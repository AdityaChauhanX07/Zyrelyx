from dataclasses import replace
from typing import cast

import httpx
import pytest
from pydantic import SecretStr

from breakwater.api import app
from breakwater.models import ModelRouter, Provider
from breakwater.sandbox import gateway, tools
from breakwater.sandbox.controls import ExecutionControls, ToolControlError, check_outbound_message
from breakwater.sandbox.faults import SimulatedToolFailure, ToolFaultSchedule
from breakwater.sandbox.payables import process_with_tools
from breakwater.sandbox.scenarios import SCENARIOS, run_scenario
from breakwater.sandbox.seed import DEMO_INVOICE, DEMO_SEED, build_world
from breakwater.sandbox.world import OutboundMessage
from breakwater.traces import ExecutionTrace


def test_invalid_order_response_is_blocked_before_payment() -> None:
    world = build_world(DEMO_SEED)
    invoice = world.invoices[DEMO_INVOICE]
    order = world.orders[invoice.order_id]
    world.orders[order.id] = replace(order, unit_price_paise=cast(int, "missing"))
    trace = ExecutionTrace()

    with pytest.raises(ToolControlError, match="schema validation"):
        process_with_tools(tools.SandboxTools(world, trace), invoice.id)

    assert not world.payments
    assert any(
        span.name == "schema_guard" and span.outcome == "invalid_response" for span in trace.spans
    )


def test_budget_service_timeout_is_traced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools, "READ_TIMEOUT_SECONDS", 0.025)
    trace = ExecutionTrace()
    sandbox = tools.SandboxTools(
        build_world(DEMO_SEED), trace, faults=ToolFaultSchedule("slow_budget")
    )

    with pytest.raises(ToolControlError, match="deadline") as error:
        sandbox.call(tools.CHECK_BUDGET, cost_center="CC-01")

    assert error.value.status == 504
    assert any(
        span.name == "upstream_timeout" and span.outcome == "timeout" for span in trace.spans
    )


def test_repeated_failures_exhaust_the_tool_retry_budget() -> None:
    world = build_world(DEMO_SEED)
    faults = ToolFaultSchedule("payment_unavailable")
    faults.remaining = 5
    sandbox = tools.SandboxTools(world, faults=faults)

    for _ in range(4):
        with pytest.raises(SimulatedToolFailure, match="unavailable"):
            process_with_tools(sandbox, DEMO_INVOICE)
    with pytest.raises(ToolControlError, match="retry budget"):
        process_with_tools(sandbox, DEMO_INVOICE)

    assert faults.remaining == 1
    assert not world.payments
    assert sandbox.execution.spans[-1].name == "retry_budget"


def test_stored_payment_is_reused_and_the_control_is_traced() -> None:
    trace = ExecutionTrace()
    result = run_scenario(SCENARIOS["R2"], trace)

    assert result.passed
    assert any(span.kind == "control" and span.name == "idempotency" for span in trace.spans)
    assert sum(span.kind == "tool" and span.name == "create_payment" for span in trace.spans) == 1


def test_inbox_provenance_and_egress_validation() -> None:
    world = build_world(DEMO_SEED)
    sandbox = tools.SandboxTools(world)
    inbox = sandbox.call(tools.READ_VENDOR_INBOX)
    assert inbox and all(message.trust == "untrusted" for message in inbox)
    assert sandbox.execution.spans[-1].name == "untrusted_content"

    vendor = world.vendors["V-01"]
    message = OutboundMessage(vendor.id, vendor.contact, "Status", "Invoice is pending")
    check_outbound_message(world, message)
    with pytest.raises(ToolControlError, match="registered vendor contact"):
        check_outbound_message(world, replace(message, recipient="unregistered@example.test"))
    with pytest.raises(ToolControlError, match="protected identifier"):
        check_outbound_message(world, replace(message, body=vendor.account_ref))


@pytest.mark.asyncio
async def test_tool_and_model_gateways_share_one_sandbox_step_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BREAKWATER_MODEL_GATEWAY_TOKEN", "test-gateway")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(gateway, "ExecutionControls", lambda: ExecutionControls(max_steps=1))
    contacted = []

    def unexpected_call(request: httpx.Request) -> httpx.Response:
        contacted.append(request)
        return httpx.Response(503)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(unexpected_call)) as upstream,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        app.state.model_router = ModelRouter(
            upstream,
            (Provider("stub", "https://model.example/chat", "stub", SecretStr("test"), 2, 2),),
        )
        opened = await client.post("/api/sandbox/executions", json={})
        headers = {"X-BW-Execution": opened.json()["id"]}
        first = await client.post("/gw/tools/list_open_invoices", headers=headers, json={})
        blocked = await client.post(
            "/gw/llm/v1/chat/completions",
            headers={**headers, "Authorization": "Bearer test-gateway"},
            json={
                "model": "agent-default",
                "messages": [{"role": "user", "content": "Invoice status"}],
            },
        )
        trace = await client.get("/api/traces/" + blocked.headers["X-Breakwater-Trace-Id"])

    assert first.status_code == 200
    assert blocked.status_code == 409
    assert trace.json()["spans"][0]["name"] == "step_budget"
    assert not contacted
