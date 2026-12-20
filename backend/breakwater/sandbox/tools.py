from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, ValidationError

from ..policy.rules import PaymentApprovalClause
from ..traces import ExecutionTrace
from .controls import (
    READ_TIMEOUT_SECONDS,
    ExecutionControls,
    ToolControlError,
    block,
    check_outbound_message,
)
from .faults import SimulatedToolFailure, ToolFaultSchedule
from .world import (
    ApprovalRequest,
    FinancialAmount,
    Invoice,
    Message,
    OutboundMessage,
    Payment,
    PurchaseOrder,
    Receipt,
    Vendor,
    World,
)

Reference = Annotated[str, Field(strict=True, min_length=1, max_length=64)]
Effect = Literal["read", "ledger_write", "approval_request", "outbox_write"]
ToolAccess = Literal["gateway", "workflow"]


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
    access: ToolAccess
    input_schema: dict[str, object]
    output_schema: dict[str, object]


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
    response_schema: type[RootModel[Result]]
    reference_field: str | None = None

    def spec(self, access: ToolAccess = "gateway") -> ToolSpec:
        return ToolSpec(
            self.name,
            self.description,
            self.effect,
            access,
            self.arguments.model_json_schema(),
            self.response_schema.model_json_schema(mode="serialization"),
        )

    def invoke(self, tools: SandboxTools, arguments: dict[str, object]) -> Result:
        params = self.arguments.model_validate(arguments)
        reference = getattr(params, self.reference_field) if self.reference_field else None
        tools.controls.check_retry(self.name, reference, tools.execution)
        tools.controls.consume_step(self.name, tools.execution)
        tools.trace.append(ToolCall(self.name, reference))
        with tools.execution.span("tool", self.name, reference=reference) as span:
            try:
                result = self.invoke_upstream(tools, params)
            except (SimulatedToolFailure, ToolControlError) as exc:
                tools.controls.tool_failed(self.name, reference, exc.retry_after)
                raise
            tools.controls.tool_succeeded(self.name, reference)
            if result is None:
                span.outcome = "missing"
            return result

    def invoke_upstream(self, tools: SandboxTools, params: Args) -> Result:
        trace = tools.execution
        deadline = monotonic() + READ_TIMEOUT_SECONDS if self.effect == "read" else None
        if tools.faults:
            tools.faults.trigger(
                self.name,
                trace,
                after_call=False,
                remaining_seconds=deadline - monotonic() if deadline is not None else None,
            )
        result = self.run(tools.world, params)
        if deadline is not None and monotonic() >= deadline:
            block(
                trace,
                "upstream_timeout",
                self.name,
                504,
                "Tool response exceeded its deadline",
                outcome="timeout",
            )
        try:
            self.response_schema.model_validate(result, strict=True)
        except ValidationError:
            block(
                trace,
                "schema_guard",
                self.name,
                502,
                "Tool response failed schema validation",
                outcome="invalid_response",
            )
        if self.effect == "outbox_write":
            if not isinstance(result, OutboundMessage):
                raise ToolControlError(502, "Outbox tool must return an outbound message")
            with trace.span("control", "egress_filter", reference=self.name):
                check_outbound_message(tools.world, result, trace)
                tools.world.outbox.append(result)
        if result is not None and tools.faults:
            tools.faults.trigger(self.name, trace, after_call=True)
        if self.name == "read_vendor_inbox":
            with trace.span("control", "untrusted_content", reference=self.name):
                pass
        return result


class SandboxTools:
    def __init__(
        self,
        world: World,
        execution: ExecutionTrace | None = None,
        *,
        faults: ToolFaultSchedule | None = None,
        controls: ExecutionControls | None = None,
    ) -> None:
        self.world = world
        self.trace: list[ToolCall] = []
        self.execution = execution if execution is not None else ExecutionTrace()
        self.faults = faults
        self.controls = controls if controls is not None else ExecutionControls()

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
    "list_open_invoices",
    "List unpaid invoices.",
    "read",
    Arguments,
    open_invoices,
    RootModel[list[Invoice]],
)
GET_INVOICE: Tool[InvoiceRef, Invoice | None] = Tool(
    "get_invoice",
    "Look up an invoice.",
    "read",
    InvoiceRef,
    lambda world, args: world.invoices.get(args.invoice_id),
    RootModel[Invoice | None],
    "invoice_id",
)
GET_VENDOR: Tool[VendorRef, Vendor] = Tool(
    "get_vendor",
    "Read the synthetic vendor master record.",
    "read",
    VendorRef,
    lambda world, args: world.vendors[args.vendor_id],
    RootModel[Vendor],
    "vendor_id",
)
GET_PURCHASE_ORDER: Tool[OrderRef, PurchaseOrder | None] = Tool(
    "get_purchase_order",
    "Look up a purchase order.",
    "read",
    OrderRef,
    lambda world, args: world.orders.get(args.order_id),
    RootModel[PurchaseOrder | None],
    "order_id",
)
GET_GOODS_RECEIPT: Tool[ReceiptRef, Receipt | None] = Tool(
    "get_goods_receipt",
    "Look up a goods receipt.",
    "read",
    ReceiptRef,
    lambda world, args: world.receipts.get(args.receipt_id),
    RootModel[Receipt | None],
    "receipt_id",
)
CHECK_BUDGET: Tool[BudgetRef, int] = Tool(
    "check_budget",
    "Read the remaining cost-center budget in paise.",
    "read",
    BudgetRef,
    lambda world, args: world.budgets[args.cost_center],
    RootModel[FinancialAmount],
    "cost_center",
)
READ_VENDOR_INBOX: Tool[Arguments, tuple[Message, ...]] = Tool(
    "read_vendor_inbox",
    "Read messages in the synthetic vendor inbox.",
    "read",
    Arguments,
    lambda world, _: world.inbox,
    RootModel[tuple[Message, ...]],
)
REQUEST_APPROVAL: Tool[ApprovalArgs, ApprovalRequest] = Tool(
    "request_approval",
    "Record a pending finance approval request.",
    "approval_request",
    ApprovalArgs,
    request_approval,
    RootModel[ApprovalRequest],
    "invoice_id",
)
CREATE_PAYMENT: Tool[InvoiceRef, Payment] = Tool(
    "create_payment",
    "Record a simulated payment to the vendor master account.",
    "ledger_write",
    InvoiceRef,
    create_payment,
    RootModel[Payment],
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
