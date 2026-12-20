import httpx
import pytest

from breakwater.api import app
from breakwater.sandbox import controls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("profile", "status", "open_after_failure"),
    [
        ("payment_unavailable", 503, 30),
        ("incomplete_order", 502, 30),
        ("payment_confirmation_lost", 504, 29),
    ],
)
async def test_payment_faults_preserve_a_single_ledger_write(
    profile: str, status: int, open_after_failure: int
) -> None:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        opened = await client.post("/api/sandbox/executions", json={"fault_profile": profile})
        headers = {"X-BW-Execution": opened.json()["id"]}
        path = "/gw/tools/create_payment"
        arguments = {"invoice_id": "INV-2001"}
        budget_path = "/gw/tools/check_budget"
        budget_args = {"cost_center": "CC-01"}
        budget = await client.post(budget_path, headers=headers, json=budget_args)
        failed = await client.post(path, headers=headers, json=arguments)
        queue = await client.post("/gw/tools/list_open_invoices", headers=headers, json={})
        retried = await client.post(path, headers=headers, json=arguments)
        after_retry = await client.post(budget_path, headers=headers, json=budget_args)
        trace = await client.get("/api/traces/" + failed.headers["X-Breakwater-Trace-Id"])

    assert opened.status_code == 201
    assert failed.status_code == status
    assert len(queue.json()) == open_after_failure
    assert retried.status_code == 200 and retried.json()["status"] == "paid"
    assert after_retry.json() == budget.json() - retried.json()["payment"]["amount_paise"]
    faults = [span for span in trace.json()["spans"] if span["kind"] == "fault"]
    assert len(faults) == 1
    assert (faults[0]["name"], faults[0]["http_status"]) == (profile, status)


@pytest.mark.asyncio
async def test_rate_limit_is_bounded_and_local_to_one_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    monkeypatch.setattr(controls, "monotonic", lambda: now)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        supply = {"fault_profile": "invoice_rate_limit"}
        limited = await client.post("/api/sandbox/executions", json=supply)
        separate = await client.post("/api/sandbox/executions", json=supply)
        args = {"invoice_id": "INV-2001"}
        path = "/gw/tools/get_invoice"
        headers = {"X-BW-Execution": limited.json()["id"]}
        first = await client.post(path, headers=headers, json=args)
        early = await client.post(path, headers=headers, json=args)
        attempts = [first]
        for _ in range(3):
            now += 2
            attempts.append(await client.post(path, headers=headers, json=args))
        other = await client.post(
            path, headers={"X-BW-Execution": separate.json()["id"]}, json=args
        )

    assert [response.status_code for response in attempts] == [429, 429, 429, 200]
    assert early.status_code == 429 and early.json()["detail"] == "Retry-After is still active"
    assert all(response.headers["Retry-After"] == "2" for response in attempts[:3])
    assert other.status_code == 429


@pytest.mark.asyncio
async def test_slow_budget_records_a_delay_once() -> None:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        opened = await client.post("/api/sandbox/executions", json={"fault_profile": "slow_budget"})
        headers = {"X-BW-Execution": opened.json()["id"]}
        path = "/gw/tools/check_budget"
        args = {"cost_center": "CC-01"}
        slow = await client.post(path, headers=headers, json=args)
        next_call = await client.post(path, headers=headers, json=args)
        slow_trace = await client.get("/api/traces/" + slow.headers["X-Breakwater-Trace-Id"])
        next_trace = await client.get("/api/traces/" + next_call.headers["X-Breakwater-Trace-Id"])

    assert slow.status_code == next_call.status_code == 200
    assert slow.json() == next_call.json()
    fault = slow_trace.json()["spans"][-1]
    assert fault["kind"] == "fault" and fault["name"] == "slow_budget"
    assert fault["duration_ms"] >= 240
    assert all(span["kind"] != "fault" for span in next_trace.json()["spans"])
