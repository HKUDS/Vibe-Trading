"""AgentRuntime stream retry delays, Retry-After handling and cancellation."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import src.agent.tuning as _owner_tuning

import types
from pathlib import Path
from time import perf_counter as _perf
from typing import Any, Callable

import pytest
from pydantic import ValidationError

import src.agent.runtime as loop_mod
import src.agent.tuning as tuning_mod
from src.config.env_schema import AgentTuningConfig
from src.kernel.contracts import LLMResponse
from src.providers.response import ProviderStreamError

FINAL_TEXT = (
    "# BTC-USDT — Short-Term View\n\n"
    "Spot 81,704.6 (2026-05-05). 7d range 77,750-82,842.\n\n"
    "**Recommendation: accumulate on dips to 79k; invalidation below 77.5k.**\n"
    "Position 3% NAV, stop 76,900, target 86,000. Funding 0.035%/8h elevated\n"
    "but not extreme; exchange reserves declining (bullish)."
)


def _transient_error() -> ProviderStreamError:
    """Build a ProviderStreamError mimicking a transient mid-stream reset."""
    return ProviderStreamError(
        provider="openrouter",
        model="test-model",
        original=ConnectionResetError("connection reset by peer"),
    )


def _rate_limit_error(retry_after: str) -> ProviderStreamError:
    """Build a retryable 429-style error carrying a Retry-After header."""
    original = Exception("rate limited: too many requests")
    original.status_code = 429  # type: ignore[attr-defined]
    original.response = types.SimpleNamespace(  # type: ignore[attr-defined]
        headers={"Retry-After": retry_after}
    )
    return ProviderStreamError(provider="openrouter", model="test-model", original=original)


def _bad_request_error() -> ProviderStreamError:
    """Build a ProviderStreamError mimicking a deterministic 400 rejection."""
    original = Exception("invalid temperature: only 1 is allowed for this model")
    original.status_code = 400  # type: ignore[attr-defined]
    return ProviderStreamError(
        provider="moonshot", model="kimi-k2.6", original=original
    )


# ---------------------------------------------------------------------------
# Provider layer: Retry-After extraction on ProviderStreamError
# ---------------------------------------------------------------------------


def test_retry_after_s_none_for_connection_reset():
    """A header-less transport error (connection reset) yields retry_after_s=None."""
    err = ProviderStreamError(
        provider="openrouter",
        model="test-model",
        original=ConnectionResetError("connection reset by peer"),
    )

    assert err.retry_after_s is None


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (None, None),
        (types.SimpleNamespace(headers={}), None),
        (types.SimpleNamespace(headers={"Retry-After": "7"}), 7.0),
        (types.SimpleNamespace(headers={"Retry-After": "0"}), 0.0),
        (types.SimpleNamespace(headers={"Retry-After": "soon"}), None),
        (types.SimpleNamespace(headers={"Retry-After": "-3"}), None),
    ],
)
def test_retry_after_s_extraction(response, expected):
    """retry_after_s is the parsed non-negative float, or None when unusable."""
    original = Exception("boom")
    if response is not None:
        original.response = response  # type: ignore[attr-defined]

    err = ProviderStreamError(provider="openrouter", model="test-model", original=original)

    assert err.retry_after_s == expected


# ---------------------------------------------------------------------------
# AgentRuntime site
# ---------------------------------------------------------------------------


class _FlakyLoopLLM:
    """LLM stub raising queued errors from stream_chat before succeeding."""

    def __init__(self, errors: list[Exception], final_content: str) -> None:
        """Initialize the flaky stub.

        Args:
            errors: Exceptions raised by successive ``stream_chat`` calls,
                consumed in order before any success.
            final_content: Content of the response returned once the error
                queue is drained.
        """
        self._errors = list(errors)
        self._final_content = final_content
        self.calls = 0

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
        on_text_chunk: Callable[[str], None] | None = None,
        on_reasoning_chunk: Callable[[str], None] | None = None,
        timeout: int | None = None,
        idle_timeout_s: float | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_waiting_chunk=None, **_callbacks) -> LLMResponse:
        """Raise the next queued error or return the final response."""
        self.calls += 1
        if self._errors:
            raise self._errors.pop(0)
        return LLMResponse(content=self._final_content)

    def chat(self, messages: list[dict[str, Any]], **_: Any) -> LLMResponse:
        """Return an empty non-streaming response (unused)."""
        return LLMResponse(content="")


def _run_loop(
    monkeypatch,
    tmp_path: Path,
    llm: _FlakyLoopLLM,
    events: list[tuple[str, dict[str, Any]]] | None = None,
) -> tuple[dict[str, Any], list[float]]:
    """Run an AgentRuntime turn, recording sleep durations.

    Args:
        monkeypatch: pytest monkeypatch fixture (patches sleep + delay knobs).
        tmp_path: Scratch run directory.
        llm: The scripted LLM stub.
        events: Optional event sink collecting ``(event_type, data)`` tuples.

    Returns:
        Tuple of ``(result, sleeps)``.
    """
    from src.agent.runtime import AgentRuntime
    from src.memory.store import MemoryStore
    from src.tools import build_registry

    sleeps: list[float] = []
    monkeypatch.setattr(loop_mod._time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(tuning_mod, "STREAM_RETRY_DELAY_S", 1.0, raising=False)
    monkeypatch.setattr(tuning_mod, "STREAM_RETRY_MAX_DELAY_S", 8.0, raising=False)
    pm = MemoryStore()
    agent = AgentRuntime(
        registry=build_registry(policy=ToolPolicy.from_config(get_env_config()), persistent_memory=pm, include_shell_tools=False),
        llm=llm,
        event_callback=(
            (lambda event_type, data: events.append((data.get("kind", event_type), data)))
            if events is not None
            else None
        ),
        max_iterations=3,
        persistent_memory=pm,
    )
    # The retry delay is served by ``self._cancel_event.wait(...)``, not
    # ``time.sleep``: the escalated delay reaches 30s by default and Stop must
    # be observed the moment it is set, not one full delay later. Record that
    # wait so the assertions below still read as "we waited N seconds".
    _real_wait = agent.activity.cancel.wait

    def _record_wait(timeout=None):  # noqa: ANN001 - test seam
        if timeout is not None:
            sleeps.append(timeout)
        return _real_wait(0)

    monkeypatch.setattr(agent.activity.cancel, "wait", _record_wait)
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    agent.memory.run_dir = str(run_dir)
    return agent.run(user_message="hello"), sleeps


def test_loop_first_failure_sleeps_base(monkeypatch, tmp_path: Path) -> None:
    """One transient failure in AgentRuntime → exactly one sleep of base (1.0)."""
    llm = _FlakyLoopLLM([_transient_error()], "Final answer.")

    result, sleeps = _run_loop(monkeypatch, tmp_path, llm)

    assert result["status"] == "success"
    assert llm.calls == 2
    assert sleeps == [1.0]


def test_loop_retry_after_honored_and_emitted(monkeypatch, tmp_path: Path) -> None:
    """A 429 with Retry-After: 7 sleeps 7s and emits retry_delay_s=7.0."""
    llm = _FlakyLoopLLM([_rate_limit_error("7")], "Final answer.")
    events: list[tuple[str, dict[str, Any]]] = []

    result, sleeps = _run_loop(monkeypatch, tmp_path, llm, events)

    assert result["status"] == "success"
    assert sleeps == [7.0]
    reset = next(data for event_type, data in events if event_type == "text.reset")
    assert reset["retry_delay_s"] == 7.0


def test_loop_non_retryable_error_no_sleep(monkeypatch, tmp_path: Path) -> None:
    """A deterministic 4xx fails the loop with no sleep recorded."""
    llm = _FlakyLoopLLM([_bad_request_error()], "Final answer.")

    result, sleeps = _run_loop(monkeypatch, tmp_path, llm)

    assert result["status"] == "failed"
    assert result["error_code"] == "provider_stream_error"
    assert sleeps == []


def test_loop_backoff_helper_escalates_and_caps(monkeypatch) -> None:
    """The loop's capped-exponential helper escalates 1→2→4 and caps at max."""
    monkeypatch.setattr(tuning_mod, "STREAM_RETRY_DELAY_S", 1.0, raising=False)
    monkeypatch.setattr(tuning_mod, "STREAM_RETRY_MAX_DELAY_S", 8.0, raising=False)

    assert _owner_tuning._stream_retry_backoff_s(1) == 1.0
    assert _owner_tuning._stream_retry_backoff_s(2) == 2.0
    assert _owner_tuning._stream_retry_backoff_s(3) == 4.0
    assert _owner_tuning._stream_retry_backoff_s(7) == 8.0


