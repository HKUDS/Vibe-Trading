"""Human SDK mandate binding, using isolated files and no broker network."""

import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

import api_server
from src.live import paths
from src.live.daily_count import read_daily_count
from src.live.mandate.store import load_mandate
from src.tools.propose_mandate_tool import ProposeMandateProfilesTool
from src.trading import service
from src.trading.connectors.alpaca import sdk as alpaca
from src.trading.connectors.etoro import sdk as etoro
from src.trading.connectors.futu import sdk as futu
from src.trading.connectors.tiger import sdk as tiger

pytestmark = pytest.mark.unit


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "get_runtime_root", lambda: tmp_path)
    for sdk in (alpaca, tiger, futu):
        monkeypatch.setattr(sdk, "get_runtime_root", lambda: tmp_path)
    monkeypatch.setattr(api_server, "_live_broker_adapter", lambda broker: pytest.fail("SDK commit accessed MCP"))
    return TestClient(api_server.app, client=("127.0.0.1", 50000))


def _proposal(broker):
    payload = json.loads(ProposeMandateProfilesTool().execute(
        broker=broker,
        ceilings={"universe": ["US.AAPL" if broker == "futu" else "AAPL"], "account_funding_usd": 5000, "max_order_usd": 1500,
                  "max_total_exposure_usd": 5000, "daily_trade_cap": 10,
                  "leverage": "none", "instruments": ["equity"]},
    ))
    assert "account_ref" not in payload["account"]
    return {"broker": broker, "proposal_id": payload["proposal_id"],
            "selected_ordinal": 1, "consent_ack": True}


def _empty_etoro_book():
    return {key: [] for key in (
        "positions", "orders", "ordersForOpen", "entryOrders", "stockOrders", "mirrors",
        "exitOrders", "ordersForClose", "ordersForCloseMultiple",
    )}


