"""Run read dispatch through TigerOpen's request builders and response decoders."""

import json
from decimal import Decimal

import pytest

from src.portfolio.config import PortfolioSettingsStore
from src.portfolio.service import PortfolioService
from src.trading import service
from src.trading.connectors.tiger import sdk
from src.trading.connectors.tiger.profiles import TIGER_PROFILES


@pytest.mark.parametrize("profile", TIGER_PROFILES, ids=lambda profile: profile.id)
def test_tiger_read_dispatch(profile, monkeypatch, tmp_path):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    pytest.importorskip("tigeropen")
    from tigeropen.tiger_open_client import TigerOpenClient

    number = "12345678901234567" if profile.environment == "paper" else "12345678"
    args = {"account": number}
    holding = dict(account=number, symbol="AAPL", secType="STK", market="US", currency="USD",
                   position=2, positionQty=2.5, latestPrice=100, marketValue=250)
    replies = {
        "assets": {"items": [dict(account=number, currency="USD", netLiquidation=750, cashValue=500)]},
        "positions": {"items": [holding]},
        "active_orders": {"items": []},
        "filled_orders": {"items": [dict(account=number, id=12, symbol="AAPL", action="BUY", status="Filled",
                                        totalQuantity=2, filledQuantity=2, filledQuantityScale=0, avgFillPrice=100)]},
        "quote_real_time": [dict(symbol="AAPL", latestPrice=100)],
        "kline": [dict(symbol="AAPL", items=[dict(time=1700000000000, open=99, close=100, high=101, low=98, volume=20)])],
    }
    calls = []

    def execute(self, request, **kwargs):
        params = request.get_params()
        method = params["method"]
        calls.append(method)
        body = json.loads(params["biz_content"])
        if method in ("assets", "positions", "active_orders", "filled_orders"):
            assert body["account"] == number
        if method == "positions":
            assert body["sec_type"] == "ALL"
        if method == "kline":
            assert body["period"] == "4hour"
        return {"code": 0, "data": replies[method]}

    monkeypatch.setattr(sdk, "_client_config", lambda cfg: None)
    monkeypatch.setattr(TigerOpenClient, "__init__", lambda *a, **kw: None)
    monkeypatch.setattr(TigerOpenClient, "execute", execute)
    snapshot = service.get_account(profile.id, **args)
    assert snapshot["assets"][0]["net_liquidation"] == 750
    assert snapshot["assets"][0]["cash"] == 500
    positions = service.get_positions(profile.id, **args)
    assert positions["positions"][0]["quantity"] == 2.5
    orders = service.get_open_orders(profile.id, include_executions=True, **args)
    assert orders["open_orders"] == []
    assert orders["executions"][0]["filled"] == 2
    quote = service.get_quote("AAPL", profile.id, **args)
    bars = service.get_history("AAPL", profile.id, period="4H", **args)
    assert quote["quote"]["last"] == bars["bars"][0]["close"] == 100
    assert calls == list(replies)
    json.dumps([snapshot, positions, orders, quote, bars], allow_nan=False)
    replies["positions"] = {"items": []}
    assert service.get_positions(profile.id, **args)["positions"] == []
    assert calls.count("positions") == 2
    if profile.readonly:
        replies["positions"] = {"items": [holding]}
        settings = PortfolioSettingsStore()
        settings.connection_store.ensure("demo", profile.id, "Demo")
        settings.save({"sources": [{"connection_id": "demo", "label": "Demo"}]})
        portfolio = PortfolioService(
            settings_store=settings,
            get_account=lambda pid: service.get_account(pid, **args),
            get_positions=lambda pid: service.get_positions(pid, **args),
            get_quote=lambda *a, **kw: pytest.fail("position already has a price"),
            fx_fetcher=lambda: (Decimal(7), Decimal(8), "2026-12-01T00:00:00+00:00"),
        )
        saved = portfolio.refresh()
        assert saved["complete"] and number not in json.dumps(saved)
        assert saved["totals"]["usd"] == 750
        assert saved["positions"][0]["market_value_usd"] == 250
        assert saved["accounts"][0]["cash_usd"] == 500
    for bad in ({}, {"items": [{**holding, "account": "other"}]}, {"items": [], "nextPageToken": "more"}):
        replies["positions"] = bad
        with pytest.raises(RuntimeError):
            service.get_positions(profile.id, **args)
    pending = dict(account=number, id=10, symbol="AAPL", secType="STK", market="US", currency="USD",
                   action="BUY", orderType="LMT", limitPrice=100, status="Submitted",
                   totalQuantity=5, filledQuantity=2, totalQuantityScale=0, filledQuantityScale=0)
    replies["active_orders"] = {"items": [pending]}

    def reserve():
        return service.get_open_orders(profile.id, **args)["open_orders"][0]["reserved_usd"]

    assert reserve() == 300
    replies["active_orders"] = {"items": [dict(pending, filledQuantity=5, filledQuantityScale=1)]}
    scaled = service.get_open_orders(profile.id, **args)["open_orders"][0]
    assert scaled["status"] == "PartiallyFilled"
    assert scaled["filled"] == 0.5 and scaled["remaining"] == 4.5 and scaled["reserved_usd"] == 450
    replies["active_orders"] = {"items": [dict(pending, totalQuantity=125, totalQuantityScale=2,
                                               filledQuantity=5, filledQuantityScale=1)]}
    assert reserve() == 75
    replies["active_orders"]["items"][0]["action"] = "SELL"
    assert service.get_open_orders(profile.id, **args)["open_orders"][0]["pending_sell_qty"] == "0.75"
    replies["positions"] = {"items": [dict(holding, positionQty=None, positionScale=1)]}
    with pytest.raises(RuntimeError):
        service.get_positions(profile.id, **args)
    for change in ({"filledQuantityScale": None}, {"totalQuantityScale": 1}, {"secType": "OPT"},
                   {"currency": "HKD"}, {"action": "SELL"}, {"market": "HK"}, {"orderType": "MKT"},
                   {"limitPrice": -2}, {"multiplier": 100}, {"filledQuantity": None},
                   {"parentId": 111}, {"totalCashAmount": 100}, {"algoStrategy": "TWAP"}):
        replies["active_orders"] = {"items": [dict(pending, **change)]}
        assert reserve() is None, change
    replies["active_orders"] = {"items": [{"account": number}]}
    with pytest.raises(RuntimeError, match="Incomplete Tiger order"):
        service.get_open_orders(profile.id, **args)
    replies["positions"] = {"items": [{**holding, "secType": "OPT"}]}
    with pytest.raises(RuntimeError, match="unsupported"):
        service.get_positions(profile.id, **args)
    replies["assets"] = {"items": [dict(account=number, currency="USD")]}
    with pytest.raises(RuntimeError, match="summary"):
        service.get_account(profile.id, **args)
    replies["quote_real_time"] = [dict(symbol="MSFT", latestPrice=100)]
    with pytest.raises(RuntimeError, match="matching Tiger"):
        service.get_quote("AAPL", profile.id, **args)
    with pytest.raises(ValueError, match="interval"):
        service.get_history("AAPL", profile.id, period="invalid", **args)


