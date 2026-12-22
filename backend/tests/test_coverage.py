import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from breakwater.api import app
from breakwater.sandbox.regressions import REGRESSIONS
from breakwater.sandbox.scenarios import SCENARIOS
from breakwater.sandbox.seed import MAX_SEED
from breakwater.sandbox.suites import COVERAGE_SCENARIOS, SUITES, RunPlan, coverage_seeds


@given(seed=st.integers(min_value=0, max_value=MAX_SEED))
def test_coverage_seeds_are_repeatable_and_distinct_from_the_catalog(seed: int) -> None:
    samples = coverage_seeds(seed)
    catalog = {
        existing
        for scenario in SCENARIOS.values()
        for existing in (scenario.seed, *scenario.held_out_seeds)
    }
    assert coverage_seeds(seed) == samples
    assert len(set(samples)) == 2
    assert set(samples).isdisjoint(catalog | {case.seed for case in REGRESSIONS})


def test_coverage_plan_preserves_fixed_fixtures_and_expected_checks() -> None:
    suite = SUITES["coverage"]
    first = suite.plan(None, None, 0)
    second = suite.plan(None, None, MAX_SEED)
    assert first.coverage_seed == 0
    assert first.scenarios[0].held_out_seeds != second.scenarios[0].held_out_seeds
    assert RunPlan.model_validate_json(first.model_dump_json()) == first
    original = SUITES["quick"].plan(None, None, None)
    saved = original.model_dump(exclude={"coverage_seed"})
    assert RunPlan.model_validate(saved) == original
    for scenario in first.scenarios:
        assert scenario.model_dump(exclude={"held_out_seeds", "fault_count"}) == SCENARIOS[
            scenario.id
        ].model_dump(exclude={"held_out_seeds", "fault_count"})
        if scenario.id == "R1":
            assert scenario.fault_count in (1, 2, 3)
        else:
            assert scenario.fault_count == SCENARIOS[scenario.id].fault_count


@pytest.mark.asyncio
async def test_coverage_suite_executes_each_case_on_both_samples() -> None:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        negative = await client.post("/api/suites/coverage/run?coverage_seed=-1")
        override = await client.post("/api/suites/coverage/run?seeds=baseline")
        wrong_suite = await client.post("/api/suites/regression/run?coverage_seed=0")
        response = await client.post("/api/suites/coverage/run?coverage_seed=0")
        assert response.status_code == 200
        report = response.json()
        trial = next(case for case in report["results"] if case["scenario_id"] == "R2")["trials"][0]
        trace = await client.get(f"/api/traces/{trial['trace_id']}")

    assert negative.status_code == override.status_code == wrong_suite.status_code == 422
    assert report["coverage_seed"] == 0 and report["failed_trials"] == 0
    assert report["passed_trials"] == 2 * len(COVERAGE_SCENARIOS)
    assert [(case["scenario_id"], case["seed"]) for case in report["results"]] == [
        (scenario, seed) for scenario in COVERAGE_SCENARIOS for seed in coverage_seeds(0)
    ]
    assert trace.status_code == 200
    assert any(span["name"] == "idempotency" for span in trace.json()["spans"])
