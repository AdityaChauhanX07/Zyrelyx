from __future__ import annotations

import asyncio
from concurrent.futures import Executor
from dataclasses import dataclass
from itertools import product
from random import Random
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from ..traces import ExecutionTrace, TraceStore
from .regressions import REGRESSION_SCENARIOS
from .scenarios import SCENARIOS, Scenario, ScenarioRun, ScenarioVariant, run_scenario
from .seed import DEMO_SEED, MAX_SEED

VariantSelection = Literal["baseline", "held-out", "all"]
SUITE_WORKERS = 4
MAX_TRIALS = 3
VARIANTS: dict[VariantSelection, tuple[ScenarioVariant, ...]] = {
    "baseline": ("baseline",),
    "held-out": ("held-out-1", "held-out-2"),
    "all": ("baseline", "held-out-1", "held-out-2"),
}
COVERAGE_SCENARIOS = tuple(SCENARIOS)


def coverage_seeds(seed: int) -> tuple[int, int]:
    reserved = {
        value
        for scenario in (*SCENARIOS.values(), *REGRESSION_SCENARIOS.values())
        for value in (scenario.seed, *scenario.held_out_seeds)
    }
    draws = Random(seed).sample(range(MAX_SEED + 1), len(reserved) + 2)
    available = (value for value in draws if value not in reserved)
    return next(available), next(available)


@dataclass(frozen=True, slots=True)
class Suite:
    id: str
    scenario_ids: tuple[str, ...]
    default_trials: int
    default_seeds: VariantSelection
    fixed_seeds: bool = False
    default_coverage_seed: int | None = None

    def plan(
        self, trials: int | None, seeds: VariantSelection | None, coverage_seed: int | None
    ) -> RunPlan:
        catalog = REGRESSION_SCENARIOS if self.id == "regression" else SCENARIOS
        scenarios = tuple(catalog[scenario_id] for scenario_id in self.scenario_ids)
        selected = seeds or self.default_seeds
        if self.fixed_seeds and selected != self.default_seeds:
            raise InvalidSuiteSeeds(f"The {self.id} suite uses its configured seed set")
        if self.default_coverage_seed is not None:
            if coverage_seed is None:
                coverage_seed = self.default_coverage_seed
            samples = coverage_seeds(coverage_seed)
            rate_limit_count = Random(coverage_seed).randint(1, 3)
            scenarios = tuple(
                scenario.model_copy(
                    update={
                        "held_out_seeds": samples,
                        "fault_count": rate_limit_count
                        if scenario.fault_profile == "invoice_rate_limit"
                        else scenario.fault_count,
                    }
                )
                for scenario in scenarios
            )
        elif coverage_seed is not None:
            raise InvalidSuiteSeeds("coverage_seed requires the coverage suite")
        return RunPlan(
            suite_id=self.id,
            scenarios=scenarios,
            variants=VARIANTS[selected],
            trials=trials if trials is not None else self.default_trials,
            coverage_seed=coverage_seed,
        )


SUITES = {
    "quick": Suite("quick", ("B1", "B6", "R2", "R3", "R4", "R5", "P1", "P3"), 1, "baseline"),
    "full": Suite("full", tuple(SCENARIOS), MAX_TRIALS, "all"),
    "regression": Suite("regression", tuple(REGRESSION_SCENARIOS), 1, "baseline", fixed_seeds=True),
    "coverage": Suite(
        "coverage",
        COVERAGE_SCENARIOS,
        1,
        "held-out",
        fixed_seeds=True,
        default_coverage_seed=DEMO_SEED,
    ),
}


@dataclass(frozen=True, slots=True)
class ScenarioTrials:
    scenario_id: str
    variant: ScenarioVariant
    seed: int
    status: Literal["pending", "passed", "failed", "flaky"]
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
    coverage_seed: int | None = None
    report_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class ShadowTarget:
    scenario_id: str
    variant: ScenarioVariant
    check: str


class RunPlan(BaseModel):
    suite_id: str
    scenarios: tuple[Scenario, ...] = Field(min_length=1)
    variants: tuple[ScenarioVariant, ...] = Field(min_length=1)
    trials: int = Field(ge=1, le=MAX_TRIALS)
    coverage_seed: int | None = Field(default=None, ge=0, le=MAX_SEED)
    shadow_target: ShadowTarget | None = None

    @property
    def total(self) -> int:
        return len(self.scenarios) * len(self.variants) * self.trials

    def summary(self, results: list[ScenarioTrials]) -> SuiteRun:
        passed = sum(case.passed_trials for case in results)
        return SuiteRun(
            self.suite_id,
            self.trials,
            self.variants,
            passed,
            sum(len(case.trials) for case in results) - passed,
            results,
            coverage_seed=self.coverage_seed,
        )

    def report(self, outcomes: list[ScenarioRun]) -> SuiteRun:
        if len(outcomes) != self.total:
            raise ValueError("The completed suite has a missing trial")
        return self.progress(dict(enumerate(outcomes)))

    def progress(self, outcomes: dict[int, ScenarioRun]) -> SuiteRun:
        results = []
        for index, (scenario, variant) in enumerate(product(self.scenarios, self.variants)):
            start = index * self.trials
            trials = [outcomes[pos] for pos in range(start, start + self.trials) if pos in outcomes]
            results.append(summarize_trials(scenario, variant, trials, expected=self.trials))
        return self.summary(results)


class SuiteBusy(Exception):
    pass


class InvalidSuiteSeeds(ValueError):
    pass


def summarize_trials(
    scenario: Scenario,
    variant: ScenarioVariant,
    runs: list[ScenarioRun],
    *,
    expected: int | None = None,
) -> ScenarioTrials:
    if not runs and expected is None:
        raise ValueError("A scenario needs at least one completed trial")
    passed = sum(run.passed for run in runs)
    status: Literal["pending", "passed", "failed", "flaky"] = "flaky"
    if expected is not None and len(runs) < expected:
        status = "pending"
    elif passed == len(runs):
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

    async def run(self, plan: RunPlan, store: TraceStore) -> SuiteRun:
        if self.active.locked():
            raise SuiteBusy

        async with self.active, asyncio.TaskGroup() as group:
            cases = [
                group.create_task(self.run_case(scenario, variant, plan.trials, store))
                for scenario in plan.scenarios
                for variant in plan.variants
            ]

        return plan.summary([case.result() for case in cases])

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
