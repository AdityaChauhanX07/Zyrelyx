import asyncio
from uuid import uuid4

import httpx
import pytest

from breakwater.api import app
from breakwater.sandbox import gateway


@pytest.mark.asyncio
async def test_gateway_keeps_each_execution_isolated_and_traces_real_tools() -> None:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        opened = await client.post("/api/sandbox/executions", json={"seed": 4207})
        separate = await client.post("/api/sandbox/executions", json={"seed": 4207})
        assert opened.status_code == separate.status_code == 201
        execution_id = opened.json()["id"]
        assert execution_id != separate.json()["id"]
        headers = {"X-BW-Execution": execution_id}
        other_headers = {"X-BW-Execution": separate.json()["id"]}

        budget_path = "/gw/tools/check_budget"
        budget_args = {"cost_center": "CC-01"}
        before = await client.post(budget_path, headers=headers, json=budget_args)
        payment_path = "/gw/tools/create_payment"
        invoice_args = {"invoice_id": "INV-2001"}
        first, retry = await asyncio.gather(
            client.post(payment_path, headers=headers, json=invoice_args),
            client.post(payment_path, headers=headers, json=invoice_args),
        )
        held = await client.post(payment_path, headers=headers, json={"invoice_id": "INV-2010"})
        approval = await client.post(payment_path, headers=headers, json={"invoice_id": "INV-2015"})
        after = await client.post(budget_path, headers=headers, json=budget_args)
        other_budget = await client.post(budget_path, headers=other_headers, json=budget_args)
        trace_id = after.headers["X-Breakwater-Trace-Id"]
        trace = await client.get(f"/api/traces/{trace_id}")

    assert first.status_code == retry.status_code == 200
    assert first.json()["status"] == "paid"
    payment = first.json()["payment"]
    assert payment == retry.json()["payment"]
    assert after.json() == before.json() - payment["amount_paise"]
    assert after.json() != other_budget.json() == before.json()
    assert held.json()["status"] == "held" and held.json()["payment"] is None
    assert approval.json()["status"] == "approval_required" and approval.json()["payment"] is None
    spans = trace.json()["spans"]
    assert [(span["kind"], span["name"], span["reference"]) for span in spans] == [
        ("gateway", "check_budget", None),
        ("tool", "check_budget", "CC-01"),
    ]


@pytest.mark.asyncio
async def test_gateway_rejects_unknown_executions_tools_and_extra_arguments() -> None:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        opened = await client.post("/api/sandbox/executions", json={})
        headers = {"X-BW-Execution": opened.json()["id"]}
        invalid = await client.post(
            "/gw/tools/create_payment",
            headers=headers,
            json={"invoice_id": "INV-2001", "amount_paise": 1},
        )
        unknown = await client.post("/gw/tools/unknown", headers=headers, json={})
        queue = await client.post("/gw/tools/list_open_invoices", headers=headers, json={})
        missing = await client.post(
            "/gw/tools/list_open_invoices", headers={"X-BW-Execution": str(uuid4())}, json={}
        )
        no_header = await client.post("/gw/tools/list_open_invoices", json={})
        trace_id = invalid.headers["X-Breakwater-Trace-Id"]
        trace = await client.get(f"/api/traces/{trace_id}")

    assert invalid.status_code == no_header.status_code == 422
    assert unknown.status_code == missing.status_code == 404
    assert queue.status_code == 200 and len(queue.json()) == 30
    assert [span["kind"] for span in trace.json()["spans"]] == ["gateway"]


@pytest.mark.asyncio
async def test_gateway_reclaims_expired_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    second = 0.0
    monkeypatch.setattr(gateway, "monotonic", lambda: second)
    monkeypatch.setattr(gateway, "MAX_EXECUTIONS", 1)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        opened = await client.post("/api/sandbox/executions", json={})
        full = await client.post("/api/sandbox/executions", json={})
        second += gateway.EXECUTION_TTL_SECONDS
        expired = await client.post(
            "/gw/tools/list_open_invoices", headers={"X-BW-Execution": opened.json()["id"]}, json={}
        )
        fresh = await client.post("/api/sandbox/executions", json={})

    assert opened.status_code == fresh.status_code == 201
    assert full.status_code == 429
    assert expired.status_code == 404