@pytest.mark.parametrize("value", [0, -75])
def test_net_liquidation_is_not_replaced_by_gross_assets(value):
    from src.portfolio.normalization import account_total_usd

    account = {"assets": [dict(currency="USD", net_liquidation=value)]}
    assert account_total_usd("tiger", account, {"USD": Decimal(1)}, Decimal(500)) == value


def test_tiger_read_does_not_retry_without_account(monkeypatch):
    class Client:
        def _TradeClient__fetch_data(self, request):
            pytest.fail("invalid client must not issue any request")

        def get_positions(self, **kw):
            assert kw == {"account": "12345678", "sec_type": "ALL"}
            raise TypeError("unsupported SDK")

    monkeypatch.setattr(sdk, "_trade_client", lambda cfg: Client())
    with pytest.raises(TypeError, match="unsupported SDK"):
        sdk.get_positions(sdk.TigerConfig(account="12345678", profile="live-readonly"))


def test_cancel_global_id_only(monkeypatch):
    pytest.importorskip("tigeropen")
    from tigeropen.tiger_open_client import TigerOpenClient

    calls = []
    cfg = sdk.TigerConfig(account="12345678901234567")
    oid = 9007199254740993
    reply = {"id": oid, "orderId": 7}

    def execute(self, request, **kwargs):
        params = request.get_params()
        calls.append(json.loads(params["biz_content"]))
        return {"code": 0, "data": reply}

    monkeypatch.setattr(sdk, "_client_config", lambda cfg: None)
    monkeypatch.setattr(TigerOpenClient, "__init__", lambda *a, **kw: None)
    monkeypatch.setattr(TigerOpenClient, "execute", execute)
    result = sdk.cancel_order(cfg, str(oid))
    assert result["cancel_state"] == "requested" and not result["cancellation_confirmed"]
    assert calls[0]["account"] == cfg.account and str(calls[0]["id"]) == str(oid)
    assert not calls[0].get("order_id")
    for reply in ({"id": oid + 1}, {"orderId": oid}, {}):
        assert sdk.cancel_order(cfg, oid)["cancel_state"] == "unknown"
    assert len(calls) == 4


