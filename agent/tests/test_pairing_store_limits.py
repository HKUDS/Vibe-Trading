"""Regression tests for SEC-35 (#2610) pairing store resource bounds.

Covers:
1. At most one active (non-expired) pending code per ``(channel, sender_id)``;
   repeated DMs return the existing active code without rewriting ``pairing.json``.
2. Global cap on total pending codes (expired entries are pruned first; once at
   cap, new senders receive ``None`` while existing active senders still receive
   their active code).
3. Stat-cached reads in ``pairing/store.py`` so repeated ``is_approved()`` calls
   do not re-parse ``pairing.json`` until the file changes on disk.
4. Graceful cap handling in ``BaseChannel``, ``SlackChannel``, and ``SignalChannel``.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from src.channels.base import BaseChannel
from src.channels.bus.events import OutboundMessage
from src.channels.bus.queue import MessageBus
from src.channels.pairing import PAIRING_CODE_META_KEY
from src.channels.pairing import store as pairing_store
from src.channels.signal import SignalChannel, SignalConfig


@pytest.fixture(autouse=True)
def _isolated_pairing_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    store_file = tmp_path / "pairing.json"
    monkeypatch.setattr(pairing_store, "_store_path", lambda: store_file)
    pairing_store._invalidate_cache()
    return store_file


class _DummyChannel(BaseChannel):
    name = "dummy"
    display_name = "Dummy"

    def __init__(self, allow_from: list[str] | None = None) -> None:
        super().__init__({"allow_from": allow_from or []}, MessageBus())
        self.sent: list[OutboundMessage] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def send(self, msg: OutboundMessage) -> None:
        self.sent.append(msg)


def test_generate_code_reuses_active_code_without_rewriting_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes = 0
    real_write = pairing_store._write_text_atomic

    def counting_write(path: Path, text: str) -> None:
        nonlocal writes
        writes += 1
        real_write(path, text)

    monkeypatch.setattr(pairing_store, "_write_text_atomic", counting_write)

    first = pairing_store.generate_code("telegram", "user-1")
    assert first is not None
    assert writes == 1

    for _ in range(20):
        again = pairing_store.generate_code("telegram", "user-1")
        assert again == first

    assert writes == 1
    assert len(pairing_store.list_pending()) == 1
    on_disk = json.loads((tmp_path / "pairing.json").read_text(encoding="utf-8"))
    assert list(on_disk["pending"].keys()) == [first]


def test_generate_code_reissues_after_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_700_000_000.0
    monkeypatch.setattr(pairing_store.time, "time", lambda: now)

    first = pairing_store.generate_code("telegram", "user-1", ttl=60)
    assert first is not None

    # Advance past expiry; a new code is issued and the expired one is pruned.
    now += 61.0
    second = pairing_store.generate_code("telegram", "user-1", ttl=60)
    assert second is not None
    assert second != first
    pending = pairing_store.list_pending()
    assert len(pending) == 1
    assert pending[0]["code"] == second


def test_generate_code_enforces_global_cap_and_prunes_expired_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pairing_store, "_MAX_PENDING_CODES", 3)
    now = 1_700_000_000.0
    monkeypatch.setattr(pairing_store.time, "time", lambda: now)

    c1 = pairing_store.generate_code("telegram", "u1", ttl=10)
    c2 = pairing_store.generate_code("telegram", "u2", ttl=100)
    c3 = pairing_store.generate_code("telegram", "u3", ttl=100)
    assert c1 and c2 and c3

    # At cap: new sender is rejected cleanly without modifying the store.
    assert pairing_store.generate_code("telegram", "u4", ttl=100) is None
    assert len(pairing_store.list_pending()) == 3

    # Existing active sender still receives their existing code even at cap.
    assert pairing_store.generate_code("telegram", "u2", ttl=100) == c2

    # Once u1's code expires, pruning frees a slot for u4.
    now += 15.0
    c4 = pairing_store.generate_code("telegram", "u4", ttl=100)
    assert c4 is not None
    pending_senders = {item["sender_id"] for item in pairing_store.list_pending()}
    assert pending_senders == {"u2", "u3", "u4"}


def test_generate_code_cap_holds_under_concurrent_flood(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pairing_store, "_MAX_PENDING_CODES", 10)
    results: list[str | None] = []
    lock = threading.Lock()

    def worker(idx: int) -> None:
        code = pairing_store.generate_code("telegram", f"flood-{idx}")
        with lock:
            results.append(code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    issued = [c for c in results if c is not None]
    assert len(issued) == 10
    assert len(pairing_store.list_pending()) == 10


def test_is_approved_uses_stat_cache_and_invalidates_on_external_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = pairing_store.generate_code("telegram", "alice")
    assert code is not None
    assert pairing_store.approve_code(code) == ("telegram", "alice")

    # Clear cache so the first read populates it from disk, then count json.load calls.
    pairing_store._invalidate_cache()
    loads = 0
    real_json_load = pairing_store.json.load

    def counting_load(*args: Any, **kwargs: Any) -> Any:
        nonlocal loads
        loads += 1
        return real_json_load(*args, **kwargs)

    monkeypatch.setattr(pairing_store.json, "load", counting_load)

    assert pairing_store.is_approved("telegram", "alice") is True
    assert loads == 1

    # Repeated checks hit the stat cache with zero JSON re-parsing.
    for _ in range(50):
        assert pairing_store.is_approved("telegram", "alice") is True
        assert pairing_store.is_approved("telegram", "bob") is False
    assert loads == 1

    # External atomic replacement (e.g., another process running CLI approve)
    # changes inode/mtime/size and invalidates the cache automatically.
    store_file = tmp_path / "pairing.json"
    external_tmp = tmp_path / "pairing.json.ext"
    external_tmp.write_text(
        json.dumps({"approved": {"telegram": ["alice", "bob"]}, "pending": {}}),
        encoding="utf-8",
    )
    os.replace(external_tmp, store_file)

    assert pairing_store.is_approved("telegram", "bob") is True
    assert loads == 2

    # Subsequent calls are cached again.
    assert pairing_store.is_approved("telegram", "bob") is True
    assert loads == 2

    # Deleting the file invalidates cache and returns False.
    store_file.unlink()
    assert pairing_store.is_approved("telegram", "bob") is False


def test_corrupted_non_dict_store_resets_cleanly(tmp_path: Path) -> None:
    store_file = tmp_path / "pairing.json"
    store_file.write_text('["not", "a", "dict"]', encoding="utf-8")

    assert pairing_store.is_approved("telegram", "alice") is False
    assert pairing_store.list_pending() == []


def test_expired_approve_and_deny_do_not_rewrite_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1_700_000_000.0
    monkeypatch.setattr(pairing_store.time, "time", lambda: now)

    code = pairing_store.generate_code("telegram", "alice", ttl=30)
    assert code is not None

    writes = 0
    real_write = pairing_store._write_text_atomic

    def counting_write(path: Path, text: str) -> None:
        nonlocal writes
        writes += 1
        real_write(path, text)

    monkeypatch.setattr(pairing_store, "_write_text_atomic", counting_write)

    now += 31.0
    assert pairing_store.approve_code(code) is None
    assert pairing_store.deny_code(code) is False
    assert writes == 0


def test_save_succeeds_and_invalidates_cache_when_post_write_stat_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the file vanishes right after atomic write, _save must not fail the mutation."""
    real_write = pairing_store._write_text_atomic

    def write_then_unlink(path: Path, text: str) -> None:
        real_write(path, text)
        path.unlink()

    monkeypatch.setattr(pairing_store, "_write_text_atomic", write_then_unlink)

    code = pairing_store.generate_code("telegram", "alice")
    assert code is not None
    assert pairing_store._CACHE_KEY is None
    assert pairing_store._CACHE_DATA is None


