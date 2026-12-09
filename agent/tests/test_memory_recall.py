"""Recall, journal, and the memory path through a real AgentRuntime turn."""

from __future__ import annotations

import copy
import json
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.agent.runtime import AgentRuntime
from src.agent.tools import BaseTool, ToolRegistry
from src.config.accessor import get_env_config
from src.memory import journal
from src.memory import store as store_module
from src.memory.recall import RECALL_HEADER, mentioned_symbols, recall_block, relevant_notes, system_section
from src.memory.store import MemoryStore
from src.product.tool_policy import ToolPolicy
from src.tools.remember_tool import RememberTool


@pytest.fixture()
def store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(tmp_path / "memory")


# --- recall ---------------------------------------------------------------

def test_bare_numeric_code_matches_its_listing() -> None:
    known = {"600519.SH", "AAPL", "BTC-USDT"}
    assert mentioned_symbols("茅台 600519 怎么看", known) == {"600519.SH"}
    assert mentioned_symbols("aapl and btc-usdt", known) == {"AAPL", "BTC-USDT"}
    assert mentioned_symbols("AAPLX 16005190", known) == set()


def test_suffixed_listing_matches_its_bare_ticker() -> None:
    known = {"AAPL.US", "A.US", "BRK.B"}
    assert mentioned_symbols("thoughts on aapl?", known) == {"AAPL.US"}
    assert mentioned_symbols("buy A today", known) == {"A.US"}
    assert mentioned_symbols("a quick look", known) == set()
    assert mentioned_symbols("BRK.B and brk", known) == {"BRK.B"}
    assert mentioned_symbols("AAPL.USD", known) == set()


def test_symbol_match_outranks_word_overlap(store: MemoryStore) -> None:
    store.save("valuation notes", "valuation valuation multiples", "context")
    store.save("moutai", "brand moat", "view", symbols=["600519.SH"])
    ranked = relevant_notes(store, "valuation of 600519", {"600519.SH"})
    assert ranked[0].name == "moutai"


def test_recall_block_stays_bounded_with_thousands_of_matches(store: MemoryStore) -> None:
    for i in range(600):
        store.save(f"dividend note {i}", "dividend yield payout " * 60, "context")
    block = recall_block(store, "dividend yield ideas", new_session=False)
    count = store_module.limit("recall_results")
    assert block.count("\n- [") == count
    assert len(block) < len(RECALL_HEADER) + count * (store_module.limit("recall_preview_chars") + 200)


def test_recall_block_lists_each_item_once(store: MemoryStore) -> None:
    store.save("NVDA margin", "NVDA gross margin NVDA margin", "view", symbols=["NVDA.US"])
    block = recall_block(store, "NVDA margin NVDA.US margin", new_session=False)
    assert block.count("NVDA margin:") == 1


def test_filler_words_alone_recall_nothing(store: MemoryStore) -> None:
    # Live eval 2026-12-09: "What is 17 times 23?" pulled up a dividend note through "is"/"the".
    store.save("Dividend profile", "User is a dividend investor; the yield must be above 4%.", "preference")
    assert relevant_notes(store, "What is the answer? Just tell me.") == []
    assert relevant_notes(store, "any dividend ideas?")[0].name == "Dividend profile"


def test_forgetting_a_note_blanks_the_journal_line_that_saved_it(store: MemoryStore) -> None:
    # Live eval 2026-12-09: after "forget", the journal still read "I hold 200 shares of INTC".
    journal.append(store, "Remember: I hold 200 shares of INTC.", status="success", session_id="aaaaaaaa1111")
    journal.append(store, "Compare growth and value.", status="success", session_id="bbbbbbbb2222")
    store.save("INTC position", "200 shares of INTC", "fact", session_id="aaaaaaaa1111")
    store.forget(store.find("INTC position"))
    text = "\n".join(journal.recent(store))
    assert "200 shares" not in text and store_module.FORGOTTEN in text
    assert "Compare growth and value." in text


def test_recall_block_labels_provenance_and_staleness(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_module, "utc_now", lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))
    store.save("AAPL view", "Services drive the multiple.", "view", symbols=["AAPL"], inputs=["get_market_data"])
    block = recall_block(store, "what about AAPL", new_session=False, today=date(2026, 3, 1))
    assert block.startswith(RECALL_HEADER)
    assert "[view · saved 2026-01-01 · by agent · after get_market_data · STALE] AAPL view:" in block
    fresh = recall_block(store, "what about AAPL", new_session=False, today=date(2026, 1, 10))
    assert "· STALE]" not in fresh


def test_recent_activity_only_on_a_new_session(store: MemoryStore) -> None:
    journal.append(store, "Backtest 20/60 on AAPL", status="success", symbols=["AAPL"], session_id="abcdef123")
    assert "<recent-activity>" in recall_block(store, "hello", new_session=True)
    assert "<recent-activity>" not in recall_block(store, "hello", new_session=False)
    assert recall_block(MemoryStore(store.root.parent / "empty"), "hello", new_session=True) == ""


