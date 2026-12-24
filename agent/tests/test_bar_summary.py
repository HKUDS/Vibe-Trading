"""Returned-series summaries reduce inspection turns without hiding gaps or sampling."""

from src.tools.path_utils import FileRoots
from src.config.accessor import get_env_config


import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from src.data_gateway.bar_summary import summarize_bars
from src.product.result_artifacts import persist_calculation_result
from src.config.limits import TOOL_RESULT_LIMIT


def payload():
    start = datetime(2026, 11, 13)
    return {"BTC-USDT": [{"trade_date": (start + timedelta(minutes=5*i)).isoformat(), "close": 100+i} for i in range(288)],
            "_provenance": {"BTC-USDT": {"source": "fixture", "timezone": "UTC"}}}


def test_full_series_summary_is_delivered_without_reading_parts(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    raw = payload()
    raw["_summary"] = summarize_bars(raw, "5m")
    response = json.loads(persist_calculation_result(json.dumps(raw), tmp_path, roots=FileRoots.from_config(get_env_config().api)))
    summary = response["_summary"]["BTC-USDT"]
    assert summary["source_rows"] == summary["returned_rows"] == 288
    assert summary["first_time"] == "2026-11-13T00:00:00"
    assert summary["last_time"] == "2026-11-13T23:55:00"
    assert summary["sequence"]["irregular_steps"] == 0
    assert summary["sequence"]["non_increasing_steps"] == 0
    assert summary["coverage"]["coverage_verified"] is False
    assert len(json.dumps(response, ensure_ascii=False)) <= TOOL_RESULT_LIMIT
    assert json.loads(Path(response["_result_file"]["path"]).read_text()) == raw


@pytest.mark.parametrize("fault", ["gap", "duplicate", "backward", "invalid"])
def test_sequence_defects_are_visible(fault):
    raw = payload()
    rows = raw["BTC-USDT"]
    if fault == "gap":
        rows.pop(5)
    elif fault == "duplicate":
        rows[5] = rows[4]
    elif fault == "backward":
        rows[5], rows[6] = rows[6], rows[5]
    else:
        rows[5]["trade_date"] = "not-a-date"
    sequence = summarize_bars(raw, "5m")["BTC-USDT"]["sequence"]
    if fault == "invalid":
        assert not sequence["timestamps_parsed"]
        assert sequence["irregular_steps"] is None
    else:
        assert sequence["irregular_steps"] > 0


def test_sampling_never_claims_consecutive_coverage():
    raw = payload()
    raw["BTC-USDT"] = {"rows": 288, "truncated": True, "data": raw["BTC-USDT"][::10]}
    result = summarize_bars(raw, "5m")["BTC-USDT"]
    assert result["sampled"] and result["source_rows"] == 288
    assert result["returned_rows"] == 29 and "sequence" not in result


def test_large_multisymbol_summary_still_respects_tool_envelope(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    raw = {"_summary": {str(i): {"text": "x"*200} for i in range(100)}}
    response = persist_calculation_result(json.dumps(raw), tmp_path, roots=FileRoots.from_config(get_env_config().api))
    assert len(response) <= TOOL_RESULT_LIMIT
    assert "_summary_omitted" in json.loads(response)


def test_statistics_use_all_rows_and_preserve_missing_fields():
    raw = {"AAPL.US": [{"close": 10, "high": 12, "low": 8, "volume": 1},
                       {"close": 12, "high": 15, "low": 9, "volume": 2}]}
    stats = summarize_bars(raw, "1D")["AAPL.US"]["statistics"]
    assert stats["high"] == 15 and stats["low"] == 8 and stats["volume_sum"] == 3
    assert stats["first_to_last_close_change_pct"] == pytest.approx(20)
    del raw["AAPL.US"][0]["volume"]
    assert summarize_bars(raw, "1D")["AAPL.US"]["statistics"]["volume_sum"] is None


def test_overflow_in_optional_statistics_does_not_break_data_delivery():
    raw = {"AAPL.US": [{"close": 1e-308, "volume": 1e308}, {"close": 1e308, "volume": 1e308}]}
    stats = summarize_bars(raw, "1D")["AAPL.US"]["statistics"]
    assert stats["first_to_last_close_change_pct"] is None and stats["volume_sum"] is None


def test_summary_receipt_keeps_missing_symbol_diagnostics(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    raw = payload()
    raw["_unresolved"] = ["BHP.AX"]
    raw["_diagnostics"] = {"BHP.AX": [{"reason": "unsupported_market"}]}
    raw["_summary"] = summarize_bars(raw, "5m")
    response = json.loads(persist_calculation_result(json.dumps(raw), tmp_path, roots=FileRoots.from_config(get_env_config().api)))
    assert response["_unresolved"] == ["BHP.AX"]
    assert response["_diagnostics"] == raw["_diagnostics"]


@pytest.mark.parametrize("fault", ["duplicate", "invalid", "single", "sampled", "intraday"])
def test_warmup_change_requires_two_ordered_unsampled_daily_closes(fault):
    rows = [{"trade_date": f"2026-11-{day}", "close": day} for day in (10, 11, 12)]
    window = {"warmup_start_date": "2026-11-10", "analysis_start": "2026-11-11", "analysis_end": "2026-11-12"}
    if fault == "duplicate":
        rows[-1]["trade_date"] = "2026-11-11"
    elif fault == "invalid":
        rows[-1]["close"] = None
    elif fault == "single":
        rows.pop()
    raw = {"A": {"truncated": True, "data": rows} if fault == "sampled" else rows, "_request_window": window}
    assert "analysis_period" not in summarize_bars(raw, "5m" if fault == "intraday" else "1D")["A"]


@pytest.mark.parametrize("warmup", [None, "2026-11-13"])
def test_drawdown_uses_only_observed_closes_in_the_requested_window(warmup):
    from src.data_gateway.bar_summary import summarize_bars

    rows = [{"trade_date": f"2026-11-{day}", "close": price}
            for day, price in [(13, 200), (16, 100), (17, 120), (18, 120), (19, 90)]]
    payload = {"A": rows, "_request_window": {
        "warmup_start_date": warmup, "analysis_start": "2026-11-16", "analysis_end": "2026-11-19",
    }}
    summary = summarize_bars(payload, "1D")["A"]
    assert summary["statistics"]["first_to_last_close_change_pct"] == pytest.approx(-55)
    period = summary["analysis_period"]
    assert period["observed_rows"] == 4
    assert period["first_to_last_close_change_pct"] == pytest.approx(-10)
    assert period["max_close_drawdown_magnitude_pct"] == 25
    assert (period["peak_date"], period["trough_date"]) == ("2026-11-18", "2026-11-19")
    rows[-1]["close"] = 130
    rising = summarize_bars(payload, "1D")["A"]["analysis_period"]
    assert rising["max_close_drawdown_magnitude_pct"] == 0
    assert "peak_date" not in rising and "trough_date" not in rising


@pytest.mark.parametrize("case, expected", [
    ("aligned", True), ("different_middle", False), ("missing", None), ("sampled", None), ("invalid", None),
])
def test_comparison_checks_each_observed_date_without_assuming_calendar_coverage(case, expected):
    def rows(*days):
        return [{"trade_date": f"2026-11-{day}", "close": day} for day in days]

    payload = {"A": rows(12, 16, 17, 19), "B": rows(13, 16, 17, 19),
               "_request_window": {"analysis_start": "2026-11-16", "analysis_end": "2026-11-19"}}
    if case == "different_middle":
        payload["B"] = rows(13, 16, 18, 19)
    elif case == "missing":
        payload.pop("B")
        payload["_unresolved"] = ["B"]
    elif case == "sampled":
        payload["B"] = {"data": payload["B"], "truncated": True}
    elif case == "invalid":
        payload["B"][2]["close"] = None
    period = summarize_bars(payload, "1D")["A"]["analysis_period"]
    assert period["same_observed_dates_across_symbols"] is expected
    assert period["observed_rows"] == 3