def test_non_finite_expires_at_is_treated_as_expired_and_pruned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Corrupted NaN/Inf expires_at in pairing.json must never be approved or pin a slot."""
    monkeypatch.setattr(pairing_store, "_MAX_PENDING_CODES", 1)
    store_file = tmp_path / "pairing.json"
    store_file.write_text(
        '{"approved": {}, "pending": {"BAD1-CODE": {"channel": "telegram", "sender_id": "eve", "expires_at": NaN}}}',
        encoding="utf-8",
    )

    assert pairing_store.approve_code("BAD1-CODE") is None
    assert pairing_store.deny_code("BAD1-CODE") is False
    assert pairing_store.list_pending() == []

    # NaN entry must be pruned so the single cap slot is reclaimed for a legitimate sender.
    fresh = pairing_store.generate_code("telegram", "alice")
    assert fresh is not None
    assert {item["sender_id"] for item in pairing_store.list_pending()} == {"alice"}


def test_base_channel_handles_pairing_cap_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pairing_store, "_MAX_PENDING_CODES", 1)

    async def scenario() -> None:
        channel = _DummyChannel(allow_from=["owner"])
        await channel._handle_message("stranger-1", "chat-1", "hi", is_dm=True)
        assert len(channel.sent) == 1
        first_code = channel.sent[0].metadata[PAIRING_CODE_META_KEY]

        # Repeat DM from stranger-1 reuses the same code.
        await channel._handle_message("stranger-1", "chat-1", "hello?", is_dm=True)
        assert len(channel.sent) == 2
        assert channel.sent[1].metadata[PAIRING_CODE_META_KEY] == first_code

        # New stranger when cap is full is dropped cleanly without crashing or sending None.
        await channel._handle_message("stranger-2", "chat-2", "flood", is_dm=True)
        assert len(channel.sent) == 2
        assert channel.bus.inbound.empty()

    asyncio.run(scenario())


def test_signal_channel_handles_pairing_cap_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pairing_store, "_MAX_PENDING_CODES", 1)

    async def scenario() -> None:
        config = SignalConfig(enabled=True, phone_number="+10000000000")
        config.dm.enabled = True
        config.dm.policy = "allowlist"
        config.dm.allow_from = ["+19990000000"]
        bus = MessageBus()
        channel = SignalChannel(config, bus)
        channel.send = AsyncMock()  # type: ignore[method-assign]
        channel._start_typing = AsyncMock()  # type: ignore[method-assign]

        def dm(number: str) -> dict[str, Any]:
            return {
                "envelope": {
                    "sourceNumber": number,
                    "sourceName": "User",
                    "dataMessage": {"message": "hi", "timestamp": 1},
                }
            }

        await channel._handle_receive_notification(dm("+15550001111"))
        assert channel.send.await_count == 1

        # Cap reached -> second distinct stranger does not trigger a send or crash.
        await channel._handle_receive_notification(dm("+15550002222"))
        assert channel.send.await_count == 1
        assert bus.inbound.empty()

    asyncio.run(scenario())


def test_slack_channel_handles_pairing_cap_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.slack_stubs import install_slack_stubs

    install_slack_stubs()
    from slack_sdk.socket_mode.request import SocketModeRequest
    from src.channels.slack import SlackChannel, SlackConfig

    monkeypatch.setattr(pairing_store, "_MAX_PENDING_CODES", 1)

    async def scenario() -> None:
        config = SlackConfig(enabled=True, bot_token="xoxb-test", app_token="xapp-test")
        config.dm.policy = "allowlist"
        config.dm.allow_from = ["U_OWNER"]
        channel = object.__new__(SlackChannel)
        channel.config = config
        channel._bot_user_id = None
        channel.logger = __import__("logging").getLogger("test.slack.cap")
        channel.send = AsyncMock()

        client = AsyncMock()

        def make_req(user: str, envelope_id: str) -> Any:
            return SocketModeRequest(
                type="events_api",
                envelope_id=envelope_id,
                payload={
                    "event": {
                        "type": "message",
                        "user": user,
                        "channel": "D123",
                        "channel_type": "im",
                        "text": "hello",
                    }
                },
            )

        await channel._on_socket_request(client, make_req("U_ONE", "env-1"))
        assert channel.send.await_count == 1

        # Cap reached -> second distinct stranger does not send a reply with None.
        await channel._on_socket_request(client, make_req("U_TWO", "env-2"))
        assert channel.send.await_count == 1

    asyncio.run(scenario())
