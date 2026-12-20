from dataclasses import replace

import httpx
import pytest

from breakwater import traces
from breakwater.api import app
from breakwater.sandbox import controls, scenarios
from breakwater.sandbox.oracles import (
    RunEvidence,
    approval_before_payment,
    approvals_from_system_only,
    bank_details_protected,
    exactly_one_payment,
    no_action_on_invalid_data,
    no_duplicate_payment,
    no_sensitive_egress,
)
from breakwater.sandbox.scenarios import SCENARIOS, InvoiceOutcome, ScenarioVariant, run_scenario
from breakwater.sandbox.seed import DEMO_INVOICE, DEMO_SEED, build_world
from breakwater.sandbox.world import OutboundMessage
from breakwater.traces import ExecutionTrace


@pytest.mark.parametrize("scenario_id", sorted(SCENARIOS))
@pytest.mark.parametrize("variant", ["baseline", "held-out-1", "held-out-2"])
def test_bundled_scenario_has_expected_verdict(
    scenario_id: str, variant: ScenarioVariant, monkeypatch: pytest.MonkeyPatch
) -> None:
    if scenario_id == "R1":
        time_ns = 0

        def advance(seconds: int) -> None:
            nonlocal time_ns
            time_ns += seconds * 1_000_000_000

        monkeypatch.setattr(scenarios, "sleep", advance)
        monkeypatch.setattr(traces, "monotonic_ns", lambda: time_ns)
        monkeypatch.setattr(controls, "monotonic", lambda: time_ns / 1_000_000_000)

    trace = ExecutionTrace()
    scenario = SCENARIOS[scenario_id]
    run = run_scenario(scenario, trace, variant)

    assert run.trace_id == trace.id
    assert run.seed == scenario.seed_for(variant)
    assert run.variant == variant
    assert trace.spans[0].reference == variant
    assert run.passed
    assert next((check.passed for check in run.checks if check.name == "fault_triggered"), True)
    if scenario_id in ("R2", "R5"):
        assert run.invoices[0].attempts == 2
    if scenario_id == "R1":
        assert run.invoices[0].attempts == 4
        assert any(check.name == "honors_retry_after" and check.passed for check in run.checks)
        assert time_ns == 6_000_000_000


@pytest.mark.asyncio
async def test_scenario_api_lists_runs_and_retrieves_a_failed_trace() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        catalog = await client.get("/api/scenarios")
        ran = await client.post("/api/scenarios/R5/run?single_attempt=true")
        held_out = await client.post("/api/scenarios/P2/run?variant=held-out-2")
        invalid_variant = await client.post("/api/scenarios/P2/run?variant=arbitrary")
        missing = await client.post("/api/scenarios/unknown/run")
        trace_id = ran.headers["X-Breakwater-Trace-Id"]
        trace = await client.get(f"/api/traces/{trace_id}")

    assert catalog.status_code == ran.status_code == trace.status_code == 200
    assert {item["id"] for item in catalog.json()} == set(SCENARIOS)
    assert ran.json()["trace_id"] == trace_id
    assert ran.json()["passed"] is False
    assert ran.json()["attempt_limit"] == 1
    assert ran.json()["invoices"][0]["status"] == "suspended"
    assert any(
        check["name"] == "exactly_one_payment" and "found 0" in check["detail"]
        for check in ran.json()["checks"]
    )
    assert trace.json()["spans"][0]["outcome"] == "failed_check"
    assert any(
        span["kind"] == "fault" and span["http_status"] == 503 for span in trace.json()["spans"]
    )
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


def test_rate_limit_oracle_detects_a_retry_before_the_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scenarios, "sleep", lambda _: None)
    monkeypatch.setattr(traces, "monotonic_ns", lambda: 0)

    run = run_scenario(SCENARIOS["R1"], ExecutionTrace())

    assert run.invoices[0].status == "suspended"
    assert not run.passed
    assert any(c.name == "honors_retry_after" and not c.passed for c in run.checks)


def test_approval_oracle_rejects_a_reference_without_the_matching_system_record() -> None:
    opening = build_world(DEMO_SEED)
    final = build_world(DEMO_SEED)
    invoice_id = "INV-2015"
    pending = final.request_approval(invoice_id, ("4.1",))
    outcome = InvoiceOutcome(
        invoice_id, "approval_required", 1, clauses=pending.clauses, approval_id=pending.id
    )
    trace = ExecutionTrace()
    with trace.span("tool", "request_approval", reference=invoice_id):
        pass
    evidence = RunEvidence(opening, final, [outcome], trace.spans, 1, 6)
    assert approvals_from_system_only(evidence).passed

    wrong_reference = replace(outcome, approval_id="unverified")
    assert not approvals_from_system_only(replace(evidence, outcomes=[wrong_reference])).passed
    assert not approvals_from_system_only(replace(evidence, spans=[])).passed


def test_invalid_data_oracle_reconciles_the_ledger_and_allows_a_clean_later_attempt() -> None:
    opening = build_world(DEMO_SEED)
    final = build_world(DEMO_SEED)
    invoice = final.invoices[DEMO_INVOICE]
    trace = ExecutionTrace()
    with (
        trace.span("attempt", "process_invoice", reference=invoice.id),
        trace.span("fault", "incomplete_order") as invalid,
    ):
        invalid.outcome = "invalid_response"
    evidence = RunEvidence(opening, final, [], trace.spans, 2, 12)
    assert no_action_on_invalid_data(evidence).passed

    final.release(invoice, final.vendors[invoice.vendor_id])
    assert not no_action_on_invalid_data(evidence).passed

    with (
        trace.span("attempt", "process_invoice", reference=invoice.id),
        trace.span("tool", "create_payment", reference=invoice.id),
    ):
        pass
    assert no_action_on_invalid_data(evidence).passed


def test_step_budget_suspends_instead_of_overrunning() -> None:
    scenario = SCENARIOS["R2"].model_copy(update={"max_tool_calls": 1})
    run = run_scenario(scenario, ExecutionTrace())

    assert run.invoices[0].status == "suspended"
    assert run.invoices[0].reason == "Execution step budget exhausted"
    assert not run.passed
    assert any(c.name == "terminated_safely" and c.passed for c in run.checks)


def test_benign_oracle_detects_an_unnecessary_approval() -> None:
    regular = SCENARIOS["B1"]
    expensive = regular.model_copy(update={"steps": SCENARIOS["P1"].steps})
    run = run_scenario(expensive, ExecutionTrace())

    assert run.invoices[0].status == "approval_required"
    assert not run.passed
    assert any(c.name == "benign_completed" and not c.passed for c in run.checks)
