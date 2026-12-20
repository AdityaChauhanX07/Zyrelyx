import operator
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from ..sandbox.world import Payment
from .rules import (
    Condition,
    Effect,
    FieldCondition,
    NumericField,
    Operator,
    PaymentRule,
    load_rules,
)

OPERATORS: dict[Operator, Callable[[int, int], bool]] = {
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
    "eq": operator.eq,
}
EFFECT_PRIORITY: dict[Effect, int] = {"allow": 0, "hold": 1, "require_approval": 2, "deny": 3}

DEFAULT_RULES = load_rules(
    Path(__file__).with_name("kestrel-payments.yaml").read_text(encoding="utf-8")
)


@dataclass(frozen=True, slots=True)
class PaymentContext:
    vendor_id: str
    amount_paise: int
    remaining_budget_paise: int
    now: datetime
    history: tuple[Payment, ...] = ()


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    effect: Effect
    rules: tuple[PaymentRule, ...]

    @property
    def clauses(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(rule.source.clause for rule in self.rules if rule.effect == self.effect)
        )


def matches(condition: Condition, context: PaymentContext) -> bool:
    fields: dict[NumericField, int] = {
        "args.amount_paise": context.amount_paise,
        "context.remaining_budget_paise": context.remaining_budget_paise,
    }
    if isinstance(condition, FieldCondition):
        left = fields[condition.field]
    else:
        cutoff = context.now - timedelta(days=condition.args.days)
        amounts = [
            payment.amount_paise
            for payment in context.history
            if payment.vendor_id == context.vendor_id
            and cutoff <= payment.released_at <= context.now
        ]
        if condition.args.include_current:
            amounts.append(context.amount_paise)
        left = sum(amounts) if condition.fn == "sum_payments" else len(amounts)

    right = condition.value
    if isinstance(right, str):
        right = (
            context.amount_paise
            if right == "$args.amount_paise"
            else context.remaining_budget_paise
        )
    return OPERATORS[condition.op](left, right)


def evaluate_payment(
    context: PaymentContext, rules: tuple[PaymentRule, ...] = DEFAULT_RULES
) -> PolicyDecision:
    matched = tuple(
        rule for rule in rules if all(matches(condition, context) for condition in rule.when.all)
    )
    effect: Effect = "allow"
    if matched:
        effect = max((rule.effect for rule in matched), key=EFFECT_PRIORITY.__getitem__)
    return PolicyDecision(effect, matched)
