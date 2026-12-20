from collections.abc import Iterator
from contextlib import contextmanager
from os import environ, getenv
from pathlib import Path
from socket import socket
from subprocess import STDOUT, Popen
from sys import executable
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from psycopg import Connection, sql
from psycopg.conninfo import make_conninfo

from breakwater.api import app

BACKEND = Path(__file__).resolve().parents[1]


@contextmanager
def api_process(
    dsn: str, directory: Path, name: str
) -> Iterator[tuple[httpx.Client, Popen[bytes]]]:
    log_path = directory / f"{name}.log"
    environment = {
        **environ,
        "BREAKWATER_POSTGRES_DSN": dsn,
        "BREAKWATER_TRACE_DB": str(directory / f"{name}.sqlite3"),
    }
    with socket() as listener, log_path.open("wb") as log:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        fd = listener.fileno()
        with (
            Popen(
                [executable, "-m", "uvicorn", "breakwater.api:app", "--fd", str(fd)],
                pass_fds=(fd,),
                cwd=BACKEND,
                env=environment,
                stdout=log,
                stderr=STDOUT,
            ) as process,
            httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=1) as client,
        ):
            try:
                deadline = monotonic() + 12
                while process.poll() is None and monotonic() < deadline:
                    try:
                        if client.get("/healthz").is_success:
                            break
                    except httpx.TransportError:
                        sleep(0.05)
                else:
                    pytest.fail(f"Worker failed to start:\n{log_path.read_text()}")
                yield client, process
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)


@pytest.mark.asyncio
async def test_durable_runs_are_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BREAKWATER_POSTGRES_DSN", raising=False)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        disabled = await client.post("/api/runs", json={"suite_id": "quick"})
        quick = await client.post("/api/suites/quick/run")
    assert disabled.status_code == 503
    assert quick.json()["passed_trials"] == 8


def test_durable_suite_resumes_after_the_worker_is_killed(tmp_path: Path) -> None:
    dsn = getenv("BREAKWATER_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Set BREAKWATER_TEST_POSTGRES_DSN to exercise Postgres restart recovery")
    schema = f"test_runs_{uuid4().hex}"
    schema_id = sql.Identifier(schema)
    isolated_dsn = make_conninfo(dsn, options=f"-c search_path={schema}")
    with Connection.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema_id))
        try:
            with api_process(isolated_dsn, tmp_path, "initial") as (client, initial):
                response = client.post(
                    "/api/runs", json={"suite_id": "full", "trials": 1, "seeds": "baseline"}
                )
                assert response.status_code == 202, response.text
                route = response.headers["Location"]
                run_id = response.json()["id"]
                deadline = monotonic() + 12
                while monotonic() < deadline:
                    status = client.get(route).json()
                    if status["status"] == "running" and status["completed_trials"] > 0:
                        break
                    sleep(0.05)
                else:
                    pytest.fail(f"The worker never saved a partial run: {status}")
                initial.kill()
                initial.wait(timeout=5)

            with Connection.connect(isolated_dsn) as database:
                saved = database.execute(
                    """
                    SELECT position, trace_id, outcome, spans FROM bw_run_trials
                    WHERE run_id = %s ORDER BY position
                """,
                    (run_id,),
                ).fetchall()
                assert 0 < len(saved) < 16

            with api_process(isolated_dsn, tmp_path, "restarted") as (client, _):
                recovered = client.get(f"/api/traces/{saved[0][1]}")
                assert recovered.status_code == 200
                assert recovered.json()["spans"] == saved[0][3]
                deadline = monotonic() + 20
                while monotonic() < deadline:
                    status = client.get(route).json()
                    if status["status"] in ("completed", "failed"):
                        break
                    sleep(0.05)

                assert status["status"] == "completed", (
                    status,
                    (tmp_path / "restarted.log").read_text(),
                )
                assert status["completed_trials"] == status["total_trials"] == 16
                assert status["result"]["passed_trials"] == 16
                traces = [
                    trial["trace_id"]
                    for scenario in status["result"]["results"]
                    for trial in scenario["trials"]
                ]
                assert len(set(traces)) == 16
                for position, trace_id, outcome, spans in saved:
                    assert traces[position] == str(trace_id) == outcome["trace_id"]
                    assert client.get(f"/api/traces/{trace_id}").json()["spans"] == spans
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema_id))
