"""Tests for real-token propagation from LangChain through to swarm totals.

The swarm's ``total_input_tokens`` / ``total_output_tokens`` used to be
character-count guesses (``len(json.dumps(messages)) // 4``) — wrong by
20-50% for English prompts and dramatically wrong for CJK / Thai /
emoji-heavy traffic. LangChain already attaches real provider token
counts on every ``AIMessage.usage_metadata``; the swarm just wasn't
reading them. These tests pin down both ends of the new contract:

* :class:`LLMResponse` carries ``usage_metadata`` straight off the
  parsed message (covered by exercising :meth:`parse_response`
  on a fake AIMessage).
* :func:`worker._estimate_tokens` prefers those real counts when present
  and only falls back to the legacy heuristic when the provider didn't
  report usage.
"""

from __future__ import annotations

from types import SimpleNamespace


from src.providers.response import parse_response


# --------------------------------------------------------------------------- #
# parse_response — usage_metadata propagation
# --------------------------------------------------------------------------- #


def _fake_ai_message(usage_metadata=None, content="hello", finish="stop", response_metadata=None):
    """Build the smallest object that quacks like a LangChain AIMessage."""
    return SimpleNamespace(
        content=content,
        tool_calls=[],
        additional_kwargs={},
        response_metadata={"finish_reason": finish, **(response_metadata or {})},
        usage_metadata=usage_metadata,
    )


def test_parse_response_propagates_usage_metadata_dict() -> None:
    msg = _fake_ai_message(
        usage_metadata={"input_tokens": 1234, "output_tokens": 56, "total_tokens": 1290}
    )
    parsed = parse_response(msg)
    assert parsed.usage_metadata == {
        "input_tokens": 1234,
        "output_tokens": 56,
        "total_tokens": 1290,
    }


def test_parse_response_propagates_authoritative_provider_model_metadata() -> None:
    msg = _fake_ai_message(
        response_metadata={
            "model_name": "deepseek-v4-flash-202607",
        }
    )

    parsed = parse_response(msg)

    assert parsed.response_model == "deepseek-v4-flash-202607"


def test_parse_response_normalises_typed_dict_like_usage_to_plain_dict() -> None:
    """Some LangChain versions return a TypedDict; we want a plain dict on the wire."""

    class _UsageLike:
        def __iter__(self):
            return iter([("input_tokens", 7), ("output_tokens", 11)])

    msg = _fake_ai_message(usage_metadata=_UsageLike())
    parsed = parse_response(msg)
    assert isinstance(parsed.usage_metadata, dict)
    assert parsed.usage_metadata == {"input_tokens": 7, "output_tokens": 11}


def test_parse_response_keeps_usage_metadata_none_when_provider_omits_it() -> None:
    msg = _fake_ai_message(usage_metadata=None)
    parsed = parse_response(msg)
    assert parsed.usage_metadata is None


def test_parse_response_handles_unconvertible_usage_gracefully() -> None:
    """A non-iterable, non-dict usage object should degrade to None, not crash."""
    msg = _fake_ai_message(usage_metadata=object())
    parsed = parse_response(msg)
    assert parsed.usage_metadata is None


# --------------------------------------------------------------------------- #
# worker._estimate_tokens — prefers real counts, falls back otherwise
# --------------------------------------------------------------------------- #
