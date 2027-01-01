"""Cross-client invalidation carries no thread content or session identifiers."""

import asyncio
from types import SimpleNamespace

from src.api.session_actions import _notify_session_list
from src.api.session_reads import _session_list_changes
from src.session.events import EventBus


def test_list_changes_subscribe_before_snapshot_and_detach_on_close():
    async def exercise():
        bus = EventBus(heartbeat_interval_s=0.05)
        stream = _session_list_changes(bus)
        refresh = "event: sessions.changed\ndata: {}\n\n"
        heartbeat = "event: heartbeat\ndata: {}\n\n"
        assert await anext(stream) == refresh
        try:
            # A change between the first notification and reading the list
            # must be observed. Streaming tokens must not trigger full reads.
            bus.emit("private", "session.created", {"title": "private"})
            bus.emit("private", "message.received", {"content": "private"})
            assert await anext(stream) == refresh
            bus.emit("private", "item.delta", {"text": "private"})
            assert await anext(stream) == heartbeat
            await asyncio.to_thread(bus.emit, "private", "run.completed")
            assert await anext(stream) == refresh
            _notify_session_list(SimpleNamespace(event_bus=bus))
            assert await anext(stream) == refresh
        finally:
            await stream.aclose()
        assert not bus._listeners
        # A reconnect has no cursor and always asks for the current list.
        resumed = _session_list_changes(bus)
        assert await anext(resumed) == refresh
        await resumed.aclose()

    asyncio.run(exercise())
