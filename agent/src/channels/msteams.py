"""Microsoft Teams channel MVP using a tiny built-in HTTP webhook server.

Scope:
- DM-focused MVP
- text inbound/outbound
- conversation reference persistence
- sender allowlist support
- optional inbound Bot Framework bearer-token validation
- no attachments/cards/polls yet
"""

from __future__ import annotations

import asyncio
import html
import importlib.util
import json
import os
import re
import socket
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

try:  # pragma: no cover - Windows fallback path
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

import httpx
from pydantic import Field

from src.channels.bus.events import OutboundMessage
from src.channels.bus.queue import MessageBus
from src.channels.base import BaseChannel
from src.config.paths import get_workspace_path
from pydantic import BaseModel

MSTEAMS_AVAILABLE = (
    importlib.util.find_spec("jwt") is not None
    and importlib.util.find_spec("cryptography") is not None
)

if TYPE_CHECKING:
    import jwt

if MSTEAMS_AVAILABLE:
    import jwt

MSTEAMS_REF_TTL_DAYS = 30
MSTEAMS_WEBCHAT_HOST = "webchat.botframework.com"
MSTEAMS_DEFAULT_TRUSTED_SERVICE_URL_HOSTS = [
    "smba.trafficmanager.net",
    "smba.infra.gcc.teams.microsoft.com",
    "smba.infra.gov.teams.microsoft.us",
    "smba.infra.dod.teams.microsoft.us",
    "*.botframework.com",
]
# Hard ceiling on an inbound webhook body. Read before the bearer token can be
# validated (the token is checked against the activity payload), so an
# unauthenticated caller controls this allocation -- a Bot Framework activity is
# a few KB, and 1 MiB leaves generous headroom without letting a declared
# Content-Length drive unbounded memory use.
MSTEAMS_MAX_INBOUND_BODY_BYTES = 1024 * 1024
# Per-connection socket timeout and overall request-body read deadline so a
# stalled or slow-trickle unauthenticated client cannot pin a handler thread.
MSTEAMS_REQUEST_TIMEOUT_S = 10.0
# Hard cap on concurrent in-flight webhook requests so stalled or burst
# unauthenticated connections cannot spawn unbounded handler threads.
MSTEAMS_MAX_CONCURRENT_REQUESTS = 32

_MSTEAMS_OVERLOADED_BODY = b'{"error":"service_unavailable"}'
_MSTEAMS_OVERLOADED_RESPONSE = (
    b"HTTP/1.1 503 Service Unavailable\r\n"
    b"Content-Type: application/json\r\n"
    + f"Content-Length: {len(_MSTEAMS_OVERLOADED_BODY)}\r\n".encode("ascii")
    + b"Connection: close\r\n"
    + b"\r\n"
    + _MSTEAMS_OVERLOADED_BODY
)


def _graceful_half_close(connection: Any) -> None:
    """Half-close and non-blockingly drain buffered bytes to send FIN instead of RST."""
    with suppress(OSError):
        connection.shutdown(socket.SHUT_WR)
    with suppress(OSError):
        connection.setblocking(False)
        connection.recv(4096)


class _DeadlineReader:
    """Wrap ``rfile`` to enforce one monotonic wall-clock deadline across all reads.

    Covers the HTTP request line, every header line, and the request body so
    neither a stalled socket nor a slow-trickle (Slowloris) client can keep a
    handler thread pinned past ``request_timeout_s``.
    """

    def __init__(self, rfile: Any, connection: Any, deadline: float) -> None:
        self._rfile = rfile
        self._connection = connection
        self.deadline = deadline

    def _apply_remaining_timeout(self) -> None:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("request read deadline exceeded")
        if self._connection is not None and hasattr(self._connection, "settimeout"):
            self._connection.settimeout(remaining)

    def _take_buffered_line_chunk(self, buffered: bytes, size: int, current_len: int) -> bytes:
        nl = buffered.find(b"\n")
        take = (nl + 1) if nl != -1 else len(buffered)
        if size > 0:
            take = min(take, size - current_len)
        return self._rfile.read(take)

    def readline(self, size: int = -1) -> bytes:
        if size == 0:
            return b""
        if not hasattr(self._rfile, "peek"):
            self._apply_remaining_timeout()
            return self._rfile.readline(size)
        buf = bytearray()
        while size < 0 or len(buf) < size:
            self._apply_remaining_timeout()
            buffered = self._rfile.peek(1)
            if not buffered:
                break
            chunk = self._take_buffered_line_chunk(buffered, size, len(buf))
            if not chunk:
                break
            buf.extend(chunk)
            if buf.endswith(b"\n"):
                break
        return bytes(buf)

    def read1(self, size: int = -1) -> bytes:
        self._apply_remaining_timeout()
        if hasattr(self._rfile, "read1"):
            return self._rfile.read1(size)
        return self._rfile.read(size)

    def read_exact(self, length: int) -> bytes:
        """Read exactly *length* bytes within the shared monotonic read deadline."""
        if length <= 0:
            return b"{}"
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = self.read1(min(remaining, 65536))
            if not chunk:
                raise ValueError(
                    f"Incomplete request body: expected {length} bytes, got {length - remaining}"
                )
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def close(self) -> None:
        self._rfile.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._rfile, name)


