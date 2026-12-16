"""Only explicit transport evidence can complete a durable notification."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from src.channels.bus.events import OutboundMessage
from src.channels.bus.queue import MessageBus
from src.channels.delivery import DeliveryFailure, send_direct, send_text
from src.channels.discord import DiscordChannel


def _message(name="telegram", text="ready"):
    return OutboundMessage(name, "123", text, metadata={"force_send": True})


@pytest.mark.parametrize("name", ["telegram", "discord"])
def test_idle_clients_do_not_accept(name):
    if name == "telegram":
        if not hasattr(pytest.importorskip("telegram"), "Bot"):
            pytest.skip("python-telegram-bot is not installed")
        from src.channels.telegram import TelegramChannel

        adapter = TelegramChannel({}, MessageBus())
    else:
        adapter = DiscordChannel({}, MessageBus())
    with pytest.raises(DeliveryFailure, match="not_ready"):
        asyncio.run(adapter.send_with_receipt(_message(name)))


def test_telegram_proof_and_partial_send():
    if not hasattr(pytest.importorskip("telegram"), "Bot"):
        pytest.skip("python-telegram-bot is not installed")
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)
        if len(sent) == 2:
            raise TimeoutError("secret")
        return SimpleNamespace(chat_id=123, message_id=17)

    bot = SimpleNamespace(send_message=send)
    config = SimpleNamespace(token="stub")
    assert asyncio.run(send_text(_message(), config, bot=bot)).provider_message_id == "17"
    sent.clear()
    with pytest.raises(DeliveryFailure, match="partial") as exc:
        asyncio.run(send_text(_message(text="x" * 4001), config, bot=bot))
    assert exc.value.confirmed == 1 and len(sent) == 2


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (200, {"channel_id": "123", "id": "7"}, "sent"),
        (200, {"channel_id": "123"}, "unknown"),
        (200, {"channel_id": "456", "id": "7"}, "unknown"),
        (429, {"retry_after": 30}, "rate_limited"),
        (403, {}, "rejected"),
        (503, {}, "unknown"),
    ],
)
def test_discord_rest_receipt(monkeypatch, status, body, code):
    calls = []

    async def post(self, url, *, json):
        calls.append(url)
        assert json["allowed_mentions"]["parse"] == []
        return httpx.Response(status, json=body)

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    operation = send_direct(_message("discord"), {"token": "stub"})
    if code == "sent":
        assert asyncio.run(operation).provider_message_id == "7"
    else:
        with pytest.raises(DeliveryFailure, match=code) as exc:
            asyncio.run(operation)
        if status == 429:
            assert exc.value.delay == 30
    assert len(calls) == 1


@pytest.mark.parametrize("address", ["", "first@example.test,second@example.test", "a@b\nBcc:c@d"])
def test_invalid_email_never_reaches_smtp(address):
    with pytest.raises(DeliveryFailure, match="invalid_target"):
        asyncio.run(
            send_direct(OutboundMessage("email", address, "ready"), {"consent_granted": True, "smtp_host": "unused"})
        )


def test_invalid_telegram_bot_at_startup_is_a_definitive_rejection(monkeypatch):
    telegram = pytest.importorskip("telegram")
    if not hasattr(telegram, "Bot"):
        pytest.skip("python-telegram-bot is not installed")
    from telegram.error import InvalidToken

    async def denied(self, *args, **kwargs):
        raise InvalidToken("invalid")

    monkeypatch.setattr(telegram.Bot, "get_me", denied)
    with pytest.raises(DeliveryFailure, match="rejected"):
        asyncio.run(send_direct(_message(), {"token": "123:test-only"}))
