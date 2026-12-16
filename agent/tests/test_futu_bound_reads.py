"""Exercise Futu account boundaries without opening a gateway or unlocking trades."""

import json
from types import SimpleNamespace

import pytest

from src.trading import service
from src.trading.connectors.futu import sdk
from src.trading.connectors.futu.profiles import FUTU_PROFILES
from src.live.enforcement import _position_signed_market_value

PAPER = 9007199254740993
REAL = 9007199254740997


@pytest.fixture
def books(monkeypatch):
    rows = [
        dict(trd_env="SIMULATE", acc_id=PAPER),
        dict(trd_env="REAL", acc_id=REAL),
        dict(trd_env="REAL", acc_id=REAL + 1, acc_status="DISABLED"),
    ]
    ctx = SimpleNamespace(get_acc_list=lambda: (0, rows), close=lambda: None)
    monkeypatch.setattr(sdk, "_trade_ctx", lambda _: ctx)
    monkeypatch.setattr(
        sdk,
        "_require_futu",
        lambda: SimpleNamespace(RET_OK=0, TrdEnv=SimpleNamespace(SIMULATE="SIMULATE", REAL="REAL")),
    )
    return ctx, rows


def test_no_first_account_fallback(books):
    ctx, rows = books
    cfg = sdk.FutuConfig(profile="live")
    assert sdk._resolve_acc_id(cfg, ctx) == REAL
    rows.append(dict(trd_env="REAL", acc_id=REAL + 2))
    for _ in range(2):
        with pytest.raises(sdk.FutuProfileMismatchError):
            sdk._resolve_acc_id(cfg, ctx)
        rows.reverse()
        assert sdk._resolve_acc_id(cfg.with_overrides(acc_id=REAL), ctx) == REAL
    for bad in (PAPER, REAL + 1, 987):
        with pytest.raises(sdk.FutuProfileMismatchError):
            sdk._resolve_acc_id(cfg.with_overrides(acc_id=bad), ctx)


@pytest.mark.parametrize("value", [None, True, 0, 1.5, -10, "1e5", 2**64])
def test_invalid_account_ids_cannot_reach_sdk_defaults(books, value):
    ctx, rows = books
    rows[0]["acc_id"] = value
    with pytest.raises(sdk.FutuConfigError):
        sdk._resolve_acc_id(sdk.FutuConfig(), ctx)


@pytest.mark.parametrize("bad", [(0, None), (0, "error"), (0, [None]), (0, [{}]), None, (1, "denied")])
def test_error_is_not_empty(books, bad):
    ctx, _ = books
    ctx.position_list_query = ctx.accinfo_query = ctx.order_list_query = lambda **kwargs: bad
    cfg = sdk.FutuConfig()
    for read in (sdk.get_account_snapshot, sdk.get_positions, sdk.get_open_orders):
        assert read(cfg)["status"] == "error"
    ctx.order_list_query = lambda **kwargs: (0, [])
    ctx.deal_list_query = lambda **kwargs: bad
    assert sdk.get_open_orders(cfg, include_executions=True)["status"] == "error"


def test_wrong_account_position_rejected_and_failed_snapshot_not_healthy(books, monkeypatch):
    ctx, _ = books
    ctx.position_list_query = lambda **kw: (0, [dict(code="HK.00700", qty=2, position_side="LONG", acc_id=REAL)])
    ctx.accinfo_query = lambda **kw: (1, "error")
    monkeypatch.setattr(sdk, "tcp_port_open", lambda *a, **k: True)
    monkeypatch.setattr(sdk, "futu_available", lambda: True)
    assert sdk.get_positions(sdk.FutuConfig())["status"] == "error"
    assert sdk.check_status(sdk.FutuConfig())["status"] == "error"


