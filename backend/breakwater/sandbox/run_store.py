from dataclasses import asdict, dataclass, replace
from typing import Literal
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from ..traces import ExecutionTrace, Span
from .scenarios import ScenarioRun
from .suites import RunPlan, SuiteBusy, SuiteRun
from .verification import ShadowReport, compare_shadow

RunState = Literal["queued", "running", "completed", "failed"]
TRIAL_PAYLOAD = TypeAdapter(ScenarioRun)
SPANS = TypeAdapter(list[Span])
MAX_PENDING_RUNS = 8
JUDGE_HOURLY_RUNS = 3
JUDGE_DAILY_RUNS = 24
LOCK_NAMESPACE = 19672
ENQUEUE_LOCK = 3


@dataclass(frozen=True, slots=True)
class DurableRun:
    id: UUID
    suite_id: str
    status: RunState
    completed_trials: int
    total_trials: int
    result: SuiteRun | None = None
    progress: SuiteRun | None = None
    shadow: ShadowReport | None = None


@dataclass(frozen=True, slots=True)
class JudgeQuota:
    hourly_remaining: int
    daily_remaining: int


class JudgeQuotaExceeded(ValueError):
    pass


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
        connection.execute("""
            CREATE TABLE IF NOT EXISTS bw_judge_runs (
                run_id UUID PRIMARY KEY REFERENCES bw_runs(id) ON DELETE CASCADE,
                address TEXT NOT NULL,
                admitted_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        connection.execute(
            "CREATE INDEX IF NOT EXISTS bw_judge_admission_idx ON bw_judge_runs(admitted_at)"
        )

    def judge_quota(self, connection: Connection[TupleRow], address: str) -> JudgeQuota:
        row = connection.execute(
            """
            SELECT count(*) FILTER (WHERE address = %s AND admitted_at > now() - interval '1 hour'),
                   count(*) FILTER (WHERE admitted_at >= date_trunc('day', now(), 'UTC'))
            FROM bw_judge_runs
            WHERE admitted_at >= LEAST(date_trunc('day', now(), 'UTC'), now() - interval '1 hour')
            """,
            (address,),
        ).fetchone()
        assert row is not None
        return JudgeQuota(max(0, JUDGE_HOURLY_RUNS - row[0]), max(0, JUDGE_DAILY_RUNS - row[1]))

    def enqueue(self, plan: RunPlan, *, judge_address: str | None = None) -> DurableRun:
        run_id = uuid4()
        with self.connect() as connection, connection.transaction():
            connection.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_NAMESPACE, ENQUEUE_LOCK)
            )
            if judge_address is not None:
                quota = self.judge_quota(connection, judge_address)
                if not quota.daily_remaining:
                    raise JudgeQuotaExceeded(
                        "Today's live runs are used up. Replay is still available."
                    )
                if not quota.hourly_remaining:
                    raise JudgeQuotaExceeded("Your live runs for this hour are used up.")
            pending = connection.execute(
                "SELECT count(*) FROM bw_runs WHERE status IN ('queued', 'running')"
            ).fetchone()
            if pending is not None and pending[0] >= MAX_PENDING_RUNS:
                raise SuiteBusy
            connection.execute(
                "INSERT INTO bw_runs (id, plan) VALUES (%s, %s)",
                (run_id, Jsonb(plan.model_dump(mode="json"))),
            )
            if judge_address is not None:
                connection.execute(
                    "INSERT INTO bw_judge_runs (run_id, address) VALUES (%s, %s)",
                    (run_id, judge_address),
                )
                connection.execute("""
                    UPDATE bw_judge_runs SET address = ''
                    WHERE address <> '' AND admitted_at <= now() - interval '1 hour'
                      AND admitted_at < date_trunc('day', now(), 'UTC')
                """)
        return DurableRun(run_id, plan.suite_id, "queued", 0, plan.total)

    def load(
        self, run_id: UUID, *, include_progress: bool = False, judge_only: bool = False
    ) -> DurableRun | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT status, plan FROM bw_runs WHERE id = %s
                AND (NOT %s OR EXISTS (SELECT 1 FROM bw_judge_runs WHERE run_id = bw_runs.id))
                """,
                (run_id, judge_only),
            ).fetchone()
            if row is None:
                return None
            status, data = row
            plan = RunPlan.model_validate(data)
            if status == "completed" or (include_progress and plan.shadow_target is None):
                rows = connection.execute(
                    "SELECT position, outcome FROM bw_run_trials WHERE run_id = %s ORDER BY position",
                    (run_id,),
                ).fetchall()
                outcomes = {
                    position: TRIAL_PAYLOAD.validate_python(outcome) for position, outcome in rows
                }
                if status == "completed":
                    result = replace(plan.report(list(outcomes.values())), report_id=run_id)
                    if plan.shadow_target is not None:
                        shadow = compare_shadow(result, plan.shadow_target)
                        return DurableRun(
                            run_id,
                            plan.suite_id,
                            status,
                            len(outcomes),
                            plan.total,
                            shadow=replace(shadow, report_id=run_id),
                        )
                    return DurableRun(
                        run_id,
                        plan.suite_id,
                        status,
                        len(outcomes),
                        plan.total,
                        result=result,
                    )
                return DurableRun(
                    run_id,
                    plan.suite_id,
                    status,
                    len(outcomes),
                    plan.total,
                    progress=plan.progress(outcomes),
                )
            count = connection.execute(
                "SELECT count(*) FROM bw_run_trials WHERE run_id = %s", (run_id,)
            ).fetchone()
            assert count is not None
            return DurableRun(run_id, plan.suite_id, status, count[0], plan.total)

    def load_trace(self, trace_id: UUID, *, judge_only: bool = False) -> ExecutionTrace | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT spans FROM bw_run_trials WHERE trace_id = %s
                AND (NOT %s OR EXISTS (
                    SELECT 1 FROM bw_judge_runs WHERE run_id = bw_run_trials.run_id
                ))
                """,
                (trace_id, judge_only),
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
