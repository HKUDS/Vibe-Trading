"""The API owns outbound delivery. Independent workers never start chat clients."""

from __future__ import annotations

import asyncio
from importlib.util import find_spec
import hashlib
import json
import logging
import sqlite3
import time

from src.channels.bus.events import OutboundMessage
from src.config.loader import load_agent_config
from src.channels.delivery import DIRECT, SMTP_REQUIREMENTS, DeliveryFailure, configured_field, send_direct, valid_address
from src.channels.registry import _enabled_flag, _section_enabled
from src.channels.targets import list_delivery_targets, resolve_delivery_target
from src.notifications import briefings, sources, store
from src.notifications.policy import bind, recipient_key
from src.notifications.templates import render
from src.scheduling.kernel import SchedulerKernel

log = logging.getLogger(__name__)


def _revoked(rows):
    revoked = set()
    for item in rows:
        try:
            if not sources.current(item):
                revoked.add(item["id"])
            elif item["source"] == "scheduled" and item["scope"] != "briefing":
                briefings.resolve_job(item, json.loads(item["detail"]))
        except DeliveryFailure as exc:
            if exc.code != "revoked":
                raise
            revoked.add(item["id"])
    return revoked


def _destination(row, detail):
    target, paused = briefings.resolve_job(row, detail) if row["scope"] == "briefing" else (None, False)
    # Authorize and select credentials from one validated settings snapshot.
    try:
        channels = load_agent_config(strict=True, required=True).channels
    except ValueError:
        raise DeliveryFailure("not_ready") from None
    if row["ref"]:
        try:
            target = resolve_delivery_target(row["ref"], channels=channels)
        except ValueError:
            raise DeliveryFailure("revoked") from None
    if not target or bind(target) != row["binding"] or not target.target:
        raise DeliveryFailure("revoked")
    section = channels.model_dump(mode="json", by_alias=False).get(target.channel, {})
    # Revocation wins even when the job was paused before the event was routed.
    if paused or not isinstance(section, dict) or (not target.send_only and not _section_enabled(section)):
        raise DeliveryFailure("not_ready")
    aliases = set()
    if target.channel == "email" and row["scope"] not in ("test", "briefing"):
        aliases = {
            bind(other) for other in list_delivery_targets(channels=channels)
            if other.target != target.target and recipient_key(other) == recipient_key(target)
        }
    return target, section, aliases


def _prepare(rows, reader):
    row = rows[0]
    detail = json.loads(row["detail"])
    metadata = {}
    if row["channel"] == "email":
        metadata = {"force_send": True, "subject": "Vibe-Trading"}
    text = None
    try:
        if row["scope"] == "briefing":
            # A session read can outlive its lease or an operator's consent.
            # Check both before accessing private content and again before I/O.
            _destination(row, detail)
            text = briefings.read_text(detail, reader)
            b = detail["briefing"]
            if b["format"]:
                metadata.update(delivery_format=b["format"], protect_pdf=b["protected"])
        revoked = _revoked(rows)
        target, section, aliases = _destination(row, detail)
    except (sqlite3.Error, OSError):
        # A source store can be unavailable even while the outbox is healthy.
        store.finish(row, error=DeliveryFailure("source_unavailable"), preparing=True)
        return None
    except DeliveryFailure as exc:
        store.finish(row, error=exc, preparing=True)
        return None

    batch = store.begin(rows, revoked, aliases=aliases)
    if not batch:
        return None
    eligible, language = batch
    if text is None:
        text = render(eligible, language)
    msg = OutboundMessage(target.channel, target.target, text, metadata=metadata)
    return eligible[0], msg, target.send_only, section