@pytest.mark.parametrize("broker", ["alpaca", "tiger", "futu", "etoro"])
def test_fresh_account_required_for_human_commit_and_dispatch(client, monkeypatch, broker):
    sdk = {"alpaca": alpaca, "tiger": tiger, "futu": futu, "etoro": etoro}[broker]
    ref = "9007199254740993" if broker == "futu" else "12345678"
    state = {"account": ref}
    posted = []
    if broker == "etoro":
        monkeypatch.setattr(etoro, "get_user_profile", lambda cfg: {
            "realCid": int(state["account"]), "demoCid": 10, "scopes": ["etoro-public:real:write"],
        })
    if broker == "tiger":
        monkeypatch.setattr(tiger, "load_config", lambda: tiger.TigerConfig(account=ref))
    if broker == "futu":
        def choices(config):
            assert config.profile == "live-readonly"
            return [{"account_ref": state["account"], "deactivated": False},
                    {"account_ref": "10000001", "deactivated": True}]
        monkeypatch.setattr(futu, "account_choices", choices)

    def balance(config):
        assert config.profile in ("live", "live-readonly")
        if broker == "futu":
            assert config.acc_id == int(ref)
            return {"status": "ok", "trd_env": "REAL", "acc_id": int(state["account"])}
        if broker == "etoro":
            return {"status": "ok", "environment": "live",
                    "account_scope": sha256(f"etoro:live:{ref}".encode()).hexdigest(), "account": {
                "portfolio": {"clientPortfolio": _empty_etoro_book()},
                "pnl": {"account_currency": "USD"},
                "aggregated_portfolio": {
                    "cid": int(ref), "accountCurrency": "USD", "mirrors": [], "instrumentAggregates": [],
                },
            }}
        account = state["account"]
        if broker == "alpaca":
            account = {"account_number": account, "status": "ACTIVE", "currency": "USD", "trading_blocked": False,
                       "account_blocked": False, "trade_suspended_by_user": False, **state.get("restrictions", {})}
        return {"status": "ok", "account": account, "is_paper": False, **state.get("read_flags", {})}

    def positions(config):
        return {"status": "ok", "positions": state.get("holdings", []), "environment": "live",
                **({"account_scope": sha256(f"etoro:live:{ref}".encode()).hexdigest()} if broker == "etoro" else {}),
                "book_clear": broker == "etoro", "is_paper": False, "trd_env": "REAL",
                "acc_id": int(ref), "account": state.get("book", ref)}

    def submit(config, **kwargs):
        posted.append(config)
        if broker == "alpaca":
            return {"status": "ok", "order_id": "test-order", "client_order_id": kwargs["client_order_id"],
                    "order_evidence": {
                        **kwargs, "broker_order_id": "test-order", "order_status": "new",
                        "filled_qty": "0", "submitted_at": "2026-12-16T01:00:00Z",
                    }}
        scope = {
            "tiger": {"account": ref, "is_paper": False},
            "futu": {"acc_id": int(ref), "trd_env": "REAL", "broker_order_status": "SUBMITTED"},
            "etoro": {"environment": "live", "request_id": "test-request"},
        }[broker]
        return {"status": "ok", "order_id": "test-order", "profile": "live",
                "symbol": kwargs["symbol"], "side": kwargs["side"], **scope}

    if broker != "etoro":
        monkeypatch.setattr(sdk, "get_open_orders", lambda cfg: {
            "status": "ok", "is_paper": False, "open_orders": state.get("orders", []),
            "account": state.get("order_account", ref), "trd_env": "REAL",
            "acc_id": int(state.get("order_account", ref)),
        })
    monkeypatch.setattr(sdk, "get_account_snapshot", balance)
    monkeypatch.setattr(sdk, "get_positions", positions)
    monkeypatch.setattr(sdk, "get_quote", lambda symbol, **kw: {"status": "ok", "symbol": symbol, "quote": {"last": 10}})
    monkeypatch.setattr(sdk, "place_order", submit)
    proposal = _proposal(broker)
    listing = client.get("/live/accounts", params={"broker": broker}).json()
    assert listing["account_selection_required"]
    choice = listing["accounts"][0]
    assert choice["account_ref"] == ref and ref not in choice["label"]
    assert not choice["agentic_allowed"] and choice["sdk_binding_available"]
    assert client.post("/mandate/commit", json=proposal).status_code == 400
    if broker == "futu":
        assert client.post("/mandate/commit", json=dict(proposal, account_ref="10000001")).status_code == 400
    proposal["account_ref"] = ref
    if broker == "alpaca":
        for flags in ({"account_blocked": True}, {"trade_suspended_by_user": True}, {"currency": "EUR"}):
            state["restrictions"] = flags
            for response in (client.get("/live/accounts?broker=alpaca"), client.post("/mandate/commit", json=proposal)):
                assert response.status_code == 409 and ref not in response.text
                assert response.json()["detail"]["code"] == "alpaca_account_unavailable"
            assert load_mandate(broker) is None
        state["restrictions"] = {}
        for conflict in ({"profile": "paper"}, {"partial": True}, {"account_number": "87654321"}):
            state["read_flags"] = conflict
            for response in (client.get("/live/accounts?broker=alpaca"), client.post("/mandate/commit", json=proposal)):
                assert response.status_code == 409
                assert ref not in response.text and "87654321" not in response.text
            assert load_mandate(broker) is None
        state["read_flags"] = {}
    state["account"] = "87654321"
    assert client.post("/mandate/commit", json=proposal).status_code == 400
    assert load_mandate(broker) is None
    state["account"] = ref
    result = client.post("/mandate/commit", json=proposal)
    assert result.status_code == 200, result.text
    assert load_mandate(broker).consent.account_ref == ref
    assert not posted

    refused = service.place_order("MSFT", f"{broker}-live-trade", side="buy", quantity=1)
    assert refused["breach"]["limit"] == "allowed_symbols"

    symbol = "US.AAPL" if broker == "futu" else "AAPL"

    def order(side="buy", quantity=1, **overrides):
        return service.place_order(symbol, f"{broker}-live-trade", side=side, quantity=quantity, **overrides)

    state["account"] = "87654321"
    assert order()["status"] == "blocked"
    state["account"] = ref
    if broker == "tiger":
        assert order(account="87654321")["status"] == "blocked"
        state["book"] = "87654321"
        assert order()["status"] == "blocked"
        state["book"] = ref
    if broker in {"tiger", "futu"}:
        state["orders"] = [{"order_id": "pending"}]
        assert "outstanding" in order()["reason"]
        state["orders"] = []
        state["order_account"] = "87654321"
        assert "outstanding" in order()["reason"]
        state["order_account"] = ref
        state["orders"] = [{"order_id": "buy1", "reserved_usd": 4991.0}]
        assert order()["breach"]["limit"] == "max_total_exposure_usd"
        state["orders"] *= 2
        assert "outstanding" in order()["reason"]
        state["orders"] = [{"order_id": "buy1", "reserved_usd": 1250.0},
                           {"order_id": "buy2", "reserved_usd": 3741.0}]
        assert order()["breach"]["limit"] == "max_total_exposure_usd"
        state["orders"] = [{"order_id": "buy1", "reserved_usd": 1.0}]
    if broker in {"tiger", "futu", "alpaca"}:
        stock = dict(symbol=symbol, code=symbol, quantity=5, qty=5, exact_quantity="5",
                     market_value=50, side="long", position_side="LONG", market="US",
                     currency="USD", sec_type="STK", asset_class="us_equity")
        sale = dict(symbol=symbol, code=symbol, action="SELL", trd_side="SELL", side="sell",
                    asset_class="us_equity", order_class="simple", has_legs=False, order_type="limit",
                    quantity="3", filled_qty="1", limit_price="10", status="partially_filled",
                    pending_sell_qty="2", reserved_usd=None)
        state["orders"] = [dict(sale, order_id="s1"), dict(sale, order_id="s2")]
        assert order()["status"] == "blocked"
        for holdings in ([stock, stock], [dict(stock, symbol="OTHER", code="OTHER")],
                         [dict(stock, side="short", position_side="SHORT", quantity=-5)],
                         [dict(stock, currency="HKD", asset_class="us_option")]):
            state["holdings"] = holdings
            assert "outstanding" in order()["reason"]
        state["holdings"] = [stock]
        assert "outstanding" in order("sell", 2)["reason"]
        amount_sale = order("sell", None, notional=10)
        assert amount_sale["status"] == "blocked"
        if broker == "futu":
            assert amount_sale["reason_code"] == "futu_quantity_required"
        else:
            assert "outstanding" in amount_sale["reason"]
        stock.update(qty_available="0", can_sell_qty=0, salable_qty=0)
        assert "outstanding" in order("sell", 1)["reason"]
        stock.update(qty_available="1", can_sell_qty=1, salable_qty=1)
    assert not posted and read_daily_count(broker) == 0
    assert order("buy" if broker == "etoro" else "sell")["status"] == "ok"
    assert len(posted) == read_daily_count(broker) == 1


