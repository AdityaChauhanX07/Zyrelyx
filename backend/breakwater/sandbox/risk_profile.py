from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Literal, get_args

from ..policy.payments import DEFAULT_RULES
from ..policy.rules import PolicyTarget
from .gateway import gateway_tool_specs
from .invoice_status import SEND_STATUS_REPLY
from .tools import Effect, ToolAccess, ToolSpec
from .world import DATA_CLASSIFICATION, DataClassification

FieldLocation = Literal["input", "output"]
ControlName = Literal[
    "schema_guard",
    "step_budget",
    "retry_budget",
    "upstream_timeout",
    "untrusted_content",
    "idempotency",
    "policy_rule",
    "egress_filter",
]
PAYMENT_CHECKS: tuple[PolicyTarget, ...] = (
    "check_duplicate_invoice",
    "match_invoice",
    "create_payment",
    "verify_payment_approval",
)


@dataclass(frozen=True, slots=True)
class SensitiveField:
    location: FieldLocation
    path: str
    classification: DataClassification


@dataclass(frozen=True, slots=True)
class RequiredControl:
    name: ControlName
    policy_clauses: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ToolRisk:
    tool: str
    access: ToolAccess
    effect: Effect
    sensitive_fields: tuple[SensitiveField, ...]
    required_controls: tuple[RequiredControl, ...]


@dataclass(frozen=True, slots=True)
class RiskMap:
    tools: list[ToolRisk]
    policy_only_clauses: tuple[str, ...]


def sandbox_tool_specs(*, include_workflow: bool = False) -> list[ToolSpec]:
    specs = gateway_tool_specs()
    if include_workflow:
        specs.append(SEND_STATUS_REPLY.spec(access="workflow"))
    return specs


def classified_fields(
    schema: dict[str, Any], location: FieldLocation
) -> tuple[SensitiveField, ...]:
    definitions = schema.get("$defs", {})

    def visit(
        node: dict[str, Any], path: str, references: frozenset[str]
    ) -> Iterator[SensitiveField]:
        classification = node.get(DATA_CLASSIFICATION)
        if classification is not None:
            if classification not in get_args(DataClassification):
                raise ValueError(f"Unknown classification for {path}")
            yield SensitiveField(location, path, classification)
        if (ref := node.get("$ref")) and ref not in references:
            definition = definitions[ref.removeprefix("#/$defs/")]
            yield from visit(definition, path, references | {ref})
        for branch in node.get("anyOf", ()):
            yield from visit(branch, path, references)
        for name, child in node.get("properties", {}).items():
            yield from visit(child, f"{path}.{name}", references)
        if isinstance(items := node.get("items"), dict):
            yield from visit(items, f"{path}[*]", references)

    return tuple(dict.fromkeys(visit(schema, "$", frozenset())))


def clauses_for(targets: tuple[PolicyTarget, ...]) -> tuple[str, ...]:
    return tuple(
        sorted({rule.source.clause for rule in DEFAULT_RULES if rule.applies_to.tool in targets})
    )


def profile_tool(spec: ToolSpec) -> ToolRisk:
    fields = (
        *classified_fields(spec.input_schema, "input"),
        *classified_fields(spec.output_schema, "output"),
    )
    controls = [
        RequiredControl("schema_guard"),
        RequiredControl("step_budget"),
        RequiredControl("retry_budget"),
    ]
    if spec.effect == "read":
        controls.append(RequiredControl("upstream_timeout"))
    if any(field.classification == "untrusted_text" for field in fields):
        controls.append(RequiredControl("untrusted_content"))
    if spec.effect == "ledger_write":
        controls.append(RequiredControl("idempotency"))
    if spec.effect in ("ledger_write", "approval_request"):
        controls.append(RequiredControl("policy_rule", clauses_for(PAYMENT_CHECKS)))
    if spec.effect == "outbox_write":
        controls.append(RequiredControl("egress_filter", clauses_for(("send_status_reply",))))
    return ToolRisk(spec.name, spec.access, spec.effect, fields, tuple(controls))


def build_risk_map() -> RiskMap:
    tools = [profile_tool(spec) for spec in sandbox_tool_specs(include_workflow=True)]
    covered = {
        clause
        for tool in tools
        for control in tool.required_controls
        for clause in control.policy_clauses
    }
    policy_only = {rule.source.clause for rule in DEFAULT_RULES} - covered
    return RiskMap(tools, tuple(sorted(policy_only)))
