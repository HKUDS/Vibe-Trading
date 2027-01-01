"""A fold cut short tells the model which turns its summary lacks (#2467, #2491).

The head is folded chunk by chunk. A failed call stopped the fold and an empty
reply kept the summary as it was; either way the unfolded turns were removed,
and the degraded note was added only when no summary existed at all.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import src.session.compaction as compaction
from src.agent.runtime import AgentRuntime
from src.agent.tools import ToolRegistry
from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy
from src.session.compaction_ops import _summary_chunks
from tests.recording_helpers import recorder_at

GOAL = "Goal: compare AAPL and MSFT margins over five years."


@pytest.fixture
def compact(tmp_path, monkeypatch):
    monkeypatch.setattr(compaction, "_summary_chunks", lambda msgs: _summary_chunks(msgs, limit=400))

    def run(replies, previous_summary=""):
        calls = []

        def chat(messages, **kwargs):
            reply = replies[min(len(calls), len(replies) - 1)]
            calls.append(messages[0]["content"])
            if isinstance(reply, Exception):
                raise reply
            return SimpleNamespace(content=reply, usage_metadata=None)

        agent = AgentRuntime(registry=ToolRegistry(policy=ToolPolicy.from_config(get_env_config())),
                             llm=SimpleNamespace(chat=chat))
        agent.memory.run_dir = str(tmp_path)
        compactor = agent._context_compactor
        compactor.previous_summary = previous_summary
        compactor.timeout_seconds = lambda: 5
        messages = [{"role": "system", "content": "system"}, {"role": "user", "content": GOAL}]
        for i in range(12):
            messages.append({"role": "assistant", "content": f"step {i}: " + "x" * 300})
            messages.append({"role": "user", "content": f"continue {i}"})
        trace = recorder_at(tmp_path)
        compactor.auto_compact(messages, tmp_path, trace)
        trace.close()
        return messages[1]["content"], calls, compactor

    return run


def test_a_fold_cut_after_its_first_chunk_is_marked_degraded(compact):
    content, calls, compactor = compact(["first chunk summary", RuntimeError("provider down")])
    assert len(calls) == 2
    assert "first chunk summary" in content
    assert "[compaction degraded:" in content and "]" in content.split("[compaction degraded:", 1)[1]
    assert "[compaction degraded:" in compactor.previous_summary


def test_a_failure_on_top_of_an_earlier_summary_is_marked_degraded(compact):
    content, _calls, _ = compact([RuntimeError("provider down")], previous_summary="earlier summary")
    assert "earlier summary" in content
    assert "[compaction degraded:" in content


def test_an_empty_first_summary_is_marked_degraded(compact):
    content, calls, _ = compact([""])
    assert len(calls) == 1
    assert "[compaction degraded:" in content


def test_a_complete_fold_carries_no_note(compact):
    content, calls, _ = compact(["summary so far"])
    assert len(calls) > 1
    assert "compaction degraded" not in content


def test_truncated_update_does_not_supersede_a_complete_summary(compact, monkeypatch):
    monkeypatch.setattr(compaction, "request_summary", lambda *args: SimpleNamespace(
        content="partial update", finish_reason="length"))
    content, _, _ = compact([], previous_summary="complete summary")
    assert "complete summary" in content and "partial update" not in content
    assert "compaction degraded" in content
