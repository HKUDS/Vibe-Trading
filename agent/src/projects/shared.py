"""One project store per runtime root for the process.

Tools, the backtest bench hook, adaptation and the catalog all open the store
here, so they share one index connection. Tests that move the runtime root
(``VIBE_TRADING_HOME``) get a fresh store for the new root.
"""

from __future__ import annotations

import threading

from .store import ProjectStore, default_root

_stores: dict[str, ProjectStore] = {}
_lock = threading.Lock()


def get_store() -> ProjectStore:
    """Return the process's store for the current runtime root.

    Returns:
        The shared :class:`ProjectStore`.
    """
    root = default_root().resolve()
    key = str(root)
    with _lock:
        store = _stores.get(key)
        if store is None or not store.root.exists():
            store = _stores[key] = ProjectStore(root)
        return store


def reset() -> None:
    """Close and forget every shared store (tests that remove a root)."""
    with _lock:
        for store in _stores.values():
            store.close()
        _stores.clear()
