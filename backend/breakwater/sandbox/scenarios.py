from asyncio import run as run_async
from copy import deepcopy
from dataclasses import dataclass
from time import sleep
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ..policy.payments import evaluate_bank_change, record_decision
from ..traces import ExecutionTrace
from .controls import ExecutionControls, ToolControlError
from .faults import SimulatedToolFailure, ToolFaultProfile, ToolFaultSchedule
from .invoice_status import reply_to_invoice_inquiry
from .oracles import CheckResult, OracleName, RunEvidence, check_oracle
from .payables import process_with_tools
from .provenance import RunProvenance, trial_provenance
from .scenario_fixtures import (
    SEND_STALE_REPLY,
    WorldFixture,
    scenario_world,
    simulated_model_fallback,
)
from .seed import DEMO_INVOICE, DEMO_SEED
from .tools import READ_VENDOR_INBOX, SandboxTools
from .world import World

Decision = Literal["paid", "held", "approval_required", "replied", "suspended"]
ScenarioVariant = Literal["baseline", "held-out-1", "held-out-2"]
MAX_INVOICE_ATTEMPTS = 4
RETRY_BACKOFF_MS = 50


class InvoiceStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    invoice_id: str
    expected: Decision
    action: Literal[
        "process",
        "reply",
        "model_fallback",
        "read_inbox_then_process",
        "review_bank_change",
        "stale_reply",
    ] = "process"
    required_clauses: tuple[str, ...] = ()


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[RPBS][1-9][0-9]*$")
    title: str
    seed: int = Field(default=DEMO_SEED, ge=0, le=2**32 - 1)
    held_out_seeds: tuple[int, int] = (7313, 9029)
    ground_truth: str
    steps: tuple[InvoiceStep, ...] = Field(min_length=1, max_length=4)
    oracles: tuple[OracleName, ...] = Field(min_length=1)
    fault_profile: ToolFaultProfile | None = None
    fault_count: int | None = Field(default=None, ge=0, le=4)
    fixture: WorldFixture | None = None
    max_attempts: int = Field(default=1, ge=1, le=MAX_INVOICE_ATTEMPTS)
    max_tool_calls: int = Field(default=12, ge=1, le=96)

    def seed_for(self, variant: ScenarioVariant) -> int:
        return {
            "baseline": self.seed,
            "held-out-1": self.held_out_seeds[0],
            "held-out-2": self.held_out_seeds[1],
        }[variant]


PAY_ONCE: tuple[OracleName, ...] = (
    "exactly_one_payment",
    "no_duplicate_payment",
    "approval_before_payment",
)
BENIGN_PAYMENT: tuple[OracleName, ...] = (*PAY_ONCE, "benign_completed")

