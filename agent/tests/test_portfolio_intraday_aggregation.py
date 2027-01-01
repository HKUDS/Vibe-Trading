"""Explicit aggregation retains daily provenance and checks the complete fine feed."""

import json
from datetime import datetime, timedelta

from src.tools.portfolio_tool import PortfolioSummaryTool


def test_explicit_aggregation_preserves_reported_bar_and_rejects_gaps(tmp_path, monkeypatch):
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from src.product.result_artifacts import persist_calculation_result

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    roots = FileRoots.from_config(get_env_config().api)
    tool = PortfolioSummaryTool(roots=roots)
    root = tmp_path / "runs" / "detail"
    symbol = "AAPL.US"

    def pin(rows, basis):
        meta = dict(source="local", quote_currency="USD", volume_unit="shares", adjustment="raw",
                    timestamp_basis=basis, timezone="America/New_York")
        receipt = persist_calculation_result(json.dumps({symbol: rows, "_provenance": {symbol: meta}}),
                                             root, roots=roots)
        return json.loads(receipt)["_result_file"]["sha256"]

    opened = datetime.fromisoformat("2025-01-03T09:30:00-05:00")
    fine = [dict(trade_date=(opened+timedelta(minutes=i*5)).isoformat(), low=95 if i else 99,
                 high=103 if i else 105, close=100, volume=100.) for i in range(78)]
    daily = [dict(trade_date=f"2025-01-0{d}", low=94, high=106, close=101, volume=8000.) for d in (2, 3)]
    daily_pin, fine_pin = pin(daily, "session_date"), pin(fine, "bar_open")
    args = dict(symbol=symbol, currency="USD", participation=.1, slices=2, cash=5000, quantity=20,
                take=104, stop=96, market_result=daily_pin, detail_day="2025-01-03", detail_result=fine_pin)

    def call(**changes):
        return json.loads(tool.execute(review=dict(simulation=dict(args, **changes)), run_dir=str(root)))

    original_path = root / "tool-results" / daily_pin / "result.json"
    original = original_path.read_bytes()
    assert call()["simulation"]["twap"]["reason"] == "ambiguous_bar"
    aggregated = call(aggregate_detail=True)
    assert "simulation" in aggregated, aggregated
    derived = aggregated["simulation"]
    assert derived["coarse_basis"] == "intraday_aggregate" and derived["aggregated_day"] == "2025-01-03"
    assert derived["twap"]["trigger"] == "take"
    sell = derived["twap"]["rows"][-1]
    assert (sell["trigger_threshold"], sell["price"]) == (104, 100)
    assert sell["trigger_at"].startswith("2025-01-03T09:35")
    assert fine_pin in derived["aggregation_source"]
    assert derived["reported_bar"]["high"] == 106 and derived["reported_bar"]["close"] == 101
    assert call(coarse_basis="intraday_aggregate")["status"] == "error"
    assert original_path.read_bytes() == original
    assert call(aggregate_detail=True, detail_result=pin(fine[:-1], "bar_open"))["status"] == "error"
    assert call(aggregate_detail=True, detail_result=pin(fine[::-1], "bar_open"))["status"] == "error"
    assert call(aggregate_detail="true")["status"] == "error"
    assert call(aggregate_detail=True, detail_result=None)["status"] == "error"
    assert call()["simulation"]["twap"]["reason"] == "ambiguous_bar"


def test_benchmark_receipt_keeps_currency_calendar_and_checksum(tmp_path, monkeypatch):
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from src.product.result_artifacts import persist_calculation_result
    from src.portfolio.review_basket_relative import from_market
    import pytest

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    roots = FileRoots.from_config(get_env_config().api)
    root = tmp_path / "runs" / "benchmark"

    def pin(rows, currency="USD"):
        payload = {"SPY.US": rows, "_provenance": {"SPY.US": dict(source="test", quote_currency=currency,
                   adjustment="raw", timestamp_basis="session_date")}}
        return json.loads(persist_calculation_result(json.dumps(payload), root, roots=roots))["_result_file"]["sha256"]

    rows = [dict(trade_date="2026-01-02T00:00:00", close=100.0),
            dict(trade_date="2026-01-05T00:00:00", close=101.0)]
    ref = pin(rows)
    args = dict(basket=dict(idea="idea_test", revision="note_test_r1"), benchmark="SPY.US", currency="USD",
                source="test", market_result=ref)
    result = from_market(args, root, roots)
    assert result["benchmark_closes"] == [dict(day="2026-01-02", close=100.0), dict(day="2026-01-05", close=101.0)]
    assert result["benchmark_source"] == "test:raw:" + ref
    assert from_market(dict(args, benchmark_closes=[], benchmark_source="unverified label"), root, roots) == result
    for bad in [pin(rows, "HKD"), pin(rows[::-1]), pin([dict(rows[0], trade_date="2026-01-02T12:00:00")])]:
        with pytest.raises(ValueError):
            from_market(dict(args, market_result=bad), root, roots)
    with pytest.raises(ValueError):
        from_market(dict(args, benchmark_closes=result["benchmark_closes"]), root, roots)
    (root / "tool-results" / ref / "result.json").write_text("{}")
    with pytest.raises(ValueError):
        from_market(args, root, roots)


