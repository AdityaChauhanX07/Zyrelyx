import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace

import httpx
import pytest
from pytest_asyncio import fixture

from breakwater.api import app
from breakwater.policy.compiler import REFERENCE_POLICY
from breakwater.sandbox.oracles import approval_before_payment
from breakwater.sandbox.payables import process_invoice
from breakwater.sandbox.seed import DEMO_SEED, build_world

QUEUE = "/api/sandbox/approvals"
PAY = "/gw/tools/create_payment"
POLICY_REVIEWS = "/api/policies/reviews"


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


@pytest.mark.asyncio
async def test_policy_review_decisions_are_session_scoped_and_idempotent(
    client: httpx.AsyncClient,
) -> None:
    agent, reviewer = await sandbox_headers(client)
    other_agent, other_reviewer = await sandbox_headers(client)
    reference = (await client.get("/api/policies/reference")).json()
    assert reference == {"document": REFERENCE_POLICY}
    assert (await client.post(POLICY_REVIEWS, headers=agent, json=reference)).status_code == 403

    created = await client.post(POLICY_REVIEWS, headers=reviewer, json=reference)
    review = created.json()
    assert created.status_code == 201 and review["decision"] is None
    path = f"{POLICY_REVIEWS}/{review['id']}"
    approve = {"decision": "approved"}
    assert (await client.get(path, headers=other_reviewer)).status_code == 404
    assert (await client.get(path, headers=agent)).status_code == 403
    assert (await client.post(f"{path}/decision", headers=agent, json=approve)).status_code == 403

    first, retry = await asyncio.gather(
        client.post(f"{path}/decision", headers=reviewer, json=approve),
        client.post(f"{path}/decision", headers=reviewer, json=approve),
    )
    decided = first.json()
    assert first.status_code == retry.status_code == 200
    assert decided == retry.json() and decided["decision"] == "approved"
    assert decided["decided_at"]
    revision = decided["activated_sha256"]
    assert len(revision) == 64
    saved = await client.get(path, headers=reviewer)
    assert saved.json() == decided and saved.headers["Cache-Control"] == "no-store"
    repeated = await client.post(POLICY_REVIEWS, headers=reviewer, json=reference)
    assert repeated.status_code == 200 and repeated.json() == decided
    conflict = await client.post(
        f"{path}/decision", headers=reviewer, json={"decision": "rejected"}
    )
    assert conflict.status_code == 409

    traces = [
        r.headers["X-Breakwater-Trace-Id"]
        for r in (first, retry)
        if "X-Breakwater-Trace-Id" in r.headers
    ]
    assert len(traces) == 1
    spans = (await client.get(f"/api/traces/{traces[0]}")).json()["spans"]
    assert [(span["name"], span["policy_effect"], span["reference"]) for span in spans] == [
        ("review_policy_draft", "approved", review["id"]),
        ("activate_policy", None, revision),
    ]
    for headers, expected_version in ((agent, [revision]), (other_agent, [])):
        run = await client.post(
            "/gw/tools/create_payment", headers=headers, json={"invoice_id": "INV-2001"}
        )
        assert run.status_code == 200
        trace = await client.get(f"/api/traces/{run.headers['X-Breakwater-Trace-Id']}")
        assert [
            span["reference"] for span in trace.json()["spans"] if span["name"] == "active_policy"
        ] == expected_version


@pytest.mark.asyncio
async def test_failed_policy_checks_prevent_approval_of_a_revised_draft(
    client: httpx.AsyncClient,
) -> None:
    _, reviewer = await sandbox_headers(client)
    baseline = (await client.post(POLICY_REVIEWS, headers=reviewer, json={})).json()
    document = REFERENCE_POLICY.replace("greater than ₹50,000", "greater than ₹60,000")
    created = await client.post(POLICY_REVIEWS, headers=reviewer, json={"document": document})
    review = created.json()

    assert created.status_code == 201 and baseline["id"] != review["id"]
    assert review["draft"]["status"] == "blocked"
    path = f"{POLICY_REVIEWS}/{review['id']}/decision"
    blocked = await client.post(path, headers=reviewer, json={"decision": "approved"})
    assert blocked.status_code == 409
    rejected = await client.post(path, headers=reviewer, json={"decision": "rejected"})
    assert rejected.status_code == 200 and rejected.json()["decision"] == "rejected"
    assert (
        await client.get(f"{POLICY_REVIEWS}/{baseline['id']}", headers=reviewer)
    ).json() == baseline