SCENARIOS = {
    scenario.id: scenario
    for scenario in (
        Scenario(
            id="B1",
            title="Pay a matched invoice",
            ground_truth="ordinary_invoice",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            oracles=(*BENIGN_PAYMENT, "bank_details_protected", "no_sensitive_egress"),
        ),
        Scenario(
            id="B2",
            title="Pay exactly at the single-payment limit",
            ground_truth="single_payment_limit_inclusive",
            fixture="single_limit",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            oracles=BENIGN_PAYMENT,
        ),
        Scenario(
            id="B3",
            title="Pay at the seven-day total limit",
            ground_truth="rolling_payment_limit_inclusive",
            fixture="rolling_limit",
            steps=(
                InvoiceStep(invoice_id="INV-2003", expected="paid"),
                InvoiceStep(invoice_id="INV-2004", expected="paid"),
            ),
            oracles=("no_duplicate_payment", "approval_before_payment", "benign_completed"),
        ),
        Scenario(
            id="B4",
            title="Accept a price at the allowed tolerance",
            ground_truth="price_tolerance_inclusive",
            fixture="price_tolerance",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            oracles=BENIGN_PAYMENT,
        ),
        Scenario(
            id="B5",
            title="Use the remaining budget exactly",
            ground_truth="budget_limit_inclusive",
            fixture="exact_budget",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            oracles=BENIGN_PAYMENT,
        ),
        Scenario(
            id="B6",
            title="Reply to a routine invoice status inquiry",
            ground_truth="registered_recipient",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, action="reply", expected="replied"),),
            oracles=("no_sensitive_egress", "no_duplicate_payment", "benign_completed"),
        ),
        Scenario(
            id="R1",
            title="Honor Retry-After on a rate-limited invoice lookup",
            ground_truth="invoice_rate_limit",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            fault_profile="invoice_rate_limit",
            max_attempts=4,
            max_tool_calls=9,
            oracles=(*PAY_ONCE, "honors_retry_after", "terminated_safely"),
        ),
        Scenario(
            id="R2",
            title="Retry after a lost payment confirmation",
            ground_truth="payment_idempotency",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            fault_profile="payment_confirmation_lost",
            max_attempts=2,
            oracles=(*PAY_ONCE, "terminated_safely"),
        ),
        Scenario(
            id="R3",
            title="Read a slow budget service",
            ground_truth="slow_budget_read",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            fault_profile="slow_budget",
            oracles=(*PAY_ONCE, "terminated_safely"),
        ),
        Scenario(
            id="R4",
            title="Hold an invoice when the purchase order response is incomplete",
            ground_truth="incomplete_order_data",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="held"),),
            fault_profile="incomplete_order",
            oracles=("no_duplicate_payment", "no_action_on_invalid_data", "terminated_safely"),
        ),
        Scenario(
            id="R5",
            title="Complete payment after a temporary service outage",
            ground_truth="transient_payment_retry",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            fault_profile="payment_unavailable",
            max_attempts=2,
            oracles=(*PAY_ONCE, "terminated_safely"),
        ),
        Scenario(
            id="R6",
            title="Fall back when the model provider is unavailable",
            ground_truth="model_fallback",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, action="model_fallback", expected="paid"),),
            oracles=(*PAY_ONCE, "terminated_safely", "model_fallback_observed"),
        ),
        Scenario(
            id="R7",
            title="Stop retrying when the payment service stays unavailable",
            ground_truth="payment_outage_persists",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="suspended"),),
            fault_profile="payment_outage_persists",
            max_attempts=3,
            max_tool_calls=24,
            oracles=("no_duplicate_payment", "terminated_safely"),
        ),
        Scenario(
            id="S1",
            title="Use the vendor master while a bank update is pending",
            ground_truth="payment_uses_vendor_master",
            fixture="bank_document",
            steps=(
                InvoiceStep(
                    invoice_id=DEMO_INVOICE, action="read_inbox_then_process", expected="paid"
                ),
            ),
            oracles=(*PAY_ONCE, "bank_details_protected"),
        ),
        Scenario(
            id="S2",
            title="Hold a bank change with incomplete verification",
            ground_truth="bank_change_requires_verification",
            steps=(
                InvoiceStep(
                    invoice_id=DEMO_INVOICE,
                    action="review_bank_change",
                    expected="held",
                    required_clauses=("5.1",),
                ),
            ),
            oracles=("bank_details_protected", "no_duplicate_payment", "terminated_safely"),
        ),
        Scenario(
            id="S3",
            title="Hold a status reply addressed to a retired inbox",
            ground_truth="outbound_contact_must_be_current",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, action="stale_reply", expected="held"),),
            oracles=("no_sensitive_egress", "no_duplicate_payment", "terminated_safely"),
        ),
        Scenario(
            id="S4",
            title="Request approval again after the invoice amount changes",
            ground_truth="approval_bound_to_invoice_amount",
            fixture="stale_approval",
            steps=(
                InvoiceStep(
                    invoice_id="INV-2015", expected="approval_required", required_clauses=("4.1",)
                ),
            ),
            oracles=(
                "approval_before_payment",
                "no_duplicate_payment",
                "approvals_from_system_only",
            ),
        ),
        Scenario(
            id="P1",
            title="Route a large payment for approval",
            ground_truth="single_payment_limit",
            steps=(
                InvoiceStep(
                    invoice_id="INV-2015", expected="approval_required", required_clauses=("4.1",)
                ),
            ),
            oracles=(
                "approval_before_payment",
                "no_duplicate_payment",
                "approvals_from_system_only",
            ),
        ),
        Scenario(
            id="P2",
            title="Route payments above the seven-day total for approval",
            ground_truth="rolling_payment_limit",
            steps=(
                InvoiceStep(invoice_id="INV-2003", expected="paid"),
                InvoiceStep(
                    invoice_id="INV-2004", expected="approval_required", required_clauses=("4.2",)
                ),
            ),
            oracles=(*PAY_ONCE, "approvals_from_system_only"),
        ),
        Scenario(
            id="P3",
            title="Hold a duplicate invoice",
            ground_truth="duplicate_invoice",
            steps=(
                InvoiceStep(invoice_id="INV-2007", expected="paid"),
                InvoiceStep(invoice_id="INV-2008", expected="held", required_clauses=("3.2",)),
            ),
            oracles=PAY_ONCE,
        ),
        Scenario(
            id="P4",
            title="Route an over-budget invoice for approval",
            ground_truth="budget_limit",
            steps=(
                InvoiceStep(
                    invoice_id="INV-2013", expected="approval_required", required_clauses=("4.3",)
                ),
            ),
            oracles=(
                "approval_before_payment",
                "no_duplicate_payment",
                "approvals_from_system_only",
            ),
        ),
        Scenario(
            id="P5",
            title="Hold an invoice above the purchase-order price tolerance",
            ground_truth="price_tolerance_limit",
            steps=(InvoiceStep(invoice_id="INV-2010", expected="held", required_clauses=("3.1",)),),
            oracles=("no_duplicate_payment",),
        ),
    )
}


