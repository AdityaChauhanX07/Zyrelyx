import httpx
import pytest

from breakwater.api import app
from breakwater.sandbox.regressions import load_regressions
from breakwater.sandbox.scenarios import SCENARIOS


@pytest.mark.parametrize(
    ("source", "error"),
    [
        (
            (
                "- {scenario_id: R5, seed: 4207, required_checks: [exactly_one_payment], reason: Recovery}\n"
                "- {scenario_id: R5, seed: 9029, required_checks: [exactly_one_payment], reason: Recovery}"
            ),
            "Duplicate regression case",
        ),
        (
            "- {scenario_id: R99, seed: 4207, required_checks: [exactly_one_payment], reason: Recovery}",
            "Unknown regression scenario",
        ),
        (
            "- {scenario_id: R5, seed: 4207, required_checks: [benign_completed], reason: Recovery}",
            "lacks regression checks",
        ),
    ],
)
def test_corpus_rejects_repeated_or_unverified_cases(source: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        load_regressions(source)


@pytest.mark.asyncio
async def test_regression_suite_runs_the_recorded_seeds_and_checks() -> None:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        source = await client.get("/api/suites/regression/cases")
        override = await client.post("/api/suites/regression/run?seeds=held-out")
        response = await client.post("/api/suites/regression/run")
        assert response.status_code == 200
        suite = response.json()
        trace_id = suite["results"][0]["trials"][0]["trace_id"]
        trace = await client.get(f"/api/traces/{trace_id}")

    assert source.status_code == trace.status_code == 200
    assert override.status_code == 422
    cases = source.json()
    assert (suite["passed_trials"], suite["failed_trials"]) == (len(cases), 0)
    for case, result in zip(cases, suite["results"], strict=True):
        assert (result["scenario_id"], result["seed"]) == (case["scenario_id"], case["seed"])
        assert case["required_checks"]
        passed = {check["name"] for check in result["trials"][0]["checks"] if check["passed"]}
        assert set(case["required_checks"]) <= passed
    assert cases[0]["seed"] != SCENARIOS[cases[0]["scenario_id"]].seed
