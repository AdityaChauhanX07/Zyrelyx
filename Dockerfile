FROM node:24-bookworm-slim AS console
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=secret,id=package_ca \
    if [ -f /run/secrets/package_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/package_ca; fi; \
    npm ci --no-audit --no-fund
COPY frontend/index.html frontend/judge.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
RUN npm run build

FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
WORKDIR /app/backend
ENV UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
COPY backend/.python-version backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=secret,id=package_ca \
    if [ -f /run/secrets/package_ca ]; then export SSL_CERT_FILE=/run/secrets/package_ca; fi; \
    uv sync --system-certs --locked --no-dev
COPY backend/breakwater ./breakwater
COPY evals/cassettes /app/evals/cassettes
COPY policy/kestrel-finance-policy.md policy/golden_cases.yaml /app/policy/
COPY --from=console /app/frontend/dist /app/frontend/dist
RUN groupadd --system breakwater \
    && useradd --system --gid breakwater --no-create-home breakwater \
    && chmod -R a+rX /app/backend/breakwater /app/evals/cassettes /app/frontend/dist /app/policy \
    && install -d -o breakwater -g breakwater /app/data
ENV PATH="/app/backend/.venv/bin:$PATH" \
    BREAKWATER_TRACE_DB=/app/data/traces.sqlite3 \
    BREAKWATER_CASSETTE_DIR=/app/data/cassettes \
    BREAKWATER_WEB_DIST=/app/frontend/dist
USER breakwater
EXPOSE 10000
CMD ["sh", "-c", "exec uvicorn breakwater.api:app --host 0.0.0.0 --port \"${PORT:-10000}\""]
