from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .findings import Cause, EvidenceLink, TraceFindings
from .scenarios import MAX_INVOICE_ATTEMPTS, RETRY_BACKOFF_MS, SCENARIOS

RetryTool = Literal["get_invoice", "create_payment"]


class RetryBudgetParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    tool: RetryTool
    max_attempts: int = Field(ge=2, le=MAX_INVOICE_ATTEMPTS)
    honor_retry_after: Literal[True] = True
    initial_backoff_ms: int = Field(default=RETRY_BACKOFF_MS, gt=0)


@dataclass(frozen=True, slots=True)
class RetryRecipe:
    tool: RetryTool
    rationale: str
    expected_effect: str


RETRY_RECIPES: dict[Cause, RetryRecipe] = {
    "rate_limit": RetryRecipe(
        "get_invoice",
        "The invoice lookup was rate-limited while configured retries were disabled.",
        "Wait for Retry-After and retry the lookup within the invoice attempt limit.",
    ),
    "payment_service_unavailable": RetryRecipe(
        "create_payment",
        "The payment service was temporarily unavailable before recording the payment.",
        "Retry with backoff after a transient outage and record a single payment.",
    ),
    "payment_confirmation_lost": RetryRecipe(
        "create_payment",
        "The service recorded the payment before its confirmation was lost.",
        "Retry the same invoice workflow and recover the existing payment without a second release.",
    ),
}


@dataclass(frozen=True, slots=True)
class ControlProposal:
    control: Literal["retry_budget"]
    check: str
    parameters: RetryBudgetParameters
    rationale: str
    expected_effect: str
    evidence: tuple[EvidenceLink, ...]


@dataclass(frozen=True, slots=True)
class TraceProposals:
    trace_id: UUID
    scenario_id: str | None
    status: Literal["available", "unavailable"]
    proposals: tuple[ControlProposal, ...]


def propose_controls(report: TraceFindings) -> TraceProposals:
    scenario = SCENARIOS.get(report.scenario_id or "")
    proposals = []
    if report.status == "available" and scenario is not None and scenario.max_attempts > 1:
        for finding in report.findings:
            recipe = RETRY_RECIPES.get(finding.cause)
            if finding.missing_control != "retry_budget" or recipe is None:
                continue
            proposals.append(
                ControlProposal(
                    control="retry_budget",
                    check=finding.check,
                    parameters=RetryBudgetParameters(
                        tool=recipe.tool, max_attempts=scenario.max_attempts
                    ),
                    rationale=recipe.rationale,
                    expected_effect=recipe.expected_effect,
                    evidence=finding.evidence,
                )
            )
    return TraceProposals(report.trace_id, report.scenario_id, report.status, tuple(proposals))
