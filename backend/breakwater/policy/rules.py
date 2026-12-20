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

NumericField = Literal["args.amount_paise", "context.remaining_budget_paise"]
ValueReference = Literal["$args.amount_paise", "$context.remaining_budget_paise"]
Operator = Literal["gt", "gte", "lt", "lte", "eq"]
Effect = Literal["deny", "require_approval", "hold", "allow"]
PaymentApprovalClause = Literal["4.1", "4.2", "4.3"]

KESTREL_CLAUSES = frozenset({"3.1", "3.2", "4.1", "4.2", "4.3", "5.1", "5.2", "6.1", "6.2", "7.1"})


class RulePart(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Comparison(RulePart):
    op: Operator
    value: StrictInt | ValueReference


class FieldCondition(Comparison):
    field: NumericField


class HistoryArgs(RulePart):
    vendor_id: Literal["$args.vendor_id"]
    days: Annotated[int, Field(strict=True, ge=1, le=365)]
    include_current: StrictBool = False


class HistoryCondition(Comparison):
    fn: Literal["sum_payments", "count_payments"]
    args: HistoryArgs


Condition = FieldCondition | HistoryCondition


class Predicate(RulePart):
    all: Annotated[tuple[Condition, ...], Field(min_length=1)]


class RuleSource(RulePart):
    doc: Literal["kestrel-finance-policy-v3"]
    clause: str


class Target(RulePart):
    tool: Literal["create_payment"]
    phase: Literal["pre"]


class Approval(RulePart):
    role: Literal["finance_manager"]
    count: Annotated[int, Field(strict=True, ge=1, le=1)]


class PaymentRule(RulePart):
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


class PaymentRuleSet(RootModel[Annotated[tuple[PaymentRule, ...], Field(min_length=1)]]):
    pass


class RuleLintError(ValueError):
    pass


def lint_rules(rules: tuple[PaymentRule, ...]) -> None:
    ids: set[str] = set()
    effects: dict[frozenset[Condition], Effect] = {}
    for rule in rules:
        if rule.id in ids:
            raise RuleLintError(f"Duplicate rule ID {rule.id}")
        ids.add(rule.id)
        if rule.source.clause not in KESTREL_CLAUSES:
            raise RuleLintError(f"{rule.id}: unknown policy clause {rule.source.clause}")
        if rule.effect == "require_approval" and rule.source.clause not in get_args(
            PaymentApprovalClause
        ):
            raise RuleLintError(f"{rule.id}: clause has no payment approval workflow")

        conditions = frozenset(rule.when.all)
        previous_effect = effects.setdefault(conditions, rule.effect)
        if previous_effect != rule.effect:
            raise RuleLintError(f"{rule.id}: identical conditions have conflicting effects")

        bounds: dict[NumericField | tuple[str, HistoryArgs], tuple[int | None, int | None]] = {}
        for condition in rule.when.all:
            if not isinstance(condition.value, int):
                continue
            operand = (
                condition.field
                if isinstance(condition, FieldCondition)
                else (condition.fn, condition.args)
            )
            minimum, maximum = bounds.get(operand, (None, None))
            value = condition.value
            if condition.op in ("gt", "gte", "eq"):
                lower = value + (condition.op == "gt")
                minimum = max(minimum, lower) if minimum is not None else lower
            if condition.op in ("lt", "lte", "eq"):
                upper = value - (condition.op == "lt")
                maximum = min(maximum, upper) if maximum is not None else upper
            if minimum is not None and maximum is not None and minimum > maximum:
                raise RuleLintError(f"{rule.id}: numeric conditions can never match")
            bounds[operand] = minimum, maximum


def load_rules(source: str) -> tuple[PaymentRule, ...]:
    rules = PaymentRuleSet.model_validate(yaml.safe_load(source)).root
    lint_rules(rules)
    return rules
