from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def trace_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BREAKWATER_TRACE_DB", str(tmp_path / "traces.sqlite3"))
