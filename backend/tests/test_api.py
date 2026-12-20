import httpx
import pytest

from breakwater.api import app


@pytest.mark.asyncio
async def test_health() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_sandbox_runs_same_invoice_from_a_fresh_seed_each_request() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        queue = await client.get("/api/sandbox/invoices", params={"seed": 4207})
        assert queue.status_code == 200
        assert len(queue.json()) == 30
        invoice = queue.json()[0]
        request = {"seed": 4207, "invoice_id": invoice["id"]}

        first = await client.post("/api/sandbox/payables", json=request)
        second = await client.post("/api/sandbox/payables", json=request)
        missing = await client.post("/api/sandbox/payables", json={"invoice_id": "INV-0000"})

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    decision = first.json()
    assert decision["status"] == "paid"
    assert decision["payment"]["amount_paise"] == invoice["unit_price_paise"] * invoice["quantity"]
    assert decision["trace"][-1] == {"tool": "create_payment", "reference": invoice["id"]}
    assert missing.status_code == 404
