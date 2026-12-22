# Credits

Breakwater's application code is released under the [MIT License](LICENSE).
The Kestrel policy, invoices, vendor records, and demo fixtures are fictional
project material. The console uses custom CSS with the
[Inter](https://rsms.me/inter/) and [IBM Plex Mono](https://www.ibm.com/plex/)
typefaces, both under the SIL Open Font License and packaged by
[Fontsource](https://fontsource.org/).

## Application and storage

- [Python](https://www.python.org/), [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/), and [Pydantic](https://docs.pydantic.dev/) power the API and validate requests.
- [HTTPX](https://www.python-httpx.org/) makes optional provider requests and supports API tests. [PyYAML](https://pyyaml.org/) loads the payment rules and labeled fixtures.
- [LangGraph](https://github.com/langchain-ai/langgraph), [LangChain Core](https://github.com/langchain-ai/langchain), and [LangGraph's PostgreSQL checkpointer](https://pypi.org/project/langgraph-checkpoint-postgres/) support resumable suite runs.
- [PostgreSQL](https://www.postgresql.org/) and [Psycopg](https://www.psycopg.org/) store and retrieve durable runs. [SQLite](https://sqlite.org/) stores local traces and reports.
- [React and React DOM](https://react.dev/), [TypeScript](https://www.typescriptlang.org/), [Vite](https://vite.dev/), and the [Vite React plugin](https://github.com/vitejs/vite-plugin-react) power the console.

## Build, testing, and hosting

- [uv](https://docs.astral.sh/uv/), [Node.js](https://nodejs.org/), and [npm](https://docs.npmjs.com/) manage the build and dependencies. [DefinitelyTyped](https://github.com/DefinitelyTyped/DefinitelyTyped) supplies React type definitions. [types-PyYAML](https://pypi.org/project/types-PyYAML/) supplies PyYAML stubs.
- [pytest](https://docs.pytest.org/), [pytest-asyncio](https://pytest-asyncio.readthedocs.io/), and [Hypothesis](https://hypothesis.readthedocs.io/) support test and boundary coverage. [Ruff](https://docs.astral.sh/ruff/) and [mypy](https://mypy-lang.org/) check the Python code.
- [Docker](https://www.docker.com/) packages the app from the Node.js, Python, and uv images. [Render](https://render.com/) is the target for the checked-in deployment Blueprint.
- [GitHub Actions](https://github.com/features/actions) runs checks using [checkout](https://github.com/actions/checkout), [setup-node](https://github.com/actions/setup-node), and [setup-uv](https://github.com/astral-sh/setup-uv).
- [Gitleaks](https://github.com/gitleaks/gitleaks) scans commit history in CI and staged changes through [pre-commit](https://pre-commit.com/).
- Mermaid renders the diagram in the architecture notes. The image for the
  submission was made with Graphviz. [Mermaid](https://mermaid.js.org/) ·
  [Graphviz](https://graphviz.org/)

## Model services and recordings

[Groq](https://groq.com/) and [OpenRouter](https://openrouter.ai/) are optional
providers for the local model adapter. Model IDs are chosen by whoever runs
the adapter. The bundled `payables-reference` response is a project-owned
stub. The reviewed evaluation and judge replay use no hosted model outputs.
[Recorded evaluation](evals/results/reference.json)

The lockfiles list the installed versions and transitive dependencies.
[Python lockfile](backend/uv.lock) · [Frontend lockfile](frontend/package-lock.json)
