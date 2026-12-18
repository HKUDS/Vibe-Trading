"""API contracts for IM channel runtime controls."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

import api_server


class FakeSessionService:
    """SessionService placeholder for channel status tests."""


def _client(
    tmp_path: Path,
    monkeypatch,
    *,
    channels_config: dict[str, object] | None = None,
) -> TestClient:
    import src.channels.config as channel_config
    import src.channels.pairing.store as pairing_store

    config_path = tmp_path / "agent.json"
    config_path.write_text(
        json.dumps({"channels": channels_config or {}}),
        encoding="utf-8",
    )
    config = channel_config.load_channels_config(config_path)
    config.update(
        {
            "websocket": {"enabled": False, "allow_from": ["*"]},
            "telegram": {"enabled": False},
            "slack": {"enabled": True},
        }
    )

    monkeypatch.setattr(api_server, "_channel_runtime", None)
    monkeypatch.setattr(api_server, "_channel_bus", None)
    monkeypatch.setattr(api_server, "_channel_manager", None)
    monkeypatch.setattr(api_server, "_get_session_service", lambda: FakeSessionService())
    monkeypatch.setattr(channel_config, "load_channels_config", lambda: dict(config))
    monkeypatch.setattr(pairing_store, "_store_path", lambda: tmp_path / "pairing.json")
    return TestClient(api_server.app, client=("127.0.0.1", 50000))


def test_channels_status_reports_all_configured_adapters(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)

    response = client.get("/channels/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["running"] is False
    assert payload["channels"]["websocket"]["configured"] is True
    assert payload["channels"]["telegram"]["enabled"] is False
    assert payload["channels"]["slack"]["enabled"] is True
    assert "available" in payload["channels"]["slack"]
    assert payload["channels"]["email"]["delivery_target_label"] == "Recipient email address"
    assert payload["channels"]["email"]["delivery_target_kind"] == "email_address"
    assert payload["channels"]["email"]["delivery_target_input_type"] == "email"
    assert payload["channels"]["telegram"]["delivery_target_label"] == "Telegram chat"
    assert "reply_timeout_s" not in payload["channels"]
    assert "send_max_retries" not in payload["channels"]
    assert api_server._channel_runtime is not None
    assert api_server._channel_runtime.config.reply_timeout_s == 600.0


def test_channels_runtime_uses_configured_reply_timeout(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch, channels_config={"reply_timeout_s": 42})

    response = client.get("/channels/status")

    assert response.status_code == 200
    assert api_server._channel_runtime is not None
    assert api_server._channel_runtime.config.reply_timeout_s == 42


def test_channels_start_stop_are_controlled_runtime_actions(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)

    start = client.post("/channels/start")
    stop = client.post("/channels/stop")

    assert start.status_code == 200
    assert start.json()["status"] == "started"
    assert start.json()["running"] is True
    assert stop.status_code == 200
    assert stop.json()["status"] == "stopped"
    assert stop.json()["running"] is False


def test_channels_pairing_command_uses_shared_store(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)

    response = client.post(
        "/channels/pairing/command",
        json={"channel": "telegram", "command": "list"},
    )

    assert response.status_code == 200
    assert response.json()["channel"] == "telegram"
    assert "No pending pairing requests" in response.json()["reply"]


def test_cold_channel_reads_keep_health_responsive_and_share_runtime(tmp_path, monkeypatch):
    """Hold real discovery at its config read while other HTTP requests run."""
    import asyncio
    import threading

    import httpx

    from src.api import channels_config_routes, state
    from src.channels import config

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr("src.api.security._configured_api_key", lambda: "")
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    for module in (state, api_server):
        for name in ("_channel_runtime", "_channel_manager", "_channel_bus"):
            monkeypatch.setattr(module, name, None)
    monkeypatch.setattr(state, "_get_session_service", FakeSessionService)
    lock = asyncio.Lock()
    monkeypatch.setattr(state, "_channel_runtime_lock", lock)
    monkeypatch.setattr(channels_config_routes, "_runtime_lock", lock)
    original = config.load_channels_config
    transport = httpx.ASGITransport(app=api_server.app, client=("127.0.0.1", 50000))

    async def probe():
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            for path in ("/channels/status", "/channels/config"):
                started = asyncio.Event()
                release = threading.Event()
                calls = []

                def read():
                    calls.append(threading.get_ident())
                    loop.call_soon_threadsafe(started.set)
                    assert calls[-1] != loop_thread
                    assert release.wait(30)
                    return original()

                monkeypatch.setattr(config, "load_channels_config", read)
                first = asyncio.create_task(client.get(path))
                first.add_done_callback(lambda _: started.set())
                try:
                    await asyncio.wait_for(started.wait(), timeout=30)
                    other = asyncio.create_task(client.get("/channels/status"))
                    assert (await client.get("/live")).status_code == 200
                    assert not first.done()
                    if path == "/channels/status":
                        # A save that finished writing during the cold read
                        # must invalidate the pre-write instance, not defer it.
                        save = asyncio.create_task(channels_config_routes._hot_apply("email", {}))
                        await asyncio.sleep(0)
                        assert not save.done()
                finally:
                    release.set()
                    result = await first
                assert result.status_code == (await other).status_code == 200
                assert len(calls) == 1
                if path == "/channels/status":
                    assert await save == ("reset", None)
                    assert api_server._channel_runtime is None
                    monkeypatch.setattr(config, "load_channels_config", original)
                    assert (await client.get("/channels/status")).status_code == 200

    asyncio.run(probe())


def test_channel_discovery_does_not_import_chat_clients(tmp_path, monkeypatch):
    """Check a fresh interpreter even when the suite already imported both SDKs."""
    import os
    import subprocess
    import sys

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    subprocess.run(
        [
            sys.executable, "-c",
            """
import sys
from src.channels.registry import inspect_channel

for name, sdk in (("discord", "discord"), ("matrix", "nio")):
    status = inspect_channel(name)
    assert status.name == name
    assert sdk not in sys.modules, sdk
""",
        ],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        cwd=tmp_path,
        check=True,
    )


def test_missing_telegram_sdk_keeps_metadata_without_enabling_delivery(monkeypatch):
    import asyncio
    import importlib.util
    import sys

    import pytest

    from src.channels.registry import inspect_channel

    monkeypatch.setitem(sys.modules, "telegram", None)
    spec = importlib.util.find_spec("src.channels.telegram")
    adapter = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, adapter)
    spec.loader.exec_module(adapter)

    status = inspect_channel("telegram")
    assert not status.available
    assert status.delivery_target_label == "Telegram chat"
    assert status.delivery_target_kind == "chat"
    assert "vibe-trading-ai[telegram]" in status.install_hint
    channel = adapter.TelegramChannel({"enabled": True}, bus=None)
    with pytest.raises(RuntimeError, match="dependencies not installed"):
        asyncio.run(channel.start())
