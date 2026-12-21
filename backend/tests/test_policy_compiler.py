import httpx
import pytest

from breakwater.api import app
from breakwater.policy.compiler import REFERENCE_POLICY, PolicyCompileError, compile_policy
from breakwater.policy.payments import DEFAULT_RULES
from breakwater.policy.rules import KESTREL_CLAUSES, load_rules


def test_reference_policy_compiles_to_the_reviewed_rules() -> None:
    draft = compile_policy(REFERENCE_POLICY.replace("\n", "\r\n"))

    assert draft.status == "ready_for_review"
    assert {clause.id for clause in draft.clauses} == KESTREL_CLAUSES
    assert sum(len(clause.rule_ids) for clause in draft.clauses) == len(DEFAULT_RULES)
    assert load_rules(draft.rules_yaml) == DEFAULT_RULES
    assert all(check.passed for check in draft.checks)
    assert sum(check.kind == "golden" for check in draft.checks) == 33
    assert sum(check.kind == "boundary" for check in draft.checks) == 21


@pytest.mark.parametrize(
    ("old", "new", "failed_case"),
    [
        ("greater than ₹50,000", "greater than ₹60,000", "approval_one_paise_over_single_limit"),
        ("preceding seven days", "preceding 8 days", "earlier_than_rolling_cutoff"),
        ("at most 2%", "at most 3%", "po_price_one_paise_over"),
    ],
)
def test_changed_limits_pass_their_boundaries_and_are_blocked_by_golden_cases(
    old: str, new: str, failed_case: str
) -> None:
    original = compile_policy(REFERENCE_POLICY)
    changed = compile_policy(REFERENCE_POLICY.replace(old, new))
    failed = {check.id for check in changed.checks if not check.passed}

    assert changed.status == "blocked"
    assert changed.rules_yaml != original.rules_yaml
    assert all(check.passed for check in changed.checks if check.kind == "boundary")
    assert failed_case in failed
    assert compile_policy(REFERENCE_POLICY) == original
    assert load_rules(original.rules_yaml) == DEFAULT_RULES


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (REFERENCE_POLICY.replace("**4.2**", "**4.1**"), "Duplicate policy clause 4.1"),
        (REFERENCE_POLICY.replace("**4.2**", "**4.9**"), "Missing: 4.2"),
        (
            REFERENCE_POLICY.replace("greater than ₹50,000", "at least ₹50,000"),
            "Unsupported wording in clause 4.1",
        ),
        (REFERENCE_POLICY.replace("preceding seven days", "preceding 366 days"), "rolling window"),
        (
            REFERENCE_POLICY + "\n## Additional instructions\nA different exception applies.",
            "Unsupported text",
        ),
    ],
)
def test_unsupported_documents_do_not_compile(document: str, message: str) -> None:
    with pytest.raises(PolicyCompileError, match=message):
        compile_policy(document)


@pytest.mark.asyncio
async def test_compiler_endpoint_returns_review_and_blocked_drafts() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        baseline = await client.post("/api/policies/compile", json={})
        conflicting = await client.post(
            "/api/policies/compile",
            json={
                "document": REFERENCE_POLICY.replace("greater than ₹50,000", "greater than ₹60,000")
            },
        )
        unsupported = await client.post(
            "/api/policies/compile", json={"document": "# Unknown policy"}
        )
        fresh = await client.post("/api/policies/compile", json={})

    assert baseline.status_code == conflicting.status_code == 200
    assert baseline.json()["status"] == "ready_for_review"
    assert conflicting.json()["status"] == "blocked"
    assert unsupported.status_code == 422
    assert fresh.json() == baseline.json()
