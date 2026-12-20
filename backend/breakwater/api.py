from os import getenv
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field

from .sandbox.payables import InvoiceNotFound, PayablesResult, process_invoice
from .sandbox.seed import DEMO_INVOICE, DEMO_SEED, build_world
from .sandbox.tools import LIST_OPEN_INVOICES, TOOL_CATALOG, SandboxTools, ToolSpec
from .sandbox.world import Invoice

MAX_SEED = 2**32 - 1


class PayablesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed: int = Field(default=DEMO_SEED, ge=0, le=MAX_SEED)
    invoice_id: str = Field(default=DEMO_INVOICE, min_length=1, max_length=64)


app = FastAPI(title="Breakwater")
if web_origin := getenv("BREAKWATER_WEB_ORIGIN"):
    app.add_middleware(CORSMiddleware, allow_origins=[web_origin])


@app.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/sandbox/invoices")
def sandbox_invoices(
    seed: Annotated[int, Query(ge=0, le=MAX_SEED)] = DEMO_SEED,
) -> list[Invoice]:
    return SandboxTools(build_world(seed)).call(LIST_OPEN_INVOICES)


@app.get("/api/sandbox/tools")
def sandbox_tools() -> list[ToolSpec]:
    return [tool.spec() for tool in TOOL_CATALOG]


@app.post("/api/sandbox/payables")
def sandbox_payables(request: PayablesRequest) -> PayablesResult:
    world = build_world(request.seed)
    try:
        return process_invoice(world, request.invoice_id)
    except InvoiceNotFound as exc:
        raise HTTPException(status_code=404, detail="Invoice not found in this sandbox") from exc
