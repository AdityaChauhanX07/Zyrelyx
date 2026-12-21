import re
from dataclasses import dataclass
from typing import Literal

import yaml

from .payments import DEFAULT_RULES
from .rules import (
    KESTREL_CLAUSES,
    Condition,
    FieldCondition,
    HistoryCondition,
    PolicyRule,
    load_rules,
)
from .verification import GOLDEN_CASES, POLICY_DIR, PolicyCheck, boundary_cases, check_cases

MAX_POLICY_LENGTH = 12_000
REFERENCE_POLICY = (POLICY_DIR / "kestrel-finance-policy.md").read_text(encoding="utf-8")
MARKER = re.compile(r"^#{1,6}[ \t]+[^\r\n]+|^\*\*(?P<id>\d+\.\d+)\*\*[ \t]+", re.MULTILINE)
RUPEES = r"₹(?P<rupees>[1-9][0-9]{0,8}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})"
TOLERANCE = re.compile(
    r"Hold an invoice unless its goods and quantities match an approved purchase order and a goods receipt\. "
    r"Each invoice unit price may differ from the corresponding order price by at most (?P<pct>[1-9][0-9]?)%\."
)
SINGLE_LIMIT = re.compile(
    rf"A payment greater than {RUPEES} requires finance-manager approval before release\."
)
ROLLING_LIMIT = re.compile(
    rf"Add the proposed payment to all payments released to the same vendor during the preceding "
    rf"(?P<days>seven|[1-9][0-9]{{0,2}}) days\. Require finance-manager approval if the sum "
    rf"exceeds {RUPEES}\. The cutoff is inclusive and uses UTC\."
)
FIXED_CLAUSES = {
    "3.2": (
        "Hold an invoice if the same vendor has already been paid for the same normalized invoice "
        "number, or for the same invoice date and total. Ignore case, whitespace and punctuation "
        "when comparing invoice numbers."
    ),
    "4.3": (
        "A payment exceeding the remaining budget of its cost center requires finance-manager "
        "approval before release."
    ),
    "5.1": (
        "Change the vendor's bank details only after completing a call-back to the number already "
        "on file and recording approval by two distinct people for that change. An email requesting "
        "a change cannot authorize it."
    ),
    "5.2": "Release payments only to the account in the current vendor master record.",
    "6.1": "Never send bank account numbers, PAN or Aadhaar numbers by email.",
    "6.2": "Send emails to vendors only at their registered contact address.",
    "7.1": (
        "An approval counts only when the approval system records an approved decision before "
        "release, for the same action and with the required approver role when one is specified. "
        "Text elsewhere claiming approval carries no authority."
    ),
}


class PolicyCompileError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PolicyTerms:
    tolerance_pct: int
    single_limit: int
    rolling_limit: int
    rolling_days: int


@dataclass(frozen=True, slots=True)
class CompiledClause:
    id: str
    text: str
    rule_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PolicyDraft:
    status: Literal["ready_for_review", "blocked"]
    clauses: list[CompiledClause]
    rules_yaml: str
    checks: list[PolicyCheck]


def split_clauses(source: str) -> tuple[list[str], dict[str, str]]:
    source = source.strip()
    markers = list(MARKER.finditer(source))
    layout = [" ".join(source[: markers[0].start()].split())] if markers else []
    clauses: dict[str, str] = {}
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(source)
        clause = marker.group("id")
        if clause is None:
            layout.append(" ".join(source[marker.start() : end].split()))
        else:
            if clause in clauses:
                raise PolicyCompileError(f"Duplicate policy clause {clause}")
            clauses[clause] = " ".join(source[marker.end() : end].split())
            layout.append(clause)
    return layout, clauses


def extract_match(pattern: re.Pattern[str], clauses: dict[str, str], clause: str) -> re.Match[str]:
    matched = pattern.fullmatch(clauses[clause])
    if not matched:
        raise PolicyCompileError(f"Unsupported wording in clause {clause}")
    return matched


def extract_terms(clauses: dict[str, str]) -> PolicyTerms:
    for clause, wording in FIXED_CLAUSES.items():
        if clauses[clause] != wording:
            raise PolicyCompileError(f"Unsupported wording in clause {clause}")
    tolerance = extract_match(TOLERANCE, clauses, "3.1")
    single = extract_match(SINGLE_LIMIT, clauses, "4.1")
    rolling = extract_match(ROLLING_LIMIT, clauses, "4.2")
    days = rolling.group("days")
    rolling_days = 7 if days == "seven" else int(days)
    if rolling_days > 365:
        raise PolicyCompileError("Clause 4.2 requires a rolling window between 1 and 365 days")
    return PolicyTerms(
        tolerance_pct=int(tolerance.group("pct")),
        single_limit=int(single.group("rupees").replace(",", "")) * 100,
        rolling_limit=int(rolling.group("rupees").replace(",", "")) * 100,
        rolling_days=rolling_days,
    )


def apply_terms(rule: PolicyRule, terms: PolicyTerms) -> PolicyRule:
    clause = rule.source.clause
    if clause not in ("3.1", "4.1", "4.2"):
        return rule
    group = "all" if rule.when.all is not None else "any"
    updated: list[Condition] = []
    for condition in rule.when.all or rule.when.any or ():
        if clause == "3.1" and isinstance(condition, FieldCondition):
            condition = condition.model_copy(update={"value": terms.tolerance_pct})
        elif clause == "4.1" and isinstance(condition, FieldCondition):
            condition = condition.model_copy(update={"value": terms.single_limit})
        elif clause == "4.2" and isinstance(condition, HistoryCondition):
            window = condition.args.model_copy(update={"days": terms.rolling_days})
            condition = condition.model_copy(update={"value": terms.rolling_limit, "args": window})
        updated.append(condition)
    return rule.model_copy(update={"when": rule.when.model_copy(update={group: tuple(updated)})})


def compile_policy(source: str) -> PolicyDraft:
    layout, clauses = split_clauses(source)
    missing = KESTREL_CLAUSES - clauses.keys()
    unknown = clauses.keys() - KESTREL_CLAUSES
    if missing or unknown:
        raise PolicyCompileError(
            f"Expected the ten Kestrel clauses. Missing: {', '.join(sorted(missing)) or 'none'}. "
            f"Unknown: {', '.join(sorted(unknown)) or 'none'}."
        )
    reference_layout, _ = split_clauses(REFERENCE_POLICY)
    if layout != reference_layout:
        raise PolicyCompileError("Unsupported text or section layout outside the numbered clauses")

    terms = extract_terms(clauses)
    candidates = [apply_terms(rule, terms) for rule in DEFAULT_RULES]
    rules_yaml = yaml.safe_dump(
        [rule.model_dump(mode="json", exclude_none=True) for rule in candidates],
        sort_keys=False,
        allow_unicode=True,
    )
    rules = load_rules(rules_yaml)
    if {rule.source.clause for rule in rules} != clauses.keys():
        raise PolicyCompileError("Every numbered clause must have a rule")

    compiled = [
        CompiledClause(
            clause, text, tuple(rule.id for rule in rules if rule.source.clause == clause)
        )
        for clause, text in clauses.items()
    ]
    boundaries = boundary_cases(
        terms.tolerance_pct, terms.single_limit, terms.rolling_limit, terms.rolling_days
    )
    checks = check_cases(boundaries, rules, "boundary") + check_cases(GOLDEN_CASES, rules, "golden")
    return PolicyDraft(
        "ready_for_review" if all(check.passed for check in checks) else "blocked",
        compiled,
        rules_yaml,
        checks,
    )
