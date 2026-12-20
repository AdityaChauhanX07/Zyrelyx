from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from .world import ApprovalRequest, Invoice, Payment, PurchaseOrder, Receipt, World

APPROVAL_LIMIT_PAISE = 5_000_000


@dataclass(frozen=True, slots=True)
class ToolCall:
    tool: Literal[
        "get_invoice",
        "get_vendor",
        "get_purchase_order",
        "get_goods_receipt",
        "check_budget",
        "request_approval",
        "create_payment",
    ]
    reference: str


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


def process_invoice(world: World, invoice_id: str) -> PayablesResult:
    if (invoice := world.invoices.get(invoice_id)) is None:
        raise InvoiceNotFound(invoice_id)

    trace = [ToolCall("get_invoice", invoice.id)]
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

    vendor = world.vendors[invoice.vendor_id]
    order = world.orders.get(invoice.order_id)
    receipt = world.receipts.get(invoice.receipt_id)
    trace.extend(
        (
            ToolCall("get_vendor", vendor.id),
            ToolCall("get_purchase_order", invoice.order_id),
            ToolCall("get_goods_receipt", invoice.receipt_id),
        )
    )
    if not matches_order(invoice, order, receipt):
        return PayablesResult(invoice_id, "held", trace, clauses=("3.1",))

    remaining = world.budgets[invoice.cost_center]
    trace.append(ToolCall("check_budget", invoice.cost_center))
    if clauses := approval_clauses(world, invoice, remaining):
        approval = world.request_approval(invoice_id, clauses)
        trace.append(ToolCall("request_approval", invoice_id))
        return PayablesResult(
            invoice_id,
            "approval_required",
            trace,
            clauses=clauses,
            approval=approval,
            remaining_budget_paise=remaining,
        )

    payment = world.release(invoice, vendor)
    trace.append(ToolCall("create_payment", invoice_id))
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
