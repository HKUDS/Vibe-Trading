"""``invalid_bars`` drops or rejects bars that fail the OHLC invariants."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import yaml

import backtest.loaders.local_loader as local_loader
from backtest.loaders import base

# The middle bar has ``open`` a tick above ``high``: the shape an
# opening-auction print takes when the vendor's range covers only the
# continuous session.
AUCTION_ROWS: list[dict[str, Any]] = [
    {"date": "2024-01-02", "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2},
    {"date": "2024-01-03", "open": 10.6, "high": 10.5, "low": 9.9, "close": 10.1},
    {"date": "2024-01-04", "open": 10.1, "high": 10.4, "low": 9.7, "close": 10.3},
]
CLEAN_ROWS = [row for row in AUCTION_ROWS if row["date"] != "2024-01-03"]


def _bridge(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    top: str | None = None,
    source: str | None = None,
    rows: list[dict[str, Any]] | None = None,
) -> None:
    path = tmp_path / "bars.csv"
    frame = pd.DataFrame(rows or AUCTION_ROWS)
    frame["volume"] = 100
    frame.to_csv(path, index=False)
    entry: dict[str, Any] = {"symbol": "TEST.HK", "type": "csv", "path": str(path)}
    if source is not None:
        entry["invalid_bars"] = source
    config: dict[str, Any] = {"sources": [entry]}
    if top is not None:
        config["invalid_bars"] = top
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    monkeypatch.setattr(local_loader, "_CONFIG_PATH", config_path)


def _fetch() -> pd.DataFrame | None:
    return (
        local_loader.DataLoader()
        .fetch(["TEST.HK"], "2024-01-01", "2024-01-31")
        .get("TEST.HK")
    )


def test_default_drops_the_bar_so_existing_configs_are_unaffected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _bridge(monkeypatch, tmp_path)
    frame = _fetch()
    assert frame is not None
    assert len(frame) == len(AUCTION_ROWS) - 1


def test_raise_propagates_instead_of_dropping_the_symbol(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A symbol that silently goes missing is the quiet outcome ``raise`` rules out."""
    _bridge(monkeypatch, tmp_path, top="raise")
    with pytest.raises(local_loader.InvalidBarsError, match="TEST.HK") as info:
        _fetch()
    assert "violate OHLC invariants" in str(info.value)
    assert isinstance(info.value, ValueError)


def test_per_source_setting_overrides_the_top_level_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _bridge(monkeypatch, tmp_path, top="raise", source="drop")
    frame = _fetch()
    assert frame is not None
    assert len(frame) == len(AUCTION_ROWS) - 1


@pytest.mark.parametrize("value", ["raisee", "warn"])
def test_unknown_value_fails_instead_of_falling_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str
) -> None:
    """A misspelt ``raise`` must not quietly become ``drop``."""
    _bridge(monkeypatch, tmp_path, source=value, rows=CLEAN_ROWS)
    with pytest.raises(local_loader.InvalidBarsError, match=repr(value)):
        _fetch()


@pytest.mark.parametrize("policy", ["drop", "raise"])
def test_clean_file_returns_every_row_under_each_policy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, policy: str
) -> None:
    _bridge(monkeypatch, tmp_path, top=policy, rows=CLEAN_ROWS)
    frame = _fetch()
    assert frame is not None
    assert len(frame) == len(CLEAN_ROWS)


def test_default_policy_keeps_existing_cache_keys() -> None:
    """Upgrading must not invalidate every cached local source.

    The digest is the one ``main`` produced for this entry before
    ``invalid_bars`` existed.
    """
    entry = {"type": "csv", "path": "/x.csv"}
    assert local_loader._source_cache_identity(entry, "drop") == (
        "337503687d273954ff5fb4ac390f20ba259a3b2b21fd676df5ea3b808b39148d"
    )
    assert local_loader._source_cache_identity(entry) != (
        local_loader._source_cache_identity(entry, "raise")
    )


def test_cache_does_not_hide_invalid_bars_after_switching_to_raise(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A frame cached under ``drop`` must not satisfy a ``raise`` read."""
    monkeypatch.setattr(base, "loader_cache_enabled", lambda: True)
    monkeypatch.setattr(base, "loader_cache_root", lambda: tmp_path / "cache")

    _bridge(monkeypatch, tmp_path, top="drop")
    assert _fetch() is not None
    assert list((tmp_path / "cache").rglob("*.parquet")), "exercise the real cache"

    _bridge(monkeypatch, tmp_path, top="raise")
    with pytest.raises(local_loader.InvalidBarsError):
        _fetch()
