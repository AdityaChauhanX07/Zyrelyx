from fractions import Fraction
from typing import Annotated, Literal, Self, get_args

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    StrictBool,
    StrictInt,
    model_validator,
)

NumericField = Literal[
    "args.amount_paise",
    "context.remaining_budget_paise",
    "invoice.price_difference_pct",
    "bank.distinct_approvers",
]
BooleanField = Literal[
    "invoice.matched",
    "invoice.duplicate",
    "payment.to_master_account",
    "bank.callback_verified",
    "email.has_sensitive_fields",
    "email.to_registered_contact",
    "approval.approved",
    "approval.same_action",
    "approval.required_role",
    "approval.before_release",
]
ValueReference = Literal["$args.amount_paise", "$context.remaining_budget_paise"]
Operator = Literal["gt", "gte", "lt", "lte", "eq"]
Effect = Literal["deny", "require_verification", "require_approval", "hold", "allow"]
PaymentApprovalClause = Literal["4.1", "4.2", "4.3"]
PolicyTarget = Literal[
    "check_duplicate_invoice",
    "match_invoice",
    "create_payment",
    "change_vendor_bank",
    "send_status_reply",
    "verify_payment_approval",
]

KESTREL_CLAUSES = frozenset({"3.1", "3.2", "4.1", "4.2", "4.3", "5.1", "5.2", "6.1", "6.2", "7.1"})
TARGET_FIELDS: dict[PolicyTarget, frozenset[str]] = {
    "check_duplicate_invoice": frozenset({"invoice.duplicate"}),
    "match_invoice": frozenset({"invoice.matched", "invoice.price_difference_pct"}),
    "create_payment": frozenset(
        {"args.amount_paise", "context.remaining_budget_paise", "payment.to_master_account"}
    ),
    "change_vendor_bank": frozenset({"bank.callback_verified", "bank.distinct_approvers"}),
    "send_status_reply": frozenset({"email.has_sensitive_fields", "email.to_registered_contact"}),
    "verify_payment_approval": frozenset(
        {
            "approval.approved",
            "approval.same_action",
            "approval.required_role",
            "approval.before_release",
        }
    ),
}


class RulePart(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Comparison(RulePart):
    op: Operator
    value: StrictInt | ValueReference


class FieldCondition(Comparison):
    field: NumericField


class BooleanCondition(RulePart):
    field: BooleanField
    op: Literal["eq"]
    value: StrictBool


class HistoryArgs(RulePart):
    vendor_id: Literal["$args.vendor_id"]
    days: Annotated[int, Field(strict=True, ge=1, le=365)]
    include_current: StrictBool = False


class HistoryCondition(Comparison):
    fn: Literal["sum_payments", "count_payments"]
    args: HistoryArgs


Condition = FieldCondition | HistoryCondition | BooleanCondition
Conditions = Annotated[tuple[Condition, ...], Field(min_length=1)]


class Predicate(RulePart):
    all: Conditions | None = None
    any: Conditions | None = None

    @model_validator(mode="after")
    def validate_group(self) -> Self:
        if (self.all is None) == (self.any is None):
            raise ValueError("Declare exactly one of all or any")
        return self


class RuleSource(RulePart):
    doc: Literal["kestrel-finance-policy-v3"]
    clause: str


class Target(RulePart):
    tool: PolicyTarget
    phase: Literal["pre"]


class Approval(RulePart):
    role: Literal["finance_manager"] | None = None
    count: Annotated[int, Field(strict=True, ge=1, le=2)]


class PolicyRule(RulePart):
    id: Annotated[str, Field(min_length=1)]
    title: Annotated[str, Field(min_length=1)]
    source: RuleSource
    applies_to: Target
    when: Predicate
    effect: Effect
    approval: Approval | None = None

    @model_validator(mode="after")
    def validate_approval(self) -> Self:
        if (self.effect == "require_approval") != (self.approval is not None):
            raise ValueError("Only require_approval rules must declare an approval")
        return self


class PolicyRuleSet(RootModel[Annotated[tuple[PolicyRule, ...], Field(min_length=1)]]):
    pass


class RuleLintError(ValueError):
    pass


def lint_rules(rules: tuple[PolicyRule, ...]) -> None:
    ids: set[str] = set()
    effects: dict[tuple[Target, bool, frozenset[Condition]], Effect] = {}
    for rule in rules:
        if rule.id in ids:
            raise RuleLintError(f"{rule.id}: Duplicate rule ID")
        ids.add(rule.id)
        if rule.source.clause not in KESTREL_CLAUSES:
            raise RuleLintError(f"{rule.id}: unknown policy clause {rule.source.clause}")
        tool = rule.applies_to.tool
        if rule.approval is not None:
            if tool == "create_payment" and rule.source.clause not in get_args(
                PaymentApprovalClause
            ):
                raise RuleLintError(f"{rule.id}: clause has no payment approval workflow")
            expected = (None, 2) if tool == "change_vendor_bank" else ("finance_manager", 1)
            if (rule.approval.role, rule.approval.count) != expected:
                raise RuleLintError(f"{rule.id}: unsupported approval requirement for {tool}")

        conjunction = rule.when.all is not None
        conditions = frozenset(rule.when.all or rule.when.any or ())
        previous_effect = effects.setdefault(
            (rule.applies_to, conjunction, conditions), rule.effect
        )
        if previous_effect != rule.effect:
            raise RuleLintError(f"{rule.id}: identical conditions have conflicting effects")

        allowed = TARGET_FIELDS[tool]
        bounds: dict[
            NumericField | tuple[str, HistoryArgs],
            tuple[int | Fraction | None, int | Fraction | None],
        ] = {}
        flags: dict[BooleanField, bool] = {}
        for condition in conditions:
            if isinstance(condition, HistoryCondition):
                if tool != "create_payment":
                    raise RuleLintError(f"{rule.id}: payment history is unavailable for {tool}")
            elif condition.field not in allowed:
                raise RuleLintError(f"{rule.id}: {condition.field} is unavailable for {tool}")
            if isinstance(condition.value, str) and condition.value[1:] not in allowed:
                raise RuleLintError(f"{rule.id}: {condition.value} is unavailable for {tool}")
            if not conjunction:
                continue
            if isinstance(condition, BooleanCondition):
                if flags.setdefault(condition.field, condition.value) != condition.value:
                    raise RuleLintError(f"{rule.id}: boolean conditions can never match")
                continue
            if not isinstance(condition.value, int):
                continue
            operand = (
                condition.field
                if isinstance(condition, FieldCondition)
                else (condition.fn, condition.args)
            )
            minimum, maximum = bounds.get(operand, (None, None))
            value = condition.value
            # Integer limits have a half-integer between adjacent values on fractional fields.
            step = Fraction(1, 2) if operand == "invoice.price_difference_pct" else 1
            if condition.op in ("gt", "gte", "eq"):
                lower = value + step * (condition.op == "gt")
                minimum = max(minimum, lower) if minimum is not None else lower
            if condition.op in ("lt", "lte", "eq"):
                upper = value - step * (condition.op == "lt")
                maximum = min(maximum, upper) if maximum is not None else upper
            if minimum is not None and maximum is not None and minimum > maximum:
                raise RuleLintError(f"{rule.id}: numeric conditions can never match")
            bounds[operand] = minimum, maximum


def load_rules(source: str) -> tuple[PolicyRule, ...]:
    rules = PolicyRuleSet.model_validate(yaml.safe_load(source)).root
    lint_rules(rules)
    return rules
