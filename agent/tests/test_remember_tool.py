"""The ``remember`` tool: the model's side of memory."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from src.memory.store import MemoryStore
from src.tools.remember_tool import RememberTool


@pytest.fixture()
def store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(tmp_path / "memory")


@pytest.fixture()
def tool(store: MemoryStore) -> RememberTool:
    return RememberTool(memory=store)


def _run(tool: RememberTool, **kwargs) -> dict:
    return json.loads(tool.execute(**kwargs))


def test_save_then_recall_then_forget(tool: RememberTool, store: MemoryStore) -> None:
    saved = _run(tool, action="save", name="Fee drag", content="Turnover above 200% kills the edge.",
                 kind="fact", instruments=["aapl"])
    assert saved["status"] == "ok" and Path(saved["path"]).exists()
    note = store.find("Fee drag")
    assert note.symbols == ("AAPL",) and note.source == "agent"

    recalled = _run(tool, action="recall", query="turnover edge")
    assert recalled["notes"][0]["name"] == "Fee drag"
    assert recalled["notes"][0]["by"] == "agent" and recalled["notes"][0]["stale"] is False
    assert "not evidence" in recalled["reminder"]

    assert _run(tool, action="forget", name="Fee drag")["status"] == "ok"
    assert _run(tool, action="recall", query="turnover edge")["notes"] == []


def test_save_defaults_to_context_and_validates(tool: RememberTool, store: MemoryStore) -> None:
    _run(tool, action="save", name="n", content="x")
    assert store.find("n").kind == "context"
    assert _run(tool, action="save", name="n", content="x", kind="../../etc")["status"] == "error"
    assert _run(tool, action="save", name="", content="x")["status"] == "error"
    assert _run(tool, action="save", name="n", content="")["status"] == "error"


def test_secret_is_refused_not_errored(tool: RememberTool, store: MemoryStore) -> None:
    result = _run(tool, action="save", name="k", content="api key sk-proj-abcdefghijklmnopqrstuvwxyz0123456789")
    assert result["status"] == "refused"
    assert store.notes() == []


def test_user_note_is_read_only_to_the_tool(tool: RememberTool, store: MemoryStore) -> None:
    store.save("Style", "Short answers.", "preference", source="user")
    assert _run(tool, action="save", name="Style", content="Long answers.", kind="preference")["status"] == "refused"
    assert _run(tool, action="forget", name="Style")["status"] == "refused"
    assert "Short answers." in store.find("Style").body


def test_recall_requires_query_and_forget_requires_name(tool: RememberTool) -> None:
    assert _run(tool, action="recall")["status"] == "error"
    assert _run(tool, action="forget")["status"] == "error"
    assert _run(tool, action="forget", name="missing")["status"] == "not_found"
    assert _run(tool, action="explode")["status"] == "error"


def test_recall_includes_named_thesis_and_journal(tool: RememberTool, store: MemoryStore,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    from src.memory import journal

    monkeypatch.setattr("backtest.benchmark.default_benchmark", lambda codes, market: "")
    monkeypatch.setattr(
        "src.memory.theses.fetch_closes",
        lambda symbol, start, end: ([(date(2026, 1, 2), 50.0)], "fake"),
    )
    thesis = _run(tool, action="thesis", symbol="NVDA", reason="AI capex", invalidation="capex cut")
    assert thesis["status"] == "ok" and thesis["entry_price"] == 50.0
    journal.append(store, "Backtested NVDA momentum", status="success", symbols=["NVDA"])

    recalled = _run(tool, action="recall", query="NVDA momentum")
    assert "thesis NVDA" in recalled["theses"][0] and "AI capex" in recalled["theses"][0]
    assert "Backtested NVDA momentum" in recalled["journal"][0]


def test_review_of_unknown_symbol_is_an_error(tool: RememberTool) -> None:
    assert _run(tool, action="review", symbol="TSLA")["status"] == "error"


def test_parameter_names_keep_the_identity_gate_on_theses_only() -> None:
    # ``symbol`` (thesis) fetches prices and must stay an identity-gated key;
    # a note's tags must not be, or saving a note would demand search_symbol.
    from src.product.identity.authorization import extract_symbol_arguments

    props = RememberTool.parameters["properties"]
    assert extract_symbol_arguments({"symbol": "AAPL"}) == ["AAPL"]
    assert "symbol" in props and "symbols" not in props
    assert extract_symbol_arguments({"instruments": ["AAPL"]}) == []


def test_an_empty_recall_points_at_project(tool: RememberTool) -> None:
    # Live eval 2026-12-10: the model stopped after an empty recall; the note was in a project.
    empty = json.loads(tool.execute(action="recall", query="dividend stocks rate cuts"))
    assert "project" in empty["next"]
    json.loads(tool.execute(action="save", name="style", content="prefers dividend stocks", kind="preference"))
    found = json.loads(tool.execute(action="recall", query="dividend stocks"))
    assert found["notes"] and "next" not in found
