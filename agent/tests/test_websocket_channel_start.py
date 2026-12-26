"""The WebSocket channel must start: its logger symbol is a Logger, not a factory."""

from __future__ import annotations

import asyncio
import logging

from src.channels.websocket import WebSocketChannel
from src.channelsui.websocket_logging import websockets_server_logger
from src.channelsui.gateway_services import build_gateway_services


def test_websockets_server_logger_is_a_logger_not_a_factory():
    # the channel passes this object straight to websockets' logger= kwarg;
    # calling it used to raise TypeError before start() bound anything
    assert isinstance(websockets_server_logger, logging.Logger)


def test_websocket_channel_starts_on_a_unix_socket():
    from src.channels.bus.queue import MessageBus

    # macOS caps unix socket paths at 104 chars, so keep it short
    import tempfile
    import uuid as _uuid

    sock = f"{tempfile.gettempdir()}/vt-{_uuid.uuid4().hex[:8]}.sock"
    channel = WebSocketChannel(
        {
            "enabled": True,
            "unix_socket_path": sock,
            "path": "/ws",
            "host": "127.0.0.1",
            "port": 0,
        },
        MessageBus(),
        gateway=build_gateway_services(),
    )

    async def run():
        task = asyncio.create_task(channel.start())
        await asyncio.sleep(0.5)
        # start() reaches the serve loop: no TypeError from the logger line,
        # the task is alive and the channel reports running
        assert not task.done() or task.exception() is None
        assert channel.is_running
        await channel.stop()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(run())


def test_websocket_only_buffers_active_streams_and_preserves_turn_metadata(tmp_path):
    import json

    from src.channels.bus.queue import MessageBus

    class Client:
        def __init__(self):
            self.frames = []

        async def send(self, raw):
            self.frames.append(json.loads(raw))

    async def run():
        bus = MessageBus()
        gateway = build_gateway_services(workspace_path=tmp_path)
        channel = WebSocketChannel({"allow_from": ["client"]}, bus, gateway=gateway)
        client, peer = Client(), Client()
        for kind, detail in (
            ("fork_chat", "fork_chat is not available in this runtime"),
            ("transcribe_audio", "audio transcription is not configured"),
        ):
            await channel._dispatch_envelope(client, "client", {"type": kind, "chat_id": "one"})
            assert client.frames[-1]["event"] == "error"
            assert client.frames[-1]["detail"] == detail
        for path, event in ((tmp_path / "research", "session_updated"), (tmp_path.parent, "error")):
            await channel._dispatch_envelope(client, "client", {
                "type": "set_workspace_scope", "chat_id": "one", "workspace_scope": {"root": str(path)},
            })
            assert client.frames[-1]["event"] == event
        assert client.frames[-1]["detail"] == "workspace_scope_rejected"
        assert gateway.workspaces.resolve({}, "one").root == str((tmp_path / "research").resolve())
        await channel._dispatch_envelope(client, "client", {
            "type": "message", "chat_id": "one", "content": "hello", "webui": True, "turn_id": "t1",
        })
        message = await asyncio.wait_for(bus.consume_inbound(), timeout=2)
        assert message.content == "hello"
        assert message.metadata["turn_id"] == "t1"
        assert not hasattr(gateway, "transcripts")
        channel._attach(peer, "one")
        channel._attach(peer, "two")
        await channel.send_delta("absent", "ignored")
        await channel.send_delta("one", "part", {"_stream_id": "a"})
        await channel.send_delta("two", "other")
        channel._cleanup_connection(client)
        await channel.send_delta("one", "!", {"_stream_id": "a", "_stream_end": True})
        assert peer.frames[-1]["text"] == "part!"
        await channel.send_delta("one", "interrupted")
        await channel.send_turn_end("one")
        assert channel._stream_text_buffers == {("two", ""): ["other"]}
        channel._cleanup_connection(peer)
        assert not channel._stream_text_buffers

    asyncio.run(run())


def test_workspace_scope_client_cannot_loosen_restriction(tmp_path):
    from src.channelsui.gateway_services import WorkspaceService

    for value in (False, "false", 0, None):
        locked = WorkspaceService(workspace_path=tmp_path, default_restrict_to_workspace=True)
        env = {"workspace_scope": {"root": str(tmp_path), "restrict_to_workspace": value}}
        assert locked.resolve(env).restrict_to_workspace is True
    open_ = WorkspaceService(workspace_path=tmp_path, default_restrict_to_workspace=False)
    for value in (True, False):
        env = {"workspace_scope": {"root": str(tmp_path), "restrict_to_workspace": value}}
        assert open_.resolve(env).restrict_to_workspace is value