class NotificationService:
    """Wakeable sender with a single local owner and transactional cross-host claims."""

    def __init__(self, adapter, reader):
        self.adapter = adapter
        self.reader = reader
        self.results = sources.Results()
        self.kernel = SchedulerKernel(tick_interval_ms=5000, on_tick=self.tick, task_name="notifications")
        self.last_pass = None
        self.confirmed_tests: dict[str, str] = {}

    def _collect(self):
        self.results.collect()
        backlog = store.route() or self.results.backlog
        return store.claim(time.time(), defer_digest=backlog), backlog

    async def tick(self, _now=None):
        """Recover durable results and drain independent channels concurrently.

        Args:
            _now: Unused kernel clock in milliseconds.
        """
        try:
            batches, backlog = await asyncio.to_thread(self._collect)
            await asyncio.gather(*(self._dispatch(rows) for rows in batches))
        except Exception:
            self.results.errors.add("outbox")
            log.warning("Notification queue unavailable")
            return
        self.last_pass = time.time()
        if batches or backlog:
            self.kernel.request_wake()

    def _delivery_adapter(self, channel, direct, section):
        if direct and channel in DIRECT:
            return None
        if not _section_enabled(section):
            raise DeliveryFailure("not_ready")
        adapter = self.adapter(channel)
        if not adapter or not adapter.is_running or not getattr(adapter, "delivery_ready", True):
            raise DeliveryFailure("not_ready")
        # Listener-backed sends use the running client's credentials. Mail
        # opens a fresh SMTP connection from the current section below.
        fields = {
            "telegram": ("token", "proxy"),
            "discord": ("token", "proxy", "proxy_username", "proxy_password"),
            "feishu": ("app_id", "app_secret", "domain"),
        }.get(channel, ())
        config = getattr(adapter, "config", None)
        for field in fields:
            default = "feishu" if field == "domain" else ""
            active = getattr(config, field, None) or default
            if active != (section.get(field) or default):
                raise DeliveryFailure("not_ready")
        return adapter

    async def _dispatch(self, rows):
        prepared = await asyncio.to_thread(_prepare, rows, self.reader)
        if not prepared:
            return
        row, msg, direct, section = prepared
        testing = row["source"] == "test"
        if testing:
            self.confirmed_tests.pop(row["ref"], None)
        try:
            async with asyncio.timeout(90):
                adapter = self._delivery_adapter(msg.channel, direct, section)
                # Read the current mail consent and PDF settings even when
                # an older inbound IMAP session is still running.
                if adapter is None or msg.channel == "email":
                    receipt = await send_direct(msg, section)
                else:
                    receipt = await adapter.send_with_receipt(msg)
        except DeliveryFailure as exc:
            await asyncio.to_thread(store.finish, row, error=exc)
        except TimeoutError:
            confirmed = msg.metadata.get("_confirmed_parts", 0)
            error = DeliveryFailure("partial" if confirmed else "unknown", confirmed=confirmed)
            await asyncio.to_thread(store.finish, row, error=error)
        except Exception:
            log.warning("Unconfirmed notification %s", row["id"])
            await asyncio.to_thread(store.finish, row, error=DeliveryFailure("unknown"))
        else:
            accepted = await asyncio.to_thread(store.finish, row, receipt=receipt)
            if testing and accepted:
                self.confirmed_tests[row["ref"]] = _test_identity(row["binding"], section, direct)


_owner: NotificationService | None = None


def start(adapter, reader):
    """Start the existing API host's sender without enabling IM listeners.

    Args:
        adapter: Lookup of an already-running channel.
        reader: First-turn scheduled briefing reader.
    """
    global _owner
    if _owner is None:
        _owner = NotificationService(adapter, reader)
        _owner.kernel.start()


async def stop():
    """Drain the sender before closing its channels."""
    global _owner
    if _owner is not None:
        await _owner.kernel.stop()
        _owner = None


def wake():
    """Promptly process owner-initiated tests and retries."""
    if _owner:
        _owner.kernel.request_wake()


def _test_identity(binding, section, direct):
    # Ephemeral proof only. Never store or expose a credential fingerprint.
    return hashlib.sha256(json.dumps([binding, section, direct], sort_keys=True, default=str).encode()).hexdigest()


def route_issue(target, config):
    """Check locally required credentials, consent, address and SDK.

    Args:
        target: Currently authorized destination.
        config: Effective configuration of its channel.

    Returns:
        A setup issue and reason, or None when the local prerequisites exist.
    """
    name = target.channel
    if not isinstance(config, dict) or not valid_address(name, target.target) or (
        not target.send_only and not _section_enabled(config)
    ):
        return "incomplete", "target_not_ready"
    if name == "email" and (
        not _enabled_flag(config.get("consent_granted")) or not all(configured_field(config.get(k)) for k in SMTP_REQUIREMENTS)
    ):
        return "incomplete", "mail_credentials_or_consent_required"
    if name in ("telegram", "discord") and not configured_field(config.get("token")):
        return "incomplete", "channel_token_required"
    if name == "feishu":
        if not all(configured_field(config.get(k)) for k in ("app_id", "app_secret")):
            return "incomplete", "channel_credentials_required"
        if find_spec("lark_oapi") is None:
            return "dependency", "sdk_missing"
    if (name == "telegram" or (name == "discord" and not target.send_only)) and find_spec(name) is None:
        return "dependency", "sdk_missing"
    return None


def route_ready(target, section):
    """Check the same local transport conditions as dispatch, without sending.

    Args:
        target: Currently authorized destination.
        section: Effective channel configuration.

    Returns:
        Whether the local sender has the required adapter or direct transport.
    """
    if _owner is None or route_issue(target, section):
        return False
    try:
        _owner._delivery_adapter(target.channel, target.send_only, section)
    except DeliveryFailure:
        return False
    return True


def test_confirmed(target, section):
    """Check test acceptance for the same destination and channel settings.

    Args:
        target: Currently authorized destination.
        section: Effective channel configuration.

    Returns:
        Whether this sender observed acceptance since startup.
    """
    return bool(
        _owner and route_ready(target, section)
        and _owner.confirmed_tests.get(target.ref) == _test_identity(bind(target), section, target.send_only)
    )


def status():
    """Return sender health without credentials.

    Returns:
        Host liveness, last successful pass and unreadable sources.
    """
    return dict(
        online=bool(_owner and _owner.kernel.is_running),
        last_pass=_owner.last_pass if _owner else None,
        errors=sorted(_owner.results.errors) if _owner else [],
    )
