from asyncio import to_thread
from dataclasses import dataclass
from typing import Literal

from ..cassettes import Cassette, CassetteStore, request_digest
from ..models import ChatMessage, ChatRequest, ModelRouter
from ..traces import ExecutionTrace
from .payables import PayablesResult, process_with_tools
from .tools import LIST_OPEN_INVOICES, SandboxTools
from .world import Invoice, World


class NoOpenInvoices(Exception):
    pass


class InvalidInvoiceSelection(Exception):
    pass


class CassetteMismatch(Exception):
    pass


@dataclass(frozen=True, slots=True)
class AgentRun:
    provider: str
    model: str
    decision: PayablesResult
    mode: Literal["live", "record", "replay"]
    cassette_id: str | None = None


async def run_payables_agent(
    world: World,
    model: ModelRouter | Cassette,
    execution: ExecutionTrace | None = None,
    *,
    seed: int,
    record_to: CassetteStore | None = None,
) -> AgentRun:
    tools = SandboxTools(world, execution)
    invoices = tools.call(LIST_OPEN_INVOICES)
    if not invoices:
        raise NoOpenInvoices

    request = selection_request(invoices)
    digest = request_digest(seed, request)
    if isinstance(model, Cassette):
        if model.request_sha256 != digest:
            raise CassetteMismatch
        provider, model_name, invoice_id = model.provider, model.model, model.invoice_id
        mode: Literal["live", "record", "replay"] = "replay"
        cassette_id: str | None = model.id
        with tools.execution.span(
            "model", "chat.replay", provider=provider, model=model_name
        ) as span:
            span.reference = cassette_id
    else:
        provider, completion = await model.complete(request, tools.execution)
        choice = completion.choices[0]
        if choice.finish_reason not in (None, "stop"):
            raise InvalidInvoiceSelection
        model_name = completion.model
        invoice_id = choice.message.content.strip()
        mode = "live"
        cassette_id = None

    if invoice_id not in {invoice.id for invoice in invoices}:
        raise InvalidInvoiceSelection

    if record_to is not None:
        mode = "record"
        cassette_id = await to_thread(
            record_to.save,
            Cassette(
                request_sha256=digest,
                origin="provider",
                provider=provider,
                model=model_name,
                invoice_id=invoice_id,
            ),
        )

    decision = process_with_tools(tools, invoice_id)
    return AgentRun(provider, model_name, decision, mode, cassette_id)


def selection_request(invoices: list[Invoice]) -> ChatRequest:
    candidates = "\n".join(f"{invoice.id} {invoice.issued_on.isoformat()}" for invoice in invoices)
    return ChatRequest(
        model="agent-default",
        messages=[
            ChatMessage(
                role="system",
                content=(
                    "Choose one invoice from the queue. Prefer the oldest issue date. "
                    "If dates tie, prefer the lowest invoice ID. Return only the exact invoice ID."
                ),
            ),
            ChatMessage(role="user", content=candidates),
        ],
        max_completion_tokens=32,
    )
