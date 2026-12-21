import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic_ns
from typing import Literal
from uuid import UUID, uuid4

SpanKind = Literal[
    "tool", "model", "gateway", "fault", "scenario", "attempt", "policy", "control", "check"
]
Outcome = Literal[
    "ok",
    "error",
    "missing",
    "timeout",
    "transport_error",
    "rate_limited",
    "http_error",
    "invalid_response",
    "failed_check",
]


@dataclass(slots=True)
class Span:
    kind: SpanKind
    name: str
    started_at: str
    duration_ms: float = 0.0
    outcome: Outcome = "ok"
    reference: str | None = None
    provider: str | None = None
    model: str | None = None
    http_status: int | None = None
    total_tokens: int | None = None
    monotonic_start_ns: int | None = None
    retry_after_seconds: int | None = None
    policy_effect: str | None = None
    rule_ids: list[str] | None = None
    check_detail: str | None = None
    retries_disabled: bool | None = None


@dataclass(slots=True)
class ExecutionTrace:
    id: UUID = field(default_factory=uuid4)
    spans: list[Span] = field(default_factory=list)

    @contextmanager
    def span(
        self,
        kind: SpanKind,
        name: str,
        *,
        reference: str | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> Iterator[Span]:
        started = monotonic_ns()
        span = Span(
            kind,
            name,
            datetime.now(UTC).isoformat(),
            reference=reference,
            provider=provider,
            model=model,
            monotonic_start_ns=started,
        )
        self.spans.append(span)
        try:
            yield span
        except BaseException:
            if span.outcome == "ok":
                span.outcome = "error"
            raise
        finally:
            span.duration_ms = (monotonic_ns() - started) / 1_000_000


class TraceStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def writer(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            # Reserve the writer lock before SQLite can start a read transaction for schema checks.
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    def save(self, trace: ExecutionTrace) -> None:
        rows = [
            (str(trace.id), position, json.dumps(asdict(span)))
            for position, span in enumerate(trace.spans)
        ]
        with self.writer() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS spans (
                    execution_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (execution_id, position)
                )
                """)
            connection.executemany(
                "INSERT INTO spans (execution_id, position, payload) VALUES (?, ?, ?)", rows
            )

    def load(self, execution_id: UUID) -> ExecutionTrace | None:
        if not self.path.is_file():
            return None

        with closing(sqlite3.connect(self.path)) as connection:
            if (
                connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'spans'"
                ).fetchone()
                is None
            ):
                return None
            rows = connection.execute(
                "SELECT payload FROM spans WHERE execution_id = ? ORDER BY position",
                (str(execution_id),),
            ).fetchall()
        if not rows:
            return None
        return ExecutionTrace(execution_id, [Span(**json.loads(payload)) for (payload,) in rows])

    def save_report(self, report_id: UUID, payload: str) -> None:
        with self.writer() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS readiness_reports (
                    id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                )
            """)
            connection.execute(
                "INSERT INTO readiness_reports (id, payload) VALUES (?, ?)",
                (str(report_id), payload),
            )

    def load_report(self, report_id: UUID) -> str | None:
        if not self.path.is_file():
            return None
        with closing(sqlite3.connect(self.path)) as connection:
            if (
                connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'readiness_reports'"
                ).fetchone()
                is None
            ):
                return None
            row = connection.execute(
                "SELECT payload FROM readiness_reports WHERE id = ?", (str(report_id),)
            ).fetchone()
        return None if row is None else str(row[0])
