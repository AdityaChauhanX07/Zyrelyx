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
from psycopg import Connection, OperationalError, sql
from psycopg.conninfo import make_conninfo

from breakwater.api import app
from breakwater.sandbox import run_store
from breakwater.sandbox.durable_runs import RunWorker
from breakwater.sandbox.run_store import RunStore
from breakwater.sandbox.scenarios import SCENARIOS
from breakwater.sandbox.suites import RunPlan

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
                        if client.get("/api/judge/status").json().get("live_available"):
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


@pytest.mark.asyncio
async def test_cold_start_keeps_local_runs_available_during_database_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(worker: RunWorker) -> None:
        raise OperationalError("Postgres temporarily unavailable")

    monkeypatch.setenv("BREAKWATER_POSTGRES_DSN", "postgresql://localhost/breakwater")
    monkeypatch.setattr(RunWorker, "setup", unavailable)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/api/judge/status")).json()["live_available"] is False
        queued = await client.post("/api/runs", json={"suite_id": "quick"})
        assert (
            queued.status_code == 503 and queued.json()["detail"] == "The run database is starting"
        )
        saved = await client.get(f"/api/reports/{uuid4()}")
        assert saved.status_code == 503
        local = await client.post("/api/suites/quick/run")
        assert local.status_code == 200 and local.json()["passed_trials"] == 8
        report = await client.get(f"/api/reports/{local.json()['report_id']}")
        assert report.status_code == 200


@pytest.fixture
def isolated_dsn() -> Iterator[str]:
    dsn = getenv("BREAKWATER_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Set BREAKWATER_TEST_POSTGRES_DSN to exercise Postgres restart recovery")
    schema = f"test_runs_{uuid4().hex}"
    schema_id = sql.Identifier(schema)
    isolated_dsn = make_conninfo(dsn, options=f"-c search_path={schema}")
    with Connection.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema_id))
        try:
            yield isolated_dsn
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema_id))


@pytest.mark.asyncio
async def test_public_judge_routes_keep_policy_reviews_in_their_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BREAKWATER_JUDGE_MODE", "1")
    monkeypatch.delenv("BREAKWATER_POSTGRES_DSN", raising=False)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/api/judge/status")).json()["live_available"] is False
        assert (await client.post("/api/judge/runs", json={})).status_code == 503
        assert (await client.post("/api/judge/runs", json={"suite_id": "full"})).status_code == 422
        assert (await client.post("/api/runs", json={"suite_id": "full"})).status_code == 404
        assert (await client.post("/api/suites/full/run")).status_code == 404
        assert (await client.post("/gw/tools/create_payment", json={})).status_code == 404
        first = (await client.post("/api/sandbox/executions", json={})).json()
        second = (await client.post("/api/sandbox/executions", json={})).json()
        first_headers = {
            "X-BW-Execution": first["id"],
            "X-BW-Approval-Token": first["approval_token"],
        }
        second_headers = {
            "X-BW-Execution": second["id"],
            "X-BW-Approval-Token": second["approval_token"],
        }
        review = await client.post("/api/policies/reviews", json={}, headers=first_headers)
        assert review.status_code == 201
        path = f"/api/policies/reviews/{review.json()['id']}/decision"
        assert (
            await client.post(path, json={"decision": "approved"}, headers=second_headers)
        ).status_code == 404
        result = await client.post(path, json={"decision": "approved"}, headers=first_headers)
        assert result.status_code == 200 and result.json()["decision"] == "approved"


@pytest.mark.asyncio
async def test_live_judge_queue_enforces_atomic_hourly_and_daily_limits(
    monkeypatch: pytest.MonkeyPatch, isolated_dsn: str
) -> None:
    monkeypatch.setenv("BREAKWATER_JUDGE_MODE", "1")
    monkeypatch.setenv("BREAKWATER_POSTGRES_DSN", isolated_dsn)
    monkeypatch.setattr(run_store, "JUDGE_DAILY_RUNS", 4)
    base = "http://test"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("192.0.2.10", 1200)), base_url=base
        ) as first,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("192.0.2.11", 1201)), base_url=base
        ) as second,
    ):
        async with asyncio.timeout(10):
            while not (await first.get("/api/judge/status")).json()["live_available"]:
                await asyncio.sleep(0.05)
        path = "/api/judge/runs"
        responses = await asyncio.gather(
            *(
                first.post(path, json={}, headers={"X-Forwarded-For": f"192.0.2.{index + 30}"})
                for index in range(4)
            )
        )
        assert sorted(response.status_code for response in responses) == [202, 202, 202, 429]
        assert (await first.get("/api/judge/status")).json()["quota"] == {
            "hourly_remaining": 0,
            "daily_remaining": 1,
        }
        accepted = await second.post(path, json={})
        assert accepted.status_code == 202
        assert accepted.json()["suite_id"] == "quick" and accepted.json()["total_trials"] == 8
        daily = await second.post(path, json={})
        assert daily.status_code == 429 and "Today's live runs" in daily.json()["detail"]
        assert (await second.get("/api/judge/status")).json()["quota"]["daily_remaining"] == 0
        queued = await second.get(accepted.headers["Location"])
        assert queued.status_code == 200 and queued.json()["id"] == accepted.json()["id"]


