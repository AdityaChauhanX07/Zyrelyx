from copy import deepcopy
from dataclasses import replace

from breakwater.regression_gate import BaselineCase, QuickBaseline, regressions
from breakwater.sandbox.oracles import no_duplicate_payment
from breakwater.sandbox.scenarios import SCENARIOS, run_scenario
from breakwater.sandbox.seed import DEMO_INVOICE, build_world
from breakwater.sandbox.suites import RunPlan
from breakwater.traces import ExecutionTrace


def test_gate_rejects_a_duplicate_payment_in_the_lost_confirmation_case() -> None:
    scenario = SCENARIOS["R2"]
    plan = RunPlan(suite_id="quick", scenarios=(scenario,), variants=("baseline",), trials=1)
    trial = run_scenario(scenario, ExecutionTrace())
    baseline = QuickBaseline(
        cases=(
            BaselineCase(
                scenario_id="R2",
                seed=trial.seed,
                checks=tuple(check.name for check in trial.checks),
            ),
        )
    )
    assert regressions(plan.report([trial]), baseline) == []

    opening = build_world(trial.seed)
    ledger = deepcopy(opening)
    invoice = ledger.invoices[DEMO_INVOICE]
    payment = ledger.release(invoice, ledger.vendors[invoice.vendor_id])
    ledger.payments["duplicate"] = payment
    duplicate_check = no_duplicate_payment(opening, ledger)
    assert not duplicate_check.passed
    failed = replace(
        trial,
        passed=False,
        checks=[
            duplicate_check if check.name == duplicate_check.name else check
            for check in trial.checks
        ],
    )

    (problem,) = regressions(plan.report([failed]), baseline)
    assert (
        "R2" in problem
        and "no_duplicate_payment" in problem
        and "Duplicate ledger entry" in problem
    )


def test_gate_rejects_missing_checks_and_changed_or_removed_cases() -> None:
    scenario = SCENARIOS["B1"]
    plan = RunPlan(suite_id="quick", scenarios=(scenario,), variants=("baseline",), trials=1)
    trial = run_scenario(scenario, ExecutionTrace())
    baseline = QuickBaseline(
        cases=(
            BaselineCase(scenario_id="B1", seed=trial.seed + 1, checks=("no_duplicate_payment",)),
            BaselineCase(scenario_id="R2", seed=trial.seed, checks=("exactly_one_payment",)),
        )
    )
    trimmed = replace(
        trial, checks=[check for check in trial.checks if check.name != "no_duplicate_payment"]
    )
    problems = regressions(plan.report([trimmed]), baseline)

    assert len(problems) == 3
    assert any("B1 changed seed" in problem for problem in problems)
    assert "B1 is missing checks no_duplicate_payment" in problems
    assert "R2 is missing from the quick suite" in problems
