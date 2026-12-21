import asyncio
from dataclasses import replace
from threading import Event, Lock

import httpx
import pytest

from breakwater.api import app
from breakwater.sandbox import suites
from breakwater.sandbox.scenarios import (
    SCENARIOS,
    Scenario,
    ScenarioRun,
    ScenarioVariant,
    run_scenario,
)
from breakwater.sandbox.suites import SUITES, RunPlan, summarize_trials
from breakwater.traces import ExecutionTrace, TraceStore


@pytest.mark.asyncio
async def test_suite_keeps_trial_results_distinct_and_retrievable() -> None:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        catalog = await client.get("/api/suites")
        response = await client.post("/api/suites/quick/run?trials=2&seeds=held-out")
        invalid = await client.post("/api/suites/quick/run?trials=0")
        unknown = await client.post("/api/suites/unknown/run")
        assert response.status_code == 200
        run = response.json()
        stored_traces = await asyncio.gather(
            *(
                client.get(f"/api/traces/{trial['trace_id']}")
                for case in run["results"]
                for trial in case["trials"]
            )
        )

    assert [item["id"] for item in catalog.json()] == ["quick", "full", "regression", "coverage"]
    assert invalid.status_code == 422 and unknown.status_code == 404
    assert (run["passed_trials"], run["failed_trials"]) == (32, 0)
    assert len({trace.json()["id"] for trace in stored_traces}) == len(stored_traces) == 32
    assert all(trace.status_code == 200 for trace in stored_traces)
    assert [(case["scenario_id"], case["variant"]) for case in run["results"]] == [
        (scenario, variant)
        for scenario in SUITES["quick"].scenario_ids
        for variant in ("held-out-1", "held-out-2")
    ]
    assert all(case["status"] == "passed" for case in run["results"])
    assert all(
        trial["invoices"][0]["attempts"] == 2
        for case in run["results"]
        if case["scenario_id"] == "R5"
        for trial in case["trials"]
    )


@pytest.mark.asyncio
async def test_runner_limits_concurrent_trials_and_rejects_an_overlapping_suite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = suites.run_trial
    all_workers_started = Event()
    release_workers = Event()
    lock = Lock()
    active = 0
    peak = 0

    def paused_trial(
        scenario: Scenario, variant: ScenarioVariant, store: TraceStore
    ) -> ScenarioRun:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active, peak)
            if active == suites.SUITE_WORKERS:
                all_workers_started.set()
        try:
            if not release_workers.wait(timeout=5):
                raise TimeoutError("Trial worker was not released")
            return original(scenario, variant, store)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(suites, "run_trial", paused_trial)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        running = asyncio.create_task(client.post("/api/suites/quick/run"))
        try:
            assert await asyncio.to_thread(all_workers_started.wait, 3)
            busy = await client.post("/api/suites/quick/run")
            assert busy.status_code == 429
        finally:
            release_workers.set()
            finished = await running

    assert peak == suites.SUITE_WORKERS
    assert finished.status_code == 200
    assert finished.json()["variants"] == ["baseline"]
    assert finished.json()["trials_per_variant"] == 1


def test_mixed_results_for_one_scenario_and_seed_are_flaky() -> None:
    scenario = SCENARIOS["B1"]
    passed = run_scenario(scenario, ExecutionTrace())
    failed = replace(passed, passed=False)

    summary = summarize_trials(scenario, "baseline", [passed, failed, passed])

    assert summary.status == "flaky"
    assert summary.passed_trials == 2 and len(summary.trials) == 3


def test_progress_keeps_pending_trials_in_their_planned_cells() -> None:
    routine, outage = SCENARIOS["B1"], SCENARIOS["R5"]
    plan = RunPlan(
        suite_id="quick",
        scenarios=(routine, outage),
        variants=("baseline", "held-out-1"),
        trials=2,
    )
    ordinary = run_scenario(routine, ExecutionTrace())
    failed = run_scenario(outage, ExecutionTrace(), "held-out-1", single_attempt=True)
    progress = plan.progress({0: ordinary, 6: failed})

    assert (progress.passed_trials, progress.failed_trials) == (1, 1)
    assert [(case.scenario_id, case.variant, case.seed) for case in progress.results] == [
        (scenario.id, variant, scenario.seed_for(variant))
        for scenario in plan.scenarios
        for variant in plan.variants
    ]
    assert [case.trials for case in progress.results] == [[ordinary], [], [], [failed]]
    assert all(case.status == "pending" for case in progress.results)
