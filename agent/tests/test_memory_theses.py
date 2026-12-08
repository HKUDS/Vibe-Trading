"""Theses: fetched entry price, fixed-horizon reviews with no lookahead, written once."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.memory import store as store_module
from src.memory import theses as theses_module
from src.memory.store import MemoryRefused, MemoryStore
from src.memory.theses import add_months, get_thesis, list_theses, review_theses, save_thesis

OPEN_DAY = date(2026, 1, 15)


def _daily(start: date, end: date, price) -> list[tuple[date, float]]:
    out, day = [], start
    while day <= end:
        if day.weekday() < 5:
            out.append((day, float(price(day))))
        day += timedelta(days=1)
    return out


def _fetcher(series: dict[str, list[tuple[date, float]]], calls: list | None = None):
    def fetch(symbol: str, start: date, end: date):
        if calls is not None:
            calls.append((symbol, start, end))
        # Deliberately returns bars past ``end``: the review must cut them itself.
        return [pair for pair in series.get(symbol, []) if pair[0] >= start], "fake"
    return fetch


@pytest.fixture()
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    monkeypatch.setattr(store_module, "utc_now", lambda: datetime(2026, 1, 15, 22, tzinfo=timezone.utc))
    monkeypatch.setattr(theses_module, "utc_now", lambda: datetime(2026, 1, 15, 22, tzinfo=timezone.utc))
    monkeypatch.setattr("backtest.benchmark.default_benchmark", lambda codes, market: "SPY")
    return MemoryStore(tmp_path / "memory")


def _series() -> dict[str, list[tuple[date, float]]]:
    # AAPL: 100 at open, +1 per calendar day afterwards; SPY: 400 flat, then 440 after month 1.
    start, end = date(2025, 12, 1), date(2026, 9, 30)
    return {
        "AAPL": _daily(start, end, lambda d: 100 if d <= OPEN_DAY else 100 + (d - OPEN_DAY).days),
        "SPY": _daily(start, end, lambda d: 400 if d <= add_months(OPEN_DAY, 1) else 440),
    }


def test_entry_price_is_fetched_not_given(store: MemoryStore) -> None:
    thesis = save_thesis(store, "aapl", "Services margin keeps rising.", "Services growth < 5% YoY.",
                         fetch=_fetcher(_series()))
    assert thesis.symbol == "AAPL"
    assert thesis.entry_price == 100 and thesis.entry_as_of == "2026-01-15"
    assert thesis.benchmark == "SPY" and thesis.benchmark_price == 400
    assert thesis.status == "open" and thesis.source == "agent"
    assert "AAPL" in store.index()


def test_no_close_means_no_thesis(store: MemoryStore) -> None:
    with pytest.raises(ValueError, match="observed entry price"):
        save_thesis(store, "AAPL", "r", "i", fetch=_fetcher({}))
    assert not list(store.theses_dir.glob("*.md"))


def test_review_uses_only_closes_up_to_each_horizon(store: MemoryStore) -> None:
    series = _series()
    save_thesis(store, "AAPL", "r", "i", fetch=_fetcher(series))
    today = add_months(OPEN_DAY, 3) + timedelta(days=10)
    rows = review_theses(store, today=today, fetch=_fetcher(series))
    assert [row.split("|")[1].strip() for row in rows] == ["1M", "3M"]

    one_month = add_months(OPEN_DAY, 1)  # 2026-02-15, a Sunday -> last close Friday 02-13
    expected_close = 100 + (date(2026, 2, 13) - OPEN_DAY).days
    first = get_thesis(store, "AAPL").reviews[0]
    assert first.startswith(f"| 1M | 2026-02-13 | {(expected_close / 100 - 1) * 100:+.2f}% |")
    assert one_month.weekday() == 6
    # SPY is still 400 on the horizon: a lookahead would read 440 (+10%).
    assert "SPY +0.00%" in first


def test_reviews_are_written_once(store: MemoryStore) -> None:
    series = _series()
    save_thesis(store, "AAPL", "r", "i", fetch=_fetcher(series))
    today = add_months(OPEN_DAY, 1) + timedelta(days=3)
    assert len(review_theses(store, today=today, fetch=_fetcher(series))) == 1
    calls: list = []
    assert review_theses(store, today=today, fetch=_fetcher(series, calls)) == []
    assert calls == []
    assert len(get_thesis(store, "AAPL").reviews) == 1


def test_nothing_is_due_before_the_horizon(store: MemoryStore) -> None:
    series = _series()
    save_thesis(store, "AAPL", "r", "i", fetch=_fetcher(series))
    day_before = add_months(OPEN_DAY, 1) - timedelta(days=1)
    assert get_thesis(store, "AAPL").due(day_before) == []
    assert review_theses(store, today=day_before, fetch=_fetcher(series)) == []
    assert get_thesis(store, "AAPL").due(add_months(OPEN_DAY, 1)) == [1]


def test_closed_thesis_is_not_reviewed_and_update_keeps_entry(store: MemoryStore) -> None:
    series = _series()
    save_thesis(store, "AAPL", "r", "i", fetch=_fetcher(series))
    updated = save_thesis(store, "AAPL", "new reason", "new invalidation", status="closed", fetch=_fetcher({}))
    assert updated.entry_price == 100 and updated.reason == "new reason" and updated.status == "closed"
    assert review_theses(store, today=add_months(OPEN_DAY, 6), fetch=_fetcher(series)) == []


def test_agent_cannot_change_a_user_thesis(store: MemoryStore) -> None:
    series = _series()
    thesis = save_thesis(store, "AAPL", "r", "i", source="user", fetch=_fetcher(series))
    with pytest.raises(MemoryRefused):
        save_thesis(store, "AAPL", "agent reason", "i", fetch=_fetcher(series))
    assert get_thesis(store, "AAPL").reason == "r"
    assert thesis.user_owned


def test_secret_in_thesis_is_refused(store: MemoryStore) -> None:
    with pytest.raises(MemoryRefused):
        save_thesis(store, "AAPL", "key sk-proj-abcdefghijklmnopqrstuvwxyz0123456789", "i",
                    fetch=_fetcher(_series()))
    assert list_theses(store) == []


def test_add_months_clamps_to_month_end() -> None:
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 11, 30), 3) == date(2027, 2, 28)


def test_bare_ticker_finds_its_only_listing(store: MemoryStore) -> None:
    (store.theses_dir / "AAPL.US.md").write_text("---\nsymbol: AAPL.US\nopened_at: 2026-01-02\n---\n\nx\n", encoding="utf-8")
    assert get_thesis(store, "aapl").symbol == "AAPL.US"
    (store.theses_dir / "AAPL.MX.md").write_text("---\nsymbol: AAPL.MX\nopened_at: 2026-01-02\n---\n\nx\n", encoding="utf-8")
    assert get_thesis(store, "AAPL") is None
