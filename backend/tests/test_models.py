import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from breakwater.api import app
from breakwater.models import (
    ChatMessage,
    ChatRequest,
    ModelQuotaExhausted,
    ModelRouter,
    NoModelAvailable,
    Provider,
    configured_providers,
    retry_delay,
)

GROQ = Provider(
    "groq",
    "https://api.groq.com/openai/v1/chat/completions",
    "test-primary",
    SecretStr("test"),
    1,
    2,
)
OPENROUTER = Provider(
    "openrouter",
    "https://openrouter.ai/api/v1/chat/completions",
    "test-fallback",
    SecretStr("stub"),
    5,
    5,
)
CHAT = ChatRequest(
    model="agent-default", messages=[ChatMessage(role="user", content="Invoice status")]
)


def completion(model: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "completion-test",
            "object": "chat.completion",
            "created": 1,
            "model": model,
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": "Pending approval"}}
            ],
        },
    )


@pytest.mark.asyncio
async def test_rate_limit_falls_back_without_reusing_primary_key() -> None:
    calls: list[str] = []
    second = 0.0

    def respond(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        calls.append(model)
        if request.url.host == "api.groq.com":
            assert model == GROQ.model and request.headers["Authorization"] == "Bearer test"
            return httpx.Response(429, headers={"Retry-After": "90"})
        assert model == OPENROUTER.model and request.headers["Authorization"] == "Bearer stub"
        return completion(model)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        router = ModelRouter(client, (GROQ, OPENROUTER), clock=lambda: second)
        provider, reply = await router.complete(CHAT)
        assert provider == "openrouter" and reply.model == OPENROUTER.model
        second = 60.0
        await router.complete(CHAT)
        second = 90.0
        await router.complete(CHAT)

    assert calls == [GROQ.model, OPENROUTER.model, OPENROUTER.model, GROQ.model, OPENROUTER.model]


@pytest.mark.asyncio
async def test_minute_bucket_refills_and_daily_budget_resets_in_utc() -> None:
    second = 0.0
    day = datetime(2026, 12, 20, tzinfo=UTC)
    requests = 0

    def respond(_: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return completion(GROQ.model)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        router = ModelRouter(client, (GROQ,), clock=lambda: second, wall_clock=lambda: day)
        await router.complete(CHAT)
        with pytest.raises(ModelQuotaExhausted):
            await router.complete(CHAT)
        second = 60.0
        await router.complete(CHAT)
        second = 120.0
        with pytest.raises(ModelQuotaExhausted):
            await router.complete(CHAT)
        day += timedelta(days=1)
        await router.complete(CHAT)

    assert requests == 3


@pytest.mark.asyncio
async def test_network_failure_and_invalid_completion_are_unavailable() -> None:
    hosts = []

    def respond(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "api.groq.com":
            raise httpx.ReadTimeout("provider timed out")
        return httpx.Response(200, json={"choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        router = ModelRouter(client, (GROQ, OPENROUTER))
        with pytest.raises(NoModelAvailable):
            await router.complete(CHAT)

    assert hosts == ["api.groq.com", "openrouter.ai"]


def test_retry_after_accepts_http_date() -> None:
    now = datetime(2026, 12, 20, tzinfo=UTC)
    assert retry_delay("Sun, 20 Dec 2026 00:02:00 GMT", now) == 120
    assert retry_delay("invalid", now) == 60


def test_provider_settings_follow_catalog_order(monkeypatch: pytest.MonkeyPatch) -> None:
    for prefix in ("OPENROUTER", "GROQ"):
        monkeypatch.setenv(f"{prefix}_API_KEY", "test-key")
        monkeypatch.setenv(f"{prefix}_MODEL", "account-model")
        monkeypatch.setenv(f"{prefix}_RPM", "3")
        monkeypatch.setenv(f"{prefix}_RPD", "20")

    first, second = configured_providers()

    assert (first.name, second.name) == ("groq", "openrouter")
    assert first.endpoint == GROQ.endpoint and second.endpoint == OPENROUTER.endpoint
    assert (first.requests_per_minute, first.requests_per_day) == (3, 20)


@pytest.mark.asyncio
async def test_execution_can_simulate_primary_outage_without_contacting_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("BREAKWATER_MODEL_GATEWAY_TOKEN", "gateway-test")
    contacted: list[str | None] = []

    def respond(request: httpx.Request) -> httpx.Response:
        contacted.append(request.url.host)
        return completion(OPENROUTER.model)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        app.state.model_router = ModelRouter(upstream, (GROQ, OPENROUTER))
        opened = await client.post(
            "/api/sandbox/executions", json={"fault_profile": "primary_model_unavailable"}
        )
        response = await client.post(
            "/gw/llm/v1/chat/completions",
            json=CHAT.model_dump(),
            headers={
                "Authorization": "Bearer gateway-test",
                "X-BW-Execution": opened.json()["id"],
            },
        )
        trace = await client.get("/api/traces/" + response.headers["X-Breakwater-Trace-Id"])

    assert opened.status_code == 201
    assert response.status_code == 200
    assert response.headers["X-Breakwater-Provider"] == "openrouter"
    assert contacted == ["openrouter.ai"]
    assert [(span["kind"], span["provider"]) for span in trace.json()["spans"]] == [
        ("fault", "groq"),
        ("model", "openrouter"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("primary_status", "primary_outcome"), [(429, "rate_limited"), (503, "http_error")]
)
async def test_model_gateway_requires_token_and_routes_configured_alias(
    monkeypatch: pytest.MonkeyPatch, primary_status: int, primary_outcome: str
) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("BREAKWATER_MODEL_GATEWAY_TOKEN", "gateway-test")
    path = "/gw/llm/v1/chat/completions"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: (
                    httpx.Response(primary_status)
                    if request.url.host == "api.groq.com"
                    else completion(OPENROUTER.model)
                )
            )
        ) as upstream,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        app.state.model_router = ModelRouter(upstream, (GROQ, OPENROUTER))
        unauthorized = await client.post(path, json=CHAT.model_dump())
        routed = await client.post(
            path, json=CHAT.model_dump(), headers={"Authorization": "Bearer gateway-test"}
        )
        trace_id = routed.headers["X-Breakwater-Trace-Id"]
        recorded = await client.get(f"/api/traces/{trace_id}")

    assert unauthorized.status_code == 401
    assert "X-Breakwater-Trace-Id" not in unauthorized.headers
    assert routed.status_code == recorded.status_code == 200
    assert routed.headers["X-Breakwater-Provider"] == "openrouter"
    assert [(span["provider"], span["http_status"]) for span in recorded.json()["spans"]] == [
        ("groq", primary_status),
        ("openrouter", 200),
    ]
    assert [span["outcome"] for span in recorded.json()["spans"]] == [primary_outcome, "ok"]
    assert "Invoice status" not in recorded.text
    assert "Pending approval" not in recorded.text
    assert routed.json()["choices"][0]["message"]["content"] == "Pending approval"
