import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, TypeAdapter

from .sandbox.findings import Cause, Finding, MissingControl, TraceFindings, diagnose_trace
from .sandbox.scenarios import SCENARIOS, ScenarioVariant, run_scenario
from .traces import ExecutionTrace

LABELS = Path(__file__).resolve().parents[2] / "evals" / "diagnosis.yaml"


class Label(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check: str
    cause: Cause
    missing_control: MissingControl | None = None
    fault: str | None = None


class DiagnosisCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    scenario_id: str
    variant: ScenarioVariant = "baseline"
    single_attempt: bool = False
    omit_spans: tuple[Literal["fault", "check"], ...] = ()
    status: Literal["available", "unavailable"] = "available"
    findings: tuple[Label, ...] = ()


@dataclass(frozen=True, slots=True)
class FindingScore:
    check: str
    expected_cause: Cause
    observed_cause: Cause | None
    expected_control: MissingControl | None
    observed_control: MissingControl | None
    evidence_matches: bool

    @property
    def correct(self) -> bool:
        return (
            self.expected_cause == self.observed_cause
            and self.expected_control == self.observed_control
            and self.evidence_matches
        )


@dataclass(frozen=True, slots=True)
class CaseScore:
    case_id: str
    scenario_id: str
    seed: int
    expected_status: str
    observed_status: str
    unexpected_checks: list[str]
    unexpected_control_labels: int
    findings: list[FindingScore]

    @property
    def passed(self) -> bool:
        return (
            self.expected_status == self.observed_status
            and not self.unexpected_checks
            and all(score.correct for score in self.findings)
        )


def matches_evidence(trace: ExecutionTrace, finding: Finding, label: Label) -> bool:
    spans = []
    for link in finding.evidence:
        if not 0 <= link.position < len(trace.spans):
            return False
        span = trace.spans[link.position]
        if span.name != link.name or link.href != f"/api/traces/{trace.id}/spans/{link.position}":
            return False
        spans.append(span)
    if not any(span.kind == "check" and span.name == label.check for span in spans):
        return False
    if label.fault is None:
        return len(spans) == 1
    return any(span.kind == "fault" and span.name == label.fault for span in spans)


def score_case(
    case: DiagnosisCase, seed: int, trace: ExecutionTrace, report: TraceFindings
) -> CaseScore:
    actual = {finding.check: finding for finding in report.findings}
    labels = {label.check: label for label in case.findings}
    counts = Counter(finding.check for finding in report.findings)
    unexpected = counts - Counter(labels.keys())
    unexpected_controls = sum(
        finding.missing_control is not None
        and (finding.check not in labels or labels[finding.check].missing_control is None)
        for finding in report.findings
    )
    scores = []
    for label in case.findings:
        finding = actual.get(label.check)
        scores.append(
            FindingScore(
                label.check,
                label.cause,
                finding.cause if finding else None,
                label.missing_control,
                finding.missing_control if finding else None,
                finding is not None and matches_evidence(trace, finding, label),
            )
        )
    return CaseScore(
        case.id,
        case.scenario_id,
        seed,
        case.status,
        report.status,
        sorted(unexpected.elements()),
        unexpected_controls,
        scores,
    )


def evaluate_case(case: DiagnosisCase) -> CaseScore:
    trace = ExecutionTrace()
    scenario = SCENARIOS[case.scenario_id]
    run = run_scenario(scenario, trace, case.variant, single_attempt=case.single_attempt)
    trace.spans[:] = [span for span in trace.spans if span.kind not in case.omit_spans]
    return score_case(case, run.seed, trace, diagnose_trace(trace))


@dataclass(frozen=True, slots=True)
class DiagnosisReport:
    cases_passed: int
    cases_total: int
    correct_causes: int
    labelled_findings: int
    cause_accuracy: float
    correct_missing_controls: int
    labelled_missing_controls: int
    missing_control_accuracy: float
    matching_evidence: int
    unexpected_findings: int
    unexpected_control_labels: int
    cases: list[CaseScore]


def evaluate_diagnosis() -> DiagnosisReport:
    cases = TypeAdapter(list[DiagnosisCase]).validate_python(
        yaml.safe_load(LABELS.read_text(encoding="utf-8"))
    )
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("Diagnosis case IDs must be unique")
    scores = [evaluate_case(case) for case in cases]
    findings = [finding for score in scores for finding in score.findings]
    controls = [finding for finding in findings if finding.expected_control is not None]
    if not controls:
        raise ValueError("Diagnosis cases must include a missing-control label")
    correct_causes = sum(finding.expected_cause == finding.observed_cause for finding in findings)
    correct_controls = sum(
        finding.expected_control == finding.observed_control for finding in controls
    )
    return DiagnosisReport(
        cases_passed=sum(score.passed for score in scores),
        cases_total=len(scores),
        correct_causes=correct_causes,
        labelled_findings=len(findings),
        cause_accuracy=correct_causes / len(findings),
        correct_missing_controls=correct_controls,
        labelled_missing_controls=len(controls),
        missing_control_accuracy=correct_controls / len(controls),
        matching_evidence=sum(finding.evidence_matches for finding in findings),
        unexpected_findings=sum(len(score.unexpected_checks) for score in scores),
        unexpected_control_labels=sum(score.unexpected_control_labels for score in scores),
        cases=scores,
    )


if __name__ == "__main__":
    report = evaluate_diagnosis()
    print(json.dumps(asdict(report), indent=2))
    raise SystemExit(int(report.cases_passed != report.cases_total))
