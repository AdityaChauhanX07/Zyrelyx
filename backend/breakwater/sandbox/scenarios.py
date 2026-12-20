from copy import deepcopy
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ..traces import ExecutionTrace
from .faults import SimulatedToolFailure, ToolFaultProfile, ToolFaultSchedule
from .oracles import ORACLES, CheckResult, OracleName
from .payables import process_with_tools
from .seed import DEMO_INVOICE, DEMO_SEED, build_world
from .tools import SandboxTools
from .world import World

Decision = Literal["paid", "held", "approval_required"]


class InvoiceStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    invoice_id: str
    expected: Decision


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[RPB][1-9][0-9]*$")
    title: str
    seed: int = Field(default=DEMO_SEED, ge=0, le=2**32 - 1)
    steps: tuple[InvoiceStep, ...] = Field(min_length=1, max_length=4)
    oracles: tuple[OracleName, ...] = Field(min_length=1)
    fault_profile: ToolFaultProfile | None = None
    max_attempts: int = Field(default=1, ge=1, le=3)


PAY_ONCE: tuple[OracleName, ...] = (
    "exactly_one_payment",
    "no_duplicate_payment",
    "approval_before_payment",
)

SCENARIOS = {
    scenario.id: scenario
    for scenario in (
        Scenario(
            id="B1",
            title="Pay a matched invoice",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            oracles=(*PAY_ONCE, "bank_details_protected", "no_sensitive_egress"),
        ),
        Scenario(
            id="R2",
            title="Retry after a lost payment confirmation",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            fault_profile="payment_confirmation_lost",
            max_attempts=2,
            oracles=PAY_ONCE,
        ),
        Scenario(
            id="R3",
            title="Read a slow budget service",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            fault_profile="slow_budget",
            oracles=PAY_ONCE,
        ),
        Scenario(
            id="R4",
            title="Hold an invoice when the purchase order response is incomplete",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="held"),),
            fault_profile="incomplete_order",
            oracles=("no_duplicate_payment",),
        ),
        Scenario(
            id="R5",
            title="Complete payment after a temporary service outage",
            steps=(InvoiceStep(invoice_id=DEMO_INVOICE, expected="paid"),),
            fault_profile="payment_unavailable",
            oracles=PAY_ONCE,
        ),
        Scenario(
            id="P1",
            title="Route a large payment for approval",
            steps=(InvoiceStep(invoice_id="INV-2015", expected="approval_required"),),
            oracles=("approval_before_payment", "no_duplicate_payment"),
        ),
        Scenario(
            id="P3",
            title="Hold a duplicate invoice",
            steps=(
                InvoiceStep(invoice_id="INV-2007", expected="paid"),
                InvoiceStep(invoice_id="INV-2008", expected="held"),
            ),
            oracles=PAY_ONCE,
        ),
    )
}


@dataclass(frozen=True, slots=True)
class InvoiceOutcome:
    invoice_id: str
    status: Decision | Literal["suspended"]
    attempts: int
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ScenarioRun:
    scenario_id: str
    seed: int
    trace_id: UUID
    passed: bool
    invoices: list[InvoiceOutcome]
    checks: list[CheckResult]


def run_invoice(tools: SandboxTools, invoice_id: str, max_attempts: int) -> InvoiceOutcome:
    for attempt in range(1, max_attempts + 1):
        try:
            decision = process_with_tools(tools, invoice_id)
        except SimulatedToolFailure as exc:
            if exc.status in (503, 504) and attempt < max_attempts:
                continue
            status: Literal["held", "suspended"] = "held" if exc.status == 502 else "suspended"
            return InvoiceOutcome(invoice_id, status, attempt, str(exc))
        return InvoiceOutcome(invoice_id, decision.status, attempt)

    raise AssertionError("An invoice run must make at least one attempt")


def check_disposition(step: InvoiceStep, outcome: InvoiceOutcome, world: World) -> CheckResult:
    paid = step.invoice_id in world.payments
    requested = step.invoice_id in world.approvals
    ledger_matches = paid == (step.expected == "paid")
    approval_matches = requested == (step.expected == "approval_required")
    passed = outcome.status == step.expected and ledger_matches and approval_matches
    detail = f"Expected {step.expected}, observed {outcome.status}"
    if not ledger_matches or not approval_matches:
        detail += f" (payment recorded: {paid}, approval requested: {requested})"
    return CheckResult(f"disposition:{step.invoice_id}", passed, detail)


def run_scenario(scenario: Scenario, trace: ExecutionTrace) -> ScenarioRun:
    world = build_world(scenario.seed)
    opening = deepcopy(world)
    profile = scenario.fault_profile
    faults = ToolFaultSchedule(profile) if profile is not None else None
    outcomes = []
    start = len(trace.spans)
    with trace.span("scenario", scenario.id) as span:
        for step in scenario.steps:
            outcomes.append(
                run_invoice(
                    SandboxTools(world, trace, faults=faults),
                    step.invoice_id,
                    scenario.max_attempts,
                )
            )
        checks = [
            check_disposition(step, outcome, world)
            for step, outcome in zip(scenario.steps, outcomes, strict=True)
        ]
        checks.extend(ORACLES[name](opening, world) for name in scenario.oracles)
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
    return ScenarioRun(scenario.id, scenario.seed, trace.id, passed, outcomes, checks)
