from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from breakwater.cassettes import CassetteStore
from breakwater.evaluate import Count, measure_live_selections, score_suite
from breakwater.models import Provider
from breakwater.sandbox.scenarios import SCENARIOS, run_scenario
from breakwater.sandbox.seed import DEMO_INVOICE
from breakwater.sandbox.suites import RunPlan
from breakwater.traces import ExecutionTrace, TraceStore


def test_suite_scores_keep_failures_and_held_out_seeds() -> None:
    scenario = SCENARIOS["R5"]
    plan = RunPlan(
        suite_id="full", scenarios=(scenario,), variants=("baseline", "held-out-1"), trials=1
    )
    failed = run_scenario(scenario, ExecutionTrace(), single_attempt=True)
    recovered = run_scenario(scenario, ExecutionTrace(), "held-out-1")
    report = score_suite(plan.report([failed, recovered]))

    assert report.trials == Count(1, 2)
    assert report.held_out == Count(1, 1)
    assert report.checks["exactly_one_payment"] == Count(1, 2)
    assert report.cases[0].trials[0].failed_checks == (
        "disposition:INV-2001",
        "exactly_one_payment",
    )
    assert report.cases[1].seed == scenario.held_out_seeds[0]


@pytest.mark.asyncio
async def test_live_selection_uses_one_request_per_provider_and_saves_the_actual_model(
    tmp_path: Path,
) -> None:
    providers = tuple(
        Provider(
            name, f"https://{name}.test/chat/completions", f"{name}-alias", SecretStr("stub"), 1, 1
        )
        for name in ("groq", "openrouter")
    )
    calls = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "openrouter.test":
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "id": "completion-test",
                "object": "chat.completion",
                "created": 1,
                "model": "provider-model-version",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": DEMO_INVOICE}}
                ],
            },
        )

    cassettes = CassetteStore(tmp_path / "cassettes", tmp_path / "bundled")
    store = TraceStore(tmp_path / "traces.sqlite3")
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        passed, failed = await measure_live_selections(store, cassettes, providers, client)

    assert calls == ["groq.test", "openrouter.test"]
    assert passed.passed and passed.model == "provider-model-version" and passed.payment_count == 1
    assert passed.cassette_id is not None
    recording = cassettes.load(passed.cassette_id)
    assert (
        recording is not None and recording.origin == "provider" and recording.model == passed.model
    )
    assert not failed.passed and failed.error == "NoModelAvailable" and failed.cassette_id is None