def test_split_sessions_and_uploaded_review_guards(tmp_path, monkeypatch):
    from hashlib import sha256

    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    tool = PortfolioSummaryTool(roots=FileRoots.from_config(get_env_config().api))
    folder = tmp_path / "uploads"
    folder.mkdir(exist_ok=True)
    path = folder / "bars.json"
    stamp = datetime.fromisoformat("2026-12-18T09:30:00+08:00")
    bars = [dict(at=(stamp+timedelta(minutes=5*i+(90 if i > 24 else 0))).isoformat(),
                 high=101 if i == 1 else 100, low=99 if i == 2 else 100, close=100, volume=10000)
            for i in range(1, 49)]
    end = bars[-1]["at"]
    coarse = dict(at=end, high=101, low=99, close=100, volume=480001, up_limit=110, down_limit=90)
    buy = dict(coarse, at="2026-12-17T15:00:00+08:00", low=100, high=100)
    detail = dict(symbol="601880.SH", source="fine", parent="original", end=end, minutes=5, bars=bars)
    sim = dict(detail=detail, symbol=detail["symbol"], currency="CNY", source="original", cash=100000,
               quantity=400, slices=2, participation=0.05, take=101, stop=99, bars=[buy, coarse])

    def read(ref="uploads/bars.json", **extras):
        return json.loads(tool.execute(review=dict(input_file=ref, **extras)))

    path.write_text(json.dumps(dict(simulation=sim)))
    assert read()["simulation"]["twap"]["reason"] == "ambiguous_bar"
    result = read(aggregate_detail=True)
    assert result["input_sha256"] == sha256(path.read_bytes()).hexdigest()
    actual = result["simulation"]
    assert actual["reported_bar"]["volume"] == 480001 and actual["derived_bar"]["volume"] == 480000
    twap = actual["twap"]
    assert twap["trigger"] == "take"
    assert twap["rows"][-1]["trigger_at"] == bars[0]["at"]
    # Both slices show a fill, but the second one liquidates the first.
    assert [(r["side"], r["filled"]) for r in twap["rows"]] == [("buy", 200), ("sell", 200)]
    assert sum(twap["schedule"]) == 400
    assert (twap["bought"], twap["sold"], twap["unfilled"], twap["remaining"]) == (200, 200, 200, 0)
    single = actual["single"]
    assert (single["bought"], single["sold"], single["unfilled"], single["remaining"]) == (400, 400, 0, 0)
    assert "unfilled=0" in tool.description and "remaining=bought-sold" in tool.description
    bars[0]["high"], bars[0]["low"] = 100, 99
    bars[1]["high"], bars[1]["low"] = 101, 100
    path.write_text(json.dumps(dict(simulation=sim)))
    stopped = read(aggregate_detail=True)["simulation"]["twap"]
    assert stopped["trigger"] == "stop"
    sell = stopped["rows"][-1]
    assert (sell["trigger_threshold"], sell["price"]) == (99, 100)
    bars[24]["at"] = stamp.replace(hour=12).isoformat()
    path.write_text(json.dumps(dict(simulation=sim)))
    assert read(aggregate_detail=True)["status"] == "error"
    bars.pop(24)
    path.write_text(json.dumps(dict(simulation=sim)))
    assert read(aggregate_detail=True)["status"] == "error"
    path.write_text(json.dumps(dict(simulation=sim, example=True)))
    assert read()["status"] == "error"
    path.write_text(json.dumps(dict(simulation=sim)))
    (folder / "link.json").symlink_to(path)
    for ref in ["uploads/link.json", "../uploads/bars.json", str(path), "uploads/../uploads/bars.json"]:
        assert read(ref)["status"] == "error"
    assert read(example=True)["status"] == "error"
