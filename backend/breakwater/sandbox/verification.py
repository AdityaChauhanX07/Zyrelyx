from dataclasses import dataclass, replace
from uuid import UUID

from ..traces import ExecutionTrace, TraceStore
from .faults import TOOL_FAULTS, ToolFaultProfile
from .findings import diagnose_trace
from .oracles import CheckResult
from .proposals import RetryBudgetParameters, propose_controls
from .scenarios import SCENARIOS, Scenario, ScenarioVariant
from .suites import VARIANTS, RunPlan, ScenarioTrials, ShadowTarget, SuiteRun, SuiteRunner


class ProposalNotFound(ValueError):
    pass


class UnreplayableProposal(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ShadowComparison:
    before: ScenarioTrials
    after: ScenarioTrials


@dataclass(frozen=True, slots=True)
class RetryReproduction:
    profile: ToolFaultProfile
    configured_faults: int
    required_faults: int
    trace_id: UUID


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
    reproduction: RetryReproduction | None = None


def apply_retry_budget(scenario: Scenario, parameters: RetryBudgetParameters) -> Scenario:
    fault = TOOL_FAULTS.get(scenario.fault_profile) if scenario.fault_profile else None
    if fault is None or fault.tool != parameters.tool or fault.status not in (429, 503, 504):
        return scenario
    return scenario.model_copy(
        update={"max_attempts": max(scenario.max_attempts, parameters.max_attempts)}
    )


def shadow_plan(
    scenarios: tuple[Scenario, ...],
    target: ShadowTarget,
    parameters: RetryBudgetParameters,
    trials: int,
) -> RunPlan:
    baseline = tuple(
        case.model_copy(update={"max_attempts": 1}) if case.id == target.scenario_id else case
        for case in scenarios
    )
    candidate = tuple(apply_retry_budget(case, parameters) for case in scenarios)
    return RunPlan(
        suite_id="shadow",
        scenarios=baseline + candidate,
        variants=VARIANTS["all"],
        trials=trials,
        shadow_target=target,
    )


def judge_shadow_plan() -> RunPlan:
    scenario = SCENARIOS["R5"]
    cases = tuple(SCENARIOS[key] for key in ("R5", "R2", "B1", "B2", "B3", "B4", "B5", "B6"))
    return shadow_plan(
        cases,
        ShadowTarget(scenario.id, "baseline", "disposition:INV-2001"),
        RetryBudgetParameters(tool="create_payment", max_attempts=scenario.max_attempts),
        1,
    )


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

    source_variant = next(
        (span.reference for span in source.spans if span.kind == "scenario"), None
    )
    original = next((variant for variant in VARIANTS["all"] if variant == source_variant), None)
    if original is None:
        raise UnreplayableProposal("The trace does not record a supported seed variant")

    target = ShadowTarget(report.scenario_id, original, check)
    plan = shadow_plan(tuple(SCENARIOS.values()), target, proposal.parameters, trials)
    comparison = compare_shadow(await runner.run(plan, store), target, source.id)
    reproduction = await minimize_retry_fault(target, runner, store)
    return replace(comparison, reproduction=reproduction)


async def minimize_retry_fault(
    target: ShadowTarget, runner: SuiteRunner, store: TraceStore
) -> RetryReproduction | None:
    scenario = SCENARIOS[target.scenario_id]
    profile = scenario.fault_profile
    if profile is None:
        return None
    configured = TOOL_FAULTS[profile].count
    plan = RunPlan(
        suite_id="retry-reproduction",
        scenarios=tuple(
            scenario.model_copy(update={"max_attempts": 1, "fault_count": count})
            for count in range(configured + 1)
        ),
        variants=(target.variant,),
        trials=1,
    )
    comparison = await runner.run(plan, store)
    for count, case in enumerate(comparison.results):
        trial = case.trials[0]
        if any(check.name == target.check and not check.passed for check in trial.checks):
            return RetryReproduction(profile, configured, count, trial.trace_id)
    return None


def compare_shadow(
    comparison: SuiteRun, target: ShadowTarget, source_id: UUID | None = None
) -> ShadowReport:
    half = len(comparison.results) // 2
    cases = [
        ShadowComparison(before, after)
        for before, after in zip(comparison.results[:half], comparison.results[half:], strict=True)
    ]
    if source_id is None:
        source_id = next(
            case.before.trials[0].trace_id
            for case in cases
            if case.before.scenario_id == target.scenario_id
            and case.before.variant == target.variant
        )
    criteria = assess_shadow(cases, target.scenario_id, target.variant, target.check)
    return ShadowReport(
        trace_id=source_id,
        target_scenario=target.scenario_id,
        source_variant=target.variant,
        proposal_check=target.check,
        accepted=all(result.passed for result in criteria),
        trials_per_variant=comparison.trials_per_variant,
        criteria=criteria,
        cases=cases,
    )
