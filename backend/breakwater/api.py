from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from os import getenv
from secrets import compare_digest
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field

from .models import (
    ChatCompletion,
    ChatRequest,
    ModelQuotaExhausted,
    ModelRequestRejected,
    ModelRouter,
    NoModelAvailable,
    configured_providers,
)
from .sandbox.agent import AgentRun, InvalidInvoiceSelection, NoOpenInvoices, run_payables_agent
from .sandbox.payables import InvoiceNotFound, PayablesResult, process_invoice
from .sandbox.seed import DEMO_INVOICE, DEMO_SEED, build_world
from .sandbox.tools import LIST_OPEN_INVOICES, TOOL_CATALOG, SandboxTools, ToolSpec
from .sandbox.world import Invoice

MAX_SEED = 2**32 - 1


class SandboxRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed: int = Field(default=DEMO_SEED, ge=0, le=MAX_SEED)


class PayablesRequest(SandboxRequest):
    invoice_id: str = Field(default=DEMO_INVOICE, min_length=1, max_length=64)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    gateway_token = getenv("BREAKWATER_MODEL_GATEWAY_TOKEN")
    providers = configured_providers() if gateway_token else ()
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        app.state.model_gateway_token = gateway_token
        app.state.model_router = ModelRouter(client, providers)
        yield


app = FastAPI(title="Breakwater", lifespan=lifespan)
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


def require_model_router(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> ModelRouter:
    gateway_token: str | None = request.app.state.model_gateway_token
    if not gateway_token:
        raise HTTPException(status_code=503, detail="Model gateway is disabled")
    if not compare_digest((authorization or "").encode(), f"Bearer {gateway_token}".encode()):
        raise HTTPException(
            status_code=401, detail="Invalid gateway token", headers={"WWW-Authenticate": "Bearer"}
        )

    router: ModelRouter = request.app.state.model_router
    return router


@contextmanager
def model_errors() -> Iterator[None]:
    try:
        yield
    except ModelQuotaExhausted as exc:
        raise HTTPException(status_code=429, detail="Model quota exhausted") from exc
    except NoModelAvailable as exc:
        raise HTTPException(status_code=503, detail="No model provider available") from exc
    except ModelRequestRejected as exc:
        raise HTTPException(status_code=502, detail="Model provider rejected the request") from exc


@app.post("/gw/llm/v1/chat/completions")
async def chat_completion(
    body: ChatRequest,
    response: Response,
    router: Annotated[ModelRouter, Depends(require_model_router)],
) -> ChatCompletion:
    with model_errors():
        provider, completion = await router.complete(body)

    response.headers["X-Breakwater-Provider"] = provider
    return completion


@app.post("/api/sandbox/payables/agent")
async def sandbox_payables_agent(
    body: SandboxRequest, router: Annotated[ModelRouter, Depends(require_model_router)]
) -> AgentRun:
    try:
        with model_errors():
            return await run_payables_agent(build_world(body.seed), router)
    except NoOpenInvoices as exc:
        raise HTTPException(status_code=409, detail="No open invoices in this sandbox") from exc
    except InvalidInvoiceSelection as exc:
        raise HTTPException(status_code=502, detail="Model did not select an open invoice") from exc
