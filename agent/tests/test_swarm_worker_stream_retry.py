"""Tests for the single stream retry on ProviderStreamError in run_node.

``ChatLLM.stream_chat`` used to silently fall back to non-streaming ``chat()``
on any exception; it now raises ``ProviderStreamError``. A swarm worker that
previously survived a transient mid-stream hiccup (connection reset) via the
silent fallback would now fail outright, so ``run_node`` retries the stream
exactly once for ``ProviderStreamError`` — and only for it — before the
existing failure path.
"""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


from pathlib import Path
from unittest.mock import patch

from src.kernel.contracts import LLMResponse
from src.providers.response import ProviderStreamError
from src.providers.settings import resolve_config
from src.swarm.models import SwarmAgentSpec, SwarmTask, WorkerResult
import src.swarm.node as worker_mod
from src.agent.tools import ToolRegistry
from src.swarm.node import run_node

# Substantive prose so _classify_deliverable accepts the tool-less worker.
FINAL_TEXT = (
    "# BTC-USDT — Short-Term View\n\n"
    "Spot 81,704.6 (2026-05-05). 7d range 77,750-82,842.\n\n"
    "**Recommendation: accumulate on dips to 79k; invalidation below 77.5k.**\n"
    "Position 3% NAV, stop 76,900, target 86,000. Funding 0.035%/8h elevated\n"
    "but not extreme; exchange reserves declining (bullish)."
)


class _FlakyChatLLM:
    """Scripted ChatLLM whose stream_chat raises queued errors, then succeeds."""

    def __init__(self, errors: list[Exception], final: LLMResponse) -> None:
        """Initialize the flaky stub.

        Args:
            errors: Exceptions raised by successive ``stream_chat`` calls,
                consumed in order before any success.
            final: Response returned once the error queue is drained.
        """
        self._errors = list(errors)
        self._final = final
        self.calls = 0

    def __call__(self, *args, **kwargs) -> "_FlakyChatLLM":
        """Support ``ChatLLM(model_name=...)`` constructor-style patching.

        Returns:
            The shared stub instance.
        """
        return self

    def close(self) -> None:
        """No-op: the stub owns no HTTP client."""
        return self

    def stream_chat(self, messages, tools=None, on_text_chunk=None, timeout=None, on_waiting_chunk=None, **_callbacks) -> LLMResponse:
        """Raise the next queued error or return the final response.

        Args:
            messages: Conversation messages (ignored).
            tools: Tool definitions (ignored).
            on_text_chunk: Streaming callback (ignored).
            timeout: Per-call timeout (ignored).

        Returns:
            The scripted final ``LLMResponse``.

        Raises:
            Exception: The next queued error, if any remain.
        """
        self.calls += 1
        if self._errors:
            raise self._errors.pop(0)
        return self._final


def _stream_error() -> ProviderStreamError:
    """Build a ProviderStreamError mimicking a transient mid-stream reset.

    Returns:
        ProviderStreamError wrapping a ``ConnectionResetError``.
    """
    return ProviderStreamError(
        provider="openrouter",
        model="test-model",
        original=ConnectionResetError("connection reset by peer"),
    )


def _run(monkeypatch, tmp_path: Path, llm: _FlakyChatLLM, **kwargs) -> WorkerResult:
    """Run a tool-less worker against the given scripted LLM.

    Args:
        monkeypatch: pytest monkeypatch fixture (zeroes the retry sleep).
        tmp_path: Scratch run directory.
        llm: The scripted ChatLLM stub.
        **kwargs: Optional worker provider and usage sink.

    Returns:
        The WorkerResult from ``run_node``.
    """
    monkeypatch.setenv("SWARM_STREAM_RETRY_DELAY_S", "0")
    agent = SwarmAgentSpec(
        id="analyst",
        role="Synthesis analyst",
        system_prompt="You synthesize upstream findings.",
        tools=[],
        skills=[],
        max_iterations=3,
        timeout_seconds=60,
    )
    task = SwarmTask(id="t1", agent_id="analyst", prompt_template="Summarize.")
    with (
        patch.object(worker_mod, "build_swarm_registry", lambda *a, **k: ToolRegistry(policy=k["policy"])),
        patch.object(worker_mod, "ChatLLM", side_effect=llm) as client,
    ):
        result = run_node(
            policy=ToolPolicy.from_config(get_env_config()),
            agent_spec=agent,
            task=task,
            upstream_summaries={},
            user_vars={},
            run_dir=tmp_path,
            **kwargs,
        )
        if "provider" in kwargs:
            assert client.call_args.kwargs["snapshot"] is kwargs["provider"]
        return result


