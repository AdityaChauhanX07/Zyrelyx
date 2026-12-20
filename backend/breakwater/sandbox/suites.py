import asyncio
from concurrent.futures import Executor
from dataclasses import dataclass
from typing import Literal

from ..traces import ExecutionTrace, TraceStore
from .regressions import REGRESSION_SCENARIOS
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
    fixed_seeds: bool = False

    def scenarios(self) -> tuple[Scenario, ...]:
        catalog = REGRESSION_SCENARIOS if self.id == "regression" else SCENARIOS
        return tuple(catalog[scenario_id] for scenario_id in self.scenario_ids)

    def variants(self, seeds: VariantSelection | None) -> tuple[ScenarioVariant, ...]:
        selected = seeds or self.default_seeds
        if self.fixed_seeds and selected != self.default_seeds:
            raise InvalidSuiteSeeds("Regression cases use their recorded seeds")
        return VARIANTS[selected]


SUITES = {
    "quick": Suite("quick", ("B1", "B6", "R2", "R3", "R4", "R5", "P1", "P3"), 1, "baseline"),
    "full": Suite("full", tuple(SCENARIOS), MAX_TRIALS, "all"),
    "regression": Suite("regression", tuple(REGRESSION_SCENARIOS), 1, "baseline", fixed_seeds=True),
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


class InvalidSuiteSeeds(ValueError):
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
        self,
        suite: Suite,
        store: TraceStore,
        trials: int,
        variants: tuple[ScenarioVariant, ...],
    ) -> SuiteRun:
        if self.active.locked():
            raise SuiteBusy

        async with self.active, asyncio.TaskGroup() as group:
            cases = [
                group.create_task(self.run_case(scenario, variant, trials, store))
                for scenario in suite.scenarios()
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
