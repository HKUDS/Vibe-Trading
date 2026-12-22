"""A cold gateway reader should see one complete version throughout refresh."""

import os
from pathlib import Path

import pytest

from src.data_gateway import cache
from src.data_gateway.config import Config
from tests.module_os_helpers import patch_module_os


def _payload(store: cache.Cache, key: str) -> object:
    entry = store.get(key)
    assert entry is not None
    return entry["payload"]


def test_old_snapshot_remains_readable_until_replacement(
    tmp_path: Path, monkeypatch
) -> None:
    config = Config(cache_dir=tmp_path, memory_bytes=0, entries=1)
    writer = cache.Cache(config)
    reader = cache.Cache(config)
    writer.put("bars", {"close": 101})
    original = reader.get("bars")
    assert original is not None
    observed = []

    def inspect_and_replace(source: Path, destination: Path) -> None:
        observed.append(reader.get("bars"))
        os.replace(source, destination)

    patch_module_os(monkeypatch, cache, replace=inspect_and_replace)
    writer.put("bars", {"close": 105})
    assert observed == [original]
    assert _payload(reader, "bars") == {"close": 105}
    assert writer.stats()["disk_entries"] == 1


def test_failed_refresh_preserves_the_previous_disk_entry(
    tmp_path: Path, monkeypatch
) -> None:
    config = Config(cache_dir=tmp_path)
    writer = cache.Cache(config)
    writer.put("bars", {"close": 101})
    original = writer.get("bars")
    assert original is not None

    def fail(source: Path, destination: Path) -> None:
        raise OSError("disk unavailable")

    patch_module_os(monkeypatch, cache, replace=fail)
    with pytest.raises(OSError, match="disk unavailable"):
        writer.put("bars", {"close": 105})
    assert not list(tmp_path.glob("*.tmp"))
    assert cache.Cache(config).get("bars") == original
    assert _payload(writer, "bars") == {"close": 105}


def test_refresh_does_not_count_the_old_version_against_the_budget(
    tmp_path: Path,
) -> None:
    config = Config(cache_dir=tmp_path, entries=2, disk_bytes=160, memory_bytes=0)
    writer = cache.Cache(config)
    writer.put("one", {"close": 101})
    writer.put("two", {"close": 102})
    writer.put("one", {"close": 103})
    reader = cache.Cache(config)
    assert _payload(reader, "one") == {"close": 103}
    assert _payload(reader, "two") == {"close": 102}
    assert reader.stats()["disk_bytes"] <= config.disk_bytes


def test_memory_only_refresh_does_not_evict_an_unrelated_symbol(tmp_path: Path) -> None:
    config = Config(cache_dir=tmp_path, disk_bytes=160, entry_bytes=1024)
    writer = cache.Cache(config)
    writer.put("one", {"close": 101})
    writer.put("two", {"close": 102})
    larger = {"history": "x" * 200}
    writer.put("one", larger)
    assert _payload(writer, "one") == larger
    reader = cache.Cache(config)
    assert reader.get("one") is None
    assert _payload(reader, "two") == {"close": 102}
