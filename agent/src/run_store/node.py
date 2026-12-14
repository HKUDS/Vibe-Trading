"""Deadline and parent cancellation for Desk work."""

import threading
import time
from typing import Protocol


class _CancellationSignal(Protocol):
    def is_set(self) -> bool: ...

    def wait(self, timeout: float | None = None) -> bool: ...


class NodeStop(threading.Event):
    """Combine the scheduler's stop signal with a private node deadline.

    Args:
        parent: Optional scheduler cancellation signal.
        seconds: Node time budget in seconds from construction.
    """

    def __init__(self, parent: _CancellationSignal | None, seconds: float):
        super().__init__()
        self.parent = parent
        self.started = time.monotonic()
        self.deadline = self.started + seconds

    def is_set(self) -> bool:
        """Check whether the node should stop.

        Returns:
            True if the local event or parent signal is set or the node deadline has expired.
        """
        return super().is_set() or (self.parent is not None and self.parent.is_set()) or self.expired

    @property
    def expired(self) -> bool:
        """Check whether the node deadline has elapsed.

        Returns:
            True once the monotonic clock reaches the node deadline.
        """
        return time.monotonic() >= self.deadline

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for a node stop signal or the caller's timeout.

        Args:
            timeout: Maximum additional seconds to wait. None waits up to the node deadline.

        Returns:
            True if the local event or parent signal was set or the node deadline expired by the
            time the wait ended.
        """
        end = self.deadline if timeout is None else min(self.deadline, time.monotonic() + timeout)
        while not self.is_set():
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            super().wait(min(remaining, 0.05))
        return self.is_set()
