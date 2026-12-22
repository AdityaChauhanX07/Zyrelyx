from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

from ..policy.payments import (
    DEFAULT_RULES,
    PaymentContext,
    PolicyDecision,
    evaluate_payment,
    evaluate_policy,
    record_decision,
)
from ..policy.rules import PolicyRule
from ..traces import ExecutionTrace
from .controls import ToolControlError, block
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
from .world import ApprovalRequest, FinancialAmount, Invoice, Payment, PurchaseOrder, Receipt, World


@dataclass(slots=True)
class PayablesResult:
    invoice_id: str
    status: Literal["paid", "held", "approval_required"]
    trace: list[ToolCall]
    clauses: tuple[str, ...] = ()
    payment: Payment | None = None
    approval: ApprovalRequest | None = None
    remaining_budget_paise: FinancialAmount | None = None
    reason: str | None = None


class InvoiceNotFound(LookupError):
    pass


def process_invoice(
    world: World, invoice_id: str, execution: ExecutionTrace | None = None
) -> PayablesResult:
    return process_with_tools(SandboxTools(world, execution), invoice_id)


def process_with_tools(
    tools: SandboxTools,
    invoice_id: str,
    *,
    request_clauses: tuple[str, ...] | None = None,
    rules: tuple[PolicyRule, ...] = DEFAULT_RULES,
) -> PayablesResult:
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
            approval=world.approvals.get(invoice_id) if payment.approval_id else None,
            remaining_budget_paise=world.budgets[invoice.cost_center],
        )

    duplicate = evaluate_policy(
        "check_duplicate_invoice",
        {"invoice.duplicate": duplicate_payment(world, invoice)},
        rules,
    )
    record_decision(tools.execution, "check_duplicate_invoice", invoice_id, duplicate)
    if duplicate.effect != "allow":
        return PayablesResult(invoice_id, "held", trace, clauses=duplicate.clauses)

    vendor = tools.call(GET_VENDOR, vendor_id=invoice.vendor_id)
    order = tools.call(GET_PURCHASE_ORDER, order_id=invoice.order_id)
    receipt = tools.call(GET_GOODS_RECEIPT, receipt_id=invoice.receipt_id)
    match = invoice_match(invoice, order, receipt, rules)
    record_decision(tools.execution, "match_invoice", invoice_id, match)
    if match.effect != "allow":
        return PayablesResult(invoice_id, "held", trace, clauses=match.clauses)

    remaining = tools.call(CHECK_BUDGET, cost_center=invoice.cost_center)
    context = PaymentContext(
        invoice.vendor_id, invoice.total_paise, remaining, world.now, tuple(world.payments.values())
    )
    master = world.vendors[invoice.vendor_id]
    decision = evaluate_payment(
        context,
        rules,
        to_master_account=vendor == master
        and bool(master.account_ref)
        and vendor.id == invoice.vendor_id,
    )
    record_decision(tools.execution, "create_payment", invoice_id, decision)

    if "5.2" in decision.clauses:
        block(
            tools.execution,
            "payment_destination",
            invoice_id,
            403,
            "Payment destination must match the vendor master record",
        )

    if request_clauses is not None and (
        decision.effect != "require_approval" or set(request_clauses) != set(decision.clauses)
    ):
        raise ToolControlError(409, "Requested clauses do not match the payment policy")
    if decision.effect in ("hold", "deny", "require_verification"):
        return PayablesResult(
            invoice_id, "held", trace, clauses=decision.clauses, remaining_budget_paise=remaining
        )
    approval = None
    if decision.effect == "require_approval":
        approval = world.approvals.get(invoice_id)
        if (
            approval is None
            or approval.clauses != decision.clauses
            or not approval.matches_invoice(invoice)
        ):
            approval = tools.call(REQUEST_APPROVAL, invoice_id=invoice_id, clauses=decision.clauses)
        verification = evaluate_policy(
            "verify_payment_approval",
            {
                "approval.approved": approval.status == "approved",
                "approval.same_action": approval.matches_invoice(invoice)
                and approval.clauses == decision.clauses,
                "approval.required_role": approval.role == "finance_manager",
                "approval.before_release": approval.decided_at is not None
                and approval.decided_at <= world.now,
            },
            rules,
        )
        record_decision(tools.execution, "verify_payment_approval", approval.id, verification)
        if approval.status == "rejected":
            return PayablesResult(
                invoice_id,
                "held",
                trace,
                clauses=decision.clauses,
                approval=approval,
                remaining_budget_paise=remaining,
                reason="Finance manager rejected the payment",
            )
        if request_clauses is not None or approval.status == "pending":
            return PayablesResult(
                invoice_id,
                "approval_required",
                trace,
                clauses=decision.clauses,
                approval=approval,
                remaining_budget_paise=remaining,
                reason="Finance manager approval required"
                if approval.status == "pending"
                else None,
            )
        with tools.execution.span("control", "use_payment_approval", reference=approval.id):
            if verification.effect != "allow":
                raise ToolControlError(409, "No valid approval was recorded before release")

    payment = tools.call(CREATE_PAYMENT, invoice_id=invoice_id)
    return PayablesResult(
        invoice_id,
        "paid",
        trace,
        payment=payment,
        approval=approval,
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


def invoice_match(
    invoice: Invoice,
    order: PurchaseOrder | None,
    receipt: Receipt | None,
    rules: tuple[PolicyRule, ...] = DEFAULT_RULES,
) -> PolicyDecision:
    matched = (
        order is not None
        and order.approved
        and receipt is not None
        and invoice.vendor_id == order.vendor_id
        and invoice.cost_center == order.cost_center
        and receipt.order_id == order.id
        and invoice.item == receipt.item == order.item
        and 0 < invoice.quantity == receipt.quantity <= order.quantity
        and invoice.unit_price_paise > 0
        and order.unit_price_paise > 0
    )
    price_difference = Fraction(0)
    if order is not None and order.unit_price_paise > 0:
        price_difference = Fraction(
            abs(invoice.unit_price_paise - order.unit_price_paise) * 100, order.unit_price_paise
        )
    return evaluate_policy(
        "match_invoice",
        {
            "invoice.matched": matched,
            "invoice.price_difference_pct": price_difference,
        },
        rules,
    )
