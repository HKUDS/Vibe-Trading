"""Historical chart hydration is read-only and limited to the observed run."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from src.api.session_prices import _session_dates, observed_prices


def _payload():
    return {
        "SPY.US": [{"trade_date": f"2025-10-0{i}T00:00:00", "open": 10, "high": 15,
                    "low": 8, "close": 10 + i, "private": "not a chart field"} for i in (1, 2, 3)],
        "_coverage": {"SPY.US": {"coverage_verified": True, "sampled": False, "expected_rows": 3}},
        "_provenance": {"SPY.US": {"source": "yahoo", "timestamp_basis": "session_date",
                                     "quote_currency": "USD", "adjustment": "split_dividend"}},
        "_request_window": {"analysis_start": "2025-10-02", "analysis_end": "2025-10-03"},
    }


def _item(payload):
    return dict(name="get_market_data", status="ok", type="tool_result", turn_id="turn",
                content=json.dumps(payload))


def test_only_observed_bars_inside_the_analysis_window():
    item = _item(_payload())
    chart, = observed_prices(None, "session", item)
    assert [chart["start"], chart["end"]] == ["2025-10-02", "2025-10-03"]
    assert chart["source"] == "yahoo" and chart["currency"] == "USD"
    assert "private" not in json.dumps(chart)
    assert "observed_prices" not in item


@pytest.mark.parametrize("problem", ["sampled", "coverage_verified", "short", "reordered", "nan",
                                     "negative", "invalid_high", "minute", "missing", "error", "other"])
def test_no_synthetic_chart_for_unusable_results(problem):
    payload = _payload()
    bars = payload["SPY.US"]
    if problem in {"sampled", "coverage_verified"}:
        payload["_coverage"]["SPY.US"][problem] = problem == "sampled"
    elif problem == "short":
        bars.pop()
    elif problem == "reordered":
        bars.reverse()
    elif problem == "nan":
        bars[-1]["open"] = float("nan")
    elif problem == "negative":
        bars[-1]["low"] = -1
    elif problem == "invalid_high":
        bars[-1]["high"] = 11
    elif problem == "minute":
        payload["_provenance"]["SPY.US"]["timestamp_basis"] = "bar_open"
    elif problem == "missing":
        payload["_unresolved"] = ["QQQ.US"]
    item = _item(payload)
    if problem == "error":
        item["status"] = "error"
    elif problem == "other":
        item["name"] = "read_file"
    assert observed_prices(None, "session", item) == []


def test_receipt_uses_only_verified_bytes_in_the_owning_run(tmp_path):
    root = tmp_path / "runs"
    run = root / "owned"
    data = json.dumps(_payload()).encode()
    digest = hashlib.sha256(data).hexdigest()
    attempt = SimpleNamespace(attempt_id="turn", session_id="session", run_dir=str(run))
    svc = SimpleNamespace(runs_dir=root, store=SimpleNamespace(get_attempt=lambda *_: attempt))
    foreign = tmp_path / "other" / "tool-results" / digest / "result.json"
    foreign.parent.mkdir(parents=True)
    foreign.write_bytes(data)
    item = _item({"_delivery": "short", "_result_file": {"sha256": digest, "path": str(foreign)}})
    path = run / "tool-results" / digest / "result.json"
    path.parent.mkdir(parents=True)
    assert observed_prices(svc, "session", item) == []
    path.symlink_to(foreign)
    assert observed_prices(svc, "session", item) == []
    path.unlink()
    path.write_bytes(data + b" ")
    assert observed_prices(svc, "session", item) == []
    path.write_bytes(data)
    assert observed_prices(svc, "session", item) == observed_prices(None, "session", _item(_payload()))
    assert observed_prices(svc, "other", item) == []
    attempt.run_dir = str(tmp_path / "other")
    assert observed_prices(svc, "session", item) == []


def test_live_receipt_requires_the_registered_session_and_recorder(tmp_path):
    run = tmp_path / "runs" / "active"
    data = json.dumps(_payload()).encode()
    digest = hashlib.sha256(data).hexdigest()
    path = run / "tool-results" / digest / "result.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    attempt = SimpleNamespace(status="running", attempt_id="turn", session_id="session", run_dir=None)
    recorder = SimpleNamespace(turn_id="turn")
    runtime = SimpleNamespace(memory=SimpleNamespace(run_dir=run), _conversation=SimpleNamespace(thread=recorder))
    service = SimpleNamespace(runs_dir=run.parent, store=SimpleNamespace(get_attempt=lambda *_: attempt),
                              _active_loops={"other": runtime})
    item = _item({"_delivery": "short", "_result_file": {"sha256": digest, "path": str(path)}})
    assert observed_prices(service, "session", item) == []
    service._active_loops["session"] = runtime
    assert observed_prices(service, "session", item) == observed_prices(None, "session", _item(_payload()))
    recorder.turn_id = "previous"
    assert observed_prices(service, "session", item) == []
    recorder.turn_id = "turn"
    attempt.status = "completed"
    assert observed_prices(service, "session", item) == []
    attempt.status = "running"
    path.write_bytes(data + b" ")
    assert observed_prices(service, "session", item) == []


@pytest.mark.parametrize("problem", [None, "gap", "sampled", "wrong_count", "unverified", "different_window"])
def test_gateway_summary_requires_a_complete_observed_session_grid(problem):
    from src.data_gateway.bar_summary import summarize_bars

    payload = _payload()
    del payload["_coverage"]
    rows = payload["SPY.US"]
    if problem == "gap":
        del rows[1]
    payload["_summary"] = summarize_bars(payload, "1D")
    info = payload["_summary"]["SPY.US"]
    if problem == "sampled":
        info["sampled"] = True
    if problem == "wrong_count":
        info["source_rows"] += 1
    if problem == "unverified":
        info["coverage"]["reason"] = "missing_sessions"
    if problem == "different_window":
        info["first_time"] = "2025-09-30"
    charts = observed_prices(None, "session", _item(payload))
    if problem:
        assert not charts
    else:
        assert [charts[0]["start"], charts[0]["end"]] == ["2025-10-02", "2025-10-03"]


def test_requests_reuse_dates_but_validate_each_series(monkeypatch):
    from unittest.mock import Mock
    from src.data_gateway import calendars
    from src.data_gateway.bar_summary import summarize_bars

    schedule = Mock(wraps=calendars.schedule)
    monkeypatch.setattr(calendars, "schedule", schedule)
    payload = _payload()
    del payload["_coverage"]
    payload["_summary"] = summarize_bars(payload, "1D")
    _session_dates.cache_clear()
    assert observed_prices(None, "session", _item(payload))
    payload["SPY.US"][1]["close"] = 14
    assert observed_prices(None, "session", _item(payload))[0]["closes"][0] == 14
    del payload["SPY.US"][1]
    payload["_summary"] = summarize_bars(payload, "1D")
    assert not observed_prices(None, "session", _item(payload))
    schedule.assert_called_once()


def test_calendar_import_failure_does_not_break_history(monkeypatch):
    from src.data_gateway import calendars
    from src.data_gateway.bar_summary import summarize_bars

    def unavailable(*args):
        raise ModuleNotFoundError("exchange_calendars")

    _session_dates.cache_clear()
    monkeypatch.setattr(calendars, "schedule", unavailable)
    payload = _payload()
    del payload["_coverage"]
    payload["_summary"] = summarize_bars(payload, "1D")
    assert observed_prices(None, "session", _item(payload)) == []


def test_chart_context_excludes_warmup_from_returns_and_never_shows_future_bars():
    payload = _payload()
    payload["_request_window"].update(warmup_start_date="2025-10-01")
    chart, = observed_prices(None, "session", _item(payload))
    assert chart["closes"] == [12, 13]
    assert chart["dates"] == ["2025-10-02", "2025-10-03"]
    assert [chart["start"], chart["end"]] == ["2025-10-02", "2025-10-03"]
    assert "private" not in json.dumps(chart)
    payload["_request_window"].update(analysis_start="2025-10-01", analysis_end="2025-10-02")
    chart, = observed_prices(None, "session", _item(payload))
    assert "preceding" not in chart
    assert chart["end"] == "2025-10-02"


@pytest.mark.parametrize("problem", [None, "gap", "sampled", "clock", "weekly", "minute", "holiday"])
@pytest.mark.parametrize("exported", [False, True])
def test_shanghai_daily_receipt_without_clock_requires_exact_sessions(problem, exported):
    from src.data_gateway.bar_summary import summarize_bars

    symbol = "000300.SH"
    dates = ["2026-09-30", "2026-10-08", "2026-10-09"]
    if problem == "gap":
        dates.pop(1)
    if problem == "holiday":
        dates.insert(1, "2026-10-01")
    rows = [dict(trade_date=day + "T00:00:00", open=99, high=102, low=98, close=101) for day in dates]
    stamp = {"source": "tencent", "adjustment": "raw"}
    if problem == "clock":
        stamp["timestamp_basis"] = "bar_open"
    payload = {symbol: rows, "_provenance": {symbol: stamp}}
    if exported:
        payload["_coverage"] = {symbol: {
            "status": "unverified", "sampled": problem == "sampled",
            "requested_start": dates[0], "requested_end": dates[-1],
            "observed_start": rows[0]["trade_date"], "observed_end": rows[-1]["trade_date"],
        }}
    payload["_summary"] = summarize_bars(payload, {"weekly": "1W", "minute": "1m"}.get(problem, "1D"))
    if problem == "sampled":
        payload["_summary"][symbol]["sampled"] = True
    if problem is None and not exported:
        assert "interval" not in payload["_summary"][symbol]  # Default daily receipt
    charts = observed_prices(None, "session", _item(payload))
    if problem:
        assert charts == []
    else:
        assert [charts[0]["start"], charts[0]["end"]] == [dates[0], dates[-1]]


@pytest.mark.parametrize("field,value", [
    ("sessions", 4), ("timestamp_basis", "bar_open"), ("status", "unverified"),
    ("observed_start", "2025-09-01"), ("observed_end", "2025-11-01"),
])
def test_reject_inconsistent_coverage(field, value):
    payload = _payload()
    payload["_coverage"]["SPY.US"][field] = value
    assert observed_prices(None, "session", _item(payload)) == []


@pytest.mark.parametrize("window", [None, {}, {"analysis_start": "2025-02-30", "analysis_end": "2025-12-31"}])
def test_reject_invalid_request_window(window):
    payload = _payload()
    payload["_request_window"] = window
    assert observed_prices(None, "session", _item(payload)) == []


@pytest.mark.parametrize("volume", [None, -2, "7", True, float("inf"), 0, 2.5])
def test_daily_chart_only_exposes_observed_volume(volume):
    payload = _payload()
    payload["SPY.US"][-1]["volume"] = volume
    chart, = observed_prices(None, "session", _item(payload))
    assert chart["bars"][0] == dict(time="2025-10-02", open=10, high=15, low=8, close=12, volume=None)
    assert chart["bars"][-1]["volume"] == (volume if volume in (0, 2.5) else None)
    assert [bar["time"] for bar in chart["bars"]] == chart["dates"]
    assert [bar["close"] for bar in chart["bars"]] == chart["closes"]
