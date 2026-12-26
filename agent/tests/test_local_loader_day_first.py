"""A date column without ``date_format`` is read in one day/month order."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
import yaml

import backtest.loaders.local_loader as local_loader


def _load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str, **options: str
) -> pd.DataFrame | None:
    """Load CSV ``text`` through a configured local source."""
    csv = tmp_path / "bars.csv"
    csv.write_text(text, encoding="utf-8")
    config = tmp_path / "config.yaml"
    source = {"symbol": "TEST", "type": "csv", "path": str(csv), **options}
    config.write_text(yaml.safe_dump({"sources": [source]}), encoding="utf-8")
    monkeypatch.setattr(local_loader, "_CONFIG_PATH", config)
    monkeypatch.setenv("VIBE_TRADING_DATA_CACHE", "0")
    loader = local_loader.DataLoader()
    return loader.fetch(["TEST"], "2024-01-01", "2024-12-31").get("TEST")


def _fetch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stamps: list[str], **options: str
) -> pd.DataFrame | None:
    """Load ``stamps`` as daily bars."""
    rows = "".join(f"{stamp},10,12,9,11,100\n" for stamp in stamps)
    text = "date,open,high,low,close,volume\n" + rows
    return _load(monkeypatch, tmp_path, text, **options)


@pytest.mark.parametrize("timestamp_basis", ["utc", "session_date"])
@pytest.mark.parametrize(
    "stamps",
    [
        ["02.01.2024", "03.01.2024", "15.01.2024"],
        ["02/01/2024", "03/01/2024", "15/01/2024"],
        ["2-1-2024", "3-1-2024", "15-1-2024"],
        ["02.01.24", "03.01.24", "15.01.24"],
    ],
)
def test_day_first_file_starting_on_an_early_day(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stamps: list[str],
    timestamp_basis: str,
) -> None:
    bars = _fetch(monkeypatch, tmp_path, stamps, timestamp_basis=timestamp_basis)

    assert bars is not None
    assert list(bars.index) == [
        pd.Timestamp("2024-01-02"),
        pd.Timestamp("2024-01-03"),
        pd.Timestamp("2024-01-15"),
    ]


def test_column_mixing_both_orders_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bars = _fetch(monkeypatch, tmp_path, ["15/01/2024", "01/16/2024"])

    assert bars is None
    assert "set date_format" in caplog.text


def test_ambiguous_column_stays_month_first_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bars = _fetch(monkeypatch, tmp_path, ["01/02/2024", "01/03/2024"])

    assert bars is not None
    assert list(bars.index) == [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")]
    assert "set date_format" in caplog.text


def test_unreadable_date_rows_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bars = _fetch(monkeypatch, tmp_path, ["2024-01-02", "Total", "2024-01-03"])

    assert bars is not None
    assert len(bars) == 2
    assert "dropped 1 row(s)" in caplog.text
    assert "Total" in caplog.text


@pytest.mark.parametrize("timestamp_basis", ["utc", "session_date"])
@pytest.mark.parametrize(
    ("stamps", "footer", "expected"),
    [
        # A day-first looking footer must not flip a month-first file.
        (["01/01/2024", "02/01/2024"], "31/01/2024 Export", ["01-01", "02-01"]),
        # ... nor make a good US file look contradictory.
        (["01/02/2024", "01/16/2024"], "31/01/2024 Export", ["01-02", "01-16"]),
    ],
)
def test_rows_without_prices_do_not_decide_the_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stamps: list[str],
    footer: str,
    expected: list[str],
    timestamp_basis: str,
) -> None:
    rows = "".join(f"{stamp},10,12,9,11,100\n" for stamp in stamps)
    text = f"date,open,high,low,close,volume\n{rows}{footer},,,,,\n"

    bars = _load(monkeypatch, tmp_path, text, timestamp_basis=timestamp_basis)

    assert bars is not None
    assert list(bars.index) == [pd.Timestamp(f"2024-{day}") for day in expected]


def test_units_row_above_the_bars_does_not_hide_day_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = (
        "date,open,high,low,close,volume\n"
        "DD.MM.YYYY,EUR,EUR,EUR,EUR,shares\n"
        "02.01.2024,10,12,9,11,100\n"
        "15.01.2024,10,12,9,11,100\n"
    )

    bars = _load(monkeypatch, tmp_path, text)

    assert bars is not None
    assert list(bars.index) == [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-15")]