@pytest.mark.parametrize("profile", FUTU_PROFILES, ids=lambda p: p.id)
def test_official_sdk_replay(monkeypatch, tmp_path, profile):
    futu = pytest.importorskip("futu")
    from futu.trade.open_trade_context import OpenContextBase

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(sdk, "_assert_gateway", lambda _: None)
    monkeypatch.setattr(OpenContextBase, "__init__", lambda *a, **k: None)
    monkeypatch.setattr(OpenContextBase, "__del__", lambda *a: None)
    monkeypatch.setattr(OpenContextBase, "close", lambda *a, **k: None)
    monkeypatch.setattr(OpenContextBase, "get_login_user_id", lambda _: 10)
    monkeypatch.setattr(OpenContextBase, "get_sync_conn_id", lambda _: 1)
    paper = profile.environment == "paper"
    aid, env = (PAPER, "SIMULATE") if paper else (REAL, "REAL")
    records = [
        dict(
            trdMarket_list=["HK"],
            trdmarket_auth=[1],
            trd_env=e,
            acc_id=n,
            security_firm=futu.SecurityFirm.FUTUSECURITIES,
            acc_type="MARGIN",
            acc_status="ACTIVE",
            uni_card_num="",
            card_num="",
            sim_acc_type="",
            competition_acc_name="",
            acc_role="",
            jp_acc_type="",
        )
        for e, n in [("REAL", REAL), ("SIMULATE", PAPER)]
    ]
    payload = {
        "GetAccountList": records,
        "AccInfoQuery": [dict(currency="HKD", total_assets=2000, cash=2100, hk_cash=2900,
                              us_cash=-100, us_avl_withdrawal_cash=0, cn_cash="N/A")],
        "PositionListQuery": [
            dict(
                code="HK.00700",
                position_side="SHORT",
                qty=2,
                acc_id=aid,
                market_val=-100,
                average_cost=49,
                currency="HKD",
                position_market="HK",
            )
        ],
        "OrderListQuery": [
            dict(order_id="a", order_status="FILLED_ALL"),
            dict(order_id="b", order_status="FILLED_PART", order_market="US", code="US.AAPL",
                 currency="USD", trd_side="BUY", order_type="NORMAL", qty=5, dealt_qty=2, price=100),
        ],
        "StockBasicInfoQuery": [dict(code="US.AAPL", stock_type="STOCK")],
        "DealListQuery": [dict(deal_id="fill")],
        "HistoryDealListQuery": [dict(deal_id="old")],
        "FlowSummary": [dict(cashflow_amount=20)],
        "MarketSnapshotQuery": [dict(code="HK.00700", last_price=50)],
        "RequestHistoryKlineQuery": (
            [dict(code="HK.00700", time_key="2025-01-02 00:00:00", open=48, close=50, high=51, low=47, volume=100)],
            False,
            None,
        ),
        "RequestRehab": [dict(per_cash_div=1)],
        "GetCapitalFlowQuery": [dict(in_flow=5)],
        "GetCapitalDistributionQuery": dict(capital_in_big=10),
        "GetFinancialsStatementsQuery": dict(structure_list=[], report_list=[dict(year=2025)]),
        "GetEarningsCalendarQuery": [dict(security="HK.00700", earnings_date="2026-01-02")],
    }
    seen = set()

    def processor(self, pack, unpack):
        name = pack.__self__.__name__

        def replay(**kwargs):
            seen.add(name)
            if name in (
                "AccInfoQuery",
                "PositionListQuery",
                "OrderListQuery",
                "DealListQuery",
                "HistoryDealListQuery",
                "FlowSummary",
            ):
                assert kwargs["acc_id"] == aid and kwargs["trd_env"] == env
            if name == "PlaceOrder":
                assert paper and kwargs["acc_id"] == PAPER and kwargs["trd_env"] == "SIMULATE"
                assert kwargs["code"] == "00700" and kwargs["qty"] == 2
                return 0, "", "901"
            if name == "OrderListQuery" and kwargs.get("order_id") == "901":
                return 0, "", receipt
            if name in ("OrderListQuery", "PositionListQuery"):
                assert kwargs["refresh_cache"] is True
            return 0, "", payload[name]

        return replay

    monkeypatch.setattr(OpenContextBase, "_get_sync_query_processor", processor)
    funds = service.get_account(profile.id)["assets"][0]
    assert funds["total_assets"] == 2000
    assert funds["cash_infos"] == [
        {"currency": "HKD", "balance": 2900, "withdraw_cash": None},
        {"currency": "USD", "balance": -100, "withdraw_cash": 0},
    ]
    payload["AccInfoQuery"] *= 2
    assert service.get_account(profile.id)["status"] == "error"
    row = service.get_positions(profile.id)["positions"][0]
    assert row["qty"] == -2 and _position_signed_market_value(row) == -100
    orders = service.get_open_orders(profile.id, include_executions=True)
    assert [o["order_id"] for o in orders["open_orders"]] == ["b"]
    assert len(orders["executions"]) == 1
    assert orders["open_orders"][0]["reserved_usd"] == 300
    with monkeypatch.context() as patch:
        patch.setitem(payload["OrderListQuery"][1], "trd_side", "SELL")
        assert service.get_open_orders(profile.id)["open_orders"][0]["pending_sell_qty"] == "3"
    for meta in ([], [dict(code="US.AAPL", stock_type="DRVT")], [dict(code="US.MSFT", stock_type="STOCK")]):
        payload["StockBasicInfoQuery"] = meta
        assert service.get_open_orders(profile.id)["open_orders"][0]["reserved_usd"] is None
    payload["StockBasicInfoQuery"] = [dict(code="US.AAPL", stock_type="STOCK")]
    for key, value in (("currency", "HKD"), ("trd_side", "SELL"), ("order_type", "MARKET"),
                       ("order_status", "SUBMITTED"), ("price", 0), ("dealt_qty", 6), ("amount", 25), ("combo_legs", [{}])):
        with monkeypatch.context() as patch:
            patch.setitem(payload["OrderListQuery"][1], key, value)
            assert service.get_open_orders(profile.id)["open_orders"][0]["reserved_usd"] is None
    code = "HK.00700"
    assert service.get_quote(code, profile.id)["quote"]["last"] == 50
    assert service.get_history(code, profile.id)["bars"][0]["close"] == 50
    assert service.get_history_deals("2025-01-02", "2025-01-03", profile.id)["deals"][0]["deal_id"] == "old"
    assert service.get_acc_cash_flow("2025-01-02", profile.id)["cash_flows"][0]["cashflow_amount"] == 20
    assert service.get_rehab(code, profile.id)["ex_dividend_events"][0]["per_cash_div"] == 1
    assert service.get_capital_flow(code, profile.id)["flows"][0]["in_flow"] == 5
    assert service.get_capital_distribution(code, profile.id)["distribution"][0]["capital_in_big"] == 10
    assert service.get_financials(code, profile.id)["report_list"][0]["year"] == 2025
    calendar = service.get_earnings_calendar(profile.id, market="HK")
    assert calendar["events"][0]["security"] == code
    json.dumps([calendar, orders, row], allow_nan=False)
    assert seen == set(payload)
    if paper and not profile.readonly:
        row = dict(code="HK.00700", order_id="901", order_status="SUBMITTED", qty=2,
                   trd_side="BUY", order_type="NORMAL", price=110, time_in_force="DAY")

        def submit():
            return service.place_order(code, profile.id, side="buy", quantity=2,
                                       order_type="limit", limit_price=110)

        receipt = [row]
        assert submit()["status"] == "ok"
        assert "PlaceOrder" in seen
        for receipt in ([], [dict(row, order_status="SUBMIT_FAILED")], [dict(row, qty=3)],
                        [dict(row, code="HK.00005")], [dict(row, trd_side="SELL")],
                        [dict(row, price=111)], [dict(row, order_type="MARKET")]):
            result = submit()
            assert result["status"] == "error" and result["retryable"] is False


