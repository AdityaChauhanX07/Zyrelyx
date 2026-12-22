from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID

from ..sandbox.world import ApprovalDecision
from .compiler import PolicyDraft

MAX_POLICY_REVIEWS = 16


class PolicyReviewConflict(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PolicyReview:
    id: UUID
    draft: PolicyDraft
    decision: ApprovalDecision | None = None
    decided_at: datetime | None = None
    activated_sha256: str | None = None

    def decide(self, decision: ApprovalDecision) -> "PolicyReview":
        if self.decision == decision:
            return self
        if self.decision is not None:
            raise PolicyReviewConflict("This draft already has a review decision")
        if decision == "approved" and self.draft.status != "ready_for_review":
            raise PolicyReviewConflict("A draft with failed checks cannot be approved")
        return replace(self, decision=decision, decided_at=datetime.now(UTC))
