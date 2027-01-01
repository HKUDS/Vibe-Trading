from __future__ import annotations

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


def _stream_through(monkeypatch, events, *, transport=None):
    """Serve ``events`` over a 200 SSE response and stream them through the adapter."""
    import json as _json

    import httpx

    from src.config.accessor import get_env_config
    from src.providers.openai_codex import OpenAICodexLLM
    from src.tools.path_utils import FileRoots

    body = "".join(f"data: {_json.dumps(event)}\n\n" for event in events)
    real_client = httpx.Client

    def client(**kwargs):
        kwargs["transport"] = transport or httpx.MockTransport(lambda request: httpx.Response(
            200, text=body, headers={"Content-Type": "text/event-stream"}))
        return real_client(**kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    llm = OpenAICodexLLM(roots=FileRoots.from_config(get_env_config().api), model="openai-codex/gpt-5.5")
    monkeypatch.setattr(llm, "_headers", lambda **_: {"Authorization": "Bearer offline"})
    return list(llm.stream([{"role": "user", "content": "Hi"}]))


def test_a_stream_closed_without_a_terminal_event_is_not_an_answer(monkeypatch) -> None:
    """#2469: partial text must not be released as a finished reply with finish_reason stop."""
    import pytest

    with pytest.raises(ConnectionError, match="terminal event"):
        _stream_through(monkeypatch, [{"type": "response.output_text.delta", "delta": "Partial ans"}])


def test_a_stream_with_a_terminal_event_still_completes(monkeypatch) -> None:
    chunks = _stream_through(monkeypatch, [
        {"type": "response.output_text.delta", "delta": "Answer"},
        {"type": "response.completed", "response": {"status": "completed"}},
    ])
    assert "".join(chunk.content for chunk in chunks) == "Answer"
    assert chunks[-1].response_metadata["finish_reason"] == "stop"


def test_stream_redirects_stay_on_provider_origin(monkeypatch):
    import httpx
    import pytest
    from src.providers.request_guards import ProviderRedirectError

    for status, target in [(307, "https://other.invalid/"), (308, "//other.invalid/"), (307, "/same")]:
        sent = []

        def handle(request):
            sent.append(request)
            if len(sent) == 1:
                return httpx.Response(status, headers={"Location": target})
            return httpx.Response(200, text='data: {"type":"response.completed","response":{"status":"completed"}}\n\n')

        with monkeypatch.context() as patch:
            transport = httpx.MockTransport(handle)
            if target == "/same":
                _stream_through(patch, [], transport=transport)
                assert len(sent) == 2 and sent[1].content == sent[0].content
            else:
                with pytest.raises(ProviderRedirectError):
                    _stream_through(patch, [], transport=transport)
                assert len(sent) == 1