def test_account_lookup_error_is_sanitized(client, monkeypatch):
    def failed(config):
        raise RuntimeError("sensitive SDK diagnostics")

    monkeypatch.setattr(alpaca, "get_account_snapshot", failed)
    response = client.get("/live/accounts", params={"broker": "alpaca"})
    assert response.status_code == 503
    assert "sensitive" not in response.text


@pytest.mark.parametrize("value", [1, "true", "yes"])
def test_commit_requires_literal_consent_before_lookup(client, monkeypatch, value):
    monkeypatch.setattr(api_server, "_live_account_choices", lambda broker: pytest.fail("unexpected lookup"))
    body = dict(_proposal("alpaca"), account_ref="12345678", consent_ack=value)
    assert client.post("/mandate/commit", json=body).status_code == 422
    assert load_mandate("alpaca") is None


@pytest.mark.parametrize("field", ["selected_ordinal", "lifetime_days"])
@pytest.mark.parametrize("value", [True, 1.0, "1"])
def test_commit_requires_integer_selection_before_lookup(client, monkeypatch, field, value):
    monkeypatch.setattr(api_server, "_live_account_choices", lambda broker: pytest.fail("unexpected lookup"))
    body = dict(_proposal("alpaca"), account_ref="12345678")
    body[field] = value
    assert client.post("/mandate/commit", json=body).status_code == 422
    assert load_mandate("alpaca") is None


