"""A broker row without a clock must not make the whole journal undatable."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.config.accessor import get_env_config
from src.tools.path_utils import FileRoots
from src.tools.trade_journal_tool import analyze_trade_journal

_FUTU = "Date,Time,Symbol,Side,Quantity,Price,Amount,Commission"
_EASTMONEY = "成交日期,成交时间,股票代码,买卖标志,成交数量,成交均价,成交金额,佣金"


def _profile(path: Path, header: str, rows: list[str]) -> dict:
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    roots = FileRoots.from_config(get_env_config().api)
    return json.loads(analyze_trade_journal(str(path), "profile", roots=roots))


@pytest.mark.parametrize("dividend_first", [False, True])
@pytest.mark.parametrize(
    ("header", "rows"),
    [
        (
            _FUTU,
            [
                "2026-01-02,10:00:00,AAPL,Buy,10,180,1800,1",
                "2026-01-10,,AAPL,Dividend,,,25.5,",
                "2026-01-20,10:30:00,AAPL,Sell,10,190,1900,1",
            ],
        ),
        (
            _FUTU,
            [
                "2026/01/02,10:00,AAPL,Buy,10,180,1800,1",
                "2026/01/10,,AAPL,Dividend,,,25.5,",
                "2026/01/20,10:30:15,AAPL,Sell,10,190,1900,1",
            ],
        ),
        (
            _EASTMONEY,
            [
                "20260102,10:00:00,600519,B,100,10,1000,1",
                "20260110,,600519,红利入账,,,25.5,",
                "20260120,10:30:00,600519,S,100,11,1100,1",
            ],
        ),
    ],
)
def test_dividend_without_a_clock_keeps_the_journal_readable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    header: str,
    rows: list[str],
    dividend_first: bool,
) -> None:
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_FILE_ROOTS", str(tmp_path))
    if dividend_first:
        rows = [rows[1], rows[0], rows[2]]

    result = _profile(tmp_path / "journal.csv", header, rows)

    assert result["status"] == "ok", result
    assert result["date_range"] == "2026-01-02 ~ 2026-01-20"
    profile = result["profile"]
    assert profile["total_roundtrips"] == 1
    assert profile["total_dividends"] == 25.5
    assert profile["total_pnl"] == 123.5


@pytest.mark.parametrize(
    ("header", "row"),
    [
        (_FUTU, ",10:00:00,AAPL,Buy,10,180,1800,1"),
        (_FUTU, ",,AAPL,Buy,10,180,1800,1"),
        (_EASTMONEY, ",10:00:00,600519,B,100,10,1000,1"),
        (_EASTMONEY, ",,600519,B,100,10,1000,1"),
    ],
)
def test_a_missing_date_is_still_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, header: str, row: str
) -> None:
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_FILE_ROOTS", str(tmp_path))
    dated = {
        _FUTU: "2026-01-02,10:00:00,AAPL,Buy,10,180,1800,1",
        _EASTMONEY: "20260102,10:00:00,600519,B,100,10,1000,1",
    }[header]

    result = _profile(tmp_path / "journal.csv", header, [dated, row])

    assert result["status"] == "error"
    assert "missing or invalid dates" in result["error"]
