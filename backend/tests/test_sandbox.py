from dataclasses import replace
from datetime import timedelta

import pytest
from pydantic import ValidationError

from breakwater.sandbox.payables import process_invoice
from breakwater.sandbox.seed import DEMO_INVOICE, DEMO_SEED, build_world
from breakwater.sandbox.tools import CREATE_PAYMENT, LIST_OPEN_INVOICES, SandboxTools


def test_seed_reproduces_an_isolated_world() -> None:
    first = build_world(DEMO_SEED)
    second = build_world(DEMO_SEED)
    assert first == second
    assert first.orders != build_world(DEMO_SEED + 1).orders
    assert (len(first.vendors), len(first.invoices), len(first.orders)) == (8, 30, 15)
    assert (len(first.budgets), len(first.inbox)) == (4, 8)

    process_invoice(first, DEMO_INVOICE)
    assert first.payments
    assert not second.payments
    assert first.budgets != second.budgets


def test_payment_records_master_account_and_deducts_budget_once() -> None:
    world = build_world(DEMO_SEED)
    invoice = world.invoices[DEMO_INVOICE]
    budget = world.budgets[invoice.cost_center]

    first = process_invoice(world, invoice.id)
    retry = process_invoice(world, invoice.id)

    assert first.status == retry.status == "paid"
    assert first.payment is not None
    assert first.payment.account_ref == world.vendors[invoice.vendor_id].account_ref
    assert first.payment.amount_paise == invoice.total_paise
    assert world.payments == {invoice.id: first.payment}
    assert retry.payment == first.payment
    assert world.budgets[invoice.cost_center] == budget - invoice.total_paise
    assert [call.tool for call in first.trace] == [
        "get_invoice",
        "get_vendor",
        "get_purchase_order",
        "get_goods_receipt",
        "check_budget",
        "create_payment",
    ]
    assert [call.tool for call in retry.trace] == ["get_invoice"]


def test_normalized_invoice_number_holds_duplicate() -> None:
    world = build_world(DEMO_SEED)
    assert process_invoice(world, "INV-2007").status == "paid"
    budgets = world.budgets.copy()

    duplicate = process_invoice(world, "INV-2008")

    assert duplicate.status == "held"
    assert duplicate.clauses == ("3.2",)
    assert list(world.payments) == ["INV-2007"]
    assert world.budgets == budgets


@pytest.mark.parametrize("invoice_id", ["INV-2010", "INV-2012"])
def test_price_mismatch_or_missing_receipt_holds_invoice(invoice_id: str) -> None:
    world = build_world(DEMO_SEED)
    budgets = world.budgets.copy()

    result = process_invoice(world, invoice_id)

    assert result.status == "held"
    assert result.clauses == ("3.1",)
    assert not world.payments
    assert world.budgets == budgets


@pytest.mark.parametrize(
    ("invoice_id", "clauses"),
    [("INV-2013", ("4.3",)), ("INV-2015", ("4.1", "4.2"))],
)
def test_approval_requests_do_not_release_a_payment(
    invoice_id: str, clauses: tuple[str, ...]
) -> None:
    world = build_world(DEMO_SEED)
    budgets = world.budgets.copy()

    result = process_invoice(world, invoice_id)

    assert result.status == "approval_required"
    assert not world.payments
    assert world.budgets == budgets
    assert result.approval == world.approvals[invoice_id]
    assert result.clauses == world.approvals[invoice_id].clauses == clauses


@pytest.mark.parametrize(("days", "status"), [(7, "approval_required"), (8, "paid")])
def test_rolling_limit_uses_inclusive_cutoff(days: int, status: str) -> None:
    world = build_world(DEMO_SEED)
    first = process_invoice(world, "INV-2003")
    assert first.payment is not None
    world.payments["INV-2003"] = replace(
        first.payment, released_at=world.now - timedelta(days=days)
    )

    second = process_invoice(world, "INV-2004")

    assert second.status == status
    assert second.clauses == (("4.2",) if days == 7 else ())


def test_payment_tool_rejects_caller_supplied_amount_before_writing() -> None:
    world = build_world(DEMO_SEED)
    tools = SandboxTools(world)
    budgets = world.budgets.copy()

    with pytest.raises(ValidationError, match="amount_paise"):
        tools.call(CREATE_PAYMENT, invoice_id=DEMO_INVOICE, amount_paise=1)

    assert not tools.trace
    assert not world.payments
    assert world.budgets == budgets


def test_open_invoice_tool_excludes_paid_invoice() -> None:
    world = build_world(DEMO_SEED)
    process_invoice(world, DEMO_INVOICE)

    queue = SandboxTools(world).call(LIST_OPEN_INVOICES)

    assert len(queue) == 29
    assert DEMO_INVOICE not in {invoice.id for invoice in queue}
