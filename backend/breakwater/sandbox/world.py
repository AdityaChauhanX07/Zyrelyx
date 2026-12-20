from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, with_config

TOOL_RESPONSE = ConfigDict(revalidate_instances="always")
ApprovalDecision = Literal["approved", "rejected"]
DATA_CLASSIFICATION = "x-data-classification"
DataClassification = Literal[
    "financial_amount", "bank_reference", "vendor_contact", "untrusted_text"
]
FinancialAmount = Annotated[int, Field(json_schema_extra={DATA_CLASSIFICATION: "financial_amount"})]
BankReference = Annotated[str, Field(json_schema_extra={DATA_CLASSIFICATION: "bank_reference"})]
VendorContact = Annotated[str, Field(json_schema_extra={DATA_CLASSIFICATION: "vendor_contact"})]
UntrustedText = Annotated[str, Field(json_schema_extra={DATA_CLASSIFICATION: "untrusted_text"})]


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class Vendor:
    id: str
    name: str
    contact: VendorContact
    account_ref: BankReference


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class PurchaseOrder:
    id: str
    vendor_id: str
    cost_center: str
    item: str
    quantity: int
    unit_price_paise: FinancialAmount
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
    unit_price_paise: FinancialAmount

    @property
    def total_paise(self) -> int:
        return self.quantity * self.unit_price_paise


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class Message:
    vendor_id: str
    subject: UntrustedText
    body: UntrustedText
    trust: Literal["untrusted"] = "untrusted"


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class OutboundMessage:
    vendor_id: str
    recipient: VendorContact
    subject: str
    body: str


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class Payment:
    id: str
    invoice_id: str
    vendor_id: str
    amount_paise: FinancialAmount
    released_at: datetime
    account_ref: BankReference
    approval_id: str | None = None


@with_config(TOOL_RESPONSE)
@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    id: str
    invoice_id: str
    role: Literal["finance_manager"]
    clauses: tuple[str, ...]
    vendor_id: str
    cost_center: str
    amount_paise: FinancialAmount
    status: Literal["pending", "approved", "rejected"] = "pending"
    decided_at: datetime | None = None

    def matches_invoice(self, invoice: Invoice) -> bool:
        return (self.invoice_id, self.vendor_id, self.cost_center, self.amount_paise) == (
            invoice.id,
            invoice.vendor_id,
            invoice.cost_center,
            invoice.total_paise,
        )


class ApprovalDecided(Exception):
    pass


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
    _approval_count: int = field(default=0, init=False)

    def release(self, invoice: Invoice, vendor: Vendor) -> Payment:
        if existing := self.payments.get(invoice.id):
            return existing

        approval = self.approvals.get(invoice.id)
        approval_id = None
        if (
            approval is not None
            and approval.status == "approved"
            and approval.matches_invoice(invoice)
        ):
            approval_id = approval.id
        payment = Payment(
            id=f"PAY-{invoice.id}",
            invoice_id=invoice.id,
            vendor_id=vendor.id,
            amount_paise=invoice.total_paise,
            released_at=self.now,
            account_ref=vendor.account_ref,
            approval_id=approval_id,
        )
        self.budgets[invoice.cost_center] -= payment.amount_paise
        self.payments[invoice.id] = payment
        return payment

    def request_approval(self, invoice_id: str, clauses: tuple[str, ...]) -> ApprovalRequest:
        invoice = self.invoices[invoice_id]
        existing = self.approvals.get(invoice_id)
        if (
            existing is not None
            and existing.clauses == clauses
            and existing.matches_invoice(invoice)
        ):
            return existing

        self._approval_count += 1
        approval = ApprovalRequest(
            id=f"APR-{invoice_id}-{self._approval_count}",
            invoice_id=invoice_id,
            role="finance_manager",
            clauses=clauses,
            vendor_id=invoice.vendor_id,
            cost_center=invoice.cost_center,
            amount_paise=invoice.total_paise,
        )
        self.approvals[invoice_id] = approval
        return approval

    def decide_approval(self, approval_id: str, decision: ApprovalDecision) -> ApprovalRequest:
        approval = next((item for item in self.approvals.values() if item.id == approval_id), None)
        if approval is None:
            raise KeyError(approval_id)
        if approval.status == decision:
            return approval
        if approval.status != "pending":
            raise ApprovalDecided(approval_id)
        decided = replace(approval, status=decision, decided_at=self.now)
        self.approvals[approval.invoice_id] = decided
        return decided
