"""Regression: a streaming reply must not be dropped when no preview was ever sent."""

from __future__ import annotations

import asyncio

pytest_plugins = ["tests.telegram_support"]


class _FakeBot:
    def __init__(self, *, rich_ok: bool = False, rich_error: Exception | None = None) -> None:
        self.send_message_calls: list[dict] = []
        self.delete_message_calls: list[dict] = []
        self._rich_ok = rich_ok
        self._rich_error = rich_error

    async def send_message(self, **kwargs):
        self.send_message_calls.append(kwargs)

        class _Sent:
            message_id = 999

        return _Sent()

    async def delete_message(self, **kwargs):
        self.delete_message_calls.append(kwargs)

    async def do_api_request(self, *args, **kwargs):
        if not self._rich_ok:
            raise (self._rich_error or RuntimeError("rich send failed"))


def _make_channel(adapter, *, rich_messages: bool, bot: _FakeBot):
    channel = adapter.TelegramChannel({"token": "x", "rich_messages": rich_messages}, bus=None)

    class _App:
        pass

    app = _App()
    app.bot = bot
    channel._app = app
    return channel


class TestStreamEndWithoutPreview:
    """If the initial streaming preview send never succeeded (message_id is
    still None), the accumulated text must still reach the user through some
    channel call, never be silently dropped.
    """

    def test_rich_messages_disabled_falls_back_to_a_fresh_send(self, telegram_adapter) -> None:
        bot = _FakeBot()
        channel = _make_channel(telegram_adapter, rich_messages=False, bot=bot)
        channel._stream_bufs["42"] = telegram_adapter._StreamBuf(text="Hello, world!", message_id=None)

        asyncio.run(channel.send_delta("42", "", {"_stream_end": True}))

        assert len(bot.send_message_calls) == 1
        assert "Hello, world!" in bot.send_message_calls[0]["text"]
        assert "42" not in channel._stream_bufs

    def test_rich_send_failure_falls_back_to_a_fresh_send(self, telegram_adapter) -> None:
        bot = _FakeBot(rich_ok=False)
        channel = _make_channel(telegram_adapter, rich_messages=True, bot=bot)
        channel._stream_bufs["42"] = telegram_adapter._StreamBuf(text="Hello, world!", message_id=None)

        asyncio.run(channel.send_delta("42", "", {"_stream_end": True}))

        assert len(bot.send_message_calls) == 1
        assert "Hello, world!" in bot.send_message_calls[0]["text"]
        assert not bot.delete_message_calls

    def test_rich_send_success_does_not_try_to_delete_a_nonexistent_preview(self, telegram_adapter) -> None:
        bot = _FakeBot(rich_ok=True)
        channel = _make_channel(telegram_adapter, rich_messages=True, bot=bot)
        channel._stream_bufs["42"] = telegram_adapter._StreamBuf(text="Hello, world!", message_id=None)

        asyncio.run(channel.send_delta("42", "", {"_stream_end": True}))

        assert not bot.send_message_calls
        assert not bot.delete_message_calls
        assert "42" not in channel._stream_bufs
