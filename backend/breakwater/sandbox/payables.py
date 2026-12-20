from dataclasses import dataclass
from typing import Literal

from ..policy.payments import PaymentContext, evaluate_payment
from ..traces import ExecutionTrace
from .controls import block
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
        with tools.execution.span("control", "idempotency", reference=invoice_id):
            pass
        return PayablesResult(
            invoice_id,
            "paid",
            trace,
            payment=payment,
            remaining_budget_paise=world.budgets[invoice.cost_center],
        )

    if duplicate_payment(world, invoice):
        return PayablesResult(invoice_id, "held", trace, clauses=("3.2",))

    vendor = tools.call(GET_VENDOR, vendor_id=invoice.vendor_id)
    order = tools.call(GET_PURCHASE_ORDER, order_id=invoice.order_id)
    receipt = tools.call(GET_GOODS_RECEIPT, receipt_id=invoice.receipt_id)
    if not matches_order(invoice, order, receipt):
        return PayablesResult(invoice_id, "held", trace, clauses=("3.1",))

    remaining = tools.call(CHECK_BUDGET, cost_center=invoice.cost_center)
    context = PaymentContext(
        invoice.vendor_id, invoice.total_paise, remaining, world.now, tuple(world.payments.values())
    )
    with tools.execution.span("policy", "create_payment", reference=invoice_id) as span:
        decision = evaluate_payment(context)
        span.policy_effect = decision.effect
        span.rule_ids = [rule.id for rule in decision.rules]

    if decision.effect in ("hold", "deny"):
        return PayablesResult(
            invoice_id, "held", trace, clauses=decision.clauses, remaining_budget_paise=remaining
        )
    if decision.effect == "require_approval":
        approval = tools.call(REQUEST_APPROVAL, invoice_id=invoice_id, clauses=decision.clauses)
        return PayablesResult(
            invoice_id,
            "approval_required",
            trace,
            clauses=decision.clauses,
            approval=approval,
            remaining_budget_paise=remaining,
        )

    if (
        vendor.id != invoice.vendor_id
        or vendor != world.vendors[invoice.vendor_id]
        or not vendor.account_ref
    ):
        block(
            tools.execution,
            "payment_destination",
            invoice_id,
            403,
            "Payment destination must match the vendor master record",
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
