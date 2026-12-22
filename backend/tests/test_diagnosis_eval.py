import json
from dataclasses import asdict, replace

from breakwater.eval_diagnosis import DiagnosisCase, Label, evaluate_diagnosis, score_case
from breakwater.evaluate import RESULTS
from breakwater.sandbox.findings import diagnose_trace
from breakwater.sandbox.scenarios import SCENARIOS, run_scenario
from breakwater.traces import ExecutionTrace


def test_saved_diagnosis_benchmark_reproduces_the_scores() -> None:
    report = evaluate_diagnosis()
    reference = json.loads((RESULTS / "reference.json").read_text(encoding="utf-8"))

    assert asdict(report) == reference["metrics"]["diagnosis"]
    assert report.cases_passed == report.cases_total == 10
    assert report.correct_causes == report.matching_evidence == report.labelled_findings == 7
    assert report.correct_missing_controls == report.labelled_missing_controls == 3
    assert report.unexpected_findings == report.unexpected_control_labels == 0


def test_case_scoring_catches_wrong_labels_and_evidence() -> None:
    case = DiagnosisCase(
        id="lost-confirmation",
        scenario_id="R2",
        single_attempt=True,
        findings=(
            Label(
                check="disposition:INV-2001",
                cause="payment_confirmation_lost",
                missing_control="retry_budget",
                fault="payment_confirmation_lost",
            ),
        ),
    )
    trace = ExecutionTrace()
    run = run_scenario(SCENARIOS[case.scenario_id], trace, single_attempt=True)
    observed = diagnose_trace(trace)
    (finding,) = observed.findings
    broken = replace(
        finding,
        cause="payment_service_unavailable",
        missing_control=None,
        evidence=(replace(finding.evidence[0], position=len(trace.spans)),),
    )
    extra = replace(finding, check="unexpected_check")
    score = score_case(case, run.seed, trace, replace(observed, findings=[broken, extra]))

    assert not score.passed
    assert score.unexpected_checks == ["unexpected_check"]
    assert score.unexpected_control_labels == 1
    (graded,) = score.findings
    assert not graded.evidence_matches
    assert graded.observed_cause != graded.expected_cause
    assert graded.observed_control != graded.expected_control
