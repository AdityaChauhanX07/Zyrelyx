from dataclasses import asdict, dataclass
from typing import Literal
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, TypeAdapter

from ..traces import ExecutionTrace, Span
from .scenarios import Scenario, ScenarioRun, ScenarioVariant
from .suites import MAX_TRIALS, SuiteBusy, SuiteRun, summarize_trials

RunState = Literal["queued", "running", "completed", "failed"]
TRIAL_PAYLOAD = TypeAdapter(ScenarioRun)
SPANS = TypeAdapter(list[Span])
MAX_PENDING_RUNS = 8
LOCK_NAMESPACE = 19672
ENQUEUE_LOCK = 3


class RunPlan(BaseModel):
    suite_id: str
    scenarios: tuple[Scenario, ...] = Field(min_length=1)
    variants: tuple[ScenarioVariant, ...] = Field(min_length=1)
    trials: int = Field(ge=1, le=MAX_TRIALS)

    @property
    def total(self) -> int:
        return len(self.scenarios) * len(self.variants) * self.trials

    def report(self, outcomes: list[ScenarioRun]) -> SuiteRun:
        if len(outcomes) != self.total:
            raise ValueError("The completed suite has a missing trial")
        batches = iter(outcomes)
        results = [
            summarize_trials(scenario, variant, [next(batches) for _ in range(self.trials)])
            for scenario in self.scenarios
            for variant in self.variants
        ]
        passed = sum(case.passed_trials for case in results)
        return SuiteRun(
            self.suite_id, self.trials, self.variants, passed, self.total - passed, results
        )


@dataclass(frozen=True, slots=True)
class DurableRun:
    id: UUID
    suite_id: str
    status: RunState
    completed_trials: int
    total_trials: int
    result: SuiteRun | None = None


class RunStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def connect(self) -> Connection[TupleRow]:
        return Connection.connect(self.dsn, autocommit=True, connect_timeout=5)

    def create_tables(self, connection: Connection[TupleRow]) -> None:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS bw_runs (
                id UUID PRIMARY KEY,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'completed', 'failed')),
                plan JSONB NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS bw_run_trials (
                run_id UUID NOT NULL REFERENCES bw_runs(id) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                trace_id UUID NOT NULL UNIQUE,
                outcome JSONB NOT NULL,
                spans JSONB NOT NULL,
                PRIMARY KEY (run_id, position)
            )
        """)

    def enqueue(self, plan: RunPlan) -> DurableRun:
        run_id = uuid4()
        with self.connect() as connection, connection.transaction():
            connection.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_NAMESPACE, ENQUEUE_LOCK)
            )
            pending = connection.execute(
                "SELECT count(*) FROM bw_runs WHERE status IN ('queued', 'running')"
            ).fetchone()
            if pending is not None and pending[0] >= MAX_PENDING_RUNS:
                raise SuiteBusy
            connection.execute(
                "INSERT INTO bw_runs (id, plan) VALUES (%s, %s)",
                (run_id, Jsonb(plan.model_dump(mode="json"))),
            )
        return DurableRun(run_id, plan.suite_id, "queued", 0, plan.total)

    def load(self, run_id: UUID) -> DurableRun | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT status, plan FROM bw_runs WHERE id = %s", (run_id,)
            ).fetchone()
            if row is None:
                return None
            status, data = row
            plan = RunPlan.model_validate(data)
            if status == "completed":
                rows = connection.execute(
                    "SELECT outcome FROM bw_run_trials WHERE run_id = %s ORDER BY position",
                    (run_id,),
                ).fetchall()
                outcomes = [TRIAL_PAYLOAD.validate_python(outcome) for (outcome,) in rows]
                report = plan.report(outcomes)
                return DurableRun(run_id, plan.suite_id, status, len(outcomes), plan.total, report)
            count = connection.execute(
                "SELECT count(*) FROM bw_run_trials WHERE run_id = %s", (run_id,)
            ).fetchone()
            assert count is not None
            return DurableRun(run_id, plan.suite_id, status, count[0], plan.total)

    def load_trace(self, trace_id: UUID) -> ExecutionTrace | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT spans FROM bw_run_trials WHERE trace_id = %s", (trace_id,)
            ).fetchone()
        if row is None:
            return None
        return ExecutionTrace(trace_id, SPANS.validate_python(row[0]))

    def next_run(self, connection: Connection[TupleRow]) -> tuple[UUID, RunPlan] | None:
        row = connection.execute("""
            SELECT id, plan FROM bw_runs
            WHERE status IN ('queued', 'running')
            ORDER BY created_at, id LIMIT 1
        """).fetchone()
        if row is None:
            return None
        return row[0], RunPlan.model_validate(row[1])

    def set_status(self, connection: Connection[TupleRow], run_id: UUID, status: RunState) -> None:
        connection.execute("UPDATE bw_runs SET status = %s WHERE id = %s", (status, run_id))

    def trial_exists(self, connection: Connection[TupleRow], run_id: UUID, position: int) -> bool:
        return (
            connection.execute(
                "SELECT 1 FROM bw_run_trials WHERE run_id = %s AND position = %s",
                (run_id, position),
            ).fetchone()
            is not None
        )

    def save_trial(
        self,
        connection: Connection[TupleRow],
        run_id: UUID,
        position: int,
        trial: ScenarioRun,
        trace: ExecutionTrace,
    ) -> None:
        connection.execute(
            """
            INSERT INTO bw_run_trials (run_id, position, trace_id, outcome, spans)
            VALUES (%s, %s, %s, %s, %s) ON CONFLICT (run_id, position) DO NOTHING
        """,
            (
                run_id,
                position,
                trace.id,
                Jsonb(TRIAL_PAYLOAD.dump_python(trial, mode="json")),
                Jsonb([asdict(span) for span in trace.spans]),
            ),
        )
