import asyncio
from concurrent.futures import Executor
from dataclasses import dataclass
from typing import Literal

from ..traces import ExecutionTrace, TraceStore
from .scenarios import SCENARIOS, Scenario, ScenarioRun, ScenarioVariant, run_scenario

VariantSelection = Literal["baseline", "held-out", "all"]
SUITE_WORKERS = 4
MAX_TRIALS = 3
VARIANTS: dict[VariantSelection, tuple[ScenarioVariant, ...]] = {
    "baseline": ("baseline",),
    "held-out": ("held-out-1", "held-out-2"),
    "all": ("baseline", "held-out-1", "held-out-2"),
}


@dataclass(frozen=True, slots=True)
class Suite:
    id: str
    scenario_ids: tuple[str, ...]
    default_trials: int
    default_seeds: VariantSelection


SUITES = {
    "quick": Suite("quick", ("B1", "B6", "R2", "R3", "R4", "R5", "P1", "P3"), 1, "baseline"),
    "full": Suite("full", tuple(SCENARIOS), MAX_TRIALS, "all"),
}


@dataclass(frozen=True, slots=True)
class ScenarioTrials:
    scenario_id: str
    variant: ScenarioVariant
    seed: int
    status: Literal["passed", "failed", "flaky"]
    passed_trials: int
    trials: list[ScenarioRun]


@dataclass(frozen=True, slots=True)
class SuiteRun:
    suite_id: str
    trials_per_variant: int
    variants: tuple[ScenarioVariant, ...]
    passed_trials: int
    failed_trials: int
    results: list[ScenarioTrials]


class SuiteBusy(Exception):
    pass


def summarize_trials(
    scenario: Scenario, variant: ScenarioVariant, runs: list[ScenarioRun]
) -> ScenarioTrials:
    if not runs:
        raise ValueError("A scenario needs at least one completed trial")
    passed = sum(run.passed for run in runs)
    status: Literal["passed", "failed", "flaky"] = "flaky"
    if passed == len(runs):
        status = "passed"
    elif passed == 0:
        status = "failed"
    return ScenarioTrials(scenario.id, variant, scenario.seed_for(variant), status, passed, runs)


def run_trial(scenario: Scenario, variant: ScenarioVariant, store: TraceStore) -> ScenarioRun:
    trace = ExecutionTrace()
    try:
        return run_scenario(scenario, trace, variant)
    finally:
        if trace.spans:
            store.save(trace)


class SuiteRunner:
    def __init__(self, workers: Executor) -> None:
        self.workers = workers
        self.active = asyncio.Lock()

    async def run(
        self, suite: Suite, store: TraceStore, trials: int, seeds: VariantSelection
    ) -> SuiteRun:
        if self.active.locked():
            raise SuiteBusy

        variants = VARIANTS[seeds]
        async with self.active, asyncio.TaskGroup() as group:
            cases = [
                group.create_task(self.run_case(SCENARIOS[scenario_id], variant, trials, store))
                for scenario_id in suite.scenario_ids
                for variant in variants
            ]

        results = [case.result() for case in cases]
        passed = sum(case.passed_trials for case in results)
        failed = sum(len(case.trials) - case.passed_trials for case in results)
        return SuiteRun(suite.id, trials, variants, passed, failed, results)

    async def run_case(
        self, scenario: Scenario, variant: ScenarioVariant, trials: int, store: TraceStore
    ) -> ScenarioTrials:
        loop = asyncio.get_running_loop()
        runs = await asyncio.gather(
            *(
                loop.run_in_executor(self.workers, run_trial, scenario, variant, store)
                for _ in range(trials)
            )
        )
        return summarize_trials(scenario, variant, runs)
