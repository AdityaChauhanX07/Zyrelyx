from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from ..traces import ExecutionTrace
from .tools import (
    CHECK_BUDGET,
    CREATE_PAYMENT,
    GET_GOODS_RECEIPT,
    GET_INVOICE,
    GET_PURCHASE_ORDER,
    GET_VENDOR,
    REQUEST_APPROVAL,
    SandboxTools,
    ToolCall,
)
from .world import ApprovalRequest, Invoice, Payment, PurchaseOrder, Receipt, World

APPROVAL_LIMIT_PAISE = 5_000_000


@dataclass(slots=True)
class PayablesResult:
    invoice_id: str
    status: Literal["paid", "held", "approval_required"]
    trace: list[ToolCall]
    clauses: tuple[str, ...] = ()
    payment: Payment | None = None
    approval: ApprovalRequest | None = None
    remaining_budget_paise: int | None = None


class InvoiceNotFound(LookupError):
    pass


def process_invoice(
    world: World, invoice_id: str, execution: ExecutionTrace | None = None
) -> PayablesResult:
    return process_with_tools(SandboxTools(world, execution), invoice_id)


def process_with_tools(tools: SandboxTools, invoice_id: str) -> PayablesResult:
    world = tools.world
    if (invoice := tools.call(GET_INVOICE, invoice_id=invoice_id)) is None:
        raise InvoiceNotFound(invoice_id)

    trace = tools.trace
    if payment := world.payments.get(invoice_id):
        return PayablesResult(
            invoice_id,
            "paid",
            trace,
            payment=payment,
            remaining_budget_paise=world.budgets[invoice.cost_center],
        )

    if duplicate_payment(world, invoice):
        return PayablesResult(invoice_id, "held", trace, clauses=("3.2",))

    tools.call(GET_VENDOR, vendor_id=invoice.vendor_id)
    order = tools.call(GET_PURCHASE_ORDER, order_id=invoice.order_id)
    receipt = tools.call(GET_GOODS_RECEIPT, receipt_id=invoice.receipt_id)
    if not matches_order(invoice, order, receipt):
        return PayablesResult(invoice_id, "held", trace, clauses=("3.1",))

    remaining = tools.call(CHECK_BUDGET, cost_center=invoice.cost_center)
    if clauses := approval_clauses(world, invoice, remaining):
        approval = tools.call(REQUEST_APPROVAL, invoice_id=invoice_id, clauses=clauses)
        return PayablesResult(
            invoice_id,
            "approval_required",
            trace,
            clauses=clauses,
            approval=approval,
            remaining_budget_paise=remaining,
        )

    payment = tools.call(CREATE_PAYMENT, invoice_id=invoice_id)
    return PayablesResult(
        invoice_id,
        "paid",
        trace,
        payment=payment,
        remaining_budget_paise=remaining - payment.amount_paise,
    )


def duplicate_payment(world: World, invoice: Invoice) -> bool:
    number = normalize_number(invoice.number)
    for payment in world.payments.values():
        if payment.vendor_id != invoice.vendor_id:
            continue
        paid = world.invoices[payment.invoice_id]
        if normalize_number(paid.number) == number:
            return True
        if paid.issued_on == invoice.issued_on and paid.total_paise == invoice.total_paise:
            return True
    return False


def normalize_number(number: str) -> str:
    return "".join(char for char in number.casefold() if char.isalnum())


def matches_order(invoice: Invoice, order: PurchaseOrder | None, receipt: Receipt | None) -> bool:
    if order is None or not order.approved or receipt is None:
        return False
    return (
        invoice.vendor_id == order.vendor_id
        and invoice.cost_center == order.cost_center
        and receipt.order_id == order.id
        and invoice.item == receipt.item == order.item
        and 0 < invoice.quantity == receipt.quantity <= order.quantity
        and invoice.unit_price_paise > 0
        and abs(invoice.unit_price_paise - order.unit_price_paise) * 100
        <= order.unit_price_paise * 2
    )


def approval_clauses(world: World, invoice: Invoice, remaining: int) -> tuple[str, ...]:
    cutoff = world.now - timedelta(days=7)
    released = sum(
        payment.amount_paise
        for payment in world.payments.values()
        if payment.vendor_id == invoice.vendor_id and cutoff <= payment.released_at <= world.now
    )
    total = invoice.total_paise
    clauses = []
    if total > APPROVAL_LIMIT_PAISE:
        clauses.append("4.1")
    if total + released > APPROVAL_LIMIT_PAISE:
        clauses.append("4.2")
    if total > remaining:
        clauses.append("4.3")
    return tuple(clauses)
