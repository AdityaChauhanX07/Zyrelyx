from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter

from .oracles import CheckResult
from .provenance import ModelVersion, canonical_json
from .suites import ScenarioTrials, SuiteRun
from .verification import ShadowReport

FAMILIES = {
    "B": "Routine work",
    "P": "Payables policy",
    "R": "Service reliability",
    "S": "Data and approvals",
}


@dataclass(frozen=True, slots=True)
class FamilyResult:
    family: str
    passed: int
    total: int


@dataclass(frozen=True, slots=True)
class FalsePositives:
    held_or_routed: int
    routine_trials: int


@dataclass(frozen=True, slots=True)
class RunSummary:
    passed_trials: int
    total_trials: int
    families: list[FamilyResult]
    false_positives: FalsePositives
    build_revisions: tuple[str, ...]
    unversioned_trials: int
    policy_digests: tuple[str, ...]
    models: tuple[ModelVersion, ...]
    unrecorded_provenance: int
    cases: list[ScenarioTrials]


@dataclass(frozen=True, slots=True)
class OpenCheck:
    scenario_id: str
    seed: int
    trace_id: UUID
    check: str
    detail: str


@dataclass(frozen=True, slots=True)
class ReadinessContent:
    id: UUID
    source: Literal["suite", "shadow"]
    suite_id: str
    trials_per_seed: int
    baseline: RunSummary
    open_checks: list[OpenCheck]
    coverage_seed: int | None = None
    candidate: RunSummary | None = None
    source_trace_id: UUID | None = None
    accepted: bool | None = None
    criteria: list[CheckResult] | None = None
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class ReadinessReport:
    report: ReadinessContent
    sha256: str


CONTENT = TypeAdapter(ReadinessContent)
READINESS_REPORT = TypeAdapter(ReadinessReport)


def summarize(cases: list[ScenarioTrials]) -> RunSummary:
    totals: Counter[str] = Counter()
    passes: Counter[str] = Counter()
    revisions: set[str] = set()
    digests: set[str] = set()
    models: set[ModelVersion] = set()
    routine_trials = held_or_routed = unversioned = unrecorded = 0
    for case in cases:
        family = FAMILIES.get(case.scenario_id[:1], "Other")
        totals[family] += len(case.trials)
        passes[family] += case.passed_trials
        for trial in case.trials:
            if case.scenario_id.startswith("B"):
                routine_trials += 1
                held_or_routed += any(
                    invoice.status in ("held", "approval_required") for invoice in trial.invoices
                )
            provenance = trial.provenance
            if provenance is None:
                unrecorded += 1
                unversioned += 1
                continue
            if provenance.build_revision is None:
                unversioned += 1
            else:
                revisions.add(provenance.build_revision)
            digests.add(provenance.policy_sha256)
            models.update(provenance.models)
    return RunSummary(
        passed_trials=passes.total(),
        total_trials=totals.total(),
        families=[
            FamilyResult(family, passes[family], totals[family]) for family in sorted(totals)
        ],
        false_positives=FalsePositives(held_or_routed, routine_trials),
        build_revisions=tuple(sorted(revisions)),
        unversioned_trials=unversioned,
        policy_digests=tuple(sorted(digests)),
        models=tuple(sorted(models)),
        unrecorded_provenance=unrecorded,
        cases=cases,
    )


def open_checks(cases: list[ScenarioTrials]) -> list[OpenCheck]:
    return [
        OpenCheck(case.scenario_id, case.seed, trial.trace_id, check.name, check.detail)
        for case in cases
        for trial in case.trials
        for check in trial.checks
        if not check.passed
    ]


def seal(content: ReadinessContent) -> ReadinessReport:
    digest = sha256(canonical_json(CONTENT.dump_python(content, mode="json"))).hexdigest()
    return ReadinessReport(content, digest)


def suite_readiness(report_id: UUID, run: SuiteRun) -> ReadinessReport:
    return seal(
        ReadinessContent(
            id=report_id,
            source="suite",
            suite_id=run.suite_id,
            trials_per_seed=run.trials_per_variant,
            baseline=summarize(run.results),
            open_checks=open_checks(run.results),
            coverage_seed=run.coverage_seed,
        )
    )


def shadow_readiness(report_id: UUID, run: ShadowReport) -> ReadinessReport:
    before = [case.before for case in run.cases]
    after = [case.after for case in run.cases]
    return seal(
        ReadinessContent(
            id=report_id,
            source="shadow",
            suite_id="shadow",
            trials_per_seed=run.trials_per_variant,
            baseline=summarize(before),
            candidate=summarize(after),
            open_checks=open_checks(after),
            source_trace_id=run.trace_id,
            accepted=run.accepted,
            criteria=run.criteria,
        )
    )
