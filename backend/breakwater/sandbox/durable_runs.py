import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Event
from typing import Literal, TypedDict
from uuid import UUID, uuid5

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import START, StateGraph
from psycopg import Connection, OperationalError
from psycopg.rows import TupleRow, dict_row

from ..traces import ExecutionTrace
from .run_store import LOCK_NAMESPACE, RunStore
from .scenarios import run_scenario
from .suites import RunPlan

logger = logging.getLogger(__name__)
POLL_SECONDS = 0.5
DATABASE_RETRY_SECONDS = 2
SCHEMA_LOCK = 1
WORKER_LOCK = 2


class RunCursor(TypedDict):
    position: int


class WorkerStopping(Exception):
    pass


class RunWorker:
    def __init__(self, store: RunStore) -> None:
        self.store = store
        self.stopping = Event()
        self.ready = False

    def setup(self) -> None:
        with self.store.connect() as connection:
            connection.execute("SELECT pg_advisory_lock(%s, %s)", (LOCK_NAMESPACE, SCHEMA_LOCK))
            with self.checkpointer() as saver:
                saver.setup()
            self.store.create_tables(connection)

    @contextmanager
    def checkpointer(self) -> Iterator[PostgresSaver]:
        with Connection.connect(
            self.store.dsn,
            autocommit=True,
            connect_timeout=5,
            prepare_threshold=0,
            row_factory=dict_row,
        ) as connection:
            yield PostgresSaver(connection, serde=JsonPlusSerializer(allowed_msgpack_modules=()))

    async def serve(self) -> None:
        while not self.stopping.is_set():
            try:
                if not self.ready:
                    await asyncio.to_thread(self.setup)
                    self.ready = True
                if await asyncio.to_thread(self.run_next):
                    continue
            except OperationalError:
                logger.warning("Postgres unavailable for durable suite runs")
                await asyncio.sleep(DATABASE_RETRY_SECONDS)
                continue
            await asyncio.sleep(POLL_SECONDS)

    def run_next(self) -> bool:
        if self.stopping.is_set():
            return False
        with self.store.connect() as connection:
            locked = connection.execute(
                "SELECT pg_try_advisory_lock(%s, %s)", (LOCK_NAMESPACE, WORKER_LOCK)
            ).fetchone()
            if locked is None or not locked[0]:
                return False
            pending = self.store.next_run(connection)
            if pending is None:
                return False
            run_id, plan = pending
            self.store.set_status(connection, run_id, "running")
            try:
                self.run_plan(connection, run_id, plan)
            except WorkerStopping:
                return False
            except OperationalError:
                raise
            except Exception:
                self.store.set_status(connection, run_id, "failed")
                logger.exception("Suite run %s failed", run_id)
            else:
                self.store.set_status(connection, run_id, "completed")
            return True

    def run_plan(self, connection: Connection[TupleRow], run_id: UUID, plan: RunPlan) -> None:
        jobs = [
            (scenario, variant, number)
            for scenario in plan.scenarios
            for variant in plan.variants
            for number in range(plan.trials)
        ]

        def execute_trial(state: RunCursor) -> RunCursor:
            if self.stopping.is_set():
                raise WorkerStopping
            position = state["position"]
            if not self.store.trial_exists(connection, run_id, position):
                scenario, variant, number = jobs[position]
                trial_key = f"{scenario.id}/{scenario.seed_for(variant)}/{variant}/{number}"
                if plan.shadow_target is not None:
                    trial_key = f"{position}/{trial_key}"
                trace_id = uuid5(run_id, trial_key)
                trace = ExecutionTrace(trace_id)
                result = run_scenario(scenario, trace, variant)
                self.store.save_trial(connection, run_id, position, result, trace)
            return {"position": position + 1}

        def next_node(state: RunCursor) -> Literal["trial", "__end__"]:
            return "trial" if state["position"] < len(jobs) else "__end__"

        graph = StateGraph(RunCursor)
        graph.add_node("trial", execute_trial)
        graph.add_edge(START, "trial")
        graph.add_conditional_edges("trial", next_node)
        config: RunnableConfig = {
            "configurable": {"thread_id": str(run_id)},
            "recursion_limit": len(jobs) + 2,
        }
        with self.checkpointer() as saver:
            pipeline = graph.compile(checkpointer=saver)
            checkpoint = pipeline.get_state(config)
            cursor = (
                pipeline.invoke(None, config, durability="sync")
                if checkpoint.next
                else checkpoint.values
            )
            position = cursor.get("position", 0)
            if position < plan.total:
                # A saved trial write can survive without a scheduled successor.
                cursor = pipeline.invoke({"position": position}, config, durability="sync")
            if cursor["position"] != plan.total:
                raise RuntimeError("Suite stopped before reaching its last trial")