def test_system_section_carries_profile_and_index(store: MemoryStore) -> None:
    assert system_section(store).find("About the user") == -1
    store.profile_path.write_text("- Never short.\n", encoding="utf-8")
    store.save("n", "x", "context")
    section = system_section(store)
    assert "Never short." in section and "[n](notes/context_n.md)" in section


# --- journal --------------------------------------------------------------

def test_journal_appends_newest_first_and_refuses_secrets(store: MemoryStore) -> None:
    journal.append(store, "first question", status="success")
    journal.append(store, "second question about NVDA", status="failed", symbols=["nvda"], run_dir="/r/1")
    assert journal.append(store, "token sk-proj-abcdefghijklmnopqrstuvwxyz0123456789", status="success") is None
    lines = journal.recent(store, 5)
    assert len(lines) == 2
    assert "second question about NVDA" in lines[0] and "symbols: NVDA" in lines[0] and "run: /r/1" in lines[0]
    assert journal.search(store, "NVDA")[0] == lines[0]
    assert journal.search(store, "zzz") == []


def test_journal_question_is_clipped(store: MemoryStore) -> None:
    cap = store_module.limit("journal_question_chars")
    journal.append(store, "q" * (cap + 30), status="success")
    assert "q" * cap + "…" in journal.recent(store, 1)[0]


# --- one real turn --------------------------------------------------------

class _LookupTool(BaseTool):
    name = "lookup"
    description = "Read a value (offline double)."
    parameters = {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]}
    is_readonly = True
    repeatable = True

    def __init__(self, calls: list) -> None:
        self.calls = calls

    def execute(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return json.dumps({"ok": True, "value": 42})


def _response(content: str = "", calls: tuple = ()) -> SimpleNamespace:
    return SimpleNamespace(
        content=content, reasoning_content=None, has_tool_calls=bool(calls), tool_calls=list(calls),
        usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
    )


class _ScriptLLM:
    model_name = "offline"

    def __init__(self, script: list[SimpleNamespace]) -> None:
        self.script = script
        self.requests: list[list[dict]] = []

    def stream_chat(self, messages: list, tools=None, on_text_chunk=None, **kwargs: Any):
        self.requests.append(copy.deepcopy(messages))
        return self.script.pop(0)

    def chat(self, messages: list, **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(content="SUMMARY", usage_metadata=None)


def _agent(store: MemoryStore, llm: _ScriptLLM, run_dir: Path) -> AgentRuntime:
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_LookupTool([]))
    registry.register(RememberTool(memory=store))
    agent = AgentRuntime(registry=registry, llm=llm, max_iterations=5, persistent_memory=store)
    run_dir.mkdir(parents=True, exist_ok=True)
    agent.memory.run_dir = str(run_dir)
    return agent


def _call(call_id: str, tool: str, **arguments: Any) -> SimpleNamespace:
    return SimpleNamespace(id=call_id, name=tool, arguments=arguments)


def test_a_turn_saves_with_provenance_journals_and_is_recalled_next_session(
    store: MemoryStore, tmp_path: Path
) -> None:
    store.profile_path.write_text("- Position cap 5%.\n", encoding="utf-8")
    first = _ScriptLLM([
        _response(calls=(_call("c1", "lookup", key="AAPL"),)),
        _response(calls=(_call("c2", "remember", action="save", name="AAPL momentum",
                               content="AAPL value read as 42.", kind="fact", instruments=["AAPL"]),)),
        _response(content="Saved."),
    ])
    result = _agent(store, first, tmp_path / "run1").run("Look up AAPL and remember it")
    assert result["status"] == "success"
    assert "Position cap 5%." in first.requests[0][0]["content"]

    note = store.find("AAPL momentum")
    assert note is not None and note.inputs == ("lookup",) and note.source == "agent"
    lines = journal.recent(store, 5)
    assert len(lines) == 1 and "Look up AAPL and remember it" in lines[0] and "success" in lines[0]

    second = _ScriptLLM([_response(content="It was 42.")])
    _agent(store, second, tmp_path / "run2").run("What did we find on AAPL?")
    system, user = second.requests[0][0]["content"], second.requests[0][-1]["content"]
    assert "AAPL momentum" in system  # index in the cached system prompt
    assert RECALL_HEADER in user and "after lookup" in user and "<recent-activity>" in user
    assert RECALL_HEADER not in system


def test_memory_failure_never_fails_a_turn(store: MemoryStore, tmp_path: Path, monkeypatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> str:
        raise OSError("disk gone")

    monkeypatch.setattr("src.memory.recall.recall_block", boom)
    monkeypatch.setattr("src.memory.recall.system_section", boom)
    monkeypatch.setattr("src.memory.journal.append", boom)
    llm = _ScriptLLM([_response(content="fine")])
    assert _agent(store, llm, tmp_path / "run").run("hello")["status"] == "success"
