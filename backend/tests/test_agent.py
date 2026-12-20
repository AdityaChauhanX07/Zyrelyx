import json

import httpx
import pytest

from breakwater import api
from breakwater.models import ModelRouter, configured_providers
from breakwater.sandbox.seed import DEMO_SEED, build_world


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("selection", "finish_reason", "expected", "last_tool"),
    [
        (" INV-2001\n", "stop", "paid", "create_payment"),
        ("INV-2010", "stop", "held", "get_goods_receipt"),
        ("INV-2013", "stop", "approval_required", "request_approval"),
        ("INV-9999", "stop", None, None),
        ("INV-2001 and INV-2002", "stop", None, None),
        ("INV-2001", "length", None, None),
    ],
)
async def test_agent_selects_one_invoice_and_keeps_checks_in_the_runner(
    monkeypatch: pytest.MonkeyPatch,
    selection: str,
    finish_reason: str,
    expected: str | None,
    last_tool: str | None,
) -> None:
    monkeypatch.setenv("BREAKWATER_MODEL_GATEWAY_TOKEN", "gateway-test")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_MODEL", "test-model")
    monkeypatch.setenv("GROQ_RPM", "1")
    monkeypatch.setenv("GROQ_RPD", "1")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    world = build_world(DEMO_SEED)
    monkeypatch.setattr(api, "build_world", lambda _: world)
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        payload = json.loads(request.content)
        assert payload["model"] == "test-model"
        identifiers = {line.split()[0] for line in payload["messages"][1]["content"].splitlines()}
        assert identifiers == set(world.invoices)
        return httpx.Response(
            200,
            json={
                "id": "agent-test",
                "object": "chat.completion",
                "created": 1,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": selection},
                        "finish_reason": finish_reason,
                    }
                ],
            },
        )

    async with (
        api.app.router.lifespan_context(api.app),
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://test"
        ) as client,
    ):
        api.app.state.model_router = ModelRouter(upstream, configured_providers())
        url = "/api/sandbox/payables/agent"
        unauthorized = await client.post(url, json={})
        response = await client.post(
            url, json={"seed": DEMO_SEED}, headers={"Authorization": "Bearer gateway-test"}
        )
        trace_id = response.headers["X-Breakwater-Trace-Id"]
        trace = await client.get(f"/api/traces/{trace_id}")

    assert unauthorized.status_code == 401
    assert calls == 1
    assert trace.status_code == 200
    spans = trace.json()["spans"]
    assert [span["name"] for span in spans[:2]] == ["list_open_invoices", "chat.completions"]
    if expected is None:
        assert response.status_code == 502
        assert len(spans) == 2
        assert not world.payments
        assert not world.approvals
        return

    assert response.status_code == 200
    run = response.json()
    assert (run["provider"], run["model"]) == ("groq", "test-model")
    decision = run["decision"]
    assert decision["invoice_id"] == selection.strip()
    assert decision["status"] == expected
    assert decision["trace"][0]["tool"] == "list_open_invoices"
    assert decision["trace"][-1]["tool"] == last_tool
    assert [span["name"] for span in spans if span["kind"] == "tool"] == [
        call["tool"] for call in decision["trace"]
    ]
    assert len(world.payments) == (1 if expected == "paid" else 0)
    assert len(world.approvals) == (1 if expected == "approval_required" else 0)