def test_no_local_order_id_or_retry(monkeypatch):
    from types import SimpleNamespace

    calls = []

    def cancel(**kwargs):
        calls.append(kwargs)
        raise TypeError("private response")

    cfg = sdk.TigerConfig(account="12345678901234567")
    monkeypatch.setattr(sdk, "_trade_client", lambda _: SimpleNamespace(cancel_order=cancel))
    assert sdk._order_to_dict({"order_id": 7})["order_id"] is None
    for bad in (False, 12.5, "007", " 7", "+7", 2**64, 0, None):
        assert sdk.cancel_order(cfg, bad)["status"] == "error"
    result = sdk.cancel_order(cfg, "7")
    assert calls == [dict(account=cfg.account, id=7)]
    assert result["cancel_state"] == "unknown" and "private" not in str(result)


@pytest.mark.parametrize("marker", [
    {"code": False}, {"code": 0.0}, {"is_success": False}, {"error": "private-detail"},
    {"data_error": "private-detail"}, {"currency": "   "}, {"currency": ["USD"]},
    {"code": 7, "message": "private-detail"}, {},
])
@pytest.mark.parametrize("profile", ["tiger-paper-sdk", "tiger-live-sdk-readonly"])
def test_tiger_health_requires_unambiguous_account_reply(profile, marker, monkeypatch, tmp_path):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    pytest.importorskip("tigeropen")
    from tigeropen.tiger_open_client import TigerOpenClient

    number = "12345678901234567" if profile == "tiger-paper-sdk" else "12345678"
    config = dict(account=number, tiger_id="test-id", private_key_path="private-path")
    flags = marker.copy()
    currency = flags.pop("currency", "USD")
    data_error = flags.pop("data_error", None)

    def execute(self, request, **kwargs):
        method = request.get_params()["method"]
        items = [dict(account=number, currency=currency, netLiquidation=0)] if method == "assets" else []
        data = {"items": items}
        if data_error:
            data["error"] = data_error
        return {"code": 0, "data": data, **flags}

    monkeypatch.setattr(sdk, "_client_config", lambda cfg: None)
    monkeypatch.setattr(TigerOpenClient, "__init__", lambda *a, **kw: None)
    monkeypatch.setattr(TigerOpenClient, "execute", execute)
    report = service.check_connection(profile, **config)
    if marker:
        assert report["status"] == "error"
        if "currency" not in marker:
            for read in (service.get_positions, service.get_open_orders):
                with pytest.raises(RuntimeError, match="Tiger"):
                    read(profile, **config)
    else:
        assert report["connection_state"] == "account_checked"
        assert service.get_positions(profile, **config)["positions"] == []
        assert service.get_open_orders(profile, **config)["open_orders"] == []
    assert all(value not in json.dumps(report) for value in (number, "private-path", "private-detail"))
