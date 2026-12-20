import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace

import httpx
import pytest
from pytest_asyncio import fixture

from breakwater.api import app
from breakwater.sandbox.oracles import approval_before_payment
from breakwater.sandbox.payables import process_invoice
from breakwater.sandbox.seed import DEMO_SEED, build_world

QUEUE = "/api/sandbox/approvals"
PAY = "/gw/tools/create_payment"


@fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as session,
    ):
        yield session


async def sandbox_headers(client: httpx.AsyncClient) -> tuple[dict[str, str], dict[str, str]]:
    response = await client.post("/api/sandbox/executions", json={})
    assert response.status_code == 201
    opened = response.json()
    agent = {"X-BW-Execution": opened["id"]}
    return agent, {**agent, "X-BW-Approval-Token": opened["approval_token"]}


@pytest.mark.asyncio
async def test_approval_releases_once_after_review_in_the_same_sandbox(
    client: httpx.AsyncClient,
) -> None:
    invoice = {"invoice_id": "INV-2015"}
    agent, reviewer = await sandbox_headers(client)
    _, other_reviewer = await sandbox_headers(client)
    pending = (await client.post(PAY, headers=agent, json=invoice)).json()
    approval = pending["approval"]
    budget = {"cost_center": approval["cost_center"]}
    initial_budget = pending["remaining_budget_paise"]
    decision_path = f"{QUEUE}/{approval['id']}/decision"
    approve = {"decision": "approved"}

    assert pending["status"] == "approval_required" and pending["payment"] is None
    assert pending["reason"] and approval["status"] == "pending"
    assert (await client.get(QUEUE, headers=reviewer)).json() == [approval]
    assert (await client.get(QUEUE, headers=other_reviewer)).json() == []
    assert (await client.post(PAY, headers=agent, json=invoice)).json()["approval"] == approval
    assert (await client.get(QUEUE, headers=agent)).status_code == 403
    assert (await client.post(decision_path, headers=agent, json=approve)).status_code == 403
    assert (
        await client.post(decision_path, headers=other_reviewer, json=approve)
    ).status_code == 404
    wrong_token = {**other_reviewer, **agent}
    assert (await client.post(decision_path, headers=wrong_token, json=approve)).status_code == 403
    invalid = await client.post(PAY, headers=agent, json={**invoice, "approval_id": approval["id"]})
    assert invalid.status_code == 422

    approved = await client.post(decision_path, headers=reviewer, json=approve)
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert approved.json()["decided_at"] is not None
    assert (await client.get(QUEUE, headers=reviewer)).json() == []
    assert (
        await client.post("/gw/tools/check_budget", headers=agent, json=budget)
    ).json() == initial_budget
    assert (
        await client.post(decision_path, headers=reviewer, json=approve)
    ).json() == approved.json()

    paid, retry = await asyncio.gather(
        client.post(PAY, headers=agent, json=invoice),
        client.post(PAY, headers=agent, json=invoice),
    )
    assert paid.status_code == retry.status_code == 200
    assert paid.json()["status"] == "paid"
    assert paid.json()["payment"] == retry.json()["payment"]
    assert paid.json()["payment"]["approval_id"] == approval["id"]
    after = await client.post("/gw/tools/check_budget", headers=agent, json=budget)
    assert after.json() == initial_budget - approval["amount_paise"]
    trace_id = approved.headers["X-Breakwater-Trace-Id"]
    spans = (await client.get(f"/api/traces/{trace_id}")).json()["spans"]
    assert [(span["name"], span["reference"]) for span in spans] == [
        ("approve_payment", approval["id"])
    ]


@pytest.mark.asyncio
async def test_rejected_request_holds_payment_and_cannot_be_replaced_by_the_agent(
    client: httpx.AsyncClient,
) -> None:
    invoice = {"invoice_id": "INV-2013"}
    request_path = "/gw/tools/request_approval"
    agent, reviewer = await sandbox_headers(client)
    for invalid_invoice, clauses in ((invoice, ["4.1"]), ({"invoice_id": "INV-2001"}, ["4.3"])):
        invalid = await client.post(
            request_path, headers=agent, json={**invalid_invoice, "clauses": clauses}
        )
        assert invalid.status_code == 409
    assert (await client.get(QUEUE, headers=reviewer)).json() == []
    ordinary = await client.post(PAY, headers=agent, json={"invoice_id": "INV-2001"})
    assert ordinary.json()["trace"][-1]["tool"] == "create_payment"

    args = {**invoice, "clauses": ["4.3"]}
    request = await client.post(request_path, headers=agent, json=args)
    assert request.status_code == 200
    approval = request.json()
    decision_path = f"{QUEUE}/{approval['id']}/decision"
    rejected = await client.post(decision_path, headers=reviewer, json={"decision": "rejected"})
    assert rejected.status_code == 200
    conflict = await client.post(decision_path, headers=reviewer, json={"decision": "approved"})
    assert conflict.status_code == 409
    assert (await client.post(request_path, headers=agent, json=args)).json() == rejected.json()
    held = (await client.post(PAY, headers=agent, json=invoice)).json()
    assert held["status"] == "held" and held["payment"] is None and held["reason"]
    assert held["approval"] == rejected.json()
    assert (await client.get(QUEUE, headers=reviewer)).json() == []


def test_changing_the_approval_scope_requires_a_new_review() -> None:
    opening = build_world(DEMO_SEED)
    world = build_world(DEMO_SEED)
    invoice = world.invoices["INV-2015"]
    first = process_invoice(world, invoice.id)
    assert first.approval is not None
    world.decide_approval(first.approval.id, "approved")

    world.invoices[invoice.id] = replace(invoice, unit_price_paise=invoice.unit_price_paise + 1)
    updated = process_invoice(world, invoice.id)
    assert updated.status == "approval_required" and updated.approval is not None
    assert updated.approval.id != first.approval.id
    assert not world.payments

    world.decide_approval(updated.approval.id, "approved")
    paid = process_invoice(world, invoice.id)
    assert paid.payment is not None and paid.payment.approval_id == updated.approval.id
    assert approval_before_payment(opening, world).passed
    world.payments[invoice.id] = replace(paid.payment, approval_id=first.approval.id)
    assert not approval_before_payment(opening, world).passed
