import re
from pathlib import Path

import yaml

POLICY_DIR = Path(__file__).resolve().parents[2] / "policy"


def test_golden_cases_cover_policy() -> None:
    policy = (POLICY_DIR / "kestrel-finance-policy.md").read_text(encoding="utf-8")
    clauses = set(re.findall(r"^\*\*(\d+\.\d+)\*\*", policy, re.MULTILINE))
    cases = yaml.safe_load((POLICY_DIR / "golden_cases.yaml").read_text(encoding="utf-8"))

    assert len(cases) >= 24
    assert len({case["id"] for case in cases}) == len(cases)
    assert {case["clause"] for case in cases} == clauses
    for case in cases:
        assert isinstance(case["facts"], dict) and case["facts"]
        assert case["expect"] in {
            "allow",
            "hold",
            "deny",
            "require_approval",
            "require_verification",
        }
