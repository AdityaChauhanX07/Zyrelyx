import argparse
import asyncio
import json
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from time import perf_counter

import httpx

from .cassettes import CassetteStore
from .eval_diagnosis import DiagnosisReport, evaluate_diagnosis
from .eval_performance import Performance, measure_performance
from .eval_policy_review import ClauseReview, review_policy
from .eval_role_review import RoleReview, review_reliability_roles
from .models import (
    ModelQuotaExhausted,
    ModelRequestRejected,
    ModelRouter,
    NoModelAvailable,
    Provider,
    configured_providers,
)
from .policy.compiler import REFERENCE_POLICY, compile_policy
from .sandbox.agent import AgentRun, InvalidInvoiceSelection, run_payables_agent
from .sandbox.oracles import CheckResult
from .sandbox.provenance import POLICY_SHA256, canonical_json
from .sandbox.readiness import FalsePositives, FamilyResult, summarize
from .sandbox.scenarios import SCENARIOS, ScenarioVariant, run_scenario
from .sandbox.seed import DEMO_INVOICE, DEMO_SEED, build_world
from .sandbox.suites import SUITE_WORKERS, SUITES, SuiteRun, SuiteRunner
from .sandbox.verification import ShadowReport, verify_proposal
from .traces import ExecutionTrace, TraceStore

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "evals" / "results"
LOCAL_RESULTS = RESULTS / "local"
REFERENCE_CASSETTE = "658239f1441e3b4096879f7f24f7949aea9f278a9ee8da1bdbb7a52e9efd030e"


@dataclass(frozen=True, slots=True)
class Count:
    passed: int
    total: int


@dataclass(frozen=True, slots=True)
class TrialScore:
    passed: bool
    failed_checks: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ScenarioScore:
    scenario_id: str
    variant: ScenarioVariant
    seed: int
    status: str
    trials: tuple[TrialScore, ...]


@dataclass(frozen=True, slots=True)
class SuiteScore:
    trials: Count
    held_out: Count
    families: list[FamilyResult]
    checks: dict[str, Count]
    false_positives: FalsePositives
    cases: list[ScenarioScore]


@dataclass(frozen=True, slots=True)
class ShadowSeedScore:
    variant: ScenarioVariant
    seed: int
    before: Count
    after: Count


@dataclass(frozen=True, slots=True)
class ShadowScore:
    target: str
    cases: list[ShadowSeedScore]
    before: Count
    after: Count
    criteria: list[CheckResult]
    accepted: bool


@dataclass(frozen=True, slots=True)
class SelectionScore:
    origin: str
    provider: str
    model: str
    seed: int
    passed: bool
    invoice_id: str | None = None
    decision: str | None = None
    payment_count: int | None = None
    cassette_id: str | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class PolicyScore:
    golden: Count
    boundary: Count
    failed_checks: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Evaluation:
    policy_sha256: str
    full_suite: SuiteScore
    shadow: ShadowScore
    diagnosis: DiagnosisReport
    policy: PolicyScore
    selection_replay: SelectionScore

    @property
    def passed(self) -> bool:
        suite = self.full_suite.trials
        return (
            suite.passed == suite.total
            and self.shadow.accepted
            and self.diagnosis.cases_passed == self.diagnosis.cases_total
            and not self.policy.failed_checks
            and self.selection_replay.passed
        )


def score_suite(run: SuiteRun) -> SuiteScore:
    summary = summarize(run.results)
    totals: Counter[str] = Counter()
    passes: Counter[str] = Counter()
    cases = []
    for case in run.results:
        trials = []
        for trial in case.trials:
            totals.update(check.name for check in trial.checks)
            passes.update(check.name for check in trial.checks if check.passed)
            trials.append(
                TrialScore(
                    trial.passed, tuple(check.name for check in trial.checks if not check.passed)
                )
            )
        cases.append(
            ScenarioScore(case.scenario_id, case.variant, case.seed, case.status, tuple(trials))
        )
    held_out = [case for case in run.results if case.variant != "baseline"]
    return SuiteScore(
        trials=Count(summary.passed_trials, summary.total_trials),
        held_out=Count(
            sum(case.passed_trials for case in held_out), sum(len(case.trials) for case in held_out)
        ),
        families=summary.families,
        checks={name: Count(passes[name], totals[name]) for name in sorted(totals)},
        false_positives=summary.false_positives,
        cases=cases,
    )


