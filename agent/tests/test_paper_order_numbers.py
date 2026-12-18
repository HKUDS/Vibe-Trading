"""Paper order parameters remain valid before SDK access and after simulation."""

from __future__ import annotations

import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.trading import service
from src.trading.connectors.futu import sdk as futu
from src.trading.connectors.kis import sdk as kis
from src.trading.connectors.okx import sdk as okx
from src.trading.connectors.upbit import sdk as upbit


@pytest.fixture
def broker_access(monkeypatch, tmp_path):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("VIBE_GATEWAY_CACHE_DIR", str(tmp_path / "gateway"))

    def refuse_network(*args, **kwargs):
        pytest.fail("Order validation attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse_network)
    quote = Mock(return_value={"status": "ok", "quote": {"last": 100.0}})
    monkeypatch.setattr(upbit, "get_quote", quote)

    okx_client = Mock()
    okx_client.place_order.return_value = {"code": "0", "data": [{"sCode": "0", "ordId": "123"}]}
    okx_factory = Mock(return_value=okx_client)
    monkeypatch.setattr(okx, "_trade_client", okx_factory)
    monkeypatch.setattr(okx, "load_config", lambda: okx.OKXConfig(
        api_key="test", api_secret="test", passphrase="test", expected_uid="123", profile="paper",
    ))
    monkeypatch.setattr(okx, "_pin_matches", lambda cfg: True)

    post = Mock(return_value={"rt_cd": "0", "output": {"ODNO": "123", "KRX_FWDG_ORD_ORGNO": "001"}})
    monkeypatch.setattr(kis, "_post", post)
    monkeypatch.setattr(kis, "load_config", lambda: kis.KISConfig(
        app_key="test", app_secret="test", account_no="12345678", profile="paper", readonly=False,
    ))

    def futu_order(**terms):
        return 0, [{**terms, "order_id": "123", "order_status": "SUBMITTED"}]

    ctx = Mock()
    ctx.place_order.side_effect = futu_order
    context_factory = Mock(return_value=ctx)
    monkeypatch.setattr(futu, "_trade_ctx", context_factory)
    monkeypatch.setattr(futu, "_require_futu", lambda: SimpleNamespace(
        RET_OK=0, TrdSide=SimpleNamespace(BUY="BUY", SELL="SELL"),
        OrderType=SimpleNamespace(MARKET="MARKET", NORMAL="NORMAL"),
        TimeInForce=SimpleNamespace(DAY="DAY"),
    ))
    monkeypatch.setattr(futu, "_resolve_acc_id", lambda cfg, context: 123)
    monkeypatch.setattr(futu, "_trd_env_enum", lambda cfg: "SIMULATE")
    monkeypatch.setattr(futu, "_unlock_if_live", lambda cfg, context, sdk: None)
    return {"okx": okx_factory, "upbit": quote, "kis": post, "futu": context_factory}


BROKERS = ("okx", "upbit", "kis", "futu")
SYMBOLS = {"okx": "BTC-USDT", "upbit": "KRW-BTC", "kis": "005930", "futu": "HK.00700"}
BAD_NUMBERS = [
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="infinity"),
    pytest.param(float("-inf"), id="negative-infinity"),
    pytest.param(10**400, id="integer-overflow"),
    pytest.param(0, id="zero"),
    pytest.param(-1, id="negative"),
    pytest.param(True, id="boolean"),
]


def submit(broker, **terms):
    return service.place_order(SYMBOLS[broker], broker + "-paper-trade", side="buy", **terms)


@pytest.mark.parametrize("broker", BROKERS)
@pytest.mark.parametrize("bad", BAD_NUMBERS)
def test_invalid_quantity_is_refused_before_access(broker, bad, broker_access):
    result = submit(broker, quantity=bad)
    assert result["status"] == "error"
    broker_access[broker].assert_not_called()


@pytest.mark.parametrize("broker", BROKERS)
@pytest.mark.parametrize("bad", BAD_NUMBERS)
def test_invalid_limit_is_refused_before_access(broker, bad, broker_access):
    result = submit(broker, quantity=2, order_type="limit", limit_price=bad,
                    time_in_force="gtc" if broker == "okx" else "day")
    assert result["status"] == "error"
    broker_access[broker].assert_not_called()


@pytest.mark.parametrize("broker", ("okx", "upbit"))
@pytest.mark.parametrize("bad", BAD_NUMBERS)
def test_invalid_notional_is_refused_before_access(broker, bad, broker_access):
    result = submit(broker, notional=bad)
    assert result["status"] == "error"
    broker_access[broker].assert_not_called()


@pytest.mark.parametrize("broker", ("futu", "kis"))
def test_fractional_shares_are_refused_without_truncation(broker, broker_access):
    result = submit(broker, quantity=1.9)
    assert result["status"] == "error"
    broker_access[broker].assert_not_called()


@pytest.mark.parametrize("broker", BROKERS)
@pytest.mark.parametrize("kind", ("market", "limit"))
def test_healthy_paper_orders_preserve_size_and_price(broker, kind, broker_access):
    terms = {"quantity": 2, "order_type": kind}
    if kind == "limit":
        terms.update(limit_price=100, time_in_force="gtc" if broker == "okx" else "day")
    result = submit(broker, **terms)
    assert result["status"] == "ok", result
    assert result["environment"] == "paper"
    broker_access[broker].assert_called_once()
    if broker == "futu":
        assert result["quantity"] == 2
    elif broker == "kis":
        body = broker_access[broker].call_args.kwargs["body"]
        assert body["ORD_QTY"] == "2"
        assert body["ORD_UNPR"] == ("100" if kind == "limit" else "0")
    elif broker == "upbit":
        assert result["quantity"] == 2
        assert result["fill_price"] == 100
    else:
        sdk_terms = broker_access[broker].return_value.place_order.call_args.kwargs
        assert sdk_terms["sz"] == "2"
        assert sdk_terms.get("px") == ("100" if kind == "limit" else None)


def test_upbit_conversion_overflow_cannot_report_a_successful_fill(broker_access):
    broker_access["upbit"].return_value = {"status": "ok", "quote": {"last": 1e-308}}
    result = submit("upbit", notional=1e308)
    assert result["status"] == "error"
