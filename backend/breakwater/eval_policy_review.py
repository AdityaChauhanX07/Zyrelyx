import json
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, ValidationError

from .models import (
    ChatMessage,
    ChatRequest,
    ModelQuotaExhausted,
    ModelRequestRejected,
    ModelRouter,
    NoModelAvailable,
)
from .policy.compiler import PolicyDraft
from .policy.rules import Effect
from .traces import ExecutionTrace


class PolicyVerdicts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decisions: dict[str, Effect]


@dataclass(frozen=True, slots=True)
class ClauseReview:
    provider: str
    model: str
    clause: str
    expected: dict[str, Effect]
    observed: dict[str, Effect] | None
    error: str | None = None

    @property
    def agrees(self) -> bool:
        return self.observed == self.expected


async def review_policy(
    draft: PolicyDraft, router: ModelRouter, trace: ExecutionTrace
) -> list[ClauseReview]:
    provider = router.providers[0]
    reviews = []
    for clause in draft.clauses:
        if clause.id not in ("3.1", "4.1", "4.2"):
            continue
        cases = [
            check
            for check in draft.checks
            if check.kind == "boundary" and check.clause == clause.id
        ]
        expected = {case.id: case.actual for case in cases}
        request = ChatRequest(
            model="agent-default",
            messages=[
                ChatMessage(
                    role="system",
                    content=(
                        "Review the supplied fictional payment policy clause in isolation. Return a JSON object "
                        'with one key "decisions" mapping each case ID to allow, hold, or require_approval. '
                        "All monetary facts ending in _paise use 100 paise per rupee. "
                        "Decide each case independently and return only JSON."
                    ),
                ),
                ChatMessage(
                    role="user",
                    content=json.dumps(
                        {
                            "clause": clause.text,
                            "cases": {case.id: case.facts for case in cases},
                        },
                        ensure_ascii=False,
                    ),
                ),
            ],
            max_completion_tokens=256,
        )
        model = provider.model
        error: str | None
        try:
            _, completion = await router.complete(request, trace)
            model = completion.model
            choice = completion.choices[0]
            if choice.finish_reason not in (None, "stop"):
                verdicts = None
                error = "Incomplete model response"
            else:
                observed = PolicyVerdicts.model_validate_json(choice.message.content).decisions
                verdicts = observed if observed.keys() == expected.keys() else None
                error = None if verdicts is not None else "Unexpected case IDs"
        except (
            ModelQuotaExhausted,
            ModelRequestRejected,
            NoModelAvailable,
            ValidationError,
        ) as exc:
            verdicts, error = None, type(exc).__name__
        reviews.append(ClauseReview(provider.name, model, clause.id, expected, verdicts, error))
    return reviews