def test_market_reads_reject_wrong_symbol_incomplete_bars_and_permission_errors(books, monkeypatch):
    cfg = sdk.FutuConfig()
    ctx, _ = books
    ctx.get_market_snapshot = lambda codes: (0, [{"code": "US.MSFT", "last_price": 100}])
    ctx.request_history_kline = lambda code, **kw: (0, [{"code": code, "time_key": "2026-01-05"}], None)
    ctx.get_rehab = lambda code: (1, [])
    monkeypatch.setattr(sdk, "_quote_ctx", lambda config: ctx)
    monkeypatch.setattr(sdk, "_require_futu", lambda: SimpleNamespace(RET_OK=0, KLType=SimpleNamespace(K_DAY="DAY")))
    assert sdk.get_quote("US.AAPL", config=cfg)["status"] == "error"
    assert sdk.get_historical_bars("US.AAPL", config=cfg)["status"] == "error"
    with pytest.raises(RuntimeError, match="permissions"):
        sdk.get_rehab("US.AAPL", config=cfg)


@pytest.mark.parametrize("extra", [{"acc_id": REAL}, {"trd_env": "REAL"}])
def test_funds_must_match_the_selected_account(books, extra):
    ctx, _ = books
    ctx.accinfo_query = lambda **kwargs: (0, [dict(total_assets=500, **extra)])
    assert sdk.get_account_snapshot(sdk.FutuConfig())["status"] == "error"

@pytest.mark.parametrize("qty", [1.5, "1.00000000000000001", True, float("inf"), float("nan")])
def test_whole_share_orders_do_not_round_before_submit(qty, monkeypatch):
    monkeypatch.setattr(sdk, "_trade_ctx", lambda cfg: pytest.fail("unexpected OpenD access"))
    result = sdk.place_order(sdk.FutuConfig(), symbol="US.AAPL", side="sell", quantity=qty)
    assert result["status"] == "error" and "whole number" in result["error"]


