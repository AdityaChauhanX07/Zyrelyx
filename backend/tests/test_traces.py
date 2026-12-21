from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

from breakwater.traces import ExecutionTrace, TraceStore


def test_concurrent_writers_save_traces_and_reports_in_a_fresh_database(tmp_path: Path) -> None:
    path = tmp_path / "concurrent.sqlite3"
    participants = 8
    starting = Barrier(participants)

    def write_batch(worker: int) -> None:
        store = TraceStore(path)
        starting.wait(timeout=5)
        for index in range(16):
            trace = ExecutionTrace()
            with trace.span("scenario", f"trial {worker}/{index}"):
                pass
            store.save(trace)
            report_id = uuid4()
            store.save_report(report_id, str(trace.id))
            assert store.load_report(report_id) == str(trace.id)
            assert store.load(trace.id) == trace

    with ThreadPoolExecutor(max_workers=participants) as workers:
        list(workers.map(write_batch, range(participants)))
