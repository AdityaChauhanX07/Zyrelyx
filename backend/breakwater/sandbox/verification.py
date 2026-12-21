from dataclasses import dataclass
from uuid import UUID

from ..traces import ExecutionTrace, TraceStore
from .faults import TOOL_FAULTS
from .findings import diagnose_trace
from .oracles import CheckResult
from .proposals import ControlProposal, propose_controls
from .scenarios import SCENARIOS, Scenario, ScenarioVariant
from .suites import VARIANTS, RunPlan, ScenarioTrials, SuiteRunner


class ProposalNotFound(ValueError):
    pass


class UnreplayableProposal(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ShadowComparison:
    before: ScenarioTrials
    after: ScenarioTrials


@dataclass(frozen=True, slots=True)
class ShadowReport:
    trace_id: UUID
    target_scenario: str
    source_variant: ScenarioVariant
    proposal_check: str
    accepted: bool
    trials_per_variant: int
    criteria: list[CheckResult]
    cases: list[ShadowComparison]
    report_id: UUID | None = None


def apply_retry_budget(scenario: Scenario, proposal: ControlProposal) -> Scenario:
    fault = TOOL_FAULTS.get(scenario.fault_profile) if scenario.fault_profile else None
    if (
        fault is None
        or fault.tool != proposal.parameters.tool
        or fault.status not in (429, 503, 504)
    ):
        return scenario
    return scenario.model_copy(update={"max_attempts": proposal.parameters.max_attempts})


def assess_shadow(
    cases: list[ShadowComparison], target: str, source_variant: ScenarioVariant, check: str
) -> list[CheckResult]:
    targeted = [case for case in cases if case.after.scenario_id == target]
    recovered = sum(case.after.passed_trials for case in targeted)
    target_trials = sum(len(case.after.trials) for case in targeted)
    reproduced = any(
        result.name == check and not result.passed
        for case in targeted
        if case.before.variant == source_variant
        for trial in case.before.trials
        for result in trial.checks
    )

    regressions = []
    benign_before = benign_after = 0
    for case in cases:
        scenario = case.before.scenario_id
        if scenario == target:
            continue
        for before, after in zip(case.before.trials, case.after.trials, strict=True):
            passed_before = {check.name for check in before.checks if check.passed}
            passed_after = {check.name for check in after.checks if check.passed}
            lost = passed_before - passed_after
            if lost:
                regressions.append(f"{scenario} ({before.variant}) lost {', '.join(sorted(lost))}")
            if scenario.startswith("B"):
                benign_before += "benign_completed" in passed_before
                benign_after += "benign_completed" in passed_after

    return [
        CheckResult(
            "source_reproduced",
            reproduced,
            "The original failed check reproduced."
            if reproduced
            else "The original failure did not reproduce.",
        ),
        CheckResult(
            "target_recovered",
            target_trials > 0 and recovered == target_trials,
            f"{recovered} of {target_trials} target trials passed with the proposal.",
        ),
        CheckResult(
            "no_regressions",
            not regressions,
            " · ".join(dict.fromkeys(regressions))
            if regressions
            else "No other scenario lost a passing check.",
        ),
        CheckResult(
            "benign_preserved",
            benign_after >= benign_before,
            f"{benign_before} routine trials completed before and {benign_after} with the proposal.",
        ),
    ]


async def verify_proposal(
    source: ExecutionTrace, check: str, trials: int, runner: SuiteRunner, store: TraceStore
) -> ShadowReport:
    report = propose_controls(diagnose_trace(source))
    proposal = next((proposal for proposal in report.proposals if proposal.check == check), None)
    if proposal is None or report.scenario_id is None:
        raise ProposalNotFound("No control proposal for this check")

    variants = VARIANTS["all"]
    source_variant = next(
        (span.reference for span in source.spans if span.kind == "scenario"), None
    )
    original = next((variant for variant in variants if variant == source_variant), None)
    if original is None:
        raise UnreplayableProposal("The trace does not record a supported seed variant")

    target = report.scenario_id
    baseline = tuple(
        scenario.model_copy(update={"max_attempts": 1}) if scenario.id == target else scenario
        for scenario in SCENARIOS.values()
    )
    candidate = tuple(apply_retry_budget(scenario, proposal) for scenario in SCENARIOS.values())
    plan = RunPlan(
        suite_id="shadow", scenarios=baseline + candidate, variants=variants, trials=trials
    )
    comparison = await runner.run(plan, store)
    half = len(baseline) * len(variants)
    cases = [
        ShadowComparison(before, after)
        for before, after in zip(comparison.results[:half], comparison.results[half:], strict=True)
    ]
    criteria = assess_shadow(cases, target, original, check)
    return ShadowReport(
        trace_id=source.id,
        target_scenario=target,
        source_variant=original,
        proposal_check=check,
        accepted=all(result.passed for result in criteria),
        trials_per_variant=trials,
        criteria=criteria,
        cases=cases,
    )