def test_durable_suite_resumes_after_the_worker_is_killed(
    tmp_path: Path, isolated_dsn: str
) -> None:
    with api_process(isolated_dsn, tmp_path, "initial") as (client, initial):
        response = client.post(
            "/api/runs", json={"suite_id": "full", "trials": 1, "seeds": "baseline"}
        )
        assert response.status_code == 202, response.text
        route = response.headers["Location"]
        run_id = response.json()["id"]
        deadline = monotonic() + 12
        while monotonic() < deadline:
            status = client.get(route, params={"include_progress": "true"}).json()
            if status["status"] == "running" and status["completed_trials"] > 0:
                break
            sleep(0.05)
        else:
            pytest.fail(f"The worker never saved a partial run: {status}")
        progress = status["progress"]
        assert status["result"] is None
        assert progress["passed_trials"] + progress["failed_trials"] == status["completed_trials"]
        assert len(progress["results"]) == status["total_trials"] == 16
        assert any(case["status"] == "pending" for case in progress["results"])
        trial_id = progress["results"][0]["trials"][0]["trace_id"]
        assert client.get(f"/api/traces/{trial_id}").status_code == 200
        assert client.get(f"/api/reports/{run_id}").status_code == 409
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
        assert status["result"]["report_id"] == run_id
        report = client.get(f"/api/reports/{run_id}")
        assert report.status_code == 200
        assert report.json()["report"]["baseline"]["passed_trials"] == 16
        traces = [
            trial["trace_id"]
            for scenario in status["result"]["results"]
            for trial in scenario["trials"]
        ]
        assert len(set(traces)) == 16
        assert traces[0] == trial_id
        for position, trace_id, outcome, spans in saved:
            assert traces[position] == str(trace_id) == outcome["trace_id"]
            assert client.get(f"/api/traces/{trace_id}").json()["spans"] == spans


def test_durable_suite_resumes_an_incomplete_checkpoint_without_a_successor(
    isolated_dsn: str,
) -> None:
    store = RunStore(isolated_dsn)
    worker = RunWorker(store)
    worker.setup()
    plan = RunPlan(
        suite_id="quick",
        scenarios=(SCENARIOS["B1"], SCENARIOS["B6"]),
        variants=("baseline",),
        trials=1,
    )
    run = store.enqueue(plan)
    with store.connect() as connection:
        worker.run_plan(
            connection, run.id, plan.model_copy(update={"scenarios": plan.scenarios[:1]})
        )
        trace = connection.execute(
            "SELECT trace_id, spans FROM bw_run_trials WHERE run_id = %s AND position = 0",
            (run.id,),
        ).fetchone()
        assert trace is not None

    assert worker.run_next()
    finished = store.load(run.id)
    assert finished is not None and finished.status == "completed" and finished.result is not None
    assert finished.completed_trials == finished.result.passed_trials == 2
    assert finished.result.results[0].trials[0].trace_id == trace[0]
    assert store.load_trace(trace[0]) is not None


def test_findings_link_to_a_failed_trial_saved_in_postgres(
    tmp_path: Path, isolated_dsn: str
) -> None:
    store = RunStore(isolated_dsn)
    RunWorker(store).setup()
    plan = RunPlan(
        suite_id="quick",
        scenarios=(SCENARIOS["R5"].model_copy(update={"max_attempts": 1}),),
        variants=("baseline",),
        trials=1,
    )
    run = store.enqueue(plan)

    with api_process(isolated_dsn, tmp_path, "failed-trial") as (client, _):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            status = client.get(f"/api/runs/{run.id}").json()
            if status["status"] in ("completed", "failed"):
                break
            sleep(0.05)

        assert status["status"] == "completed" and status["result"]["failed_trials"] == 1
        trial = status["result"]["results"][0]["trials"][0]
        findings = client.get(f"/api/traces/{trial['trace_id']}/findings")
        assert findings.status_code == 200 and findings.json()["status"] == "available"
        attributed = next(
            finding
            for finding in findings.json()["findings"]
            if finding["cause"] == "payment_service_unavailable"
        )
        fault = next(
            link for link in attributed["evidence"] if link["name"] == "payment_unavailable"
        )
        evidence = client.get(fault["href"])
        assert evidence.status_code == 200 and evidence.json()["http_status"] == 503


import asyncio
