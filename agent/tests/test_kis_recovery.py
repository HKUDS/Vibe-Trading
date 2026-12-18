"""Broker rejections remain errors and explicit token expiry retries once."""

from __future__ import annotations

import json

import pytest
import requests

from src.trading.connectors.kis import sdk as kis


@pytest.fixture
def config():
    return kis.KISConfig(app_key="fixture-key", app_secret="fixture-secret", account_no="12345678", profile="live-readonly")


def _response(status, body):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


@pytest.mark.parametrize("status", [200, 401, 403, 500])
def test_expired_token_refreshes_once_on_explicit_broker_rejection(monkeypatch, config, status):
    responses = iter([
        _response(status, {"rt_cd": "1", "msg1": "기간이 만료된 token 입니다"}),
        _response(200, {"rt_cd": "0", "output1": []}),
    ])
    calls, cleared = [], []
    monkeypatch.setattr(kis, "_headers", lambda *_args: {})
    monkeypatch.setattr(kis, "_clear_token_cache", lambda cfg: cleared.append(cfg))
    def request(*args, **kwargs):
        calls.append(args)
        return next(responses)
    monkeypatch.setattr(kis.requests, "request", request)
    payload, _ = kis._request(config, "GET", "/read", tr_id="fixture")
    assert payload["rt_cd"] == "0"
    assert len(calls) == 2
    assert cleared == [config]


def test_success_http_with_broker_error_is_not_empty_success(monkeypatch, config):
    monkeypatch.setattr(kis, "_headers", lambda *_args: {})
    monkeypatch.setattr(kis.requests, "request", lambda *_args, **_kwargs: _response(200, {"rt_cd": "1", "msg1": "invalid account"}))
    with pytest.raises(kis.KISAPIError, match="invalid account"):
        kis._request(config, "GET", "/read", tr_id="fixture")


def test_incomplete_venue_reads_cannot_look_complete(monkeypatch, config):
    def paginated(_cfg, _path, *, tr_id, params):
        if params["EXCG_ID_DVSN_CD"] == "SOR":
            raise kis.KISAPIError("temporary venue failure")
        return {"output1": []}
    monkeypatch.setattr(kis, "_get_paginated", paginated)
    with pytest.raises(kis.KISAPIError, match="incomplete"):
        kis.get_open_orders(config)


def test_expiry_cannot_retry_indefinitely(monkeypatch, config):
    calls, cleared = [], []
    monkeypatch.setattr(kis, "_headers", lambda *_args: {})
    monkeypatch.setattr(kis, "_clear_token_cache", lambda cfg: cleared.append(cfg))
    def request(*args, **kwargs):
        calls.append(args)
        return _response(200, {"rt_cd": "1", "msg1": "expired token"})
    monkeypatch.setattr(kis.requests, "request", request)
    with pytest.raises(kis.KISAPIError, match="expired token"):
        kis._request(config, "GET", "/read", tr_id="fixture")
    assert len(calls) == 2
    assert len(cleared) == 1


@pytest.mark.parametrize("body", [{"rt_cd": "0"}, {"rt_cd": "0", "output1": None}])
def test_missing_order_list_cannot_mean_no_orders(monkeypatch, config, body):
    monkeypatch.setattr(kis, "_request", lambda *args, **kwargs: (body, {}))
    with pytest.raises(kis.KISAPIError, match="incomplete"):
        kis.get_open_orders(config)


@pytest.mark.parametrize("invalid", [None, "", False, "bad", "NaN", "-Infinity"])
def test_incomplete_balances_are_not_zero_or_success(config, monkeypatch, invalid):
    summary = {"dnca_tot_amt": "0", "tot_evlu_amt": "35000", "nass_amt": invalid}
    monkeypatch.setattr(kis, "_balance", lambda _: {"output2": [summary]})
    assert kis.check_status(config)["status"] == "error"
    with pytest.raises(kis.KISAPIError):
        kis.get_account_snapshot(config)
    monkeypatch.setattr(kis, "_balance", lambda _: {"output1": [{"pdno": "005930", "hldg_qty": invalid}]})
    with pytest.raises(kis.KISAPIError):
        kis.get_positions(config)