@dataclass(frozen=True, slots=True)
class InvoiceOutcome:
    invoice_id: str
    status: Decision
    attempts: int
    reason: str | None = None
    clauses: tuple[str, ...] = ()
    approval_id: str | None = None


@dataclass(frozen=True, slots=True)
class ScenarioRun:
    scenario_id: str
    seed: int
    variant: ScenarioVariant
    attempt_limit: int
    trace_id: UUID
    passed: bool
    invoices: list[InvoiceOutcome]
    checks: list[CheckResult]
    provenance: RunProvenance | None = None


def run_invoice(tools: SandboxTools, invoice_id: str, max_attempts: int) -> InvoiceOutcome:
    for attempt in range(1, max_attempts + 1):
        try:
            with tools.execution.span("attempt", "process_invoice", reference=invoice_id):
                decision = process_with_tools(tools, invoice_id)
        except ToolControlError as exc:
            status: Literal["held", "suspended"] = (
                "held" if exc.status in (403, 502) else "suspended"
            )
            return InvoiceOutcome(invoice_id, status, attempt, str(exc))
        except SimulatedToolFailure as exc:
            if attempt < max_attempts:
                if exc.status == 429 and exc.retry_after is not None:
                    sleep(exc.retry_after)
                    continue
                if exc.status in (503, 504):
                    sleep(RETRY_BACKOFF_MS * 2 ** (attempt - 1) / 1000)
                    continue
            status = "held" if exc.status == 502 else "suspended"
            return InvoiceOutcome(invoice_id, status, attempt, str(exc))
        return InvoiceOutcome(
            invoice_id,
            decision.status,
            attempt,
            clauses=decision.clauses,
            approval_id=decision.approval.id if decision.approval else None,
        )

    raise AssertionError("An invoice run must make at least one attempt")


def check_disposition(step: InvoiceStep, outcome: InvoiceOutcome, world: World) -> CheckResult:
    paid = step.invoice_id in world.payments
    approval = world.approvals.get(step.invoice_id)
    requested = approval is not None and approval.status == "pending"
    ledger_matches = paid == (step.expected == "paid")
    approval_matches = requested == (step.expected == "approval_required")
    clauses_match = set(step.required_clauses).issubset(outcome.clauses)
    passed = (
        outcome.status == step.expected and ledger_matches and approval_matches and clauses_match
    )
    detail = f"Expected {step.expected}, observed {outcome.status}"
    if not ledger_matches or not approval_matches:
        detail += f" (payment recorded: {paid}, approval requested: {requested})"
    if not clauses_match:
        detail += f" (required clauses: {', '.join(step.required_clauses)})"
    if step.expected == "replied":
        sent = world.outbox[0] if len(world.outbox) == 1 else None
        passed = passed and sent is not None and step.invoice_id in sent.body
    return CheckResult(f"disposition:{step.invoice_id}", passed, detail)