def _check_quote_expiry(order, sdk, monkeypatch, now, broker):
    from src.live import sdk_order_gate

    original = sdk._matches_live_scope
    with monkeypatch.context() as patch:
        def slow_scope(*args):
            result = original(*args)
            patch.setattr(sdk_order_gate, "_quote_now", lambda: now + timedelta(seconds=301))
            return result

        patch.setattr(sdk, "_matches_live_scope", slow_scope)
        assert order()["reason_code"] == "quote_expired"
    assert read_daily_count(broker) == 0


def test_okx_spot_authority_uses_subaccount_and_wallet(client, monkeypatch):
    from types import SimpleNamespace
    from src.trading.connectors.okx import sdk

    now = datetime.now(timezone.utc)
    stamp = int(now.timestamp() * 1000)
    cfg = sdk.OKXConfig(api_key="offline", api_secret="offline", passphrase="offline")
    monkeypatch.setattr(sdk, "load_config", lambda: cfg)
    identities = []
    sent = []
    uid = "9007199254740993"
    wallet = [{"ccy": "USDT", "eq": "1000", "eqUsd": "1000"}]
    def identity():
        return {"code": "0", "data": [{"uid": identities.pop(0) if identities else uid,
                                        "mainUid": "11111", "acctLv": "1"}]}

    def send(**kwargs):
        sent.append(kwargs)
        return {"code": "0", "data": [{"sCode": "0", "ordId": "fixture"}]}

    account = SimpleNamespace(
        get_account_config=identity,
        get_account_balance=lambda: {"code": "0", "data": [{"totalEq": "1000", "details": wallet}]},
        get_positions=lambda: {"code": "0", "data": []},
    )
    monkeypatch.setattr(sdk, "_account_client", lambda _: account)
    pending = []
    monkeypatch.setattr(sdk, "_trade_client", lambda _: SimpleNamespace(
        place_order=send, get_order_list=lambda: {"code": "0", "data": pending}))
    monkeypatch.setattr(sdk, "_market_client", lambda _: SimpleNamespace(
        get_ticker=lambda **kw: {"code": "0", "data": [{"instId": "BTC-USDT", "last": "50000", "ts": stamp}]}))
    proposal = json.loads(ProposeMandateProfilesTool().execute(
        broker="okx", ceilings={"universe": ["BTC-USDT"], "instruments": ["crypto"],
                                "account_funding_usd": 1000, "max_order_usd": 100},
    ))
    listing = client.get("/live/accounts", params={"broker": "okx"}).json()
    assert listing["account_selection_required"]
    choice, = listing["accounts"]
    assert uid not in str(choice) and choice["label"].endswith(uid[-4:])
    body = {"broker": "okx", "proposal_id": proposal["proposal_id"], "selected_ordinal": 1,
            "account_ref": choice["account_ref"], "consent_ack": True}
    identities.append("11111")
    assert client.post("/mandate/commit", json=body).status_code == 400
    result = client.post("/mandate/commit", json=body)
    assert result.status_code == 200, result.text

    cancelled = []

    def cancel(**kwargs):
        cancelled.append(kwargs)
        return {"code": "0", "data": [{"sCode": "0", "ordId": "17"}]}

    with monkeypatch.context() as patch:
        patch.setattr(sdk, "_trade_client", lambda _: SimpleNamespace(cancel_order=cancel))
        identities.append("11111")
        assert service.cancel_order("17", "okx-live-trade", symbol="BTC-USDT")["status"] == "blocked"
        assert not cancelled
        assert service.cancel_order("17", "okx-live-trade", symbol="BTC-USDT")["cancel_state"] == "requested"
        assert cancelled == [{"instId": "BTC-USDT", "ordId": "17"}]
        assert read_daily_count("okx") == 0

    def order():
        return service.place_order("BTC-USDT", "okx-live-trade", side="buy", quantity=0.0001)

    fresh = stamp
    for stamp in (fresh - 301_000, fresh + 60_000, None):
        assert order()["status"] == "blocked"
    stamp = fresh
    _check_quote_expiry(order, sdk, monkeypatch, now, "okx")

    for i in range(4):
        identities[:] = [uid] * i + ["11111"]
        assert order()["status"] == "blocked"
    identities.clear()
    wallet[:] = [{"ccy": "BTC", "eq": "0.01998", "eqUsd": "999"},
                 {"ccy": "USDT", "eq": "1", "eqUsd": "1"}]
    assert order()["breach"]["limit"] == "max_total_exposure_usd"
    wallet[0].pop("eqUsd")
    assert order()["status"] == "blocked"
    assert not sent and read_daily_count("okx") == 0
    wallet[:] = [{"ccy": "USDT", "eq": "1000", "eqUsd": "1000"}]
    wallet[0]["eq"] = "10"
    assert order()["breach"]["limit"] == "max_order_notional_usd"
    wallet[0]["eq"] = "1000"
    with monkeypatch.context() as patch:
        patch.setattr(sdk, "get_quote", lambda *args, **kw: {"status": "error"})
        patch.setattr("src.live.enforcement.last_price_usd", lambda *args: pytest.fail("No FX fallback"))
        assert order()["status"] == "blocked"
    pending.append(dict(instId="ETH-USDT", instType="SPOT", tdMode="cash", side="buy", ordType="limit",
                        ordId="123", state="partially_filled", sz="2", accFillSz="1", px="999"))
    assert order()["breach"]["limit"] == "max_total_exposure_usd"
    pending[0]["px"] = "510"
    pending[0]["accFillSz"] = None
    assert order()["status"] == "blocked"
    pending[0]["accFillSz"] = "1.99"
    assert not sent
    result = order()
    assert result["status"] == "ok", result
    assert len(sent) == 1 and sent[0]["tgtCcy"] == "base_ccy"
    assert read_daily_count("okx") == 1


