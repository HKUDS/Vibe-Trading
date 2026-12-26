"""Pruning needs acquisition and access times, not decoded market data."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.data_gateway import cache
from src.data_gateway.config import Config


def test_pruning_and_writes_do_not_parse_resident_chains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = cache.Cache(Config(cache_dir=tmp_path))
    store.put("chain", {"contracts": [{"strike": 100}]})
    loads = Mock(wraps=cache.json.loads)
    monkeypatch.setattr(
        cache, "json", SimpleNamespace(loads=loads, dumps=cache.json.dumps)
    )
    store.put("bars", {"close": 12})
    store.prune()
    loads.assert_not_called()

    # A real cache hit must still return an unshared, decoded payload.
    first = store.get("chain")
    assert first is not None
    first["payload"]["contracts"].clear()
    second = store.get("chain")
    assert second is not None
    assert second["payload"] == {"contracts": [{"strike": 100}]}
    assert loads.call_count == 2


@pytest.mark.parametrize("cold", [False, True])
def test_recent_access_does_not_renew_acquisition_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cold: bool
) -> None:
    wall, tick = 1000.0, 1.0
    clock = SimpleNamespace(time=lambda: wall, monotonic=lambda: tick)
    monkeypatch.setattr(cache, "time", clock)
    config = Config(cache_dir=tmp_path, stale_ttl=10, memory_idle=20)
    store = cache.Cache(config)
    store.put("bars", {"close": 12})
    wall += 10
    tick += 10
    if cold:
        store = cache.Cache(config)
    entry = store.get("bars")
    assert entry is not None and entry["stored_at"] == 1000
    store.prune_memory()
    assert store.stats()["memory_entries"] == 1
    wall += 0.1
    store.prune_memory()
    assert store.stats()["memory_bytes"] == 0
    assert store.get("bars") is None


def test_replacement_resets_age_but_idle_clock_is_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wall, tick = 1000.0, 1.0
    monkeypatch.setattr(
        cache, "time", SimpleNamespace(time=lambda: wall, monotonic=lambda: tick)
    )
    config = Config(cache_dir=tmp_path, entries=2, stale_ttl=10, memory_idle=5)
    store = cache.Cache(config)
    store.put("first", {"close": 12})
    store.put("second", {"close": 14})
    wall += 9
    tick += 4
    store.put("first", {"close": 15})
    store.put("third", {"close": 18})
    assert list(store.memory) == ["first", "third"]
    assert set(store.last_access) == set(store.memory)
    wall += 3
    tick += 4
    store.prune_memory()
    assert store.stats()["memory_entries"] == 2
    tick += 1
    store.prune_memory()
    assert not store.last_access
    assert store.stats()["memory_bytes"] == 0
