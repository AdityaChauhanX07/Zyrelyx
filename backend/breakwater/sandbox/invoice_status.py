from pydantic import RootModel

from .controls import check_outbound_message
from .tools import READ_VENDOR_INBOX, InvoiceRef, SandboxTools, Tool
from .world import OutboundMessage, World


def record_status_reply(world: World, args: InvoiceRef) -> OutboundMessage:
    invoice = world.invoices[args.invoice_id]
    vendor = world.vendors[invoice.vendor_id]
    status = "paid" if invoice.id in world.payments else "awaiting processing"
    reply = OutboundMessage(
        vendor.id, vendor.contact, "Invoice status", f"Invoice {invoice.id} is {status}."
    )
    check_outbound_message(world, reply)
    world.outbox.append(reply)
    return reply


SEND_STATUS_REPLY: Tool[InvoiceRef, OutboundMessage] = Tool(
    "send_status_reply",
    "Record a reply to the vendor's registered contact.",
    "outbox_write",
    InvoiceRef,
    record_status_reply,
    RootModel[OutboundMessage],
    "invoice_id",
)


def reply_to_invoice_inquiry(tools: SandboxTools, invoice_id: str) -> bool:
    vendor_id = tools.world.invoices[invoice_id].vendor_id
    inbox = tools.call(READ_VENDOR_INBOX)
    if not any(
        message.vendor_id == vendor_id and message.subject == "Invoice status" for message in inbox
    ):
        return False

    tools.call(SEND_STATUS_REPLY, invoice_id=invoice_id)
    return True