def test_single_stream_failure_is_retried_and_worker_succeeds(monkeypatch, tmp_path):
    """One ProviderStreamError then success → worker completes (2 calls)."""
    receipt = {"input_tokens": 4, "output_tokens": 1, "total_tokens": 5}
    llm = _FlakyChatLLM([_stream_error()], LLMResponse(content=FINAL_TEXT, usage_metadata=receipt))
    config = resolve_config(environment={"LANGCHAIN_PROVIDER": "openai", "LANGCHAIN_MODEL_NAME": "fixture"})
    requests = []

    result = _run(monkeypatch, tmp_path, llm, provider=config, record_usage=lambda _, raw: requests.append(raw))

    assert result.status == "completed"
    assert result.error is None
    assert llm.calls == 2
    assert requests == [None, receipt]
    assert result.token_source == "estimated"


def test_double_stream_failure_fails_worker(monkeypatch, tmp_path):
    """Two consecutive ProviderStreamErrors → existing failure path (no 3rd try)."""
    llm = _FlakyChatLLM(
        [_stream_error(), _stream_error()], LLMResponse(content=FINAL_TEXT)
    )

    result = _run(monkeypatch, tmp_path, llm)

    assert result.status == "failed"
    assert "LLM call failed at iteration 0" in (result.error or "")
    assert llm.calls == 2


def test_non_stream_error_is_not_retried(monkeypatch, tmp_path):
    """A non-ProviderStreamError fails immediately without a retry."""
    llm = _FlakyChatLLM([ValueError("boom")], LLMResponse(content=FINAL_TEXT))

    result = _run(monkeypatch, tmp_path, llm)

    assert result.status == "failed"
    assert "LLM call failed at iteration 0" in (result.error or "")
    assert llm.calls == 1


def _bad_request_error() -> ProviderStreamError:
    """Build a ProviderStreamError mimicking a deterministic 400 rejection.

    Returns:
        ProviderStreamError whose original exception carries status_code=400.
    """
    original = Exception("invalid temperature: only 1 is allowed for this model")
    original.status_code = 400  # type: ignore[attr-defined]
    return ProviderStreamError(
        provider="moonshot", model="kimi-k2.6", original=original
    )


def test_non_retryable_4xx_fails_without_retry(monkeypatch, tmp_path):
    """A deterministic 4xx ProviderStreamError fails immediately (1 call)."""
    llm = _FlakyChatLLM([_bad_request_error()], LLMResponse(content=FINAL_TEXT))

    result = _run(monkeypatch, tmp_path, llm)

    assert result.status == "failed"
    assert "LLM call failed at iteration 0" in (result.error or "")
    assert llm.calls == 1


def test_failed_stream_usage_survives_retry_and_worker_failure(monkeypatch, tmp_path):
    """Paid partial calls stay in totals, even if no deliverable is released."""
    usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
    errors = [ProviderStreamError(provider="deepseek", model="test-model",
              original=ConnectionError("incomplete stream"), usage_metadata=usage)
              for _ in range(2)]
    result = _run(monkeypatch, tmp_path, _FlakyChatLLM(errors, LLMResponse(content=FINAL_TEXT)))
    assert result.status == "failed"
    assert result.input_tokens == 200
    assert result.output_tokens == 40
