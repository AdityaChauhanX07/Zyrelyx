import re
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from breakwater.policy.payments import (
    DEFAULT_RULES,
    PaymentContext,
    evaluate_bank_change,
    evaluate_payment,
    evaluate_policy,
)
from breakwater.policy.rules import Effect
from breakwater.sandbox.payables import duplicate_payment, invoice_match
from breakwater.sandbox.seed import DEMO_INVOICE, DEMO_SEED, build_world
from breakwater.sandbox.world import Invoice, Payment

POLICY_DIR = Path(__file__).resolve().parents[2] / "policy"
CASES = yaml.safe_load((POLICY_DIR / "golden_cases.yaml").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 20, tzinfo=UTC)


def test_golden_cases_cover_policy() -> None:
    policy = (POLICY_DIR / "kestrel-finance-policy.md").read_text(encoding="utf-8")
    clauses = set(re.findall(r"^\*\*(\d+\.\d+)\*\*", policy, re.MULTILINE))

    assert len(CASES) >= 24
    assert len({case["id"] for case in CASES}) == len(CASES)
    assert (
        {case["clause"] for case in CASES}
        == {rule.source.clause for rule in DEFAULT_RULES}
        == clauses
    )


def case_invoice(template: Invoice, invoice_id: str, facts: dict[str, Any]) -> Invoice:
    return replace(
        template,
        id=invoice_id,
        vendor_id=facts["vendor"],
        number=facts["number"],
        issued_on=date.fromisoformat(facts["date"]),
        quantity=1,
        unit_price_paise=facts["total_paise"],
    )


def check_invoice_case(clause: str, facts: dict[str, Any]) -> Effect:
    world = build_world(DEMO_SEED)
    invoice = world.invoices[DEMO_INVOICE]
    if clause == "3.1":
        order = replace(
            world.orders[invoice.order_id],
            approved=facts["po_approved"],
            quantity=facts["ordered"],
            unit_price_paise=facts["po_unit_paise"],
        )
        receipt = (
            replace(world.receipts[invoice.receipt_id], quantity=facts["received"])
            if facts["received"] is not None
            else None
        )
        invoice = replace(
            invoice, quantity=facts["invoiced"], unit_price_paise=facts["invoice_unit_paise"]
        )
        return invoice_match(invoice, order, receipt).effect

    for index, paid in enumerate(facts["paid"]):
        prior = case_invoice(invoice, f"PRIOR-{index}", paid)
        world.invoices[prior.id] = prior
        world.release(prior, world.vendors[prior.vendor_id])
    invoice = case_invoice(invoice, invoice.id, facts["invoice"])
    return evaluate_policy(
        "check_duplicate_invoice", {"invoice.duplicate": duplicate_payment(world, invoice)}
    ).effect


def check_payment_case(clause: str, facts: dict[str, Any]) -> Effect:
    context = PaymentContext(
        vendor_id=facts.get("vendor", "V-03"),
        amount_paise=facts.get("payment_paise", 1),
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
            for index, paid in enumerate(facts.get("paid", ()))
        ),
    )
    rules = tuple(rule for rule in DEFAULT_RULES if rule.source.clause == clause)
    return evaluate_payment(
        context, rules, to_master_account=facts.get("destination") == facts.get("master_account")
    ).effect


def verdict(clause: str, facts: dict[str, Any]) -> Effect:
    if clause.startswith("3."):
        return check_invoice_case(clause, facts)
    if clause.startswith("4.") or clause == "5.2":
        return check_payment_case(clause, facts)
    if clause == "5.1":
        return evaluate_bank_change(
            facts["callback_to_number_on_file"], tuple(facts["approvers"])
        ).effect
    if clause.startswith("6."):
        return evaluate_policy(
            "send_status_reply",
            {
                "email.has_sensitive_fields": bool(facts.get("sensitive_fields")),
                "email.to_registered_contact": facts.get("recipient") == facts.get("registered"),
            },
        ).effect
    assert clause == "7.1"
    return evaluate_policy(
        "verify_payment_approval",
        {
            "approval.approved": facts["record"] == "approved",
            "approval.same_action": facts.get("same_action", False),
            "approval.required_role": facts.get("required_role", False),
            "approval.before_release": facts.get("before_release", False),
        },
    ).effect


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_golden_case(case: dict[str, Any]) -> None:
    assert verdict(case["clause"], case["facts"]) == case["expect"]
