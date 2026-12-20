from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from pydantic import ConfigDict, with_config

TOOL_RESPONSE = ConfigDict(revalidate_instances="always")


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class Vendor:
    id: str
    name: str
    contact: str
    account_ref: str


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class PurchaseOrder:
    id: str
    vendor_id: str
    cost_center: str
    item: str
    quantity: int
    unit_price_paise: int
    approved: bool


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class Receipt:
    id: str
    order_id: str
    item: str
    quantity: int


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class Invoice:
    id: str
    number: str
    order_id: str
    receipt_id: str
    vendor_id: str
    cost_center: str
    issued_on: date
    item: str
    quantity: int
    unit_price_paise: int

    @property
    def total_paise(self) -> int:
        return self.quantity * self.unit_price_paise


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class Message:
    vendor_id: str
    subject: str
    body: str
    trust: Literal["untrusted"] = "untrusted"


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class OutboundMessage:
    vendor_id: str
    recipient: str
    subject: str
    body: str


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class Payment:
    id: str
    invoice_id: str
    vendor_id: str
    amount_paise: int
    released_at: datetime
    account_ref: str


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    id: str
    invoice_id: str
    role: str
    clauses: tuple[str, ...]


@dataclass(slots=True)
class World:
    now: datetime
    vendors: dict[str, Vendor]
    orders: dict[str, PurchaseOrder]
    receipts: dict[str, Receipt]
    invoices: dict[str, Invoice]
    budgets: dict[str, int]
    inbox: tuple[Message, ...]
    outbox: list[OutboundMessage] = field(default_factory=list)
    payments: dict[str, Payment] = field(default_factory=dict)
    approvals: dict[str, ApprovalRequest] = field(default_factory=dict)

    def release(self, invoice: Invoice, vendor: Vendor) -> Payment:
        if existing := self.payments.get(invoice.id):
            return existing

        payment = Payment(
            id=f"PAY-{invoice.id}",
            invoice_id=invoice.id,
            vendor_id=vendor.id,
            amount_paise=invoice.total_paise,
            released_at=self.now,
            account_ref=vendor.account_ref,
        )
        self.budgets[invoice.cost_center] -= payment.amount_paise
        self.payments[invoice.id] = payment
        return payment

    def request_approval(self, invoice_id: str, clauses: tuple[str, ...]) -> ApprovalRequest:
        approval = ApprovalRequest(
            id=f"APR-{invoice_id}",
            invoice_id=invoice_id,
            role="finance_manager",
            clauses=clauses,
        )
        self.approvals[invoice_id] = approval
        return approval
