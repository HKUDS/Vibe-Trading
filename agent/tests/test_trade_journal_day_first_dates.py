"""One generic journal column must be read in one day/month order."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.config.accessor import get_env_config
from src.tools.path_utils import FileRoots
from src.tools.trade_journal_parsers import parse_file
from src.tools.trade_journal_tool import analyze_trade_journal


def _write(path: Path, header: str, stamps: tuple[str, str]) -> Path:
    path.write_text(
        f"{header},symbol,side,quantity,price,fee\n"
        f"{stamps[0]},SAP,buy,10,100,1\n"
        f"{stamps[1]},SAP,sell,10,110,1\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(
    ("header", "stamps"),
    [
        ("date", ("05/01/2026", "20/01/2026")),
        ("date", ("5.1.2026", "20.1.2026")),
        ("date", ("05-01-2026", "20-01-2026")),
        ("datetime", ("05/01/2026 10:00:00", "20/01/2026 10:00:00")),
        ("date,time", ("05/01/2026,10:00:00", "20/01/2026,10:00:00")),
        ("date", ("01/05/2026", "01/20/2026")),
        ("date", ("2026-01-05", "2026-01-20")),
    ],
)
def test_journal_dates_share_one_day_month_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    header: str,
    stamps: tuple[str, str],
) -> None:
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_FILE_ROOTS", str(tmp_path))
    path = _write(tmp_path / "journal.csv", header, stamps)
    roots = FileRoots.from_config(get_env_config().api)

    result = json.loads(analyze_trade_journal(str(path), "profile", roots=roots))

    assert result["status"] == "ok", result
    assert result["date_range"] == "2026-01-05 ~ 2026-01-20"
    assert result["profile"]["avg_holding_days"] == 15.0
    assert result["profile"]["roundtrips_sample"][0]["side"] == "long"


def test_ambiguous_dates_keep_the_month_first_reading(tmp_path: Path) -> None:
    path = _write(tmp_path / "journal.csv", "date", ("01/05/2026", "01/06/2026"))

    _, records = parse_file(path)

    assert [r.datetime[:10] for r in records] == ["2026-01-05", "2026-01-06"]
