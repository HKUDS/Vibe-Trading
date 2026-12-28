"""History-panel import keeps each chunk's own provider provenance."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.data_gateway import history_store
from src.projects import panel_feed


def _entry(source, start, end, currency="USD"):
    return dict(
        source=source,
        start_date=start,
        end_date=end,
        quote_currency=currency,
        volume_unit="shares",
        adjustment="raw",
    )


def _row(day):
    return dict(symbol="AAA.US", time=day + "T00:00:00", open=1, high=2, low=1, close=2, volume=100)


def _page(rows, entries, next_offset=None):
    return dict(interval="1d", rows=rows, provenance={"AAA.US": entries}, next_offset=next_offset)


def _import(monkeypatch, pages):
    class Store:
        def read(self, job, offset):
            return pages[offset]

    monkeypatch.setattr(history_store, "get_history_store", lambda: Store())
    monkeypatch.setattr(
        panel_feed,
        "session",
        lambda market, day: SimpleNamespace(closes=datetime(2026, 1, 5, tzinfo=timezone.utc)),
    )
    at = datetime(2026, 2, 1, tzinfo=timezone.utc)
    return list(panel_feed.history("job-1", {"AAA.US": "security-1"}, "published", at))


def test_mixed_provider_chunks_on_one_page_keep_their_own_source(monkeypatch):
    records = _import(
        monkeypatch,
        {
            0: _page(
                [_row("2026-01-02"), _row("2026-01-05")],
                [_entry("sina", "2026-01-01", "2026-01-02"), _entry("alphavantage", "2026-01-05", "2026-01-06")],
            )
        },
    )
    assert [record.source for record in records] == ["sina", "alphavantage"]


def test_row_without_matching_chunk_provenance_fails_closed(monkeypatch):
    with pytest.raises(ValueError, match="no matching chunk provenance"):
        _import(monkeypatch, {0: _page([_row("2026-01-03")], [_entry("sina", "2026-01-01", "2026-01-02")])})


def test_row_matching_conflicting_chunks_fails_closed(monkeypatch):
    with pytest.raises(ValueError, match="conflicting chunk provenance"):
        _import(
            monkeypatch,
            {
                0: _page(
                    [_row("2026-01-02")],
                    [_entry("sina", "2026-01-01", "2026-01-02"), _entry("alphavantage", "2026-01-01", "2026-01-02")],
                )
            },
        )


def test_second_chunk_metadata_is_validated_against_its_own_rows(monkeypatch):
    with pytest.raises(ValueError, match="raw US history"):
        _import(
            monkeypatch,
            {
                0: _page(
                    [_row("2026-01-02"), _row("2026-01-05")],
                    [
                        _entry("sina", "2026-01-01", "2026-01-02"),
                        _entry("alphavantage", "2026-01-05", "2026-01-06", currency="EUR"),
                    ],
                )
            },
        )
