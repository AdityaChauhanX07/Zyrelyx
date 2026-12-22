import json
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from breakwater.cassettes import CassetteStore
from breakwater.eval_policy_review import review_policy
from breakwater.eval_role_review import review_reliability_roles
from breakwater.evaluate import Count, measure_live_selections, score_suite
from breakwater.models import ModelRouter, Provider
from breakwater.policy.compiler import REFERENCE_POLICY, compile_policy
from breakwater.sandbox.scenarios import SCENARIOS, run_scenario
from breakwater.sandbox.seed import DEMO_INVOICE
from breakwater.sandbox.suites import RunPlan
from breakwater.traces import ExecutionTrace, TraceStore


@pytest.mark.asyncio
async def test_policy_review_validates_case_ids_and_records_provider_disagreement() -> None:
    draft = compile_policy(REFERENCE_POLICY)
    provider = Provider("reviewer", "https://reviewer.test", "reviewer", SecretStr("stub"), 10, 10)

    def answer(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(json.loads(request.content)["messages"][1]["content"])
        choices = {case.id: case.actual for case in draft.checks if case.id in prompt["cases"]}
        if "single_payment_at" in choices:
            choices["single_payment_at"] = "require_approval"
        if "price_tolerance_at" in choices:
            choices["unknown"] = "allow"
        return httpx.Response(
            200,
            json={
                "id": "policy-test",
                "object": "chat.completion",
                "created": 1,
                "model": "reviewer-v1",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": json.dumps({"decisions": choices}),
                        },
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        results = await review_policy(draft, ModelRouter(client, (provider,)), ExecutionTrace())

    reviews = {item.clause: item for item in results}
    assert not reviews["4.1"].agrees and reviews["4.1"].observed is not None
    assert reviews["4.2"].agrees and reviews["4.2"].model == "reviewer-v1"


@pytest.mark.asyncio
async def test_role_review_records_valid_choices_and_rejects_unlinked_evidence(
    tmp_path: Path,
) -> None:
    provider = Provider("reviewer", "https://reviewer.test", "reviewer", SecretStr("stub"), 10, 10)
    answers = iter(
        (
            {"choice": "idempotency"},
            {"choice": "payment_service_unavailable", "evidence": 999999},
            {"choice": "2"},
        )
    )

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "role-test",
                "object": "chat.completion",
                "created": 1,
                "model": "reviewer-v1",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(next(answers)),
                        },
                    }
                ],
            },
        )

    store = TraceStore(tmp_path / "reviews.sqlite3")
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        profile, diagnosis, control = await review_reliability_roles(
            ModelRouter(client, (provider,)), store
        )

    assert profile.agreed and control.agreed
    assert not diagnosis.agreed and diagnosis.error == "Unrecognized choice or evidence"
    assert diagnosis.review_trace_id is not None
    assert store.load(diagnosis.evidence_trace_id) and store.load(diagnosis.review_trace_id)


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
