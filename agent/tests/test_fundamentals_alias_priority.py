"""Alias priority decides between same-day facts in both selection modes (#2543).

``SEC_CONCEPT_MAP`` lists aliases in priority order. Point-in-time mode keeps
the earliest filing and research mode the latest; when several aliases share
that filing date, the higher-priority alias must win in both modes.
"""

from __future__ import annotations

import pandas as pd
import pytest

from backtest.loaders import fundamentals_loader
from tests.test_fundamentals_pit import _patch_sec


def _facts(concept_rows: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    return {"facts": {"us-gaap": {c: {"units": {"USD": rows}} for c, rows in concept_rows.items()}}}


def _instant(end: str, filed: str, value: float) -> dict[str, object]:
    return {"end": end, "filed": filed, "val": value, "form": "10-K"}


def _load(monkeypatch, facts, field, date, *, pit):
    _patch_sec(monkeypatch, {"AAA": facts})
    panel = fundamentals_loader.load_fundamental_panel(
        ["AAA"], [field], date, date, freq="annual", pit=pit, index=pd.DatetimeIndex([date])
    )
    return panel[field]["AAA"].iloc[0]


# AMD's FY2018 10-K: aggregate debt split into noncurrent and current legs.
_SAME_DAY_DEBT = {
    "LongTermDebt": [_instant("2018-12-29", "2019-02-08", 1250.0)],
    "LongTermDebtNoncurrent": [_instant("2018-12-29", "2019-02-08", 1114.0)],
    "LongTermDebtCurrent": [_instant("2018-12-29", "2019-02-08", 136.0)],
}


@pytest.mark.parametrize("pit", [True, False])
def test_same_day_instants_keep_the_aggregate_alias(monkeypatch, pit):
    assert _load(monkeypatch, _facts(_SAME_DAY_DEBT), "total_debt", "2019-02-08", pit=pit) == 1250.0


@pytest.mark.parametrize("pit", [True, False])
def test_same_day_flows_keep_the_parent_net_income(monkeypatch, pit):
    span = {"start": "2023-01-01", "end": "2023-12-31", "filed": "2024-02-20", "form": "10-K"}
    facts = _facts(
        {
            "NetIncomeLoss": [{**span, "val": 100.0}],
            "ProfitLoss": [{**span, "val": 130.0}],
        }
    )
    assert _load(monkeypatch, facts, "net_income", "2024-02-21", pit=pit) == 100.0


def test_research_mode_still_prefers_a_later_filing_over_alias_rank(monkeypatch):
    rows = dict(_SAME_DAY_DEBT)
    rows["LongTermDebtNoncurrent"] = [
        *rows["LongTermDebtNoncurrent"],
        _instant("2018-12-29", "2020-01-31", 1114.0),
    ]
    assert _load(monkeypatch, _facts(rows), "total_debt", "2020-02-03", pit=False) == 1114.0
    assert _load(monkeypatch, _facts(rows), "total_debt", "2020-02-03", pit=True) == 1250.0
