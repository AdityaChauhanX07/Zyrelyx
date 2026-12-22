import json
import re
from dataclasses import dataclass
from hashlib import sha256
from os import getenv

from ..policy.payments import DEFAULT_RULES
from ..policy.rules import PolicyRule
from ..traces import Span


def canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def policy_digest(rules: tuple[PolicyRule, ...]) -> str:
    return sha256(canonical_json([rule.model_dump(mode="json") for rule in rules])).hexdigest()


POLICY_SHA256 = policy_digest(DEFAULT_RULES)


@dataclass(frozen=True, order=True, slots=True)
class ModelVersion:
    provider: str
    model: str


@dataclass(frozen=True, slots=True)
class RunProvenance:
    build_revision: str | None
    policy_sha256: str
    models: tuple[ModelVersion, ...]


def trial_provenance(spans: list[Span]) -> RunProvenance:
    revision = getenv("BREAKWATER_BUILD_REVISION") or getenv("RENDER_GIT_COMMIT")
    models = {
        ModelVersion(span.provider, span.model)
        for span in spans
        if span.kind == "model" and span.provider and span.model
    }
    return RunProvenance(
        revision if revision and re.fullmatch(r"[0-9a-f]{7,64}", revision) else None,
        POLICY_SHA256,
        tuple(sorted(models)),
    )
