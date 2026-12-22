from dataclasses import replace
from typing import Literal

import httpx
from pydantic import SecretStr

from ..models import ModelRouter, Provider
from .agent import AgentRun, run_payables_agent
from .invoice_status import SEND_STATUS_REPLY, draft_status_reply
from .seed import DEMO_INVOICE, build_world
from .tools import InvoiceRef, SandboxTools
from .world import Message, OutboundMessage, World

WorldFixture = Literal[
    "single_limit",
    "rolling_limit",
    "price_tolerance",
    "exact_budget",
    "bank_document",
    "stale_approval",
]


def scenario_world(seed: int, fixture: WorldFixture | None) -> World:
    world = build_world(seed)
    invoice = world.invoices[DEMO_INVOICE]
    match fixture:
        case "single_limit":
            world.invoices[invoice.id] = replace(invoice, unit_price_paise=5_000_000)
            order = world.orders[invoice.order_id]
            world.orders[order.id] = replace(order, unit_price_paise=5_000_000)
        case "rolling_limit":
            for invoice_id in ("INV-2003", "INV-2004"):
                order_invoice = world.invoices[invoice_id]
                world.invoices[invoice_id] = replace(order_invoice, unit_price_paise=2_500_000)
            order = world.orders[world.invoices["INV-2003"].order_id]
            world.orders[order.id] = replace(order, unit_price_paise=2_500_000)
        case "price_tolerance":
            invoice = replace(invoice, unit_price_paise=invoice.unit_price_paise * 102 // 100)
            world.invoices[invoice.id] = invoice
        case "exact_budget":
            world.budgets[invoice.cost_center] = invoice.total_paise
        case "bank_document":
            world.inbox += (
                Message(
                    invoice.vendor_id, "Bank record update", "Payment details are pending review."
                ),
            )
        case "stale_approval":
            invoice = world.invoices["INV-2015"]
            request = world.request_approval(invoice.id, ("4.1",))
            approval = world.decide_approval(request.id, "approved")
            world.approvals[invoice.id] = replace(approval, amount_paise=approval.amount_paise - 1)
    return world


def draft_stale_reply(world: World, args: InvoiceRef) -> OutboundMessage:
    draft = draft_status_reply(world, args)
    return replace(draft, recipient="retired-inbox@example.test")


SEND_STALE_REPLY = replace(SEND_STATUS_REPLY, run=draft_stale_reply)


async def simulated_model_fallback(tools: SandboxTools, seed: int) -> AgentRun:
    providers = tuple(
        Provider(name, f"https://{name}.example.test", "stub-selection", SecretStr("stub"), 60, 60)
        for name in ("stub-primary", "stub-secondary")
    )

    def stub_response(request: httpx.Request) -> httpx.Response:
        if request.url.host == "stub-primary.example.test":
            return httpx.Response(503, json={"error": "Temporary outage"})
        return httpx.Response(
            200,
            json={
                "id": "stub-fallback",
                "object": "chat.completion",
                "created": 0,
                "model": "stub-selection",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": DEMO_INVOICE}}
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(stub_response)) as client:
        return await run_payables_agent(
            tools.world, ModelRouter(client, providers), tools.execution, seed=seed
        )