def test_kis_continuation_rejects_repeated_cursor(config, monkeypatch):
    calls = []
    def page(*args, **kwargs):
        calls.append(kwargs["tr_cont"])
        return {"output1": [], "ctx_area_nk100": "same"}, {"tr_cont": "M"}
    monkeypatch.setattr(kis, "_request", page)
    with pytest.raises(kis.KISAPIError, match="repeated"):
        kis.get_positions(config)
    assert calls == ["", "N"]


def test_partial_order_is_open_and_filled_but_cancellation_is_not_a_fill(config, monkeypatch):
    partial = dict(odno="1", ord_dt=kis._kst_today(), pdno="005930", rmn_qty="3", tot_ccld_qty="2",
                   sll_buy_dvsn_cd="02", ord_qty="5")
    cancel = dict(partial, odno="2", rmn_qty="0", tot_ccld_qty="0", cncl_yn="Y")
    monkeypatch.setattr(kis, "_get_paginated", lambda *a, **k: {"output1": [partial, cancel]})
    data = kis.get_open_orders(config, include_executions=True)
    assert [r["order_id"] for r in data["open_orders"]] == ["1"]
    fill, = data["executions"]
    assert fill["side"] == "buy" and fill["filled_quantity"] == 2 and fill["remaining_quantity"] == 3
    del partial["sll_buy_dvsn_cd"]
    assert kis.get_open_orders(config)["open_orders"][0]["side"] is None
    del partial["rmn_qty"]
    with pytest.raises(kis.KISAPIError, match="rmn_qty"):
        kis.get_open_orders(config)


def test_kis_price_reads_require_matching_instrument_and_complete_history(config, monkeypatch):
    quote = {"stck_shrn_iscd": "005930", "stck_prpr": "52000", "stck_sdpr": "50500"}
    bar = dict(stck_bsop_date="20261210", stck_oprc="51000", stck_clpr="52000",
               stck_hgpr="53000", stck_lwpr="50000", acml_vol="10")
    bars = [bar, dict(bar, stck_bsop_date="20261209")]
    monkeypatch.setattr(kis, "_get", lambda *a, **k: {"output": quote, "output1": quote, "output2": bars})
    result = kis.get_quote("005930", config=config)["quote"]
    assert result["last"] == 52000 and result["volume"] is None and result["reference_price"] == 50500
    assert kis.get_historical_bars("005930", config=config, limit=1)["bars"][0]["time"] == "20261210"
    for fn in [kis.get_quote, kis.get_historical_bars]:
        with pytest.raises(kis.KISAPIError, match="mismatched"):
            fn("000660", config=config)
    bar["stck_clpr"] = "60000"
    with pytest.raises(kis.KISAPIError, match="range"):
        kis.get_historical_bars("005930", config=config)


