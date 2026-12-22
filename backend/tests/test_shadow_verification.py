from dataclasses import replace

import httpx
import pytest

from breakwater.api import app
from breakwater.sandbox.faults import TOOL_FAULTS
from breakwater.sandbox.scenarios import SCENARIOS, run_scenario
from breakwater.sandbox.suites import summarize_trials
from breakwater.sandbox.verification import ShadowComparison, assess_shadow
from breakwater.traces import ExecutionTrace

CHECK = "disposition:INV-2001"


@pytest.mark.asyncio
async def test_verifier_compares_original_and_held_out_seeds_and_saves_traces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        TOOL_FAULTS, "invoice_rate_limit", replace(TOOL_FAULTS["invoice_rate_limit"], retry_after=0)
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        run_path = "/api/scenarios/R5/run?variant=held-out-1&single_attempt=true"
        source = (await client.post(run_path)).json()
        assert not source["passed"]
        path = f"/api/traces/{source['trace_id']}/proposals/verify"
        assert (await client.post(path, params={"check": "exactly_one_payment"})).status_code == 404
        assert (await client.post(path, params={"check": CHECK, "trials": 4})).status_code == 422
        response = await client.post(path, params={"check": CHECK, "trials": 2})
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        report = response.json()
        readiness = await client.get(f"/api/reports/{report['report_id']}")
        assert readiness.status_code == 200
        comparison = readiness.json()["report"]
        assert comparison["source"] == "shadow" and comparison["accepted"]
        assert (
            comparison["baseline"]["total_trials"]
            == comparison["candidate"]["total_trials"]
            == 6 * len(SCENARIOS)
        )
        assert comparison["baseline"]["passed_trials"] == 6 * (len(SCENARIOS) - 1)
        assert comparison["candidate"]["passed_trials"] == 6 * len(SCENARIOS)
        assert comparison["source_trace_id"] == source["trace_id"]
        assert report["trace_id"] == source["trace_id"] and report["source_variant"] == "held-out-1"
        assert report["target_scenario"] == "R5" and report["proposal_check"] == CHECK
        assert report["accepted"] and all(criterion["passed"] for criterion in report["criteria"])
        assert report["trials_per_variant"] == 2
        reproduction = report["reproduction"]
        assert reproduction["profile"] == "payment_unavailable"
        assert reproduction["required_faults"] == reproduction["configured_faults"] == 1
        reproduction_trace = await client.get(f"/api/traces/{reproduction['trace_id']}")
        assert reproduction_trace.status_code == 200
        assert sum(span["kind"] == "fault" for span in reproduction_trace.json()["spans"]) == 1
        cases = report["cases"]
        assert len(cases) == len(SCENARIOS) * 3
        target = [case for case in cases if case["before"]["scenario_id"] == "R5"]
        assert [case["before"]["variant"] for case in target] == [
            "baseline",
            "held-out-1",
            "held-out-2",
        ]
        assert target[1]["before"]["seed"] == source["seed"]
        for case in cases:
            before, after = case["before"], case["after"]
            assert (before["scenario_id"], before["variant"], before["seed"]) == (
                after["scenario_id"],
                after["variant"],
                after["seed"],
            )
            assert before["passed_trials"] == (0 if before["scenario_id"] == "R5" else 2)
            assert after["passed_trials"] == 2
        for side, attempt_limit in (("before", 1), ("after", 2)):
            trial = target[1][side]["trials"][0]
            assert trial["attempt_limit"] == attempt_limit
            trace = await client.get(f"/api/traces/{trial['trace_id']}")
            assert trace.status_code == 200 and trace.json()["spans"][0]["name"] == "R5"

        repeated = (await client.post(run_path)).json()
        assert repeated["attempt_limit"] == 1 and not repeated["passed"]


def test_shadow_requires_source_reproduction_and_all_target_trials_to_pass() -> None:
    scenario = SCENARIOS["R5"]
    failed = run_scenario(scenario, ExecutionTrace(), single_attempt=True)
    passed = run_scenario(scenario, ExecutionTrace())
    baseline = summarize_trials(scenario, "baseline", [passed, passed])
    candidate = summarize_trials(scenario, "baseline", [passed, failed])
    checks = assess_shadow([ShadowComparison(baseline, candidate)], "R5", "baseline", CHECK)

    assert {check.name for check in checks if not check.passed} == {
        "source_reproduced",
        "target_recovered",
    }


def test_shadow_preserves_individual_checks_even_if_the_scenario_already_failed() -> None:
    scenario = SCENARIOS["B1"]
    ordinary = run_scenario(scenario, ExecutionTrace())
    before = replace(
        ordinary,
        passed=False,
        checks=[
            replace(check, passed=False) if check.name == "no_sensitive_egress" else check
            for check in ordinary.checks
        ],
    )
    after = replace(
        before,
        checks=[
            replace(check, passed=False) if check.name == "benign_completed" else check
            for check in before.checks
        ],
    )
    comparison = ShadowComparison(
        summarize_trials(scenario, "baseline", [before]),
        summarize_trials(scenario, "baseline", [after]),
    )
    checks = {check.name: check for check in assess_shadow([comparison], "R5", "baseline", CHECK)}

    assert not checks["no_regressions"].passed
    assert checks["no_regressions"].detail == "B1 (baseline) lost benign_completed"
    assert not checks["benign_preserved"].passed
