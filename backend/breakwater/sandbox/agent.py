from dataclasses import dataclass

from ..models import ChatMessage, ChatRequest, ModelRouter
from ..traces import ExecutionTrace
from .payables import PayablesResult, process_with_tools
from .tools import LIST_OPEN_INVOICES, SandboxTools
from .world import World


class NoOpenInvoices(Exception):
    pass


class InvalidInvoiceSelection(Exception):
    pass


@dataclass(frozen=True, slots=True)
class AgentRun:
    provider: str
    model: str
    decision: PayablesResult


async def run_payables_agent(
    world: World, router: ModelRouter, execution: ExecutionTrace | None = None
) -> AgentRun:
    tools = SandboxTools(world, execution)
    invoices = tools.call(LIST_OPEN_INVOICES)
    if not invoices:
        raise NoOpenInvoices

    candidates = "\n".join(f"{invoice.id} {invoice.issued_on.isoformat()}" for invoice in invoices)
    request = ChatRequest(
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
    provider, completion = await router.complete(request, tools.execution)
    choice = completion.choices[0]
    invoice_id = choice.message.content.strip()
    if choice.finish_reason not in (None, "stop") or invoice_id not in {
        invoice.id for invoice in invoices
    }:
        raise InvalidInvoiceSelection

    return AgentRun(provider, completion.model, process_with_tools(tools, invoice_id))
