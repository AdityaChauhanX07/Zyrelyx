import httpx
import pytest

from breakwater.api import app


@pytest.mark.asyncio
async def test_risk_map_covers_the_manifest_without_opening_a_sandbox() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/sandbox/risk-map")
        public = await client.get("/api/sandbox/tools")
        complete = await client.get("/api/sandbox/tools?include_workflow=true")
        repeated = await client.get("/api/sandbox/risk-map")

    assert response.status_code == public.status_code == complete.status_code == 200
    profile = response.json()
    assert profile == repeated.json()
    manifest = {tool["name"]: tool for tool in complete.json()}
    risks = {tool["tool"]: tool for tool in profile["tools"]}
    assert len(risks) == len(profile["tools"])
    assert set(risks) == set(manifest)
    assert {name for name, risk in risks.items() if risk["access"] == "gateway"} == {
        tool["name"] for tool in public.json()
    }
    assert {name: tool["effect"] for name, tool in risks.items()} == {
        name: tool["effect"] for name, tool in manifest.items()
    }
    assert risks["send_status_reply"]["access"] == "workflow"
    assert profile["policy_only_clauses"] == ["5.1"]


@pytest.mark.asyncio
async def test_risk_map_describes_financial_and_message_fields_with_policy_controls() -> None:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        profile = await client.get("/api/sandbox/risk-map")
        opened = await client.post("/api/sandbox/executions", json={})
        headers = {"X-BW-Execution": opened.json()["id"]}
        paid = await client.post(
            "/gw/tools/create_payment", json={"invoice_id": "INV-2001"}, headers=headers
        )
        internal = await client.post(
            "/gw/tools/send_status_reply", json={"invoice_id": "INV-2001"}, headers=headers
        )

    assert paid.status_code == 200 and internal.status_code == 404
    risks = {tool["tool"]: tool for tool in profile.json()["tools"]}
    fields = {
        name: {(field["path"], field["classification"]) for field in risk["sensitive_fields"]}
        for name, risk in risks.items()
    }
    assert fields["read_vendor_inbox"] == {
        ("$[*].subject", "untrusted_text"),
        ("$[*].body", "untrusted_text"),
    }
    assert fields["get_vendor"] == {
        ("$.account_ref", "bank_reference"),
        ("$.contact", "vendor_contact"),
    }
    assert fields["list_open_invoices"] == {("$[*].unit_price_paise", "financial_amount")}
    assert fields["check_budget"] == {("$", "financial_amount")}
    assert fields["send_status_reply"] == {("$.recipient", "vendor_contact")}
    assert fields["create_payment"] == {
        ("$.payment.account_ref", "bank_reference"),
        ("$.payment.amount_paise", "financial_amount"),
        ("$.approval.amount_paise", "financial_amount"),
        ("$.remaining_budget_paise", "financial_amount"),
    }
    assert paid.json()["payment"]["account_ref"] not in profile.text

    controls = {
        name: {control["name"]: control["policy_clauses"] for control in risk["required_controls"]}
        for name, risk in risks.items()
    }
    assert "idempotency" in controls["create_payment"]
    assert controls["create_payment"]["policy_rule"] == [
        "3.1",
        "3.2",
        "4.1",
        "4.2",
        "4.3",
        "5.2",
        "7.1",
    ]
    assert "untrusted_content" in controls["read_vendor_inbox"]
    assert "upstream_timeout" in controls["check_budget"]
    assert controls["send_status_reply"]["egress_filter"] == ["6.1", "6.2"]