def test_kis_signed_domestic_net_assets_and_account_binding(tmp_path, config, monkeypatch):
    from dataclasses import replace
    from decimal import Decimal
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.fx import FxQuote
    from src.portfolio.service import PortfolioService
    from src.portfolio.store import PortfolioStore

    summary = dict(dnca_tot_amt="26000", tot_evlu_amt="156000", nass_amt="130000")
    holding = dict(pdno="005930", hldg_qty="2", prpr="65000")
    monkeypatch.setattr(kis, "_balance", lambda _: {"output1": [holding], "output2": [summary]})
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json")
    settings.connection_store.ensure("kr", "kis-live-sdk-readonly", "KR")
    settings.save({"display_currency": "KRW", "sources": [{"connection_id": "kr", "label": "KR"}]})
    positions_config = config
    rates = {key: Decimal(v) for key, v in {"USD": 1, "CNY": 7, "HKD": 8, "KRW": 1300}.items()}
    service = PortfolioService(
        PortfolioStore(tmp_path / "portfolio.sqlite3"), settings_store=settings,
        get_account=lambda _: kis.get_account_snapshot(config),
        get_positions=lambda _: kis.get_positions(positions_config),
        fx_fetcher=lambda: FxQuote(rates, "2026-12-10T00:00:00+00:00"),
    )
    snapshot = service.refresh()
    account, = snapshot["accounts"]
    assert snapshot["complete"] and account["total_display"] == 130000, account
    assert account["total_usd"] == 100 and account["cash_usd"] == 20
    assert account["observed_account_key"] and config.account_no not in json.dumps(snapshot)
    assert snapshot["positions"][0]["symbol"] == "005930"
    assert snapshot["positions"][0]["market"] == "KRX"
    notice, = snapshot["warning_details"]
    assert notice == {"code": "experimental", "items": ["KR"], "message": snapshot["warnings"][0]}
    assert not service.analysis_context()["risk_xray_args"]["symbols"]
    for amount in (0, -1300):
        summary["nass_amt"] = str(amount)
        assert service.refresh()["totals"]["usd"] == amount / 1300
    for positions_config in (replace(config, profile="paper"), replace(config, account_product_code="02")):
        rejected = service.refresh()
        assert not rejected["complete"] and rejected["accounts"][0]["total_usd"] is None

    positions_config = replace(config, profile="paper")
    config = positions_config
    wrong_book = service.refresh()
    assert not wrong_book["complete"] and "environment mismatch" in wrong_book["accounts"][0]["error"]
    config = positions_config = replace(config, profile="live-readonly")
    settings.save({"display_currency": "USD", "sources": [{"connection_id": "kr", "label": "KR"}]})
    del rates["KRW"]
    missing_fx = service.refresh()
    assert not missing_fx["complete"]
    assert missing_fx["accounts"][0]["total_usd"] is None
    assert "KRW" in missing_fx["accounts"][0]["error"]


@pytest.mark.parametrize("status,body,reason", [
    (200, {"output1": []}, "rt_cd"),
    (200, {"rt_cd": None}, "rt_cd"),
    (307, {"rt_cd": "0"}, "redirect"),
])
def test_inquiry_requires_direct_success(config, monkeypatch, status, body, reason):
    monkeypatch.setattr(kis, "_headers", lambda *_args: {})

    def request(*args, **kwargs):
        assert kwargs["allow_redirects"] is False
        return _response(status, body)

    monkeypatch.setattr(kis.requests, "request", request)
    with pytest.raises(kis.KISAPIError, match=reason):
        kis._request(config, "GET", "/read", tr_id="fixture")


def test_missing_continuation_rejects_partial_holdings(config, monkeypatch):
    monkeypatch.setattr(kis, "_request", lambda *a, **k: ({"output1": []}, {"tr_cont": "F"}))
    with pytest.raises(kis.KISAPIError, match="Missing"):
        kis.get_positions(config)


def test_token_redirect_cannot_replay_credentials(config, monkeypatch, tmp_path):
    monkeypatch.setattr(kis, "_token_cache_path", lambda cfg: tmp_path / "token.json")

    def post(url, **kwargs):
        assert kwargs["allow_redirects"] is False
        return _response(307, {"msg1": config.app_secret})

    monkeypatch.setattr(kis.requests, "post", post)
    with pytest.raises(kis.KISAPIError, match="307") as error:
        kis._access_token(config)
    assert config.app_secret not in str(error.value)


@pytest.mark.parametrize("status", [200, 401, 500])
@pytest.mark.parametrize("operation", ["place", "cancel"])
def test_no_replay_of_paper_writes_after_expiry(monkeypatch, status, operation):
    cfg = kis.KISConfig(app_key="key", app_secret="secret", account_no="12345678", readonly=False)
    calls, cleared = [], []
    monkeypatch.setattr(kis, "_headers", lambda *_args: {})
    monkeypatch.setattr(kis, "_clear_token_cache", cleared.append)

    def reject(*args, **kwargs):
        calls.append(args)
        return _response(status, {"rt_cd": "1", "msg1": "expired token"})

    monkeypatch.setattr(kis.requests, "request", reject)
    with pytest.raises(kis.KISAPIError, match="Check paper orders"):
        if operation == "place":
            kis.place_order(cfg, symbol="005930", side="buy", quantity=1)
        else:
            kis.cancel_order(cfg, "123", order_branch="00001")
    assert len(calls) == 1 and calls[0][0] == "POST"
    assert cleared == [cfg]


