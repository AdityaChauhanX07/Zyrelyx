from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from breakwater.policy.payments import DEFAULT_RULES, PaymentContext, evaluate_payment
from breakwater.policy.rules import RuleLintError, load_rules
from breakwater.sandbox.world import Payment

GOLDEN_CASES = Path(__file__).resolve().parents[2] / "policy" / "golden_cases.yaml"
NOW = datetime(2026, 12, 20, tzinfo=UTC)


def test_payment_rules_match_the_handwritten_approval_cases() -> None:
    rules = {rule.source.clause: rule for rule in DEFAULT_RULES}
    cases = yaml.safe_load(GOLDEN_CASES.read_text(encoding="utf-8"))
    exercised = set()
    for case in cases:
        clause = case["clause"]
        if clause not in rules:
            continue
        facts = case["facts"]
        context = PaymentContext(
            vendor_id=facts.get("vendor", "V-03"),
            amount_paise=facts["payment_paise"],
            remaining_budget_paise=facts.get("remaining_paise", 20_000_000),
            now=datetime.fromisoformat(facts["now"]) if "now" in facts else NOW,
            history=tuple(
                Payment(
                    f"PAY-{index}",
                    f"INV-{index}",
                    paid["vendor"],
                    paid["amount_paise"],
                    datetime.fromisoformat(paid["released_at"]),
                    "sandbox-account",
                )
                for index, paid in enumerate(facts.get("paid", []))
            ),
        )
        assert evaluate_payment(context, (rules[clause],)).effect == case["expect"], case["id"]
        exercised.add(clause)
    assert exercised == {"4.1", "4.2", "4.3"}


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
