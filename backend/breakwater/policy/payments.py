import operator
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
from pathlib import Path

from ..sandbox.world import Payment
from ..traces import ExecutionTrace
from .rules import (
    BooleanCondition,
    Condition,
    Effect,
    FieldCondition,
    Operator,
    PolicyRule,
    PolicyTarget,
    load_rules,
)

Number = int | Fraction
OPERATORS: dict[Operator, Callable[[Number, Number], bool]] = {
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
    "eq": operator.eq,
}
EFFECT_PRIORITY: dict[Effect, int] = {
    "allow": 0,
    "hold": 1,
    "require_approval": 2,
    "require_verification": 3,
    "deny": 4,
}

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
    rules: tuple[PolicyRule, ...]

    @property
    def clauses(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(rule.source.clause for rule in self.rules if rule.effect == self.effect)
        )


def matches(
    condition: Condition, facts: Mapping[str, Number], payment: PaymentContext | None
) -> bool:
    if isinstance(condition, BooleanCondition):
        value = facts[condition.field]
        if not isinstance(value, bool):
            raise TypeError(f"{condition.field} requires a boolean fact")
        return value is condition.value
    if isinstance(condition, FieldCondition):
        left = facts[condition.field]
    else:
        if payment is None:
            raise ValueError("Payment history requires a payment context")
        cutoff = payment.now - timedelta(days=condition.args.days)
        amounts = [
            entry.amount_paise
            for entry in payment.history
            if entry.vendor_id == payment.vendor_id and cutoff <= entry.released_at <= payment.now
        ]
        if condition.args.include_current:
            amounts.append(payment.amount_paise)
        left = sum(amounts) if condition.fn == "sum_payments" else len(amounts)

    right = facts[condition.value[1:]] if isinstance(condition.value, str) else condition.value
    return OPERATORS[condition.op](left, right)


def evaluate_policy(
    target: PolicyTarget,
    facts: Mapping[str, Number],
    rules: tuple[PolicyRule, ...] = DEFAULT_RULES,
    *,
    payment: PaymentContext | None = None,
) -> PolicyDecision:
    matched = []
    for rule in rules:
        if rule.applies_to.tool != target:
            continue
        if rule.when.all is not None:
            applies = all(matches(condition, facts, payment) for condition in rule.when.all)
        else:
            applies = any(matches(condition, facts, payment) for condition in rule.when.any or ())
        if applies:
            matched.append(rule)
    allow: Effect = "allow"
    effect = max((rule.effect for rule in matched), key=EFFECT_PRIORITY.__getitem__, default=allow)
    return PolicyDecision(effect, tuple(matched))


def evaluate_payment(
    context: PaymentContext,
    rules: tuple[PolicyRule, ...] = DEFAULT_RULES,
    *,
    to_master_account: bool = True,
) -> PolicyDecision:
    return evaluate_policy(
        "create_payment",
        {
            "args.amount_paise": context.amount_paise,
            "context.remaining_budget_paise": context.remaining_budget_paise,
            "payment.to_master_account": to_master_account,
        },
        rules,
        payment=context,
    )


def evaluate_bank_change(
    callback_verified: bool,
    approvers: tuple[str, ...],
    rules: tuple[PolicyRule, ...] = DEFAULT_RULES,
) -> PolicyDecision:
    return evaluate_policy(
        "change_vendor_bank",
        {
            "bank.callback_verified": callback_verified,
            "bank.distinct_approvers": len({approver for approver in approvers if approver}),
        },
        rules,
    )


def record_decision(
    trace: ExecutionTrace, target: PolicyTarget, reference: str, decision: PolicyDecision
) -> None:
    with trace.span("policy", target, reference=reference) as span:
        span.policy_effect = decision.effect
        span.rule_ids = [rule.id for rule in decision.rules]