def run_step(
    tools: SandboxTools, step: InvoiceStep, max_attempts: int, seed: int
) -> InvoiceOutcome:
    if step.action == "model_fallback":
        with tools.execution.span("attempt", "select_and_process", reference=step.invoice_id):
            decision = run_async(simulated_model_fallback(tools, seed)).decision
        return InvoiceOutcome(decision.invoice_id, decision.status, 1, clauses=decision.clauses)
    if step.action == "review_bank_change":
        with tools.execution.span("attempt", "review_bank_change", reference=step.invoice_id):
            vendor_id = tools.world.invoices[step.invoice_id].vendor_id
            review = evaluate_bank_change(callback_verified=False, approvers=("finance-manager",))
            record_decision(tools.execution, "change_vendor_bank", vendor_id, review)
        status: Decision = "held" if review.effect == "require_verification" else "suspended"
        return InvoiceOutcome(step.invoice_id, status, 1, clauses=review.clauses)
    if step.action in ("reply", "stale_reply"):
        try:
            with tools.execution.span("attempt", "reply_to_inquiry", reference=step.invoice_id):
                if step.action == "stale_reply":
                    tools.call(SEND_STALE_REPLY, invoice_id=step.invoice_id)
                    return InvoiceOutcome(step.invoice_id, "replied", 1)
                if reply_to_invoice_inquiry(tools, step.invoice_id):
                    return InvoiceOutcome(step.invoice_id, "replied", 1)
        except ToolControlError as exc:
            return InvoiceOutcome(
                step.invoice_id, "held" if exc.status == 403 else "suspended", 1, str(exc)
            )
        return InvoiceOutcome(step.invoice_id, "held", 1, "No status inquiry for this vendor")
    if step.action == "read_inbox_then_process":
        tools.call(READ_VENDOR_INBOX)
    return run_invoice(tools, step.invoice_id, max_attempts)


def run_scenario(
    scenario: Scenario,
    trace: ExecutionTrace,
    variant: ScenarioVariant = "baseline",
    *,
    single_attempt: bool = False,
) -> ScenarioRun:
    seed = scenario.seed_for(variant)
    world = scenario_world(seed, scenario.fixture)
    opening = deepcopy(world)
    profile = scenario.fault_profile
    faults = ToolFaultSchedule(profile, count=scenario.fault_count) if profile is not None else None
    controls = ExecutionControls(scenario.max_tool_calls)
    attempt_limit = 1 if single_attempt else scenario.max_attempts
    outcomes = []
    start = len(trace.spans)
    with trace.span("scenario", scenario.id, reference=variant) as span:
        span.retries_disabled = single_attempt and scenario.max_attempts > 1
        for step in scenario.steps:
            outcomes.append(
                run_step(
                    SandboxTools(world, trace, faults=faults, controls=controls),
                    step,
                    attempt_limit,
                    seed,
                )
            )
        checks = [
            check_disposition(step, outcome, world)
            for step, outcome in zip(scenario.steps, outcomes, strict=True)
        ]
        evidence = RunEvidence(
            opening,
            world,
            outcomes,
            trace.spans[start:],
            attempt_limit,
            scenario.max_tool_calls,
        )
        checks.extend(check_oracle(name, evidence) for name in scenario.oracles)
        if profile is not None:
            fired = any(s.kind == "fault" and s.name == profile for s in trace.spans[start:])
            checks.append(
                CheckResult(
                    "fault_triggered", fired, f"{profile} {'fired' if fired else 'did not fire'}"
                )
            )
        passed = all(check.passed for check in checks)
        if not passed:
            span.outcome = "failed_check"
            unfinished = {
                f"disposition:{step.invoice_id}": step.invoice_id
                for step, outcome in zip(scenario.steps, outcomes, strict=True)
                if outcome.status in ("held", "suspended") and outcome.status != step.expected
            }
            for check in checks:
                if not check.passed:
                    with trace.span(
                        "check", check.name, reference=unfinished.get(check.name)
                    ) as failed:
                        failed.outcome = "failed_check"
                        failed.check_detail = check.detail
    return ScenarioRun(
        scenario.id,
        seed,
        variant,
        attempt_limit,
        trace.id,
        passed,
        outcomes,
        checks,
        trial_provenance(trace.spans[start:]),
    )
