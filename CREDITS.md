# Credits

- [FastAPI](https://fastapi.tiangolo.com/) and [Uvicorn](https://www.uvicorn.org/) serve the API. [Pydantic](https://docs.pydantic.dev/) validates its inputs.
- [LangGraph](https://github.com/langchain-ai/langgraph) checkpoints durable suite runs. [Psycopg](https://www.psycopg.org/) connects the worker to PostgreSQL.
- [React](https://react.dev/), [Vite](https://vite.dev/) and [TypeScript](https://www.typescriptlang.org/) build the console.
- [uv](https://docs.astral.sh/uv/) and [npm](https://docs.npmjs.com/) manage dependencies.
- [pytest](https://docs.pytest.org/) and [HTTPX](https://www.python-httpx.org/) support the tests. [PyYAML](https://pyyaml.org/) loads the payment rules and golden cases.
- [Ruff](https://docs.astral.sh/ruff/) and [mypy](https://mypy-lang.org/) check the Python code.

The lockfiles identify transitive dependencies and the versions used by the
build.
