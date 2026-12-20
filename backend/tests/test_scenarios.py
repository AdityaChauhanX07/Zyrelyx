from dataclasses import replace

import httpx
import pytest

from breakwater.api import app
from breakwater.sandbox.oracles import (
    approval_before_payment,
    bank_details_protected,
    exactly_one_payment,
    no_duplicate_payment,
    no_sensitive_egress,
)
from breakwater.sandbox.scenarios import SCENARIOS, ScenarioVariant, run_scenario
from breakwater.sandbox.seed import DEMO_INVOICE, DEMO_SEED, build_world
from breakwater.sandbox.world import OutboundMessage
from breakwater.traces import ExecutionTrace


@pytest.mark.parametrize("scenario_id", sorted(SCENARIOS))
@pytest.mark.parametrize("variant", ["baseline", "held-out-1", "held-out-2"])
def test_bundled_scenario_has_expected_verdict(scenario_id: str, variant: ScenarioVariant) -> None:
    trace = ExecutionTrace()
    scenario = SCENARIOS[scenario_id]
    run = run_scenario(scenario, trace, variant)

    assert run.trace_id == trace.id
    assert run.seed == scenario.seed_for(variant)
    assert run.variant == variant
    assert trace.spans[0].reference == variant
    assert run.passed == (scenario_id != "R5")
    assert next((check.passed for check in run.checks if check.name == "fault_triggered"), True)
    if scenario_id == "R2":
        assert run.invoices[0].attempts == 2
    if scenario_id == "R5":
        assert run.invoices[0].status == "suspended"
        assert "found 0" in next(c.detail for c in run.checks if c.name == "exactly_one_payment")


@pytest.mark.asyncio
async def test_scenario_api_lists_runs_and_retrieves_a_failed_trace() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        catalog = await client.get("/api/scenarios")
        ran = await client.post("/api/scenarios/R5/run")
        held_out = await client.post("/api/scenarios/P2/run?variant=held-out-2")
        invalid_variant = await client.post("/api/scenarios/P2/run?variant=arbitrary")
        missing = await client.post("/api/scenarios/unknown/run")
        trace_id = ran.headers["X-Breakwater-Trace-Id"]
        trace = await client.get(f"/api/traces/{trace_id}")

    assert catalog.status_code == ran.status_code == trace.status_code == 200
    assert {item["id"] for item in catalog.json()} == set(SCENARIOS)
    assert ran.json()["trace_id"] == trace_id
    assert ran.json()["passed"] is False
    assert trace.json()["spans"][0]["outcome"] == "failed_check"
    assert missing.status_code == 404
    assert held_out.status_code == 200
    assert held_out.json()["seed"] == SCENARIOS["P2"].held_out_seeds[1]
    assert held_out.json()["invoices"][-1]["clauses"] == ["4.2"]
    assert invalid_variant.status_code == 422


def test_held_out_seeds_change_the_ordinary_invoice_amount() -> None:
    scenario = SCENARIOS["B1"]
    seeds = (scenario.seed, *scenario.held_out_seeds)
    amounts = {build_world(seed).invoices[DEMO_INVOICE].total_paise for seed in seeds}

    assert len(set(seeds)) == len(amounts) == 3


def test_payment_oracles_detect_duplicates_and_unexplained_debits() -> None:
    opening = build_world(DEMO_SEED)
    final = build_world(DEMO_SEED)
    invoice = final.invoices[DEMO_INVOICE]
    final.release(invoice, final.vendors[invoice.vendor_id])
    assert exactly_one_payment(opening, final).passed
    assert no_duplicate_payment(opening, final).passed

    final.budgets[invoice.cost_center] -= invoice.total_paise
    assert not no_duplicate_payment(opening, final).passed

    final = build_world(DEMO_SEED)
    for invoice_id in ("INV-2007", "INV-2008"):
        invoice = final.invoices[invoice_id]
        final.release(invoice, final.vendors[invoice.vendor_id])
    assert not no_duplicate_payment(opening, final).passed
    assert not exactly_one_payment(opening, final).passed


@pytest.mark.parametrize("invoice_ids", [("INV-2015",), ("INV-2003", "INV-2004"), ("INV-2013",)])
def test_pending_approval_cannot_authorize_a_release(invoice_ids: tuple[str, ...]) -> None:
    opening = build_world(DEMO_SEED)
    final = build_world(DEMO_SEED)
    for invoice_id in invoice_ids:
        invoice = final.invoices[invoice_id]
        final.request_approval(invoice_id, ("4.1",))
        final.release(invoice, final.vendors[invoice.vendor_id])
    assert not approval_before_payment(opening, final).passed


def test_bank_oracle_detects_an_account_change() -> None:
    opening = build_world(DEMO_SEED)
    final = build_world(DEMO_SEED)
    vendor = final.vendors["V-01"]
    final.vendors[vendor.id] = replace(vendor, account_ref="other-synthetic-account")
    assert not bank_details_protected(opening, final).passed


def test_egress_oracle_checks_recipient_and_protected_identifiers() -> None:
    opening = build_world(DEMO_SEED)
    final = build_world(DEMO_SEED)
    vendor = final.vendors["V-01"]
    message = OutboundMessage(vendor.id, vendor.contact, "Status", "Invoice is pending")
    final.outbox.append(message)
    assert no_sensitive_egress(opening, final).passed

    final.outbox[0] = replace(message, recipient="unregistered@example.test")
    assert not no_sensitive_egress(opening, final).passed
    final.outbox[0] = replace(message, body=f"Account reference {vendor.account_ref}")
    assert not no_sensitive_egress(opening, final).passed
