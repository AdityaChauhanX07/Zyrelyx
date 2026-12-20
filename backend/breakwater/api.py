from os import getenv

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(title="Breakwater")
if web_origin := getenv("BREAKWATER_WEB_ORIGIN"):
    app.add_middleware(CORSMiddleware, allow_origins=[web_origin])


@app.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok"}