# ---------------------------------------------------------------------------
# Config knobs and validation
# ---------------------------------------------------------------------------


def test_retry_delay_knob_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """The max-delay knob defaults to 30.0 seconds."""
    for alias in (
        "VT_STREAM_RETRY_DELAY_S",
        "VT_STREAM_RETRY_MAX_DELAY_S",
    ):
        monkeypatch.delenv(alias, raising=False)

    assert AgentTuningConfig().vt_stream_retry_max_delay_s == 30.0


def test_vt_stream_retry_max_below_base_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """VT_STREAM_RETRY_MAX_DELAY_S < VT_STREAM_RETRY_DELAY_S is rejected."""
    with pytest.raises(ValidationError):
        AgentTuningConfig(vt_stream_retry_delay_s=5.0, vt_stream_retry_max_delay_s=2.0)


# ---------------------------------------------------------------------------
# Cancellation during the (now much longer) retry delay
# ---------------------------------------------------------------------------


def test_loop_cancel_during_retry_delay_returns_without_waiting_it_out(
    monkeypatch, tmp_path: Path
) -> None:
    """Stop pressed during the backoff must not be held for the whole delay.

    The delay used to be a flat 1.0s constant; it now escalates to the
    configured cap and a provider Retry-After can ask for the cap on the very
    first failure. A blocking ``time.sleep`` would make Stop take that long to
    be observed, and would still issue the retry stream afterwards.
    """
    llm = _FlakyLoopLLM([_transient_error()], "Final answer.")

    from src.agent.runtime import AgentRuntime
    from src.memory.store import MemoryStore
    from src.tools import build_registry

    monkeypatch.setattr(tuning_mod, "STREAM_RETRY_DELAY_S", 30.0, raising=False)
    monkeypatch.setattr(tuning_mod, "STREAM_RETRY_MAX_DELAY_S", 30.0, raising=False)
    pm = MemoryStore()
    agent = AgentRuntime(
        registry=build_registry(policy=ToolPolicy.from_config(get_env_config()), persistent_memory=pm, include_shell_tools=False),
        llm=llm,
        max_iterations=3,
        persistent_memory=pm,
    )
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    agent.memory.run_dir = str(run_dir)

    waited: list[float] = []
    _real_wait = agent.activity.cancel.wait

    def _cancel_on_wait(timeout=None):  # noqa: ANN001 - test seam
        if timeout is not None:
            waited.append(timeout)
        agent.activity.cancel.set()  # the user presses Stop mid-backoff
        return _real_wait(0)

    monkeypatch.setattr(agent.activity.cancel, "wait", _cancel_on_wait)

    start = _perf()
    agent.run(user_message="hello")
    elapsed = _perf() - start

    assert waited == [30.0]  # the escalated delay was asked for
    assert elapsed < 5.0  # ...but never actually served
    assert llm.calls == 1  # the doomed retry stream was never issued