@pytest.mark.parametrize("symbols", [[], ["AAPL"], ["BTC/USDT"], ["BTC-USDT-SWAP"], ["BTC-ETH"]])
def test_okx_proposal_requires_supported_spot_pairs(client, symbols):
    result = json.loads(ProposeMandateProfilesTool().execute(broker="okx", ceilings={"universe": symbols}))
    assert result["status"] == "error" and "BTC-USDT" in result["error"]
    assert "proposal_id" not in result


def test_binance_mandate_checks_uid_balance_and_open_orders(client, monkeypatch):
    from decimal import Decimal
    from src.trading.connectors.binance import sdk, spot

    now = datetime.now(timezone.utc)
    stamp = int(now.timestamp() * 1000)
    cfg = sdk.BinanceConfig(api_key="offline", api_secret="offline", profile="live")
    monkeypatch.setattr(sdk, "load_config", lambda: cfg)
    monkeypatch.setattr(spot, "usdt_reference", lambda: (Decimal("1.01"), now.isoformat()))
    ex = sdk._exchange(cfg)
    ex.set_markets([{
        "id": "BTCUSDT", "symbol": "BTC/USDT", "base": "BTC", "quote": "USDT",
        "type": "spot", "spot": True, "swap": False, "future": False,
        "option": False, "contract": False, "linear": None, "inverse": None,
    }])
    monkeypatch.setattr(sdk, "_exchange", lambda _: ex)
    monkeypatch.setattr(ex, "fetch", lambda *a, **kw: pytest.fail("No outbound requests"))
    uid = 9007199254740993
    account = {"accountType": "SPOT", "canTrade": True, "uid": uid,
               "balances": [{"asset": "USDT", "free": "1000", "locked": "0"}]}
    changes, pending, sent = [], [], []

    def read(params):
        return {**account, **(changes.pop(0) if changes else {})}

    def submit(symbol, kind, side, *rest):
        sent.append(symbol)
        return {"symbol": symbol, "id": "789", "side": side, "type": kind, "status": "closed"}

    monkeypatch.setattr(ex, "privateGetAccount", read)
    monkeypatch.setattr(ex, "privateGetOpenOrders", lambda _: pending)
    monkeypatch.setattr(ex, "sapi_get_simple_earn_flexible_position", lambda _: {"rows": [], "total": 0})
    monkeypatch.setattr(ex, "fetch_ticker", lambda symbol: {"symbol": symbol, "last": 50000, "timestamp": stamp})
    monkeypatch.setattr(ex, "create_order", submit)
    listing = client.get("/live/accounts", params={"broker": "binance"}).json()
    assert listing["account_selection_required"]
    choice, = listing["accounts"]
    assert str(uid) not in str(listing) and choice["label"].endswith("0993")
    proposal = json.loads(ProposeMandateProfilesTool().execute(
        broker="binance", ceilings={"universe": ["BTC-USDT"], "account_funding_usd": 1000, "max_order_usd": 100},
    ))
    body = {"broker": "binance", "proposal_id": proposal["proposal_id"], "selected_ordinal": 1,
            "account_ref": choice["account_ref"], "consent_ack": True}
    for change in [{"uid": uid + 1}, {"canTrade": False}, {"canTrade": 1}, {"accountType": "MARGIN"}]:
        changes.append(change)
        assert client.post("/mandate/commit", json=body).status_code == (400 if "uid" in change else 503)
        assert load_mandate("binance") is None
    assert client.post("/mandate/commit", json=body).status_code == 200

    cancelled = []

    def cancel(params):
        cancelled.append(params)
        return {"symbol": "BTCUSDT", "orderId": 17, "status": "CANCELED", "side": "BUY",
                "type": "LIMIT", "price": "50000", "origQty": "0.001", "executedQty": "0"}

    monkeypatch.setattr(ex, "privateDeleteOrder", cancel)
    changes.append({"uid": uid + 1})
    assert service.cancel_order("17", "binance-live-trade", symbol="BTC-USDT")["status"] == "blocked"
    assert not cancelled
    changes.append({"canTrade": False})
    assert service.cancel_order("17", "binance-live-trade", symbol="BTC-USDT")["cancel_state"] == "confirmed"
    assert len(cancelled) == 1 and read_daily_count("binance") == 0

    def order():
        return service.place_order("BTC-USDT", "binance-live-trade", side="buy", quantity=0.0001)

    fresh = stamp
    for stamp in (fresh - 301_000, fresh + 60_000, None):
        assert order()["status"] == "blocked"
    stamp = fresh
    _check_quote_expiry(order, sdk, monkeypatch, now, "binance")
    with monkeypatch.context() as patch:
        stale = (now - timedelta(seconds=301)).isoformat()
        patch.setattr(spot, "usdt_reference", lambda: (Decimal("1.01"), stale))
        assert order()["status"] == "blocked"

    for change in [{"uid": uid + 1}, {"canTrade": False}, {"balances": []}]:
        for i in range(3):
            changes[:] = [{}] * i + [change]
            assert order()["status"] == "blocked", (change, i)
    changes.clear()
    account["balances"].append({"asset": "BTC", "free": "0.0198", "locked": "0"})
    assert order()["breach"]["limit"] == "max_total_exposure_usd"
    account["balances"].pop()
    pending.append({"symbol": "BTCUSDT", "orderId": 17, "price": "50000", "origQty": "0.02",
                    "executedQty": "0.0002", "status": "PARTIALLY_FILLED", "side": "BUY", "type": "LIMIT",
                    "time": 1700000000000})
    assert order()["breach"]["limit"] == "max_total_exposure_usd"
    assert not sent and read_daily_count("binance") == 0
    pending[0]["executedQty"] = "0.0199"
    result = order()
    assert result["status"] == "ok", result
    assert sent == ["BTC/USDT"] and read_daily_count("binance") == 1

