import json
from pathlib import Path

import httpx
import pytest

from breakwater import api
from breakwater.models import ModelRouter, configured_providers

AGENT_PATH = "/api/sandbox/payables/agent"
REFERENCE = "658239f1441e3b4096879f7f24f7949aea9f278a9ee8da1bdbb7a52e9efd030e"


@pytest.mark.asyncio
async def test_bundled_stub_replays_without_gateway_configuration() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api.app), base_url="http://test"
    ) as client:
        request = {"mode": "replay", "cassette_id": REFERENCE}
        run = await client.post(AGENT_PATH, json=request)
        repeated = await client.post(AGENT_PATH, json=request)
        wrong_seed = await client.post(AGENT_PATH, json={**request, "seed": 4208})
        missing = await client.post(AGENT_PATH, json={**request, "cassette_id": "0" * 64})
        malformed = await client.post(AGENT_PATH, json={**request, "cassette_id": "../reference"})

    assert run.status_code == repeated.status_code == 200
    assert run.json() == repeated.json()
    assert run.json()["mode"] == "replay" and run.json()["provider"] == "stub"
    assert run.json()["decision"]["payment"]["invoice_id"] == "INV-2001"
    assert (wrong_seed.status_code, missing.status_code, malformed.status_code) == (409, 404, 422)


@pytest.mark.asyncio
async def test_record_then_replay_without_another_provider_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BREAKWATER_CASSETTE_DIR", str(tmp_path))
    monkeypatch.setenv("BREAKWATER_MODEL_GATEWAY_TOKEN", "gateway-test")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_MODEL", "test-model")
    monkeypatch.setenv("GROQ_RPM", "1")
    monkeypatch.setenv("GROQ_RPD", "1")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    calls = 0

    def respond(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "id": "selection",
                "object": "chat.completion",
                "created": 1,
                "model": "test-model",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": " INV-2013\n"}}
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
        unauthorized = await client.post(AGENT_PATH, json={"mode": "record"})
        recorded = await client.post(
            AGENT_PATH, json={"mode": "record"}, headers={"Authorization": "Bearer gateway-test"}
        )
        assert recorded.status_code == 200
        cassette_id = recorded.json()["cassette_id"]
        payload = {"mode": "replay", "cassette_id": cassette_id}
        replay = await client.post(AGENT_PATH, json=payload)
        trace_id = replay.headers["X-Breakwater-Trace-Id"]
        trace = await client.get(f"/api/traces/{trace_id}")
        cassette_file = tmp_path / f"{cassette_id}.json"
        contents = json.loads(cassette_file.read_text())
        cassette_file.write_text(json.dumps({**contents, "invoice_id": "INV-2001"}))
        altered = await client.post(AGENT_PATH, json=payload)

    assert unauthorized.status_code == 401
    assert calls == 1
    assert replay.status_code == 200
    assert recorded.json()["decision"] == replay.json()["decision"]
    assert replay.json()["decision"]["status"] == "approval_required"
    assert recorded.json()["mode"] == "record"
    assert trace.json()["spans"][1]["name"] == "chat.replay"
    assert trace.json()["spans"][1]["reference"] == cassette_id
    assert contents["invoice_id"] == "INV-2013"
    assert set(contents) == {
        "version",
        "request_sha256",
        "origin",
        "provider",
        "model",
        "invoice_id",
    }
    assert altered.status_code == 409
