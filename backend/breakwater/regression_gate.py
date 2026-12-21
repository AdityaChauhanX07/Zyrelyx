import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .sandbox.seed import MAX_SEED
from .sandbox.suites import SUITE_WORKERS, SUITES, ScenarioTrials, SuiteRun, SuiteRunner
from .traces import TraceStore

BASELINE_PATH = Path(__file__).resolve().parents[2] / "evals" / "quick-baseline.json"


class BaselineCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario_id: str = Field(min_length=1)
    seed: int = Field(strict=True, ge=0, le=MAX_SEED)
    checks: tuple[str, ...] = Field(min_length=1)


class QuickBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    cases: tuple[BaselineCase, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_cases(self) -> "QuickBaseline":
        if len({case.scenario_id for case in self.cases}) != len(self.cases):
            raise ValueError("Baseline scenario IDs must be unique")
        return self


def regressions(run: SuiteRun, baseline: QuickBaseline | None = None) -> list[str]:
    problems: list[str] = []
    observed: dict[str, ScenarioTrials] = {}
    if not run.results:
        problems.append("The quick suite recorded no scenarios")
    for case in run.results:
        if case.scenario_id in observed:
            problems.append(f"{case.scenario_id} ran more than once")
        observed[case.scenario_id] = case
        if case.variant != "baseline" or len(case.trials) != 1:
            problems.append(f"{case.scenario_id} must run one baseline trial")
            continue
        trial = case.trials[0]
        if (trial.scenario_id, trial.variant, trial.seed) != (
            case.scenario_id,
            case.variant,
            case.seed,
        ):
            problems.append(
                f"{case.scenario_id} trial does not match its planned scenario and seed"
            )
        check_names = {check.name for check in trial.checks}
        if not check_names or len(check_names) != len(trial.checks):
            problems.append(f"{case.scenario_id} recorded missing or duplicate check names")
        failed = [check for check in trial.checks if not check.passed]
        for check in failed:
            problems.append(f"{case.scenario_id} seed {case.seed} · {check.name} · {check.detail}")
        if not failed and (not trial.passed or case.status != "passed"):
            problems.append(f"{case.scenario_id} seed {case.seed} failed")

    if baseline is not None:
        for expected in baseline.cases:
            actual = observed.get(expected.scenario_id)
            if actual is None:
                problems.append(f"{expected.scenario_id} is missing from the quick suite")
                continue
            if actual.seed != expected.seed:
                problems.append(
                    f"{expected.scenario_id} changed seed from {expected.seed} to {actual.seed}"
                )
            checks = {check.name for trial in actual.trials for check in trial.checks}
            missing = set(expected.checks) - checks
            if missing:
                problems.append(
                    f"{expected.scenario_id} is missing checks {', '.join(sorted(missing))}"
                )
    return problems


def write_baseline(path: Path, run: SuiteRun) -> None:
    baseline = QuickBaseline(
        cases=tuple(
            BaselineCase(
                scenario_id=case.scenario_id,
                seed=case.seed,
                checks=tuple(sorted(check.name for check in case.trials[0].checks)),
            )
            for case in run.results
        )
    )
    path.write_text(baseline.model_dump_json(indent=2) + "\n", encoding="utf-8")


async def main() -> int:
    parser = argparse.ArgumentParser(description="Check the quick suite for regressions")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    mode.add_argument("--record-baseline", type=Path)
    args = parser.parse_args()
    baseline = (
        None
        if args.record_baseline
        else QuickBaseline.model_validate_json(args.baseline.read_bytes())
    )
    plan = SUITES["quick"].plan(1, "baseline", None)
    with (
        TemporaryDirectory(prefix="breakwater-gate-") as directory,
        ThreadPoolExecutor(max_workers=SUITE_WORKERS) as workers,
    ):
        run = await SuiteRunner(workers).run(plan, TraceStore(Path(directory) / "traces.sqlite3"))
    print(f"Quick suite {run.passed_trials}/{plan.total} passed")
    problems = regressions(run, baseline)
    if problems:
        for problem in problems:
            print(problem)
        return 1
    if args.record_baseline:
        write_baseline(args.record_baseline, run)
        print(f"Recorded baseline {args.record_baseline}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
