"""Regression: auto-recalled memories must count as accessed.

Auto-recall injects memories into every turn's prompt without a tool call.
Importance decay and GC read ``access_count``/``last_accessed``, so recall
that skips access tracking lets used memories decay as if untouched. The
explicit ``remember(action="recall")`` path already tracks access.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.product.context import ContextBuilder
from src.product.resources.memory import WorkspaceMemory
from src.agent.tools import ToolRegistry
from src.config.accessor import get_env_config, reset_env_config
from src.memory.persistent import PersistentMemory
from src.product.tool_policy import ToolPolicy


@pytest.fixture(autouse=True)
def _reset_config_cache():
    reset_env_config()
    yield
    reset_env_config()


def _memory_with_risk_entry(tmp_path: Path) -> PersistentMemory:
    mem = PersistentMemory(memory_dir=tmp_path)
    mem.add(
        "User risk preference",
        "User prefers conservative 2% risk per trade and avoids leverage.",
        "user",
        description="User risk preference",
    )
    return mem


def test_auto_recall_increments_access_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VT_MEMORY_QUALITY", "on")
    reset_env_config()
    mem = _memory_with_risk_entry(tmp_path)
    builder = ContextBuilder(ToolRegistry(policy=ToolPolicy.from_config(get_env_config())), WorkspaceMemory(), persistent_memory=mem)

    messages = builder.build_messages("What is my risk tolerance for this trade?")

    assert "User risk preference" in messages[-1]["content"]
    entry = mem.find("User risk preference")
    assert entry.access_count == 1
    assert entry.last_accessed > 0


def test_auto_recall_leaves_access_untouched_when_quality_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VT_MEMORY_QUALITY", "off")
    reset_env_config()
    mem = _memory_with_risk_entry(tmp_path)
    builder = ContextBuilder(ToolRegistry(policy=ToolPolicy.from_config(get_env_config())), WorkspaceMemory(), persistent_memory=mem)

    builder.build_messages("What is my risk tolerance for this trade?")

    assert mem.find("User risk preference").access_count == 0


def test_recall_through_stop_words_only_does_not_count_as_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VT_MEMORY_QUALITY", "on")
    reset_env_config()
    mem = PersistentMemory(memory_dir=tmp_path)
    mem.add("Old trip note", "The plan is to visit the coast of Spain.", "user", description="Old trip note")
    builder = ContextBuilder(ToolRegistry(policy=ToolPolicy.from_config(get_env_config())), WorkspaceMemory(), persistent_memory=mem)

    messages = builder.build_messages("what is the price of AAPL")

    assert "Old trip note" in messages[-1]["content"]
    assert mem.find("Old trip note").access_count == 0


@pytest.mark.parametrize(("title", "body", "query", "match"), [
    ("出门备忘", "今天出门记得带伞。", "今天苹果股价如何", False),
    ("出门备忘", "今天出门记得带伞。", "今天的苹果股价如何", False),
    ("指数偏好", "主要看沪深三百的周线。", "沪深三百今天怎么样", True),
    ("Stored note", "unrelated filler " * 38 + " zirconium metric applies", "zirconium metric", False),
])
def test_prompt_recall_access_uses_visible_relevance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, title, body, query, match,
) -> None:
    monkeypatch.setenv("VT_MEMORY_QUALITY", "on")
    reset_env_config()
    mem = PersistentMemory(memory_dir=tmp_path)
    mem.add(title, body, "user")
    builder = ContextBuilder(
        ToolRegistry(policy=ToolPolicy.from_config(get_env_config())),
        WorkspaceMemory(),
        persistent_memory=mem,
    )

    messages = builder.build_messages(query)
    recalled = messages[-1]["content"].split("<recalled-memories>")[1].split("</recalled-memories>")[0]

    assert title in recalled
    assert mem.find(title).access_count == int(match)
