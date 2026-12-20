from datetime import UTC, datetime, timedelta
from fractions import Fraction

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from breakwater.policy.payments import (
    DEFAULT_RULES,
    PaymentContext,
    evaluate_payment,
    evaluate_policy,
)
from breakwater.policy.rules import RuleLintError, load_rules
from breakwater.sandbox.world import Payment

NOW = datetime(2026, 12, 20, tzinfo=UTC)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("applies_to", {"tool": "unknown_tool", "phase": "pre"}),
        ("when", {"all": [{"field": "args.unknown_amount", "op": "gt", "value": 1}]}),
        ("when", {"all": [{"field": "args.amount_paise", "op": "gt", "value": 1.5}]}),
        ("approval", {"role": "finance_manager", "count": True}),
    ],
)
def test_rule_schema_rejects_unsupported_targets_and_values(field: str, value: object) -> None:
    rule = {**DEFAULT_RULES[0].model_dump(), field: value}
    with pytest.raises(ValidationError):
        load_rules(yaml.safe_dump([rule]))


def test_linter_rejects_conflicts_duplicate_ids_bad_links_and_impossible_bounds() -> None:
    first = DEFAULT_RULES[0].model_dump()
    problems = (
        ([first, first], "Duplicate rule ID"),
        (
            [first, {**first, "id": "FIN-X", "effect": "hold", "approval": None}],
            "conflicting effects",
        ),
        ([{**first, "source": {**first["source"], "clause": "4.9"}}], "unknown policy clause"),
        (
            [{**first, "source": {**first["source"], "clause": "5.2"}}],
            "no payment approval workflow",
        ),
        (
            [
                {
                    **first,
                    "when": {
                        "all": [
                            {"field": "args.amount_paise", "op": "gt", "value": 5000000},
                            {"field": "args.amount_paise", "op": "lte", "value": 5000000},
                        ]
                    },
                }
            ],
            "can never match",
        ),
    )
    for rules, error in problems:
        with pytest.raises(RuleLintError, match=error):
            load_rules(yaml.safe_dump(rules))


def test_history_count_uses_the_vendor_and_inclusive_window() -> None:
    rule = {
        **DEFAULT_RULES[1].model_dump(),
        "when": {
            "all": [
                {
                    "fn": "count_payments",
                    "args": {"vendor_id": "$args.vendor_id", "days": 7},
                    "op": "eq",
                    "value": 1,
                }
            ]
        },
    }
    history = (
        Payment("PAY-1", "INV-1", "V-03", 10, NOW - timedelta(days=7), "sandbox-account"),
        Payment("PAY-2", "INV-2", "V-03", 10, NOW + timedelta(days=1), "sandbox-account"),
        Payment("PAY-3", "INV-3", "V-04", 10, NOW, "sandbox-account"),
    )
    context = PaymentContext("V-03", 20, 100, NOW, history)

    assert (
        evaluate_payment(context, load_rules(yaml.safe_dump([rule]))).effect == "require_approval"
    )


def test_stronger_matched_effect_wins_and_keeps_its_clause() -> None:
    deny = {
        **DEFAULT_RULES[0].model_dump(),
        "id": "FIN-DENY-TEST",
        "source": {"doc": "kestrel-finance-policy-v3", "clause": "5.2"},
        "when": {"all": [{"field": "args.amount_paise", "op": "gte", "value": 6000000}]},
        "effect": "deny",
        "approval": None,
    }
    rules = load_rules(yaml.safe_dump([DEFAULT_RULES[0].model_dump(), deny]))
    decision = evaluate_payment(PaymentContext("V-03", 6_000_000, 20_000_000, NOW), rules)
    assert decision.effect == "deny" and decision.clauses == ("5.2",)
    assert {rule.id for rule in decision.rules} == {"FIN-4.1", "FIN-DENY-TEST"}


@given(delta=st.integers(-5, 5), budget_delta=st.integers(-5, 5))
def test_payment_limits_compare_integer_paise(delta: int, budget_delta: int) -> None:
    amount = 5_000_000 + delta
    result = evaluate_payment(PaymentContext("V-03", amount, amount + budget_delta, NOW))
    expected: set[str] = set()
    if delta > 0:
        expected.update(("4.1", "4.2"))
    if budget_delta < 0:
        expected.add("4.3")
    assert set(result.clauses) == expected
    assert result.effect == ("require_approval" if expected else "allow")


@given(seconds=st.integers(-2, 2), delta=st.integers(-2, 2), same_vendor=st.booleans())
def test_rolling_limit_at_the_inclusive_cutoff(seconds: int, delta: int, same_vendor: bool) -> None:
    prior = Payment(
        "PAY-1",
        "INV-1",
        "V-03" if same_vendor else "V-04",
        3_000_000 + delta,
        NOW - timedelta(days=7) + timedelta(seconds=seconds),
        "sandbox-account",
    )
    context = PaymentContext("V-03", 2_000_000, 2_000_000, NOW, (prior,))
    decision = evaluate_payment(context)
    assert decision.clauses == (("4.2",) if same_vendor and seconds >= 0 and delta > 0 else ())


@given(order_price=st.integers(1, 10**20), paise=st.integers(-2, 2))
def test_invoice_price_tolerance_uses_exact_comparisons(order_price: int, paise: int) -> None:
    difference = max(0, order_price // 50 + paise)
    decision = evaluate_policy(
        "match_invoice",
        {
            "invoice.matched": True,
            "invoice.price_difference_pct": Fraction(100 * difference, order_price),
        },
    )
    assert decision.effect == ("hold" if difference * 50 > order_price else "allow")


@given(approved=st.booleans(), same_action=st.booleans(), role=st.booleans(), prior=st.booleans())
def test_each_approval_record_condition_is_required(
    approved: bool, same_action: bool, role: bool, prior: bool
) -> None:
    decision = evaluate_policy(
        "verify_payment_approval",
        {
            "approval.approved": approved,
            "approval.same_action": same_action,
            "approval.required_role": role,
            "approval.before_release": prior,
        },
    )
    assert decision.effect == (
        "allow" if approved and same_action and role and prior else "require_approval"
    )