def _msteams_validate_inbound_headers(headers: Any) -> tuple[int, int | None, str | None]:
    """Validate framing headers before allocating or reading an inbound webhook body."""
    if headers.get_all("Transfer-Encoding"):
        status = 411 if headers.get("Content-Length") is None else 400
        return 0, status, f"unsupported Transfer-Encoding -> {status}"

    content_lengths = headers.get_all("Content-Length") or []
    if len(content_lengths) > 1:
        return 0, 400, "duplicate Content-Length headers"

    raw_length = headers.get("Content-Length")
    length, length_error = msteams_validate_content_length(raw_length)
    if length_error is not None:
        return 0, length_error, f"Content-Length {raw_length!r} -> {length_error}"
    return length, None, None


class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with per-socket timeout and bounded concurrency."""

    daemon_threads = True
    block_on_close = False

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[BaseHTTPRequestHandler],
        *,
        max_concurrent_requests: int = MSTEAMS_MAX_CONCURRENT_REQUESTS,
        request_timeout_s: float = MSTEAMS_REQUEST_TIMEOUT_S,
    ) -> None:
        if max_concurrent_requests < 1:
            raise ValueError("max_concurrent_requests must be >= 1")
        if request_timeout_s <= 0:
            raise ValueError("request_timeout_s must be > 0")
        self.max_concurrent_requests = max_concurrent_requests
        self.request_timeout_s = request_timeout_s
        self._request_semaphore = threading.BoundedSemaphore(max_concurrent_requests)
        super().__init__(server_address, RequestHandlerClass)

    def _reject_overloaded(self, request: Any) -> None:
        """Reject an excess connection with 503 without stalling the accept loop."""
        try:
            request.settimeout(min(0.2, self.request_timeout_s))
            request.sendall(_MSTEAMS_OVERLOADED_RESPONSE)
            _graceful_half_close(request)
        except OSError:
            pass
        finally:
            self.close_request(request)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._request_semaphore.acquire(blocking=False):
            self._reject_overloaded(request)
            return
        try:
            request.settimeout(self.request_timeout_s)
            super().process_request(request, client_address)
        except Exception:
            self._request_semaphore.release()
            self.shutdown_request(request)
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_semaphore.release()


def msteams_validate_content_length(raw: str | None) -> tuple[int, int | None]:
    """Validate an inbound ``Content-Length`` before allocating for the body.

    Args:
        raw: The raw header value, or ``None`` when absent.

    Returns:
        ``(length, error_status)``. ``error_status`` is ``None`` when the body
        may be read, ``400`` for a malformed or negative value, and ``413``
        when it exceeds :data:`MSTEAMS_MAX_INBOUND_BODY_BYTES`.
    """
    try:
        length = int(raw if raw is not None else "0")
    except (TypeError, ValueError):
        return 0, 400
    if length < 0:
        return 0, 400
    if length > MSTEAMS_MAX_INBOUND_BODY_BYTES:
        return 0, 413
    return length, None


MSTEAMS_REF_META_FILENAME = "msteams_conversations_meta.json"
MSTEAMS_REF_LOCK_FILENAME = "msteams_conversations.lock"
MSTEAMS_REF_TOUCH_INTERVAL_S = 300


class MSTeamsConfig(BaseModel):
    """Microsoft Teams channel configuration."""

    enabled: bool = False
    app_id: str = ""
    app_password: str = ""
    tenant_id: str = ""
    host: str = "0.0.0.0"
    port: int = 3978
    path: str = "/api/messages"
    allow_from: list[str] = Field(default_factory=list)
    reply_in_thread: bool = True
    mention_only_response: str = "Hi — what can I help with?"
    validate_inbound_auth: bool = True
    ref_ttl_days: int = Field(default=MSTEAMS_REF_TTL_DAYS, ge=1)
    prune_web_chat_refs: bool = True
    prune_non_personal_refs: bool = True
    ref_touch_interval_s: int = Field(default=MSTEAMS_REF_TOUCH_INTERVAL_S, ge=0)
    trusted_service_url_hosts: list[str] = Field(
        default_factory=lambda: MSTEAMS_DEFAULT_TRUSTED_SERVICE_URL_HOSTS.copy()
    )


@dataclass
class ConversationRef:
    """Minimal stored conversation reference for replies."""

    service_url: str
    conversation_id: str
    bot_id: str | None = None
    activity_id: str | None = None
    conversation_type: str | None = None
    tenant_id: str | None = None
    updated_at: float | None = None


_PAYLOAD_READ_FAILED = object()


def _make_webhook_handler(
    channel: MSTeamsChannel, request_timeout_s: float
) -> type[BaseHTTPRequestHandler]:
    """Build a bounded HTTP request handler bound to *channel*."""

    class Handler(BaseHTTPRequestHandler):
        timeout = request_timeout_s

        def setup(self) -> None:
            super().setup()
            # One monotonic deadline covers request line, headers, and body
            # so Slowloris header/line trickles cannot extend past timeout.
            self._read_deadline = time.monotonic() + request_timeout_s
            self.rfile = _DeadlineReader(self.rfile, self.connection, self._read_deadline)

        def _send_early_error(self, status_code: int) -> None:
            """Flush an early error response and half-close cleanly without RST."""
            self.close_connection = True
            with suppress(OSError):
                self.connection.settimeout(min(0.2, request_timeout_s))
                self.send_response(status_code)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.flush()
                _graceful_half_close(self.connection)

        def _send_json(self, status_code: int, body: bytes) -> None:
            with suppress(OSError):
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        def _read_json_payload(self, length: int) -> Any:
            try:
                raw = self.rfile.read_exact(length)
                return json.loads(raw.decode("utf-8"))
            except TimeoutError:
                channel.logger.warning("Timed out reading inbound MSTeams request body")
                self._send_early_error(408)
                return _PAYLOAD_READ_FAILED
            except Exception as e:
                channel.logger.warning("Invalid request body: %s", e)
                self._send_early_error(400)
                return _PAYLOAD_READ_FAILED

        def do_POST(self) -> None:
            if self.path != channel.config.path:
                self._send_early_error(404)
                return

            length, header_error, reason = _msteams_validate_inbound_headers(self.headers)
            if header_error is not None:
                channel.logger.warning("Rejecting inbound activity: %s", reason)
                self._send_early_error(header_error)
                return

            payload = self._read_json_payload(length)
            if payload is _PAYLOAD_READ_FAILED:
                return

            # Restore full write timeout for response delivery after read phase.
            with suppress(OSError):
                self.connection.settimeout(request_timeout_s)

            auth_header = self.headers.get("Authorization", "")
            if channel.config.validate_inbound_auth:
                try:
                    fut = asyncio.run_coroutine_threadsafe(
                        channel._validate_inbound_auth(auth_header, payload),
                        channel._loop,
                    )
                    fut.result(timeout=15)
                except Exception as e:
                    channel.logger.warning("Inbound auth validation failed: %s", e)
                    self._send_json(401, b'{"error":"unauthorized"}')
                    return
            try:
                fut = asyncio.run_coroutine_threadsafe(
                    channel._handle_activity(payload),
                    channel._loop,
                )
                fut.result(timeout=15)
            except Exception as e:
                channel.logger.warning("Activity handling failed: %s", e)

            self._send_json(200, b"{}")

        def log_message(self, format: str, *args: Any) -> None:
            return

    return Handler


class MSTeamsChannel(BaseChannel):
    """Microsoft Teams channel (DM-first MVP)."""

    name = "msteams"
    display_name = "Microsoft Teams"
    hot_reload_noop_keys = frozenset({"allow_from"})

    @classmethod
    def default_config(cls) -> dict[str, Any]:
        return MSTeamsConfig().model_dump(by_alias=True)

    def __init__(self, config: Any, bus: MessageBus):
        if isinstance(config, dict):
            config = MSTeamsConfig.model_validate(config)
        super().__init__(config, bus)
        self.config: MSTeamsConfig = config
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: ThreadingHTTPServer | None = None
        self._server_thread: threading.Thread | None = None
        self._http: httpx.AsyncClient | None = None
        self._token: str | None = None
        self._token_expires_at: float = 0.0
        self._botframework_openid_config_url = (
            "https://login.botframework.com/v1/.well-known/openidconfiguration"
        )
        self._botframework_openid_config: dict[str, Any] | None = None
        self._botframework_openid_config_expires_at: float = 0.0
        self._botframework_jwks: dict[str, Any] | None = None
        self._botframework_jwks_expires_at: float = 0.0
        self._refs_path = get_workspace_path() / "state" / "msteams_conversations.json"
        self._refs_path.parent.mkdir(parents=True, exist_ok=True)
        self._refs_meta_path = self._refs_path.parent / MSTEAMS_REF_META_FILENAME
        self._refs_lock_path = self._refs_path.parent / MSTEAMS_REF_LOCK_FILENAME
        self._refs_guard = threading.RLock()
        self._conversation_refs: dict[str, ConversationRef] = self._load_refs()
        with self._refs_guard:
            if self._prune_conversation_refs():
                self._save_refs_locked(prune=True)

    async def start(self) -> None:
        """Start the Teams webhook listener."""
        if not MSTEAMS_AVAILABLE:
            self.logger.error("PyJWT not installed. Run: pip install vibe-trading-ai[msteams]")
            return

        if not self.config.app_id or not self.config.app_password:
            self.logger.error("app_id/app_password not configured")
            return

        if not self.config.validate_inbound_auth:
            self.logger.warning(
                "Inbound auth validation was explicitly DISABLED in config. "
                "Anyone who knows the webhook URL can send messages as any user. "
                "Only disable this for local development or controlled testing."
            )

        self._loop = asyncio.get_running_loop()
        self._http = httpx.AsyncClient(timeout=30.0)
        self._running = True

        request_timeout_s = MSTEAMS_REQUEST_TIMEOUT_S
        handler_cls = _make_webhook_handler(self, request_timeout_s)

        self._server = _BoundedThreadingHTTPServer(
            (self.config.host, self.config.port),
            handler_cls,
            max_concurrent_requests=MSTEAMS_MAX_CONCURRENT_REQUESTS,
            request_timeout_s=request_timeout_s,
        )
        self._server_thread = threading.Thread(
            target=self._server.serve_forever,
            name="vibe-trading-msteams",
            daemon=True,
        )
        self._server_thread.start()

        self.logger.info(
            "Webhook listening on http://%s:%s%s",
            self.config.host,
            self.config.port,
            self.config.path,
        )

        while self._running:
            await asyncio.sleep(1)

    async def stop(self) -> None:
        """Stop the channel."""
        self._running = False
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._server_thread and self._server_thread.is_alive():
            self._server_thread.join(timeout=2)
        self._server_thread = None
        if self._http:
            await self._http.aclose()
            self._http = None

    async def send(self, msg: OutboundMessage) -> None:
        """Send a plain text reply into an existing Teams conversation."""
        if not self._http:
            raise RuntimeError("MSTeams HTTP client not initialized")

        ref = self._conversation_refs.get(str(msg.chat_id))
        if not ref:
            raise RuntimeError(f"MSTeams conversation ref not found for chat_id={msg.chat_id}")

        if not self._is_trusted_service_url(ref.service_url):
            raise RuntimeError(
                f"MSTeams conversation ref has untrusted service_url for chat_id={msg.chat_id}"
            )

        token = await self._get_access_token()
        base_url = f"{ref.service_url.rstrip('/')}/v3/conversations/{ref.conversation_id}/activities"
        use_thread_reply = self.config.reply_in_thread and bool(ref.activity_id)
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        payload = {
            "type": "message",
            "text": msg.content or " ",
        }
        if use_thread_reply:
            payload["replyToId"] = ref.activity_id

        try:
            resp = await self._http.post(base_url, headers=headers, json=payload)
            resp.raise_for_status()
            self.logger.info("Message sent to %s", ref.conversation_id)
            self._touch_conversation_ref(str(msg.chat_id), persist=True)
        except Exception:
            self.logger.exception("Send failed")
            raise

    async def _handle_activity(self, activity: dict[str, Any]) -> None:
        """Handle inbound Teams/Bot Framework activity."""
        if activity.get("type") != "message":
            return

        conversation = activity.get("conversation") or {}
        from_user = activity.get("from") or {}
        recipient = activity.get("recipient") or {}
        channel_data = activity.get("channelData") or {}

        sender_id = str(from_user.get("aadObjectId") or from_user.get("id") or "").strip()
        conversation_id = str(conversation.get("id") or "").strip()
        service_url = str(activity.get("serviceUrl") or "").strip()
        activity_id = str(activity.get("id") or "").strip()
        conversation_type = str(conversation.get("conversationType") or "").strip()

        if not sender_id or not conversation_id or not service_url:
            return

        if not self._is_trusted_service_url(service_url):
            self.logger.warning(
                "Ignoring MSTeams activity with untrusted serviceUrl host: %s",
                service_url,
            )
            return

        if recipient.get("id") and from_user.get("id") == recipient.get("id"):
            return

        # DM-only MVP: ignore group/channel traffic for now
        if conversation_type and conversation_type not in ("personal", ""):
            self.logger.debug("Ignoring non-DM conversation %s", conversation_type)
            return

        text = self._sanitize_inbound_text(activity)
        if not text:
            text = self.config.mention_only_response.strip()
            if not text:
                self.logger.debug("Ignoring empty message after Teams text sanitization")
                return

        if not self.is_allowed(sender_id):
            self.logger.warning(
                "Access denied for sender %s on channel %s. "
                "Add them to allowFrom list in config to grant access.",
                sender_id, self.name,
            )
            return

        with self._refs_guard:
            self._conversation_refs[conversation_id] = ConversationRef(
                service_url=service_url,
                conversation_id=conversation_id,
                bot_id=str(recipient.get("id") or "") or None,
                activity_id=activity_id or None,
                conversation_type=conversation_type or None,
                tenant_id=str((channel_data.get("tenant") or {}).get("id") or "") or None,
                updated_at=time.time(),
            )
            self._save_refs_locked()

        await self._handle_message(
            sender_id=sender_id,
            chat_id=conversation_id,
            content=text,
            metadata={
                "msteams": {
                    "activity_id": activity_id,
                    "conversation_id": conversation_id,
                    "conversation_type": conversation_type or "personal",
                    "from_name": from_user.get("name"),
                }
            },
        )

    def _sanitize_inbound_text(self, activity: dict[str, Any]) -> str:
        """Extract the user-authored text from a Teams activity."""
        text = str(activity.get("text") or "")
        text = self._strip_possible_bot_mention(text)
        text = self._normalize_html_whitespace(text)

        channel_data = activity.get("channelData") or {}
        reply_to_id = str(activity.get("replyToId") or "").strip()
        normalized_preview = html.unescape(text).replace("&rsquo", "’").strip()
        normalized_preview = normalized_preview.replace("\xa0", " ")
        normalized_preview = normalized_preview.replace("\r\n", "\n").replace("\r", "\n")
        preview_lines = [line.strip() for line in normalized_preview.split("\n")]
        while preview_lines and not preview_lines[0]:
            preview_lines.pop(0)
        first_line = preview_lines[0] if preview_lines else ""
        looks_like_quote_wrapper = first_line.lower().startswith("replying to ") or first_line.startswith("Reply wrapper")

        if reply_to_id or channel_data.get("messageType") == "reply" or looks_like_quote_wrapper:
            text = self._normalize_teams_reply_quote(text)

        return text.strip()

    def _strip_possible_bot_mention(self, text: str) -> str:
        """Remove simple Teams mention markup from message text."""
        cleaned = re.sub(r"<at\b[^>]*>.*?</at>", " ", text, flags=re.IGNORECASE | re.DOTALL)
        cleaned = re.sub(r"[^\S\r\n]+", " ", cleaned)
        cleaned = re.sub(r"(?:\r?\n){3,}", "\n\n", cleaned)
        return cleaned.strip()

    def _normalize_html_whitespace(self, text: str) -> str:
        """Normalize common HTML whitespace/entities from Teams into plain text spacing."""
        normalized = html.unescape(text).replace("&rsquo", "’")
        normalized = normalized.replace("\xa0", " ")
        return normalized

    def _normalize_teams_reply_quote(self, text: str) -> str:
        """Normalize Teams quoted replies into a compact structured form."""
        cleaned = self._normalize_html_whitespace(text).strip()
        if not cleaned:
            return ""

        normalized_newlines = cleaned.replace("\r\n", "\n").replace("\r", "\n")
        lines = [line.strip() for line in normalized_newlines.split("\n")]
        while lines and not lines[0]:
            lines.pop(0)

        # Observed native Teams reply wrapper:
        #   Replying to Bob Smith
        #   actual reply text
        if len(lines) >= 2 and lines[0].lower().startswith("replying to "):
            quoted = lines[0][len("replying to ") :].strip(" :")
            reply = "\n".join(lines[1:]).strip()
            return self._format_reply_with_quote(quoted, reply)

        # Observed reply wrapper where the quoted content is surfaced after a
        # synthetic "Reply wrapper" header, sometimes with a blank line separating quote
        # and reply, and sometimes as a compact line-based fallback shape.
        if lines and lines[0].strip().startswith("Reply wrapper"):
            body = normalized_newlines.split("\n", 1)[1] if "\n" in normalized_newlines else ""
            body = body.lstrip()
            # Split on every blank-line boundary, not just the first: a
            # multi-paragraph quoted message has its own internal blank
            # lines, and splitting on the first one leaves the remaining
            # quoted paragraphs mixed into what gets reported as the
            # user's own reply. Only the final block is the actual reply.
            parts = re.split(r"\n\s*\n", body)
            if len(parts) >= 2:
                quoted = re.sub(r"\s+", " ", "\n\n".join(parts[:-1])).strip()
                reply = re.sub(r"\s+", " ", parts[-1]).strip()
                if quoted or reply:
                    return self._format_reply_with_quote(quoted, reply)

            body_lines = [line.strip() for line in body.split("\n") if line.strip()]
            if body_lines:
                quoted = " ".join(body_lines[:-1]).strip()
                reply = body_lines[-1].strip()
                if quoted and reply:
                    return self._format_reply_with_quote(quoted, reply)

        # Observed compact fallback where the relay flattens quote and reply into
        # a single line after the synthetic Reply wrapper prefix.
        compact = re.sub(r"\s+", " ", normalized_newlines).strip()
        if compact.startswith("Reply wrapper "):
            compact = compact[len("Reply wrapper ") :].strip()
            for boundary in (". ", "! ", "? ", "… "):
                idx = compact.rfind(boundary)
                if idx == -1:
                    continue
                quoted = compact[: idx + 1].strip()
                reply = compact[idx + len(boundary) :].strip()
                if quoted and reply and len(reply) <= 160:
                    return self._format_reply_with_quote(quoted, reply)

        return cleaned

    def _format_reply_with_quote(self, quoted: str, reply: str) -> str:
        """Format a reply-with-context message for the model without Teams wrapper noise."""
        quoted = quoted.strip()
        reply = reply.strip()
        if quoted and reply:
            return f"User is replying to: {quoted}\nUser reply: {reply}"
        if reply:
            return reply
        return quoted

    async def _validate_inbound_auth(self, auth_header: str, activity: dict[str, Any]) -> None:
        """Validate inbound Bot Framework bearer token."""
        if not MSTEAMS_AVAILABLE:
            raise RuntimeError("PyJWT not installed. Run: pip install vibe-trading-ai[msteams]")

        if not auth_header.lower().startswith("bearer "):
            raise ValueError("missing bearer token")

        token = auth_header.split(" ", 1)[1].strip()
        if not token:
            raise ValueError("empty bearer token")

        header = jwt.get_unverified_header(token)
        kid = str(header.get("kid") or "").strip()
        if not kid:
            raise ValueError("missing token kid")

        jwks = await self._get_botframework_jwks()
        keys = jwks.get("keys") or []
        jwk = next((key for key in keys if key.get("kid") == kid), None)
        if not jwk:
            raise ValueError(f"signing key not found for kid={kid}")

        public_key = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk))
        claims = jwt.decode(
            token,
            key=public_key,
            algorithms=["RS256"],
            audience=self.config.app_id,
            issuer="https://api.botframework.com",
            options={
                "require": ["exp", "nbf", "iss", "aud"],
            },
        )

        claim_service_url = str(
            claims.get("serviceurl") or claims.get("serviceUrl") or "",
        ).strip()
        activity_service_url = str(activity.get("serviceUrl") or "").strip()
        if claim_service_url and activity_service_url and claim_service_url != activity_service_url:
            raise ValueError("serviceUrl claim mismatch")

    async def _get_botframework_openid_config(self) -> dict[str, Any]:
        """Fetch and cache Bot Framework OpenID configuration."""

        now = time.time()
        if self._botframework_openid_config and now < self._botframework_openid_config_expires_at:
            return self._botframework_openid_config

        if not self._http:
            raise RuntimeError("MSTeams HTTP client not initialized")

        resp = await self._http.get(self._botframework_openid_config_url)
        resp.raise_for_status()
        self._botframework_openid_config = resp.json()
        self._botframework_openid_config_expires_at = now + 3600
        return self._botframework_openid_config

    async def _get_botframework_jwks(self) -> dict[str, Any]:
        """Fetch and cache Bot Framework JWKS."""

        now = time.time()
        if self._botframework_jwks and now < self._botframework_jwks_expires_at:
            return self._botframework_jwks

        if not self._http:
            raise RuntimeError("MSTeams HTTP client not initialized")

        openid_config = await self._get_botframework_openid_config()
        jwks_uri = str(openid_config.get("jwks_uri") or "").strip()
        if not jwks_uri:
            raise RuntimeError("Bot Framework OpenID config missing jwks_uri")

        resp = await self._http.get(jwks_uri)
        resp.raise_for_status()
        self._botframework_jwks = resp.json()
        self._botframework_jwks_expires_at = now + 3600
        return self._botframework_jwks

    @staticmethod
    def _safe_float(value: Any) -> float | None:
        try:
            out = float(value)
            if out > 0:
                return out
        except (TypeError, ValueError):
            return None
        return None

    def _normalize_ref_record(self, value: Any) -> ConversationRef | None:
        """Normalize a stored ref record from legacy/current schema."""
        if not isinstance(value, dict):
            return None
        service_url = str(value.get("service_url") or "").strip()
        conversation_id = str(value.get("conversation_id") or "").strip()
        if not service_url or not conversation_id:
            return None
        return ConversationRef(
            service_url=service_url,
            conversation_id=conversation_id,
            bot_id=str(value.get("bot_id") or "") or None,
            activity_id=str(value.get("activity_id") or "") or None,
            conversation_type=str(value.get("conversation_type") or "") or None,
            tenant_id=str(value.get("tenant_id") or "") or None,
            updated_at=self._safe_float(value.get("updated_at")),
        )

    def _load_refs_raw(self) -> tuple[dict[str, Any], dict[str, Any], bool]:
        """Load raw refs/main+meta JSON payloads."""
        main_data: dict[str, Any] = {}
        meta_data: dict[str, Any] = {}
        meta_exists = self._refs_meta_path.exists()

        if self._refs_path.exists():
            try:
                loaded = json.loads(self._refs_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    main_data = loaded
            except Exception as e:
                self.logger.warning("Failed to load conversation refs: %s", e)

        if meta_exists:
            try:
                loaded_meta = json.loads(self._refs_meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded_meta, dict):
                    meta_data = loaded_meta
            except Exception as e:
                self.logger.warning("Failed to load conversation refs metadata: %s", e)

        return main_data, meta_data, meta_exists

    def _load_refs_from_disk(self) -> dict[str, ConversationRef]:
        """Load refs from disk with compatibility fallback for legacy layouts."""
        main_data, meta_data, meta_exists = self._load_refs_raw()
        if not main_data:
            return {}

        out: dict[str, ConversationRef] = {}
        now = time.time()
        for key, value in main_data.items():
            ref = self._normalize_ref_record(value)
            if not ref:
                continue

            meta_entry = meta_data.get(key) if isinstance(meta_data, dict) else None
            meta_ts = None
            if isinstance(meta_entry, dict):
                meta_ts = self._safe_float(meta_entry.get("updated_at"))
            elif meta_entry is not None:
                meta_ts = self._safe_float(meta_entry)

            if meta_ts is not None:
                ref.updated_at = meta_ts
            elif not meta_exists:
                # First run after introducing meta sidecar: keep legacy refs alive
                # by initializing timestamps to "now" instead of purging immediately.
                ref.updated_at = now
            elif ref.updated_at is None:
                ref.updated_at = now

            out[key] = ref
        return out

    def _load_refs(self) -> dict[str, ConversationRef]:
        """Load stored conversation references."""
        return self._load_refs_from_disk()

    @contextmanager
    def _refs_file_lock(self):
        """Cross-process lock while merging and writing refs state."""
        self._refs_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fp = self._refs_lock_path.open("a+", encoding="utf-8")
        try:
            if fcntl is not None:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                if fcntl is not None:
                    fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)
            finally:
                lock_fp.close()

    def _is_webchat_service_url(self, service_url: str) -> bool:
        """Return True when service URL points to unsupported Bot Framework Web Chat."""
        normalized = service_url.strip()
        if not normalized:
            return False
        host = (urlparse(normalized).hostname or "").strip().lower()
        if host:
            return host == MSTEAMS_WEBCHAT_HOST or host.endswith(f".{MSTEAMS_WEBCHAT_HOST}")
        return MSTEAMS_WEBCHAT_HOST in normalized.lower()

    def _is_trusted_service_url(self, service_url: str) -> bool:
        """Return True for HTTPS Bot Framework service URLs trusted for bearer replies."""
        parsed = urlparse(service_url.strip())
        if parsed.scheme.lower() != "https":
            return False

        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if not host:
            return False

        for pattern in self.config.trusted_service_url_hosts:
            trusted_host = str(pattern or "").strip().lower().rstrip(".")
            if not trusted_host:
                continue
            if trusted_host.startswith("*."):
                suffix = trusted_host[1:]
                if host.endswith(suffix) and host != suffix.lstrip("."):
                    return True
                continue
            if host == trusted_host:
                return True
        return False

    def _prune_conversation_refs(self, *, now: float | None = None) -> bool:
        """Remove stale and unsupported conversation refs from memory."""
        if not self._conversation_refs:
            return False

        now_ts = time.time() if now is None else now
        ttl_days = int(self.config.ref_ttl_days)
        stale_before = now_ts - (ttl_days * 24 * 60 * 60)
        keys_to_drop: list[str] = []

        for key, ref in self._conversation_refs.items():
            if not self._is_trusted_service_url(ref.service_url):
                keys_to_drop.append(key)
                continue

            if self.config.prune_web_chat_refs and self._is_webchat_service_url(ref.service_url):
                keys_to_drop.append(key)
                continue

            conv_type = str(ref.conversation_type or "").strip().lower()
            if self.config.prune_non_personal_refs and conv_type and conv_type != "personal":
                keys_to_drop.append(key)
                continue

            try:
                updated_at = float(ref.updated_at) if ref.updated_at is not None else 0.0
            except (TypeError, ValueError):
                updated_at = 0.0
            if updated_at <= 0 or updated_at < stale_before:
                keys_to_drop.append(key)

        if not keys_to_drop:
            return False

        for key in keys_to_drop:
            self._conversation_refs.pop(key, None)
        self.logger.info(
            "Pruned %s stale/unsupported conversation refs (ttl=%s days)",
            len(keys_to_drop),
            ttl_days,
        )
        return True

    def _merge_refs_from_disk_locked(self) -> None:
        """Merge disk refs into memory to reduce lost updates across processes."""
        disk_refs = self._load_refs_from_disk()
        for key, disk_ref in disk_refs.items():
            mem_ref = self._conversation_refs.get(key)
            if mem_ref is None:
                self._conversation_refs[key] = disk_ref
                continue
            disk_ts = self._safe_float(disk_ref.updated_at) or 0.0
            mem_ts = self._safe_float(mem_ref.updated_at) or 0.0
            if disk_ts > mem_ts:
                self._conversation_refs[key] = disk_ref

    def _touch_conversation_ref(self, chat_id: str, *, persist: bool = False) -> None:
        """Refresh updated_at for an active ref to keep it from expiring while used."""
        with self._refs_guard:
            ref = self._conversation_refs.get(str(chat_id))
            if not ref:
                return
            now = time.time()
            prev = self._safe_float(ref.updated_at) or 0.0
            min_interval = max(0, int(self.config.ref_touch_interval_s))
            if min_interval > 0 and prev > 0 and now - prev < min_interval:
                return
            ref.updated_at = now
            if persist:
                self._save_refs_locked()

    def _write_json_atomically(self, path, data: dict[str, Any]) -> None:
        """Write refs JSON atomically to reduce corruption risk during crashes."""
        payload = json.dumps(data, indent=2)
        tmp_path: str | None = None
        try:
            fd, tmp_path = tempfile.mkstemp(
                dir=str(path.parent),
                prefix=f"{path.name}.",
                suffix=".tmp",
            )
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, path)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                with suppress(OSError):
                    os.unlink(tmp_path)

    def _save_refs_locked(self, *, prune: bool = True) -> None:
        """Persist conversation references (caller must hold _refs_guard)."""
        try:
            with self._refs_file_lock():
                self._merge_refs_from_disk_locked()
                if prune:
                    self._prune_conversation_refs()
                refs_data = {
                    key: {
                        "service_url": ref.service_url,
                        "conversation_id": ref.conversation_id,
                        "bot_id": ref.bot_id,
                        "activity_id": ref.activity_id,
                        "conversation_type": ref.conversation_type,
                        "tenant_id": ref.tenant_id,
                    }
                    for key, ref in self._conversation_refs.items()
                }
                refs_meta = {
                    key: {
                        "updated_at": self._safe_float(ref.updated_at),
                    }
                    for key, ref in self._conversation_refs.items()
                }
                self._write_json_atomically(self._refs_path, refs_data)
                self._write_json_atomically(self._refs_meta_path, refs_meta)
        except Exception as e:
            self.logger.warning("Failed to save conversation refs: %s", e)

    async def _get_access_token(self) -> str:
        """Fetch an access token for Bot Framework / Azure Bot auth."""

        now = time.time()
        if self._token and now < self._token_expires_at - 60:
            return self._token

        if not self._http:
            raise RuntimeError("MSTeams HTTP client not initialized")

        tenant = (self.config.tenant_id or "").strip() or "botframework.com"
        token_url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
        data = {
            "grant_type": "client_credentials",
            "client_id": self.config.app_id,
            "client_secret": self.config.app_password,
            "scope": "https://api.botframework.com/.default",
        }
        resp = await self._http.post(token_url, data=data)
        resp.raise_for_status()
        payload = resp.json()
        self._token = payload["access_token"]
        self._token_expires_at = now + int(payload.get("expires_in", 3600))
        return self._token
