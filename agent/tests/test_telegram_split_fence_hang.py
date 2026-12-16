"""Regression: telegram markdown split must not hang on long fenced bodies."""

from __future__ import annotations

import os

import pytest

import signal

pytest_plugins = ["tests.telegram_support"]


class _Hang(Exception):
    pass


def _alarm_handler(signum, frame) -> None:  # noqa: ANN001
    raise _Hang()


@pytest.mark.skipif(os.name == "nt", reason="SIGALRM hang-guard is POSIX-only")
def test_split_telegram_markdown_long_fence_body_no_hang(telegram_adapter) -> None:
    """Long fenced line with no breaks must finish under the production limit."""
    body = "a" * 5000
    content = f"```\n{body}"
    signal.signal(signal.SIGALRM, _alarm_handler)
    signal.alarm(2)
    try:
        chunks = telegram_adapter._split_telegram_markdown(content, telegram_adapter.TELEGRAM_MAX_MESSAGE_LEN)
    finally:
        signal.alarm(0)

    assert chunks
    assert all(isinstance(c, str) and c for c in chunks)
    # Body must appear across chunks (close/reopen may repeat the fence marker).
    joined_body = "".join(c.replace("```", "").replace("\n", "") for c in chunks)
    assert body in joined_body or joined_body.count("a") >= len(body)


@pytest.mark.skipif(os.name == "nt", reason="SIGALRM hang-guard is POSIX-only")
def test_split_telegram_markdown_closed_long_fence_no_hang(telegram_adapter) -> None:
    content = "```\n" + "x" * 5000 + "\n```"
    signal.signal(signal.SIGALRM, _alarm_handler)
    signal.alarm(2)
    try:
        chunks = telegram_adapter._split_telegram_markdown(content, telegram_adapter.TELEGRAM_MAX_MESSAGE_LEN)
    finally:
        signal.alarm(0)
    assert len(chunks) >= 2
    assert sum(c.count("x") for c in chunks) >= 5000


def test_split_telegram_markdown_nonpositive_max_len_returns_unsplit(telegram_adapter) -> None:
    content = "hello world"
    assert telegram_adapter._split_telegram_markdown(content, 0) == [content]
    assert telegram_adapter._split_telegram_markdown(content, -1) == [content]


@pytest.mark.skipif(os.name == "nt", reason="SIGALRM hang-guard is POSIX-only")
def test_split_telegram_markdown_short_fence_mid_limit_no_hang(telegram_adapter) -> None:
    """Fence at index 0 with mid-size max_len must not rebuild the same chunk."""
    content = '```\n om/yyyyyyyyyyyyyyyyyyyy)\n\na"'
    signal.signal(signal.SIGALRM, _alarm_handler)
    signal.alarm(2)
    try:
        chunks = telegram_adapter._split_telegram_markdown(content, 32)
    finally:
        signal.alarm(0)
    assert chunks
    assert "".join(chunks).replace("```", "").count("y") >= content.count("y")