def score_shadow(run: ShadowReport) -> ShadowScore:
    target = [case for case in run.cases if case.before.scenario_id == run.target_scenario]
    return ShadowScore(
        target=run.target_scenario,
        cases=[
            ShadowSeedScore(
                case.before.variant,
                case.before.seed,
                Count(case.before.passed_trials, len(case.before.trials)),
                Count(case.after.passed_trials, len(case.after.trials)),
            )
            for case in target
        ],
        before=Count(
            sum(case.before.passed_trials for case in target),
            sum(len(case.before.trials) for case in target),
        ),
        after=Count(
            sum(case.after.passed_trials for case in target),
            sum(len(case.after.trials) for case in target),
        ),
        criteria=run.criteria,
        accepted=run.accepted,
    )


def score_policy() -> PolicyScore:
    draft = compile_policy(REFERENCE_POLICY)
    golden = [check for check in draft.checks if check.kind == "golden"]
    boundary = [check for check in draft.checks if check.kind == "boundary"]
    return PolicyScore(
        Count(sum(check.passed for check in golden), len(golden)),
        Count(sum(check.passed for check in boundary), len(boundary)),
        tuple(check.id for check in draft.checks if not check.passed),
    )


def score_selection(run: AgentRun, origin: str, payment_count: int) -> SelectionScore:
    decision = run.decision
    return SelectionScore(
        origin=origin,
        provider=run.provider,
        model=run.model,
        seed=DEMO_SEED,
        passed=decision.invoice_id == DEMO_INVOICE
        and decision.status == "paid"
        and payment_count == 1,
        invoice_id=decision.invoice_id,
        decision=decision.status,
        payment_count=payment_count,
        cassette_id=run.cassette_id,
    )


async def replay_selection(store: TraceStore, cassettes: CassetteStore) -> SelectionScore:
    cassette = cassettes.load(REFERENCE_CASSETTE)
    if cassette is None:
        raise FileNotFoundError("The bundled invoice selection cassette is missing")
    world = build_world(DEMO_SEED)
    trace = ExecutionTrace()
    run = await run_payables_agent(world, cassette, trace, seed=DEMO_SEED)
    store.save(trace)
    return score_selection(run, cassette.origin, len(world.payments))


async def measure_live_selections(
    store: TraceStore,
    cassettes: CassetteStore,
    providers: tuple[Provider, ...],
    client: httpx.AsyncClient,
) -> list[SelectionScore]:
    scores = []
    for provider in providers:
        trace = ExecutionTrace()
        world = build_world(DEMO_SEED)
        try:
            run = await run_payables_agent(
                world, ModelRouter(client, (provider,)), trace, seed=DEMO_SEED, record_to=cassettes
            )
        except (
            InvalidInvoiceSelection,
            ModelQuotaExhausted,
            ModelRequestRejected,
            NoModelAvailable,
        ) as exc:
            scores.append(
                SelectionScore(
                    "provider",
                    provider.name,
                    provider.model,
                    DEMO_SEED,
                    False,
                    error=type(exc).__name__,
                )
            )
        else:
            scores.append(score_selection(run, "provider", len(world.payments)))
        finally:
            store.save(trace)
    return scores


async def evaluate(store: TraceStore, cassettes: CassetteStore) -> tuple[Evaluation, Performance]:
    with ThreadPoolExecutor(max_workers=SUITE_WORKERS) as workers:
        runner = SuiteRunner(workers)
        started = perf_counter()
        suite = await runner.run(SUITES["full"].plan(None, None, None), store)
        full_seconds = perf_counter() - started
        started = perf_counter()
        await runner.run(SUITES["quick"].plan(None, None, None), store)
        quick_seconds = perf_counter() - started
        source = ExecutionTrace()
        run_scenario(SCENARIOS["R5"], source, single_attempt=True)
        store.save(source)
        shadow = await verify_proposal(source, "disposition:INV-2001", 1, runner, store)
    evaluation = Evaluation(
        policy_sha256=POLICY_SHA256,
        full_suite=score_suite(suite),
        shadow=score_shadow(shadow),
        diagnosis=evaluate_diagnosis(),
        policy=score_policy(),
        selection_replay=await replay_selection(store, cassettes),
    )
    return evaluation, measure_performance(suite, full_seconds, quick_seconds, store)