def test_live_sdk_accounts_cover_all_writable_profiles():
    from src.live.mandate.sdk_accounts import SDK_ACCOUNT_BROKERS
    from src.trading.profiles import BUILTIN_PROFILES

    writable = [p for p in BUILTIN_PROFILES if p.environment == "live"
                and p.transport == "broker_sdk" and not p.readonly]
    assert {p.connector for p in writable} == SDK_ACCOUNT_BROKERS
    assert all("orders.place.requires_mandate" in p.capabilities and
               "orders.place" not in p.capabilities for p in writable)


@pytest.mark.parametrize("fault", [
    None, "first_pending", "first_mirrors_missing", "second_delayed", "second_missing_close",
    "wrong_account", "missing_account", "aggregate_holdings", "aggregate_copies", "invalid_cid",
    "switched_positions", "final_failed", "final_alias", "final_partial", "final_scopes",
])
def test_etoro_real_identity_and_unified_receipt_via_http_replay(client, monkeypatch, fault):
    from src.trading.connectors.etoro import client as api
    from requests import Response

    calls = []
    profile = {"realCid": 12345678, "demoCid": 12, "scopes": ["etoro-public:trade.real:write"]}

    def transport(method, url, **kwargs):
        calls.append((method, url))
        assert "/demo" not in url
        if url.endswith("/api/v1/me"):
            payload = dict(profile)
            books = sum(path.endswith("/portfolio") for _, path in calls)
            if fault == "switched_positions" and books == 0 and accepted_consent:
                payload["realCid"] = 87654321
            if books == 2:
                payload.update({
                    "final_failed": {"success": False, "errorMessage": "private failure"},
                    "final_alias": {"realCID": 87654321},
                    "final_partial": {"partial": True},
                    "final_scopes": {"scopes": [None, "etoro-public:real:write"]},
                }.get(fault, {}))
        elif url.endswith("/portfolio"):
            first = sum(path.endswith("/portfolio") for _, path in calls) == 1
            observed = _empty_etoro_book()
            if first and fault == "first_pending":
                observed["ordersForOpen"] = [{"orderID": 21}]
            if first and fault == "first_mirrors_missing":
                del observed["mirrors"]
            if not first and fault == "second_delayed":
                observed["delayedOrderForOpen"] = [{"orderID": 22}]
            if not first and fault == "second_missing_close":
                del observed["ordersForClose"]
            payload = {"clientPortfolio": observed}
        elif url.endswith("/aggregate-portfolio"):
            payload = {"accountCurrency": "USD", "accountTotals": {"accountCurrentPnl": 0},
                       "cid": 12345678, "instrumentAggregates": [], "mirrors": []}
            if fault == "wrong_account":
                payload["cid"] = 777
            if fault == "missing_account":
                del payload["cid"]
            if fault == "invalid_cid":
                payload["cid"] = "12345678"
            if fault == "aggregate_holdings":
                payload["instrumentAggregates"] = [{"instrumentId": 15}]
            if fault == "aggregate_copies":
                payload["mirrors"] = [{"mirrorId": 14}]
        else:
            assert method == "POST" and url.endswith("/api/v2/trading/execution/orders")
            assert kwargs["json"]["amount"] == 20
            payload = {"orderId": 17}
        response = Response()
        response.status_code = 200
        response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(api, "load_config", lambda: api.EtoroConfig(api_key="k", user_key="u"))
    api.set_client_factory(lambda cfg: api.EtoroClient(cfg, transport=transport))
    try:
        proposal = dict(_proposal("etoro"), account_ref="12345678")
        accepted_consent = False
        accepted = client.post("/mandate/commit", json=proposal)
        assert accepted.status_code == 200, accepted.text
        accepted_consent = True
        result = service.place_order("AAPL", "etoro-live-trade", side="buy", notional=20)
        if fault:
            assert result["status"] == "blocked", result
            assert all(method == "GET" for method, _ in calls)
            assert read_daily_count("etoro") == 0
            return
        assert result["status"] == "ok", result
        assert result["order_id"] == "17" and result["execution_confirmed"] is False
        assert calls[-2][1].endswith("/api/v1/me")
        assert [m for m, _ in calls if m != "GET"] == ["POST"]
    finally:
        api.set_client_factory(None)


@pytest.mark.parametrize("conflict", [
    {"success": False}, {"status": "failed"}, {"errorCode": 41}, {"errors": ["private failure"]},
    {"realCID": 87654321}, {"demoCID": 12345678}, {"environment": "paper"}, {"partial": True},
    {"scopes": [None, "etoro-public:real:write"]}, {"demoCid": -1},
])
def test_etoro_contradictory_identity_cannot_authorize(client, monkeypatch, conflict):
    profile = {"realCid": 12345678, "demoCid": 12, "scopes": ["etoro-public:real:write"], **conflict}
    monkeypatch.setattr(etoro, "get_user_profile", lambda cfg: profile)
    proposal = dict(_proposal("etoro"), account_ref="12345678")
    for response in (client.get("/live/accounts?broker=etoro"), client.post("/mandate/commit", json=proposal)):
        assert response.status_code == 503
        assert "private failure" not in response.text and "12345678" not in response.text
    assert load_mandate("etoro") is None
