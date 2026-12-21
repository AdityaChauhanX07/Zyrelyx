import re

import pytest

from breakwater.policy.payments import DEFAULT_RULES
from breakwater.policy.verification import GOLDEN_CASES, POLICY_DIR, PolicyCase, verdict


def test_golden_cases_cover_policy() -> None:
    policy = (POLICY_DIR / "kestrel-finance-policy.md").read_text(encoding="utf-8")
    clauses = set(re.findall(r"^\*\*(\d+\.\d+)\*\*", policy, re.MULTILINE))

    assert len(GOLDEN_CASES) >= 24
    assert len({case.id for case in GOLDEN_CASES}) == len(GOLDEN_CASES)
    assert (
        {case.clause for case in GOLDEN_CASES}
        == {rule.source.clause for rule in DEFAULT_RULES}
        == clauses
    )


@pytest.mark.parametrize("case", GOLDEN_CASES, ids=[case.id for case in GOLDEN_CASES])
def test_golden_case(case: PolicyCase) -> None:
    assert verdict(case.clause, case.facts, DEFAULT_RULES) == case.expect
