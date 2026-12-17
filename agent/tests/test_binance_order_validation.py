"""Reject invalid paper-order numbers before constructing a Binance client."""

from __future__ import annotations

import socket
from unittest.mock import Mock

import pytest

from src.trading import service
from src.trading.connectors.binance import sdk


@pytest.fixture
def exchange(monkeypatch, tmp_path):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("VIBE_GATEWAY_CACHE_DIR", str(tmp_path / "gateway"))

    def reject_network(*args, **kwargs):
        pytest.fail("paper-order validation attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", reject_network)
    client = Mock()
    client.create_order.return_value = {
        "id": "123", "symbol": "BTC/USDT", "side": "buy", "status": "open",
    }
    factory = Mock(return_value=client)
    monkeypatch.setattr(sdk, "_exchange", factory)
    return factory


@pytest.mark.parametrize("field", ["quantity", "notional", "limit_price"])
@pytest.mark.parametrize(
    "value",
    [
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="positive-infinity"),
        pytest.param(float("-inf"), id="negative-infinity"),
        pytest.param("nan", id="text-nan"),
        pytest.param("1e400", id="text-overflow"),
        pytest.param("-1e400", id="negative-text-overflow"),
        pytest.param(10**400, id="integer-overflow"),
        pytest.param(0, id="zero"),
        pytest.param(-1, id="negative"),
    ],
)
def test_invalid_order_number_is_refused_before_client_creation(field, value, exchange):
    arguments = {field: value}
    if field == "limit_price":
        arguments.update(quantity=0.01, order_type="limit")

    result = service.place_order(
        "BTC/USDT", "binance-paper-trade", side="buy", **arguments
    )

    assert result["status"] == "error"
    assert field.split("_")[0] in result["error"].lower()
    assert result["environment"] == "paper"
    exchange.assert_not_called()


@pytest.mark.parametrize(
    ("arguments", "expected_order"),
    [
        (
            {"quantity": 0.01},
            ("BTC/USDT", "market", "buy", 0.01, None, {}),
        ),
        (
            {"notional": 25},
            ("BTC/USDT", "market", "buy", 25.0, None, {"quoteOrderQty": 25.0}),
        ),
        (
            {"quantity": "0.01", "order_type": "limit", "limit_price": "50000.5", "time_in_force": "gtc"},
            ("BTC/USDT", "limit", "buy", 0.01, 50000.5, {"timeInForce": "GTC"}),
        ),
    ],
    ids=["market-quantity", "market-notional", "limit-text-numbers"],
)
def test_healthy_paper_order_reaches_only_the_testnet_client(arguments, expected_order, exchange):
    result = service.place_order(
        "BTC/USDT", "binance-paper-trade", side="buy", **arguments
    )

    assert result["status"] == "ok"
    assert result["order_id"] == "123"
    assert result["environment"] == "paper"
    exchange.assert_called_once()
    config = exchange.call_args.args[0]
    assert config.profile == "paper"
    assert config.is_testnet is True
    assert config.host == sdk.DEFAULT_TESTNET_HOST
    exchange.return_value.create_order.assert_called_once_with(*expected_order)
