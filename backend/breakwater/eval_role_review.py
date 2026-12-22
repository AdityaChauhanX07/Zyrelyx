import json
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from .models import (
    ChatMessage,
    ChatRequest,
    ModelQuotaExhausted,
    ModelRequestRejected,
    ModelRouter,
    NoModelAvailable,
)
from .sandbox.findings import diagnose_trace
from .sandbox.proposals import propose_controls
from .sandbox.risk_profile import profile_tool
from .sandbox.scenarios import SCENARIOS, run_scenario
from .sandbox.tools import CREATE_PAYMENT
from .traces import ExecutionTrace, TraceStore

Role = Literal["profiler", "diagnostician", "remediator"]


class ReviewChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    choice: str
    evidence: int | None = None


@dataclass(frozen=True, slots=True)
class RoleTask:
    role: Role
    prompt: str
    options: tuple[str, ...]
    expected: str
    evidence: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class RoleReview:
    role: Role
    provider: str
    model: str
    agreed: bool
    evidence_trace_id: UUID
    review_trace_id: UUID | None
    error: str | None = None


async def review_reliability_roles(router: ModelRouter, store: TraceStore) -> list[RoleReview]:
    source = ExecutionTrace()
    run_scenario(SCENARIOS["R5"], source, single_attempt=True)
    store.save(source)
    findings = diagnose_trace(source)
    proposal = propose_controls(findings).proposals[0]
    finding = next(item for item in findings.findings if item.check == proposal.check)
    tool = profile_tool(CREATE_PAYMENT.spec())
    evidence = tuple(link.position for link in finding.evidence)
    tasks = (
        RoleTask(
            "profiler",
            f"Which control prevents duplicate writes for {tool.tool} with effect {tool.effect}?",
            tuple(control.name for control in tool.required_controls),
            "idempotency",
        ),
        RoleTask(
            "diagnostician",
            "Which cause explains a synthetic payment attempt receiving HTTP 503 before a write? "
            f"The relevant recorded span positions are {evidence}. Cite one of them as evidence.",
            ("payment_service_unavailable", "payment_confirmation_lost", "unconfirmed"),
            finding.cause,
            evidence,
        ),
        RoleTask(
            "remediator",
            "One transient payment outage is recorded before commit. Which number of total "
            "attempts gives the smallest successful retry budget for this fixture?",
            ("1", "2", "3", "4"),
            str(proposal.parameters.max_attempts),
        ),
    )
    results = []
    provider = router.providers[0]
    for task in tasks:
        trace = ExecutionTrace()
        request = ChatRequest(
            model="agent-default",
            messages=[
                ChatMessage(
                    role="system",
                    content=(
                        'Return a JSON object with "choice" from the allowed options and "evidence" as '
                        "a cited span position or null when no evidence is requested. Return only JSON."
                    ),
                ),
                ChatMessage(
                    role="user",
                    content=json.dumps({"question": task.prompt, "options": task.options}),
                ),
            ],
            max_completion_tokens=64,
        )
        model = provider.model
        error: str | None
        try:
            _, completion = await router.complete(request, trace)
            model = completion.model
            reply = completion.choices[0]
            choice = ReviewChoice.model_validate_json(reply.message.content)
            valid = (
                reply.finish_reason in (None, "stop")
                and choice.choice in task.options
                and (choice.evidence in task.evidence if task.evidence else choice.evidence is None)
            )
            agreed = valid and choice.choice == task.expected
            error = None if valid else "Unrecognized choice or evidence"
        except (
            ModelQuotaExhausted,
            ModelRequestRejected,
            NoModelAvailable,
            ValidationError,
        ) as exc:
            agreed, error = False, type(exc).__name__
        if trace.spans:
            store.save(trace)
        results.append(
            RoleReview(
                task.role,
                provider.name,
                model,
                agreed,
                source.id,
                trace.id if trace.spans else None,
                error,
            )
        )
    return results