@pytest.mark.parametrize("output", [
    None, [], {}, {"ODNO": "43"}, {"ODNO": "43", "KRX_FWDG_ORD_ORGNO": True},
    {"ODNO": "43", "odno": "42", "KRX_FWDG_ORD_ORGNO": "001"},
])
def test_success_code_alone_cannot_confirm_paper_requests(monkeypatch, output):
    cfg = kis.KISConfig(readonly=False)
    monkeypatch.setattr(kis, "_post", lambda *a, **k: {"rt_cd": "0", "output": output})
    assert kis.place_order(cfg, symbol="005930", side="buy", quantity=1)["status"] == "error"
    result = kis.cancel_order(cfg, "123", order_branch="00001")
    assert result["status"] == "error" and result["cancel_state"] == "unknown"


def test_paper_dispatch_only_permits_explicit_trade_profile(monkeypatch, tmp_path):
    from src.trading import service

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    calls = []

    def post(cfg, path, **kwargs):
        calls.append((cfg.profile, cfg.readonly, path))
        return {"rt_cd": "0", "output": {"ODNO": "123", "KRX_FWDG_ORD_ORGNO": "00001"}}

    monkeypatch.setattr(kis, "_post", post)
    cfg = service._sdk_config(service.profile_by_id("kis-paper-sdk"), kis, {"readonly": False})
    for invalid in (cfg, kis.KISConfig(profile="invalid", readonly=False)):
        assert kis.place_order(invalid, symbol="005930", side="buy", quantity=1)["status"] == "error"
        assert kis.cancel_order(invalid, "123", order_branch="00001")["status"] == "error"
    assert not calls
    result = service.place_order("005930", "kis-paper-trade", side="buy", quantity=1)
    assert result["status"] == "ok" and result["order_id"] == "123"
    assert calls == [("paper", False, "/uapi/domestic-stock/v1/trading/order-cash")]


def test_paper_cancel_branch_requires_one_matching_open_order(monkeypatch):
    cfg = kis.KISConfig(readonly=False)
    row = {"order_id": "123", "symbol": "005930", "order_branch": "00001"}
    monkeypatch.setattr(kis, "_post", lambda *a, **k: pytest.fail("unexpected cancel"))
    for rows in ([], [row, row], [dict(row, symbol="000660")]):
        monkeypatch.setattr(kis, "get_open_orders", lambda *a, **k: {"open_orders": rows, "executions": [row]})
        assert kis.cancel_order(cfg, "123", symbol="005930")["status"] == "error"


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), 1.5, -1, "0.5"])
def test_invalid_paper_amounts_never_become_market_or_full_cancel(monkeypatch, value):
    cfg = kis.KISConfig(readonly=False)
    monkeypatch.setattr(kis, "_post", lambda *a, **k: pytest.fail("unexpected write"))
    assert kis.place_order(cfg, symbol="005930", side="buy", quantity=value)["status"] == "error"
    assert kis.cancel_order(cfg, "123", order_branch="00001", quantity=value)["status"] == "error"


def test_agent_kis_cancel_reports_only_the_new_request(monkeypatch, tmp_path):
    from src.tools.trading_connector_tool import TradingCancelOrderTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    calls = []

    def inquiry(cfg, **kwargs):
        assert cfg.profile == "paper" and not cfg.readonly
        return {"open_orders": [{"order_id": "001", "order_branch": "002", "symbol": "005930"}]}

    def post(cfg, path, *, tr_id, body):
        calls.append((tr_id, body["ORGN_ODNO"], body["KRX_FWDG_ORD_ORGNO"]))
        return {"rt_cd": "0", "output": {"odno": "003", "krx_fwdg_ord_orgno": "002"}}

    monkeypatch.setattr(kis, "get_open_orders", inquiry)
    monkeypatch.setattr(kis, "_post", post)
    tool = TradingCancelOrderTool()
    for profile in ("kis-live-sdk-readonly", "kis-paper-sdk"):
        assert json.loads(tool.execute(connection=profile, order_id="001"))["status"] == "error"
    assert not calls
    reply = json.loads(tool.execute(connection="kis-paper-trade", order_id="001", symbol="005930"))
    assert calls == [("VTTC0013U", "001", "002")]
    assert reply["cancel_state"] == "requested" and reply["cancellation_confirmed"] is False
    assert reply["cancel_request_id"] == "003" and reply["order_id"] == "001"


