"""Single-attempt transports for durable text notifications. Never start listeners."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from src.channels.bus.events import DeliveryReceipt, OutboundMessage
from src.channels.bus.queue import MessageBus
from src.channels.utils import split_message

DIRECT = frozenset({"telegram", "discord", "email"})
SMTP_REQUIREMENTS = ("smtp_host", "smtp_username", "smtp_password", "consent_granted")


class DeliveryFailure(RuntimeError):
    """A bounded error code and optional delay, with no provider payload."""

    def __init__(self, code: str, delay: float = 0, confirmed: int = 0):
        super().__init__(code)
        self.code = code
        self.delay = delay
        self.confirmed = confirmed


def configured_field(value: Any) -> bool:
    """Check a required field without altering the credential used for delivery.

    Args:
        value: Configured string or consent flag.

    Returns:
        True for a nonblank string or affirmative flag.
    """
    return bool(value.strip()) if isinstance(value, str) else value is True


def valid_address(channel: str, value: str) -> bool:
    """Validate a single destination before using it in a URL or mail header.

    Args:
        channel: Adapter name.
        value: Private address.

    Returns:
        True for one supported destination.
    """
    if not value or value.strip() != value or any(ord(c) < 32 for c in value):
        return False
    if channel == "email":
        return bool(re.fullmatch(r"[^@\s,;:<>()\"\\]+@[^@\s,;:<>()\"\\]+", value))
    if channel in ("telegram", "discord"):
        return bool(re.fullmatch(r"-?[1-9][0-9]{0,19}" if channel == "telegram" else r"[1-9][0-9]{0,19}", value))
    return True


async def _discord(client, chat_id, content):
    response = await client.post(
        f"https://discord.com/api/v10/channels/{chat_id}/messages",
        json={"content": content, "allowed_mentions": {"parse": []}},
    )
    if response.status_code == 429:
        try:
            delay = float(response.json()["retry_after"])
        except (ValueError, KeyError, TypeError):
            delay = 0
        raise DeliveryFailure("rate_limited", delay)
    if 400 <= response.status_code < 500:
        raise DeliveryFailure("rejected")
    if not response.is_success:
        raise DeliveryFailure("unknown")
    data = response.json()
    if data.get("channel_id") != chat_id:
        raise DeliveryFailure("unknown")
    return data.get("id")


def _telegram_backoff(delay):
    seconds = delay.total_seconds() if hasattr(delay, "total_seconds") else float(delay)
    return DeliveryFailure("rate_limited", seconds)


async def _telegram(bot, chat_id, content):
    from telegram.error import BadRequest, Forbidden, InvalidToken, RetryAfter

    try:
        message = await bot.send_message(chat_id=int(chat_id), text=content, disable_web_page_preview=True)
    except RetryAfter as exc:
        raise _telegram_backoff(exc.retry_after) from None
    except (BadRequest, Forbidden, InvalidToken):
        raise DeliveryFailure("rejected") from None
    if str(message.chat_id) != chat_id:
        raise DeliveryFailure("unknown")
    return message.message_id


async def send_text(msg: OutboundMessage, config: Any, *, bot=None) -> DeliveryReceipt:
    """Send plain text once, retaining evidence of partial acceptance.

    Args:
        msg: Text and a single numeric destination.
        config: Validated adapter configuration.
        bot: Existing Telegram bot when already running.

    Returns:
        Receipt identifying the final acknowledged part.

    Raises:
        DeliveryFailure: Readiness, rejection or ambiguous delivery.
    """
    from contextlib import AsyncExitStack

    import httpx

    if not valid_address(msg.channel, msg.chat_id) or not msg.content.strip() or msg.media:
        raise DeliveryFailure("invalid_target")
    if not configured_field(config.token):
        raise DeliveryFailure("not_ready")
    count = 0
    try:
        async with AsyncExitStack() as stack:
            if msg.channel == "telegram":
                if bot is None:
                    from telegram import Bot
                    from telegram.error import InvalidToken, NetworkError, RetryAfter
                    from telegram.request import HTTPXRequest

                    # PTB validates credentials via getMe before sendMessage.
                    # No message can have arrived if initialization failed.
                    try:
                        bot = await stack.enter_async_context(
                            Bot(config.token, request=HTTPXRequest(proxy=config.proxy or None))
                        )
                    except InvalidToken:
                        raise DeliveryFailure("rejected") from None
                    except RetryAfter as exc:
                        raise _telegram_backoff(exc.retry_after) from None
                    except NetworkError:
                        raise DeliveryFailure("unreachable") from None
                client, submit, limit = bot, _telegram, 4000
            elif msg.channel == "discord":
                proxy = config.proxy or None
                if proxy and config.proxy_username:
                    proxy = httpx.Proxy(proxy, auth=(config.proxy_username, config.proxy_password or ""))
                client = await stack.enter_async_context(
                    httpx.AsyncClient(
                        headers={"Authorization": f"Bot {config.token}"},
                        proxy=proxy,
                        timeout=30,
                    )
                )
                submit, limit = _discord, 2000
            else:
                raise DeliveryFailure("unsupported")
            for chunk in split_message(msg.content, limit):
                message_id = await submit(client, msg.chat_id, chunk)
                if not re.fullmatch("[1-9][0-9]{0,19}", str(message_id)):
                    raise DeliveryFailure("unknown")
                count += 1
    except asyncio.CancelledError:
        # The sender owns the deadline. Carry acknowledgements across its
        # timeout boundary without converting shutdown into a normal failure.
        if count:
            msg.metadata["_confirmed_parts"] = count
        raise
    except Exception as exc:
        if count:
            raise DeliveryFailure("partial", confirmed=count) from None
        if isinstance(exc, DeliveryFailure):
            raise
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
            raise DeliveryFailure("unreachable") from None
        raise DeliveryFailure("unknown") from None
    return DeliveryReceipt(status="sent", provider_message_id=str(message_id), sent_at=int(time.time() * 1000))


async def send_direct(msg: OutboundMessage, section: dict) -> DeliveryReceipt:
    """Use saved credentials for a single authorized outbound operation.

    Args:
        msg: Message addressed by a trusted target resolver.
        section: Operator-owned channel configuration.

    Returns:
        Transport evidence without opening IMAP, polling or a gateway.
    """
    from src.channels.registry import load_channel_class

    if not valid_address(msg.channel, msg.chat_id):
        raise DeliveryFailure("invalid_target")
    try:
        adapter = load_channel_class(msg.channel)(section, MessageBus())
    except (ImportError, ValueError, TypeError):
        raise DeliveryFailure("not_ready") from None
    if msg.channel == "email":
        if not all(configured_field(getattr(adapter.config, key)) for key in SMTP_REQUIREMENTS):
            raise DeliveryFailure("not_ready")
        if msg.metadata.get("protect_pdf") and not adapter.config.pdf_password:
            raise DeliveryFailure("rejected")
        return await adapter.send_with_receipt(msg)
    return await send_text(msg, adapter.config)
