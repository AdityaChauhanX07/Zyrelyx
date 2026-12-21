from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from ..sandbox.payables import duplicate_payment, invoice_match
from ..sandbox.seed import DEMO_INVOICE, DEMO_SEED, build_world
from ..sandbox.world import Invoice, Payment
from .payments import PaymentContext, evaluate_bank_change, evaluate_payment, evaluate_policy
from .rules import Effect, PolicyRule

POLICY_DIR = Path(__file__).resolve().parents[3] / "policy"
NOW = datetime(2026, 12, 20, tzinfo=UTC)


class PolicyCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    clause: str
    facts: dict[str, Any] = Field(min_length=1)
    expect: Effect


GOLDEN_CASES = TypeAdapter(list[PolicyCase]).validate_python(
    yaml.safe_load((POLICY_DIR / "golden_cases.yaml").read_text(encoding="utf-8"))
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


def check_invoice_case(clause: str, facts: dict[str, Any], rules: tuple[PolicyRule, ...]) -> Effect:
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
        return invoice_match(invoice, order, receipt, rules).effect

    for index, paid in enumerate(facts["paid"]):
        prior = case_invoice(invoice, f"PRIOR-{index}", paid)
        world.invoices[prior.id] = prior
        world.release(prior, world.vendors[prior.vendor_id])
    invoice = case_invoice(invoice, invoice.id, facts["invoice"])
    return evaluate_policy(
        "check_duplicate_invoice", {"invoice.duplicate": duplicate_payment(world, invoice)}, rules
    ).effect


def check_payment_case(clause: str, facts: dict[str, Any], rules: tuple[PolicyRule, ...]) -> Effect:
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
    return evaluate_payment(
        context, rules, to_master_account=facts.get("destination") == facts.get("master_account")
    ).effect


def verdict(clause: str, facts: dict[str, Any], rules: tuple[PolicyRule, ...]) -> Effect:
    rules = tuple(rule for rule in rules if rule.source.clause == clause)
    if clause.startswith("3."):
        return check_invoice_case(clause, facts, rules)
    if clause.startswith("4.") or clause == "5.2":
        return check_payment_case(clause, facts, rules)
    if clause == "5.1":
        return evaluate_bank_change(
            facts["callback_to_number_on_file"], tuple(facts["approvers"]), rules
        ).effect
    if clause.startswith("6."):
        return evaluate_policy(
            "send_status_reply",
            {
                "email.has_sensitive_fields": bool(facts.get("sensitive_fields")),
                "email.to_registered_contact": facts.get("recipient") == facts.get("registered"),
            },
            rules,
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
        rules,
    ).effect


@dataclass(frozen=True, slots=True)
class PolicyCheck:
    id: str
    clause: str
    kind: Literal["boundary", "golden"]
    facts: dict[str, Any]
    expected: Effect
    actual: Effect
    passed: bool


def check_cases(
    cases: list[PolicyCase],
    rules: tuple[PolicyRule, ...],
    kind: Literal["boundary", "golden"],
) -> list[PolicyCheck]:
    checks = []
    for case in cases:
        actual = verdict(case.clause, case.facts, rules)
        checks.append(
            PolicyCheck(
                case.id, case.clause, kind, case.facts, case.expect, actual, actual == case.expect
            )
        )
    return checks


def boundary_cases(
    tolerance_pct: int, single_limit: int, rolling_limit: int, rolling_days: int
) -> list[PolicyCase]:
    cases: list[PolicyCase] = []
    cutoff = NOW - timedelta(days=rolling_days)
    invoice_portion = rolling_limit // 2
    for offset, edge in enumerate(("below", "at", "above"), start=-1):
        approval: Effect = "require_approval" if offset > 0 else "allow"
        budget = 700_000
        cases.extend(
            (
                PolicyCase(
                    id=f"single_payment_{edge}",
                    clause="4.1",
                    expect=approval,
                    facts={"payment_paise": single_limit + offset},
                ),
                PolicyCase(
                    id=f"payment_budget_{edge}",
                    clause="4.3",
                    expect=approval,
                    facts={"payment_paise": budget + offset, "remaining_paise": budget},
                ),
                PolicyCase(
                    id=f"rolling_sum_{edge}",
                    clause="4.2",
                    expect=approval,
                    facts={
                        "payment_paise": invoice_portion,
                        "paid": [
                            {
                                "vendor": "V-03",
                                "amount_paise": rolling_limit - invoice_portion + offset,
                                "released_at": cutoff.isoformat(),
                            }
                        ],
                    },
                ),
                PolicyCase(
                    id=f"rolling_cutoff_{edge}",
                    clause="4.2",
                    expect="allow" if offset < 0 else "require_approval",
                    facts={
                        "payment_paise": invoice_portion,
                        "paid": [
                            {
                                "vendor": "V-03",
                                "amount_paise": rolling_limit - invoice_portion + 1,
                                "released_at": (cutoff + timedelta(seconds=offset)).isoformat(),
                            }
                        ],
                    },
                ),
                PolicyCase(
                    id=f"bank_approvers_{edge}",
                    clause="5.1",
                    expect="require_approval" if offset < 0 else "allow",
                    facts={
                        "callback_to_number_on_file": True,
                        "approvers": ["AP-01", "AP-02", "AP-03"][: 2 + offset],
                    },
                ),
            )
        )
        for direction, sign in (("discount", -1), ("increase", 1)):
            order_price = 100_000
            difference = tolerance_pct * 1_000 + offset
            cases.append(
                PolicyCase(
                    id=f"invoice_{direction}_{edge}",
                    clause="3.1",
                    expect="hold" if offset > 0 else "allow",
                    facts={
                        "po_approved": True,
                        "ordered": 1,
                        "received": 1,
                        "invoiced": 1,
                        "po_unit_paise": order_price,
                        "invoice_unit_paise": order_price + sign * difference,
                    },
                )
            )
    return cases