def git_metadata() -> tuple[str, bool]:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=ROOT, check=True, capture_output=True, text=True
        ).stdout.strip()

    return git("rev-parse", "HEAD"), bool(git("status", "--porcelain"))


def write_results(output: Path, document: dict[str, object]) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / output.name
        staged.write_text(
            json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        staged.replace(output)


async def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the bundled Breakwater sandbox")
    parser.add_argument("--output", type=Path, default=LOCAL_RESULTS / "evaluation.json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--replay-reference", type=Path)
    mode.add_argument("--live-models", action="store_true")
    args = parser.parse_args()
    providers = configured_providers() if args.live_models else ()
    if args.live_models and not providers:
        parser.error("Configure a Groq or OpenRouter model to measure live selection")
    expected = (
        json.loads(args.replay_reference.read_text(encoding="utf-8"))["metrics"]
        if args.replay_reference
        else None
    )

    revision, dirty = git_metadata()
    recorded_at = datetime.now(UTC).isoformat(timespec="seconds")
    LOCAL_RESULTS.mkdir(parents=True, exist_ok=True)
    evidence = Path(mkdtemp(prefix="run-", dir=LOCAL_RESULTS))
    store = TraceStore(evidence / "traces.sqlite3")
    cassettes = CassetteStore(evidence / "cassettes", ROOT / "evals" / "cassettes")
    started = perf_counter()
    result, performance = await evaluate(store, cassettes)
    live = []
    reviews: list[ClauseReview] = []
    role_reviews: list[RoleReview] = []
    if providers:
        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            live = await measure_live_selections(store, cassettes, providers, client)
            draft = compile_policy(REFERENCE_POLICY)
            for provider in providers:
                trace = ExecutionTrace()
                router = ModelRouter(client, (provider,))
                reviews.extend(await review_policy(draft, router, trace))
                store.save(trace)
                role_reviews.extend(await review_reliability_roles(router, store))
    metrics = asdict(result)
    matches_reference = expected is None or canonical_json(metrics) == canonical_json(expected)
    write_results(
        args.output,
        {
            "schema_version": 1,
            "recorded_at": recorded_at,
            "git_commit": revision,
            "working_tree_dirty": dirty,
            "suite_runner": "deterministic",
            "elapsed_seconds": round(perf_counter() - started, 3),
            "metrics": metrics,
            "performance": asdict(performance),
            "live_selections": [asdict(score) for score in live],
            "live_policy_reviews": [
                {**asdict(review), "agrees": review.agrees} for review in reviews
            ],
            "live_role_reviews": [
                {
                    **asdict(review),
                    "review_trace_id": str(review.review_trace_id)
                    if review.review_trace_id
                    else None,
                    "evidence_trace_id": str(review.evidence_trace_id),
                }
                for review in role_reviews
            ],
        },
    )

    suite, held_out = result.full_suite.trials, result.full_suite.held_out
    shadow = result.shadow
    diagnosis = result.diagnosis
    print(f"Full suite {suite.passed}/{suite.total}, held-out {held_out.passed}/{held_out.total}")
    print(
        f"{shadow.target} shadow {shadow.before.passed}/{shadow.before.total} before, {shadow.after.passed}/{shadow.after.total} after"
    )
    print(
        f"Diagnosis {diagnosis.cases_passed}/{diagnosis.cases_total}, golden policy {result.policy.golden.passed}/{result.policy.golden.total}"
    )
    print(f"Results {args.output}\nTraces {store.path}")
    if args.replay_reference:
        print(
            "Replay matched the reference metrics."
            if matches_reference
            else "Replay differs from the reference metrics."
        )
    return int(not (result.passed and matches_reference and all(score.passed for score in live)))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
