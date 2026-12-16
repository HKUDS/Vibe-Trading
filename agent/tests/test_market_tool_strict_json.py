"""Malformed provider numbers must stay incomplete and eligible for refetch."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backtest.loaders import eastmoney_client
from src.tools import (
    block_trades_tool as block,
    lockup_expiry_tool as lockup,
    margin_trading_tool as margin,
    market_screener_tool as screener,
    fred_macro_tool as fred,
    research_reports_tool as research,
    sector_tool as sector,
    shareholder_count_tool as shareholder,
    stock_profile_tool as profile,
)


_TOOLS = (
    "block", "shareholder", "lockup", "margin", "research",
    "screener", "membership", "ranking", "fred", "profile",
)


def _strict_result(output):
    def reject_constant(value):
        pytest.fail(f"Market tool returned a non-JSON number {value}")

    result = json.loads(output, parse_constant=reject_constant)
    assert result["ok"] is True
    return result


def _observation(name, result):
    data = result["data"]
    if name == "block":
        return data["records"][0]["deal_price"]
    if name == "shareholder":
        return data["periods"][0]["avg_hold_amount"]
    if name == "lockup":
        return data["records"][0]["free_ratio"]
    if name == "margin":
        return data["rows"][0]["financing_balance"]
    if name == "screener":
        return data["rows"][0]["price"]
    if name in ("membership", "ranking"):
        return data["boards"][0]["price" if name == "membership" else "index"]
    if name == "fred":
        return data["observations"][0]["value"]
    if name == "profile":
        return data["sections"]["financials"]["currentPrice"]
    return data["reports"][0]["eps_forecast"]["this_year"]


@pytest.fixture
def source(monkeypatch, tmp_path):
    # Keep acquisition and snapshots inside this test's own runtime and cache.
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("VIBE_GATEWAY_CACHE_DIR", str(tmp_path / "gateway"))
    state = SimpleNamespace(value=None, calls=0)

    def get_json(*args, **kwargs):
        state.calls += 1
        row = {
            "SECURITY_CODE": "600519", "SECURITY_NAME_ABBR": "公司名称",
            "FREE_DATE": "2024-06-01", "TRADE_DATE": "2024-01-03",
            "DEAL_PRICE": state.value, "END_DATE": "2024-03-31",
            "HOLDER_NUM": 42, "AVG_MARKET_CAP": state.value,
            "FREE_RATIO": state.value, "DATE": "2024-01-03",
            "SCODE": "600519", "RZYE": state.value,
            "title": "研报标题", "predictThisYearEps": state.value,
            "f12": "600519", "f14": "公司名称", "f2": state.value,
        }
        if "clist/get" in args[0] or "slist/get" in args[0]:
            return {"data": {"diff": [row]}}
        if "fred/series/observations" in args[0]:
            return {"observations": [{"date": "2024-01-01", "value": state.value}]}
        return {"success": True, "result": {"data": [row], "count": 1}, "data": [row]}

    def get_summary(*args, **kwargs):
        state.calls += 1
        # Yahoo exposes native numeric cells rather than numeric strings.
        value = float(state.value) if state.value is not None else None
        return {"financialData": {"currentPrice": {"raw": value}}}

    for module in (eastmoney_client, block, shareholder, research, screener, sector):
        monkeypatch.setattr(module, "get_json", get_json)
    monkeypatch.setattr(fred, "throttled_get_json", get_json)
    monkeypatch.setattr(profile, "get_quote_summary", get_summary)
    monkeypatch.setattr(sector, "resolve_secid", lambda code: "1.600519")
    monkeypatch.setenv("FRED_API_KEY", "test-fred-key")
    monkeypatch.setattr(research, "_fetch_consensus_eps", lambda code: [])
    return state


def _execute(name):
    if name == "screener":
        return _strict_result(screener.MarketScreenerTool().execute(market="a"))
    if name in ("membership", "ranking"):
        return _strict_result(sector.SectorInfoTool().execute(code="600519.SH", mode=name))
    if name == "fred":
        return _strict_result(fred.FredMacroTool().execute(series_id="CPIAUCSL"))
    if name == "profile":
        return _strict_result(profile.StockProfileTool().execute(ticker="AAPL.US"))
    tool = {
        "block": block.BlockTradesTool,
        "shareholder": shareholder.ShareholderCountTool,
        "lockup": lockup.LockupExpiryTool,
        "margin": margin.MarginTradingTool,
        "research": research.ResearchReportsTool,
    }[name]()
    return _strict_result(tool.execute(code="600519.SH"))


@pytest.mark.parametrize("name", _TOOLS)
@pytest.mark.parametrize("bad", ["nan", "1e400", float("-inf"), float("nan")])
def test_bad_provider_numbers_are_refetched_with_the_same_arguments(name, bad, source):
    source.value = bad
    first = _execute(name)
    assert first["complete"] is False
    assert _observation(name, first) is None
    first_calls = source.calls
    assert first_calls > 0

    source.value = 0
    second = _execute(name)
    assert "complete" not in second
    assert _observation(name, second) == 0.0
    assert source.calls > first_calls

    # A healthy result still follows the reader's ordinary cache policy.
    second_calls = source.calls
    source.value = 99
    third = _execute(name)
    assert _observation(name, third) == (99 if name == "fred" else 0.0)
    if name == "fred":
        assert source.calls > second_calls  # Credential-scoped FRED stays uncached.
    else:
        assert source.calls == second_calls


@pytest.mark.parametrize("name", _TOOLS)
@pytest.mark.parametrize("value", [None, 0, 17.5])
def test_normal_missing_and_finite_numbers_keep_the_success_contract(name, value, source):
    source.value = value
    result = _execute(name)
    assert "complete" not in result
    assert _observation(name, result) == value
    first_calls = source.calls
    assert _execute(name) == result
    if name == "fred":
        assert source.calls > first_calls
    else:
        assert source.calls == first_calls


@pytest.mark.parametrize("name", ["screener", "membership", "ranking", "fred"])
@pytest.mark.parametrize("missing", ["", "-", "."])
def test_provider_missing_markers_keep_their_gap_semantics(name, missing, source):
    source.value = missing
    result = _execute(name)
    assert "complete" not in result
    assert _observation(name, result) is None


@pytest.mark.parametrize("failure", ["exception", "empty"])
def test_margin_fallback_numbers_are_cleaned_and_refetched(failure, source, monkeypatch):
    def eastmoney(*args, **kwargs):
        if failure == "exception":
            raise RuntimeError("provider unavailable")
        return {"success": True, "result": {"data": []}}

    fallback_calls = []

    def tushare(code, **kwargs):
        fallback_calls.append(code)
        return {"code": code, "rows": [{"financing_balance": source.value}]}

    monkeypatch.setattr(eastmoney_client, "get_json", eastmoney)
    monkeypatch.setattr(margin.tushare_fallbacks, "fetch_margin_trading", tushare)
    source.value = float("inf")
    first = _execute("margin")
    assert first["source"] == "tushare"
    assert first["complete"] is False
    assert _observation("margin", first) is None
    assert first["warnings"]

    source.value = 0
    second = _execute("margin")
    assert _observation("margin", second) == 0.0
    assert "complete" not in second
    assert len(fallback_calls) == 2