@pytest.mark.parametrize("profile", ["paper", "live-readonly"])
def test_kis_transport_refuses_readonly_post_before_authentication(monkeypatch, profile):
    monkeypatch.setattr(kis, "_headers", lambda *a: pytest.fail("unexpected authentication"))
    with pytest.raises(kis.KISConfigError, match="paper trading"):
        kis._request(kis.KISConfig(profile=profile), "POST", "/write", tr_id="fixture")


@pytest.mark.parametrize("profile,host,tr_id", [
    ("paper", "openapivts.koreainvestment.com:29443", "VTTC0081R"),
    ("live-readonly", "openapi.koreainvestment.com:9443", "TTTC0081R"),
])
def test_daily_totals_follow_kis_pages(monkeypatch, profile, host, tr_id):
    cfg = kis.KISConfig(app_key="k", app_secret="s", account_no="12345678", profile=profile)
    monkeypatch.setattr(kis, "_kst_today", lambda: "20261210")
    monkeypatch.setattr(kis, "_headers", lambda cfg, code, cont: {"tr_id": code, "tr_cont": cont})
    pages = []
    partial = dict(odno="1", ord_dt="20261210", pdno="005930", rmn_qty="2", tot_ccld_qty="3",
                   ord_qty="5", ord_unpr="52000", avg_prvs="51500", ord_tmd="092300")

    def request(method, url, *, params, headers, **kwargs):
        assert method == "GET" and url == f"https://{host}/uapi/domestic-stock/v1/trading/inquire-daily-ccld"
        assert headers["tr_id"] == tr_id and params["PDNO"] == ""
        assert params["INQR_STRT_DT"] == params["INQR_END_DT"] == "20261210"
        venue = params["EXCG_ID_DVSN_CD"]
        pages.append((venue, headers["tr_cont"]))
        if venue != "KRX":
            return _response(200, dict(rt_cd="0", output1=[]))
        if headers["tr_cont"] == "N":
            assert (params["CTX_AREA_FK100"], params["CTX_AREA_NK100"]) == ("a", "b")
            return _response(200, dict(rt_cd="0", output1=[dict(partial, odno="2", rmn_qty="0", cncl_yn="Y")]))
        response = _response(200, dict(rt_cd="0", output1=[partial], ctx_area_fk100="a", ctx_area_nk100="b"))
        response.headers["tr_cont"] = "F"
        return response

    monkeypatch.setattr(requests, "request", request)
    data = kis.get_open_orders(cfg, include_executions=True)
    assert pages == [("KRX", ""), ("KRX", "N"), ("SOR", ""), ("NXT", "")]
    assert data["execution_scope"] == "kis_order_totals"
    assert [r["order_id"] for r in data["executions"]] == ["1", "2"]
    row, = data["open_orders"]
    assert row == data["executions"][0] and row["order_date"] == "20261210"
    assert row["price"] == 52000 and row["avg_fill_price"] == 51500


@pytest.mark.parametrize("change,message", [
    ({"ord_dt": "20261209"}, "KST day"), ({"ord_qty": "4"}, "quantities"),
    ({"ord_qty": "5.5"}, "ord_qty"), ({}, "Repeated KIS order"),
])
def test_kis_invalid_order_totals_fail_the_read(monkeypatch, config, change, message):
    monkeypatch.setattr(kis, "_kst_today", lambda: "20261210")
    row = dict(odno="1", ord_dt="20261210", pdno="005930", rmn_qty="2", tot_ccld_qty="3", ord_qty="5")
    rows = [dict(row, **change)] if change else [row, row]
    monkeypatch.setattr(kis, "_get_paginated", lambda *a, **k: {"output1": rows})
    with pytest.raises(kis.KISAPIError, match=message):
        kis.get_open_orders(config, include_executions=True)
