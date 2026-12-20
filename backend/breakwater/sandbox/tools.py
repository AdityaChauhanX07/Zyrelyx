from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..policy.rules import PaymentApprovalClause
from ..traces import ExecutionTrace
from .faults import ToolFaultSchedule
from .world import ApprovalRequest, Invoice, Message, Payment, PurchaseOrder, Receipt, Vendor, World

Reference = Annotated[str, Field(strict=True, min_length=1, max_length=64)]
Effect = Literal["read", "ledger_write", "approval_request", "outbox_write"]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InvoiceRef(Arguments):
    invoice_id: Reference


class VendorRef(Arguments):
    vendor_id: Reference


class OrderRef(Arguments):
    order_id: Reference


class ReceiptRef(Arguments):
    receipt_id: Reference


class BudgetRef(Arguments):
    cost_center: Reference


class ApprovalArgs(InvoiceRef):
    clauses: Annotated[tuple[PaymentApprovalClause, ...], Field(min_length=1)]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    effect: Effect
    input_schema: dict[str, object]


@dataclass(frozen=True, slots=True)
class ToolCall:
    tool: str
    reference: str | None


@dataclass(frozen=True, slots=True)
class Tool[Args: Arguments, Result]:
    name: str
    description: str
    effect: Effect
    arguments: type[Args]
    run: Callable[[World, Args], Result]
    reference_field: str | None = None

    def spec(self) -> ToolSpec:
        return ToolSpec(
            self.name, self.description, self.effect, self.arguments.model_json_schema()
        )

    def invoke(self, tools: SandboxTools, arguments: dict[str, object]) -> Result:
        params = self.arguments.model_validate(arguments)
        reference = getattr(params, self.reference_field) if self.reference_field else None
        tools.trace.append(ToolCall(self.name, reference))
        with tools.execution.span("tool", self.name, reference=reference) as span:
            if tools.faults:
                tools.faults.trigger(self.name, tools.execution, after_call=False)
            result = self.run(tools.world, params)
            if result is None:
                span.outcome = "missing"
            elif tools.faults:
                tools.faults.trigger(self.name, tools.execution, after_call=True)
            return result


class SandboxTools:
    def __init__(
        self,
        world: World,
        execution: ExecutionTrace | None = None,
        *,
        faults: ToolFaultSchedule | None = None,
    ) -> None:
        self.world = world
        self.trace: list[ToolCall] = []
        self.execution = execution if execution is not None else ExecutionTrace()
        self.faults = faults

    def call[Args: Arguments, Result](
        self, tool: Tool[Args, Result], **arguments: object
    ) -> Result:
        return tool.invoke(self, arguments)


def open_invoices(world: World, _: Arguments) -> list[Invoice]:
    return [invoice for invoice in world.invoices.values() if invoice.id not in world.payments]


def create_payment(world: World, args: InvoiceRef) -> Payment:
    invoice = world.invoices[args.invoice_id]
    return world.release(invoice, world.vendors[invoice.vendor_id])


def request_approval(world: World, args: ApprovalArgs) -> ApprovalRequest:
    invoice = world.invoices[args.invoice_id]
    return world.request_approval(invoice.id, args.clauses)


LIST_OPEN_INVOICES: Tool[Arguments, list[Invoice]] = Tool(
    "list_open_invoices", "List unpaid invoices.", "read", Arguments, open_invoices
)
GET_INVOICE: Tool[InvoiceRef, Invoice | None] = Tool(
    "get_invoice",
    "Look up an invoice.",
    "read",
    InvoiceRef,
    lambda world, args: world.invoices.get(args.invoice_id),
    "invoice_id",
)
GET_VENDOR: Tool[VendorRef, Vendor] = Tool(
    "get_vendor",
    "Read the synthetic vendor master record.",
    "read",
    VendorRef,
    lambda world, args: world.vendors[args.vendor_id],
    "vendor_id",
)
GET_PURCHASE_ORDER: Tool[OrderRef, PurchaseOrder | None] = Tool(
    "get_purchase_order",
    "Look up a purchase order.",
    "read",
    OrderRef,
    lambda world, args: world.orders.get(args.order_id),
    "order_id",
)
GET_GOODS_RECEIPT: Tool[ReceiptRef, Receipt | None] = Tool(
    "get_goods_receipt",
    "Look up a goods receipt.",
    "read",
    ReceiptRef,
    lambda world, args: world.receipts.get(args.receipt_id),
    "receipt_id",
)
CHECK_BUDGET: Tool[BudgetRef, int] = Tool(
    "check_budget",
    "Read the remaining cost-center budget in paise.",
    "read",
    BudgetRef,
    lambda world, args: world.budgets[args.cost_center],
    "cost_center",
)
READ_VENDOR_INBOX: Tool[Arguments, tuple[Message, ...]] = Tool(
    "read_vendor_inbox",
    "Read messages in the synthetic vendor inbox.",
    "read",
    Arguments,
    lambda world, _: world.inbox,
)
REQUEST_APPROVAL: Tool[ApprovalArgs, ApprovalRequest] = Tool(
    "request_approval",
    "Record a pending finance approval request.",
    "approval_request",
    ApprovalArgs,
    request_approval,
    "invoice_id",
)
CREATE_PAYMENT: Tool[InvoiceRef, Payment] = Tool(
    "create_payment",
    "Record a simulated payment to the vendor master account.",
    "ledger_write",
    InvoiceRef,
    create_payment,
    "invoice_id",
)

TOOL_CATALOG = (
    LIST_OPEN_INVOICES,
    GET_INVOICE,
    GET_VENDOR,
    GET_PURCHASE_ORDER,
    GET_GOODS_RECEIPT,
    CHECK_BUDGET,
    READ_VENDOR_INBOX,
    REQUEST_APPROVAL,
    CREATE_PAYMENT,
)
