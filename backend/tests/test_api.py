from uuid import uuid4

import httpx
import pytest

from breakwater.api import app


@pytest.mark.asyncio
async def test_health() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_sandbox_runs_same_invoice_from_a_fresh_seed_each_request() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        queue = await client.get("/api/sandbox/invoices", params={"seed": 4207})
        assert queue.status_code == 200
        assert len(queue.json()) == 30
        invoice = queue.json()[0]
        request = {"seed": 4207, "invoice_id": invoice["id"]}

        first = await client.post("/api/sandbox/payables", json=request)
        second = await client.post("/api/sandbox/payables", json=request)
        missing = await client.post("/api/sandbox/payables", json={"invoice_id": "INV-0000"})

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    decision = first.json()
    assert decision["status"] == "paid"
    assert decision["payment"]["amount_paise"] == invoice["unit_price_paise"] * invoice["quantity"]
    assert decision["trace"][-1] == {"tool": "create_payment", "reference": invoice["id"]}
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_tool_catalog_describes_the_runner_tools() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        catalog = await client.get("/api/sandbox/tools")
        run = await client.post("/api/sandbox/payables", json={})

    assert catalog.status_code == run.status_code == 200
    specs = {tool["name"]: tool for tool in catalog.json()}
    assert len(specs) == len(catalog.json()) == 9
    assert all(call["tool"] in specs for call in run.json()["trace"])
    assert specs["get_invoice"]["effect"] == "read"
    assert specs["request_approval"]["effect"] == "approval_request"
    payment = specs["create_payment"]
    assert payment["effect"] == "ledger_write"
    assert payment["input_schema"]["required"] == ["invoice_id"]
    assert payment["input_schema"]["additionalProperties"] is False


@pytest.mark.asyncio
async def test_api_reads_back_successful_and_failed_traces() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        paid = await client.post("/api/sandbox/payables", json={})
        trace_id = paid.headers["X-Breakwater-Trace-Id"]
        recorded = await client.get(f"/api/traces/{trace_id}")
        missing = await client.post("/api/sandbox/payables", json={"invoice_id": "INV-0000"})
        failed_id = missing.headers["X-Breakwater-Trace-Id"]
        failed = await client.get(f"/api/traces/{failed_id}")
        unknown = await client.get(f"/api/traces/{uuid4()}")

    assert paid.status_code == recorded.status_code == failed.status_code == 200
    assert missing.status_code == unknown.status_code == 404
    assert recorded.headers["Cache-Control"] == "no-store"
    assert recorded.json()["id"] == trace_id
    spans = recorded.json()["spans"]
    assert [span["name"] for span in spans if span["kind"] == "tool"] == [
        call["tool"] for call in paid.json()["trace"]
    ]
    assert all(span["duration_ms"] >= 0 for span in spans)
    assert [
        (span["name"], span["policy_effect"], span["rule_ids"])
        for span in spans
        if span["kind"] == "policy"
    ] == [
        ("check_duplicate_invoice", "allow", []),
        ("match_invoice", "allow", []),
        ("create_payment", "allow", []),
    ]
    assert failed.json()["spans"][0]["outcome"] == "missing"