def test_cancel_requires_one_matching_receipt(books, monkeypatch):
    import pandas as pd

    ctx, _ = books
    futu = sdk._require_futu()
    futu.ModifyOrderOp = SimpleNamespace(CANCEL="CANCEL")
    monkeypatch.setattr(sdk, "_require_futu", lambda: futu)
    cfg = sdk.FutuConfig(profile="paper")
    oid = "X-9007199254740993"
    row = dict(order_id=oid, trd_env="SIMULATE")
    calls = []

    def modify(*args, **kwargs):
        calls.append((args, kwargs))
        if reply is None:
            raise TypeError("private response")
        return reply

    ctx.modify_order = modify
    reply = (0, pd.DataFrame([row]))
    result = sdk.cancel_order(cfg, oid)
    assert result["cancel_state"] == "requested" and not result["cancellation_confirmed"]
    assert calls == [(("CANCEL", oid, 0, 0), dict(trd_env="SIMULATE", acc_id=PAPER))]
    for reply in (None, (False, [row]), (-1, "private"), (0, []), (0, [row, row]),
                  (0, [dict(row, order_id="other")]), (0, [dict(row, trd_env="REAL")]),
                  (0, [dict(row, acc_id=REAL)]), (0, [{"order_id": oid}])):
        calls.clear()
        result = sdk.cancel_order(cfg, oid)
        assert result["status"] == "error" and result["cancel_state"] == "unknown"
        assert len(calls) == 1 and "private" not in str(result)


@pytest.mark.parametrize("profile", ["paper", "live"])
@pytest.mark.parametrize("amount", [0, 100, -1, float("nan")])
def test_futu_conflicting_size_rejected_before_sdk(monkeypatch, profile, amount):
    monkeypatch.setattr(sdk, "_require_futu", lambda: pytest.fail("SDK access before size validation"))
    result = sdk.place_order(sdk.FutuConfig(profile=profile), symbol="US.AAPL", side="buy", quantity=2, notional=amount)
    assert result["status"] == "error" and "Omit notional" in result["error"]


def test_futu_explicit_quantity_reaches_only_selected_simulation(books, monkeypatch):
    ctx, _ = books
    futu = sdk._require_futu()
    futu.TrdSide = SimpleNamespace(BUY="BUY")
    futu.OrderType = SimpleNamespace(NORMAL="NORMAL")
    futu.TimeInForce = SimpleNamespace(DAY="DAY")
    monkeypatch.setattr(sdk, "_require_futu", lambda: futu)
    calls = []

    def record(**kwargs):
        calls.append(kwargs)
        return 0, [{"order_id": "simulation-only", "order_status": "SUBMITTED", **kwargs}]

    ctx.place_order = record
    result = sdk.place_order(sdk.FutuConfig(profile="paper"), symbol="US.AAPL", side="buy", quantity=2,
                             order_type="limit", limit_price=110)
    assert result["status"] == "ok"
    assert len(calls) == 1 and calls[0]["acc_id"] == PAPER and calls[0]["trd_env"] == "SIMULATE"
    assert calls[0]["time_in_force"] == "DAY"
    assert calls[0]["qty"] == 2


@pytest.mark.parametrize("case", ["multiple", "switched", "disabled", "wrong_config"])
def test_cancel_pins_consent_before_opend_unlock(books, monkeypatch, case):
    from dataclasses import replace
    from tests.test_sdk_order_gate import _mandate, _patch_gate

    ctx, rows = books
    mandate = _mandate()
    consent = replace(mandate.consent, broker="futu", account_ref=str(REAL))
    _patch_gate(monkeypatch, mandate=replace(mandate, consent=consent), halted=True)
    rows.append(dict(trd_env="REAL", acc_id=REAL + 2))
    if case == "switched":
        rows.pop(1)
    elif case == "disabled":
        rows[1]["acc_status"] = "DISABLED"
    cfg = sdk.FutuConfig(profile="live", acc_id=REAL + 2 if case == "wrong_config" else 0)
    monkeypatch.setattr(service, "_sdk_config", lambda *a: cfg)
    futu = sdk._require_futu()
    futu.ModifyOrderOp = SimpleNamespace(CANCEL="CANCEL")
    monkeypatch.setattr(sdk, "_require_futu", lambda: futu)
    calls = []
    monkeypatch.setattr(sdk, "_unlock_if_live", lambda config, *_: calls.append(("unlock", config.acc_id)))

    def modify(op, oid, *args, **kwargs):
        calls.append((op, kwargs["acc_id"]))
        return 0, [dict(order_id=oid, **kwargs)]

    ctx.modify_order = modify
    result = service.cancel_order("X-17", "futu-live-trade")
    if case == "multiple":
        assert calls == [("unlock", REAL), ("CANCEL", REAL)]
        assert result["cancel_state"] == "requested"
    else:
        assert calls == [] and result["status"] in ("error", "blocked")
