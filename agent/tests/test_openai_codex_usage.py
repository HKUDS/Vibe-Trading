from __future__ import annotations

import pytest

from src.providers.openai_codex import CodexAIMessage, _message_chunks_from_events


def test_codex_incomplete_terminal_event_keeps_truncation():
    """The Codex SSE parser must propagate an incomplete answer to the kernel."""
    from src.providers.response import parse_response

    text, terminal = _message_chunks_from_events([
        {"type": "response.output_text.delta", "delta": "Partial text"},
        {"type": "response.incomplete", "response": {"status": "incomplete"}},
    ])
    response = parse_response(text + terminal)
    assert response.content == "Partial text"
    assert response.finish_reason == "length"


def test_codex_incomplete_content_filter_reason_maps_to_content_filter():
    """response.incomplete with reason=content_filter must report content_filter."""
    from src.providers.response import parse_response

    text, terminal = _message_chunks_from_events([
        {"type": "response.output_text.delta", "delta": "Partial text"},
        {
            "type": "response.incomplete",
            "response": {
                "status": "incomplete",
                "incomplete_details": {"reason": "content_filter"},
            },
        },
    ])
    response = parse_response(text + terminal)
    assert response.content == "Partial text"
    assert response.finish_reason == "content_filter"
    assert response.content_filter_triggered is True


def test_codex_incomplete_content_filter_with_tool_call_raises():
    """An incomplete response with tool calls must still trip parse_response's truncation guard."""
    import pytest
    from src.providers.response import parse_response

    chunks = list(
        _message_chunks_from_events([
            {
                "type": "response.output_item.added",
                "item": {
                    "type": "function_call",
                    "call_id": "call_1",
                    "id": "fc_1",
                    "name": "ping",
                    "arguments": "",
                },
            },
            {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "call_id": "call_1",
                    "id": "fc_1",
                    "name": "ping",
                    "arguments": "{}",
                },
            },
            {
                "type": "response.incomplete",
                "response": {
                    "status": "incomplete",
                    "incomplete_details": {"reason": "content_filter"},
                },
            },
        ])
    )
    combined = chunks[0]
    for chunk in chunks[1:]:
        combined = combined + chunk

    with pytest.raises(ValueError, match="truncated a tool call"):
        parse_response(combined)


def test_completed_event_exposes_codex_token_usage() -> None:
    [chunk] = list(
        _message_chunks_from_events(
            [
                {
                    "type": "response.completed",
                    "response": {
                        "status": "completed",
                        "usage": {
                            "input_tokens": 12,
                            "output_tokens": 7,
                            "total_tokens": 19,
                        },
                    },
                }
            ]
        )
    )

    assert chunk.usage_metadata == {
        "input_tokens": 12,
        "output_tokens": 7,
        "total_tokens": 19,
    }


def test_completed_event_passes_cached_and_reasoning_tokens() -> None:
    [chunk] = list(
        _message_chunks_from_events(
            [
                {
                    "type": "response.completed",
                    "response": {
                        "status": "completed",
                        "usage": {
                            "input_tokens": 12,
                            "output_tokens": 7,
                            "total_tokens": 19,
                            "input_tokens_details": {"cached_tokens": 5},
                            "output_tokens_details": {"reasoning_tokens": 3},
                        },
                    },
                }
            ]
        )
    )

    assert chunk.usage_metadata == {
        "input_tokens": 12,
        "output_tokens": 7,
        "total_tokens": 19,
        "input_token_details": {"cache_read": 5},
        "output_token_details": {"reasoning": 3},
    }


def test_completed_event_exposes_codex_response_model() -> None:
    [chunk] = list(
        _message_chunks_from_events(
            [
                {
                    "type": "response.completed",
                    "response": {
                        "status": "completed",
                        "model": "gpt-5.4",
                    },
                }
            ]
        )
    )

    assert chunk.response_metadata["model_name"] == "gpt-5.4"


def test_codex_message_accumulation_preserves_final_usage() -> None:
    message = CodexAIMessage(content="hello") + CodexAIMessage(
        usage_metadata={
            "input_tokens": 12,
            "output_tokens": 7,
            "total_tokens": 19,
        }
    )

    assert message.content == "hello"
    assert message.usage_metadata == {
        "input_tokens": 12,
        "output_tokens": 7,
        "total_tokens": 19,
    }


def test_codex_message_accumulation_preserves_response_model() -> None:
    message = CodexAIMessage(content="hello") + CodexAIMessage(
        response_metadata={
            "finish_reason": "stop",
            "model_name": "gpt-5.4",
        }
    )

    assert message.content == "hello"
    assert message.response_metadata["model_name"] == "gpt-5.4"


def test_completed_event_without_usage_stays_unreported() -> None:
    [chunk] = list(
        _message_chunks_from_events(
            [{"type": "response.completed", "response": {"status": "completed"}}]
        )
    )

    assert chunk.usage_metadata is None


def _collect(events):
    from src.providers.stream import collect_stream

    class _Llm:
        _llm_type = "openai-codex"

        def stream(self, messages, config=None, **_):
            return _message_chunks_from_events(iter(events))

    return collect_stream(
        _Llm(),
        lambda m, t: (_Llm(), m, {}),
        [{"role": "user", "content": "q"}],
        None,
        provider="openai-codex",
        model="gpt-5.4",
        secrets=(),
        on_text_chunk=None,
        on_reasoning_chunk=None,
        timeout=None,
        idle_timeout_s=None,
        should_cancel=None,
        on_waiting_chunk=None,
    )


def test_codex_stream_without_terminal_event_is_rejected() -> None:
    from src.providers.stream import ProviderStreamError

    events = [{"type": "response.output_text.delta", "delta": "Revenue fell 3% in Q"}]

    with pytest.raises(ProviderStreamError, match="terminal finish reason"):
        _collect(events)


def test_codex_stream_with_completed_event_still_returns_the_answer() -> None:
    events = [
        {"type": "response.output_text.delta", "delta": "Revenue fell 3%."},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]

    result = _collect(events)

    assert result.content == "Revenue fell 3%."
    assert result.finish_reason == "stop"
