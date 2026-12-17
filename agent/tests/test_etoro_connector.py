"""Tests for the eToro Public API connector."""

from __future__ import annotations

import json
from typing import Any

import pytest

from src.live import registry
from src.live.classification import ToolClass, classify_tool
from src.trading import profiles, service
from src.trading.connectors.etoro import sdk as etoro_sdk
from src.trading.connectors.etoro.client import (
    EtoroClient,
    EtoroConfig,
    EtoroConfigError,
    build_config,
    aggregate_portfolio_path,
    copy_root,
    execution_root,
    execution_v1_root,
    info_root,
    positions_root,
    set_client_factory,
)
from src.trading.connectors.etoro.classification import ETORO_TOOL_CLASS
from src.trading.connectors.etoro.profiles import ETORO_PAPER_TRADE_CAPABILITIES

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _reset_etoro_client_factory() -> None:
    from src.trading.connectors.etoro.instruments import reset_instrument_type_cache

    reset_instrument_type_cache()
    yield
    reset_instrument_type_cache()
    set_client_factory(None)


class _FakeResponse:
    def __init__(self, status_code: int, payload: Any = None, headers: dict[str, str] | None = None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.content = b"{}" if payload is not None else b""

    def json(self) -> Any:
        return self._payload


def _transport_factory(responses: dict[tuple[str, str], _FakeResponse]):
    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        key = (method.upper(), url.split("public-api.etoro.com", 1)[-1])
        if key not in responses:
            raise AssertionError(f"unexpected request {key}")
        return responses[key]

    return _transport


def test_etoro_profiles_registered() -> None:
    ids = {profile.id for profile in profiles.list_profiles()}
    assert {
        "etoro-paper-sdk",
        "etoro-paper-trade",
        "etoro-live-sdk-readonly",
        "etoro-live-trade",
    } <= ids

    paper = profiles.profile_by_id("etoro-paper-trade")
    live = profiles.profile_by_id("etoro-live-trade")
    assert paper.connector == "etoro"
    assert live.connector == "etoro"
    assert paper.environment == "paper"
    assert live.environment == "live"
    assert "orders.place" in paper.capabilities
    assert "orders.cancel" in paper.capabilities
    assert "orders.place.requires_mandate" in live.capabilities


def test_trade_profile_lists_capabilities_by_environment() -> None:
    paper = profiles.profile_by_id("etoro-paper-trade")
    live = profiles.profile_by_id("etoro-live-trade")
    assert set(ETORO_PAPER_TRADE_CAPABILITIES) <= set(paper.capabilities)
    assert "copy.start" not in paper.capabilities
    assert "orders.place" in paper.capabilities
    assert "copy.start" in live.capabilities
    assert "orders.place.requires_mandate" in live.capabilities


def test_demo_and_real_paths_separated() -> None:
    paper = EtoroConfig(profile="paper", api_key="k", user_key="u")
    live = EtoroConfig(profile="live", api_key="k", user_key="u")
    assert execution_root(paper) == "/api/v2/trading/execution/demo"
    assert execution_root(live) == "/api/v2/trading/execution"
    assert execution_v1_root(paper).endswith("/demo")
    assert "/demo" not in execution_v1_root(live)
    assert info_root(paper).endswith("/demo")
    assert aggregate_portfolio_path(paper).endswith("/demo/aggregate-portfolio")
    assert aggregate_portfolio_path(live) == "/api/v1/trading/info/aggregate-portfolio"
    assert copy_root(live) == "/api/v2/trading/copy"
    assert positions_root(paper).endswith("/demo")
    assert paper.api_key == live.api_key


def test_copy_root_refuses_a_paper_config() -> None:
    """Copy has no demo path, so a paper config must get a refusal, not the real one.

    Every other root encodes paper/live in the path. If ``copy_root`` simply
    returned the real route for a paper config, the only thing keeping demo
    credentials off the live copy endpoint would be each call site remembering
    to check first.
    """
    paper = EtoroConfig(profile="paper", api_key="k", user_key="u")
    with pytest.raises(EtoroConfigError) as excinfo:
        copy_root(paper)
    assert "demo (paper)" in str(excinfo.value)
    assert copy_root(EtoroConfig(profile="live-readonly", api_key="k", user_key="u"))
    assert copy_root(EtoroConfig(profile="live", api_key="k", user_key="u"))


def test_shared_credentials_across_paper_and_live_profiles(monkeypatch, tmp_path) -> None:
    cfg_path = tmp_path / "etoro.json"
    cfg_path.write_text(
        json.dumps({"api_key": "shared-key", "user_key": "shared-user", "profile": "paper"}),
        encoding="utf-8",
    )
    monkeypatch.setattr("src.trading.connectors.etoro.client.config_path", lambda: cfg_path)
    paper_cfg = build_config({"profile": "paper"}, None)
    live_cfg = build_config({"profile": "live"}, None)
    assert paper_cfg.api_key == "shared-key"
    assert live_cfg.api_key == "shared-key"
    assert live_cfg.user_key == "shared-user"
    assert paper_cfg.is_paper is True
    assert live_cfg.is_paper is False


def test_every_request_has_unique_request_id() -> None:
    seen: list[str] = []
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        seen.append(kwargs["headers"]["x-request-id"])
        return _FakeResponse(200, {})

    client = EtoroClient(cfg, transport=_transport)
    client.request("GET", "/api/v1/market-data/search", params={"search": "AAPL"}, allow_retry=True)
    client.request("GET", "/api/v1/market-data/search", params={"search": "MSFT"}, allow_retry=True)
    assert len(seen) == 2
    assert seen[0] != seen[1]


def test_credentials_redacted_in_public_config() -> None:
    cfg = EtoroConfig(profile="paper", api_key="secret-key", user_key="secret-user")
    from src.trading.connectors.etoro.client import public_config

    payload = public_config(cfg)
    assert "secret-key" not in json.dumps(payload)
    assert payload["api_key_configured"] is True


def test_check_status_not_configured() -> None:
    cfg = EtoroConfig(profile="live-readonly", api_key="", user_key="")
    result = etoro_sdk.check_status(cfg)
    assert result["status"] == "error"
    assert result["configured"] is False
    assert result["connection_state"] == "not_configured"
    assert result["error_code"] == "credentials_missing"


def test_check_status_partial_credentials() -> None:
    cfg = EtoroConfig(profile="live-readonly", api_key="k", user_key="")
    result = etoro_sdk.check_status(cfg)
    assert result["error_code"] == "credentials_partial"
    assert result["connection_state"] == "not_configured"


def test_check_status_connected(monkeypatch) -> None:
    cfg = EtoroConfig(profile="live-readonly", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if url.endswith("/api/v1/me"):
            return _FakeResponse(200, {"scopes": ["etoro-public:trade.real:read"], "realCid": 1})
        if "/aggregate-portfolio" in url:
            return _FakeResponse(200, {"accountTotals": {"accountCurrentPnl": 1.0}})
        if url.endswith("/portfolio"):
            return _FakeResponse(200, {"clientPortfolio": {"credit": 1.0}})
        raise AssertionError(f"unexpected {method} {url}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.check_status(cfg)
    assert result["status"] == "ok"
    assert result["configured"] is True
    assert result["connection_state"] == "connected"
    assert result["error_code"] is None
    assert result["last_checked_at"]
    assert "etoro-public:trade.real:read" in result["account"]["scopes"]


def test_check_status_auth_failure_keeps_configured(monkeypatch) -> None:
    cfg = EtoroConfig(profile="live-readonly", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        return _FakeResponse(401, {"error": "unauthorized"})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.check_status(cfg)
    assert result["status"] == "error"
    assert result["configured"] is True
    assert result["connection_state"] == "error"
    assert result["error_code"] == "authentication_failed"


def _identity_response(cfg, cid=123):
    name = "demo" if cfg.is_paper else "real"
    return _FakeResponse(200, {name + "Cid": cid, "scopes": [f"etoro-public:{name}:read"]})


def test_get_account_snapshot_uses_aggregate_portfolio_for_pnl(monkeypatch) -> None:
    cfg = EtoroConfig(profile="live", api_key="k", user_key="u")
    captured_urls: list[str] = []

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if url.endswith("/me"):
            assert method == "GET"
            return _identity_response(cfg)
        captured_urls.append(url)
        if "/portfolio" in url and "aggregate" not in url:
            return _FakeResponse(200, {"clientPortfolio": {"credit": 1.25, "positions": []}})
        if "/aggregate-portfolio" in url:
            return _FakeResponse(
                200,
                {
                    "accountCurrency": "USD",
                    "accountTotals": {
                        "accountCurrentPnl": -26.94,
                        "accountTotalValue": 615.48,
                        "accountBalance": 1.25,
                    },
                },
            )
        raise AssertionError(f"unexpected {method} {url}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.get_account_snapshot(cfg)
    assert result["status"] == "ok"
    pnl = result["account"]["pnl"]
    assert pnl["source"] == "aggregate-portfolio"
    assert pnl["account_current_pnl"] == -26.94
    assert "pnl_error" not in result["account"]
    assert any("/aggregate-portfolio" in url for url in captured_urls)
    assert not any(url.endswith("/pnl") for url in captured_urls)


def test_place_order_uses_demo_execution_path(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u", readonly=False)
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["method"] = method
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        return _FakeResponse(200, {"orderID": 42})

    monkeypatch.setattr("src.trading.connectors.etoro.trading.resolve_instrument_id", lambda symbol, c: 1001)
    client = EtoroClient(cfg, transport=_transport)
    set_client_factory(lambda c: client)

    result = etoro_sdk.place_order(
        cfg,
        symbol="AAPL",
        side="buy",
        notional=100.0,
        request_id="fixed-request-id",
    )
    assert result["status"] == "ok"
    assert "/execution/demo/orders" in captured["url"]
    assert captured["json"]["symbol"] == "AAPL"
    assert captured["method"] == "POST"


def test_limit_place_order_requires_ioc_and_sets_limit_rate(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["json"] = kwargs.get("json")
        return _FakeResponse(200, {"orderID": 7})

    monkeypatch.setattr("src.trading.connectors.etoro.trading.resolve_instrument_id", lambda symbol, c: 100000)
    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))

    refused = etoro_sdk.place_order(cfg, symbol="BTC", side="buy", notional=50,
                                    order_type="limit", limit_price=10000)
    assert "ioc" in refused["error"] and not captured
    result = etoro_sdk.place_order(
        cfg,
        symbol="BTC",
        side="buy",
        notional=50.0,
        order_type="limit",
        limit_price=10000.0, time_in_force="ioc",
    )
    assert result["status"] == "ok"
    assert captured["json"]["orderType"] == "limitIOC"
    assert "triggerRate" not in captured["json"]
    assert captured["json"]["limitRate"] == 10000.0


def test_limit_without_limit_price_errors_before_sending(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    sent: list[str] = []

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        sent.append(url)
        return _FakeResponse(200, {"orderID": 7})

    monkeypatch.setattr("src.trading.connectors.etoro.trading.resolve_instrument_id", lambda symbol, c: 100000)
    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))

    result = etoro_sdk.place_order(
        cfg,
        symbol="BTC",
        side="buy",
        notional=50.0,
        order_type="limit",
    )
    assert result["status"] == "error"
    assert "limit_price" in result["error"]
    assert sent == []


def test_cancel_order_uses_demo_delete_path(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["method"] = method
        captured["url"] = url
        return _FakeResponse(200, {})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.cancel_order(cfg, "12345", symbol="BTC")
    assert result["status"] == "ok"
    assert result["cancel_state"] == "requested" and result["cancellation_confirmed"] is False
    assert captured["method"] == "DELETE"
    assert captured["url"].endswith("/orders/12345")
    assert "/execution/demo/" in captured["url"]


def test_classification_registered() -> None:
    curated = registry._BROKER_CURATED_MAPS["etoro"]
    assert classify_tool("get_positions", None, curated) is ToolClass.READ
    assert classify_tool("place_order", None, curated) is ToolClass.WRITE
    assert classify_tool("cancel_order", None, curated) is ToolClass.WRITE
    assert classify_tool("unknown_etoro_op", None, curated) is ToolClass.UNKNOWN
    assert ETORO_TOOL_CLASS["copy_close"] is ToolClass.WRITE
    assert ETORO_TOOL_CLASS["get_instrument_metadata"] is ToolClass.READ
    assert ETORO_TOOL_CLASS["get_instrument_types"] is ToolClass.READ
    assert ETORO_TOOL_CLASS["list_instruments_by_type"] is ToolClass.READ


def test_resolve_btc_uses_internal_symbol_full(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured_params: list[dict[str, Any]] = []

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if "/market-data/search" in url:
            captured_params.append(dict(kwargs.get("params") or {}))
            if kwargs.get("params", {}).get("internalSymbolFull") == "BTC":
                return _FakeResponse(
                    200,
                    {
                        "items": [
                            {"instrumentId": 100134, "internalSymbolFull": "BTCA"},
                            {
                                "instrumentId": 100000,
                                "internalSymbolFull": "BTC",
                                "internalInstrumentDisplayName": "Bitcoin",
                            },
                        ],
                    },
                )
        raise AssertionError(f"unexpected request {method} {url}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    from src.trading.connectors.etoro.instruments import resolve_instrument_id

    assert resolve_instrument_id("BTC", cfg) == 100000
    assert resolve_instrument_id("Bitcoin", cfg) == 100000
    assert any(p.get("internalSymbolFull") == "BTC" for p in captured_params)


def test_fuzzy_search_filters_sentinel_ids(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if kwargs.get("params", {}).get("search"):
            return _FakeResponse(
                200,
                {"items": [{"instrumentId": -100000}, {"instrumentId": 100000, "internalSymbolFull": "BTC"}]},
            )
        return _FakeResponse(200, {"items": []})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    from src.trading.connectors.etoro.instruments import search_instruments

    result = search_instruments("bitcoin", cfg, limit=5, mode="discover")
    assert result["status"] == "ok"
    assert result["instruments"][0]["instrument_id"] == 100000


def test_crypto_query_browses_instrument_type_catalog(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured: list[tuple[str, dict[str, Any]]] = []

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured.append((url, dict(kwargs.get("params") or {})))
        if "/instrument-types" in url:
            return _FakeResponse(
                200,
                {"instrumentTypes": [{"instrumentTypeID": 10, "instrumentTypeDescription": "Crypto"}]},
            )
        if "/market-data/search" in url:
            return _FakeResponse(200, {"items": []})
        if "/market-data/instruments" in url and kwargs.get("params", {}).get("instrumentTypeIds") == 10:
            return _FakeResponse(
                200,
                {
                    "instrumentDisplayDatas": [
                        {
                            "instrumentID": 100000,
                            "symbolFull": "BTC",
                            "instrumentDisplayName": "Bitcoin",
                            "instrumentTypeID": 10,
                        },
                        {
                            "instrumentID": 5,
                            "symbolFull": "00001.HK",
                            "instrumentDisplayName": "CK Hutchison",
                            "instrumentTypeID": 5,
                        },
                    ],
                },
            )
        raise AssertionError(f"unexpected request {method} {url} {kwargs.get('params')}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    from src.trading.connectors.etoro.instruments import search_instruments

    result = search_instruments("crypto", cfg, limit=5)
    assert result["status"] == "ok"
    assert result["mode"] == "type"
    assert result["instrument_type_id"] == 10
    assert result["instruments"][0]["symbol"] == "BTC"
    assert all(row.get("instrument_type_id") == 10 for row in result["instruments"])
    assert any(params.get("instrumentTypeIds") == 10 for _, params in captured)


def test_stocks_query_uses_dynamic_type_catalog(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if "/instrument-types" in url:
            return _FakeResponse(
                200,
                {
                    "instrumentTypes": [
                        {"instrumentTypeID": 5, "instrumentTypeDescription": "Stocks"},
                        {"instrumentTypeID": 10, "instrumentTypeDescription": "Crypto"},
                    ],
                },
            )
        if "/market-data/search" in url:
            return _FakeResponse(200, {"items": []})
        if kwargs.get("params", {}).get("instrumentTypeIds") == 5:
            return _FakeResponse(
                200,
                {
                    "instrumentDisplayDatas": [
                        {
                            "instrumentID": 1111,
                            "symbolFull": "AAPL",
                            "instrumentTypeID": 5,
                        },
                    ],
                },
            )
        raise AssertionError(f"unexpected request {method} {url}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    from src.trading.connectors.etoro.instruments import search_instruments

    result = search_instruments("equities", cfg, limit=5)
    assert result["status"] == "ok"
    assert result["instrument_type_id"] == 5
    assert result["instruments"][0]["symbol"] == "AAPL"


def test_get_instrument_types_reads_catalog(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if "/instrument-types" in url:
            return _FakeResponse(
                200,
                {
                    "instrumentTypes": [
                        {"instrumentTypeID": 1, "instrumentTypeDescription": "Forex"},
                        {"instrumentTypeID": 10, "instrumentTypeDescription": "Crypto"},
                    ],
                },
            )
        raise AssertionError(f"unexpected request {method} {url}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    from src.trading.connectors.etoro.instruments import get_instrument_types

    result = get_instrument_types(cfg)
    assert result["status"] == "ok"
    assert {row["instrument_type_id"] for row in result["instrument_types"]} == {1, 10}
    assert result["instrument_types"][0]["label"] == "forex"


def test_crypto_browse_can_attach_flat_market_data_rates(monkeypatch) -> None:
    cfg = EtoroConfig(profile="live-readonly", api_key="k", user_key="u")
    captured_urls: list[str] = []

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured_urls.append(url)
        if "/instrument-types" in url:
            return _FakeResponse(
                200,
                {"instrumentTypes": [{"instrumentTypeID": 10, "instrumentTypeDescription": "Crypto"}]},
            )
        if "/market-data/search" in url:
            return _FakeResponse(200, {"items": []})
        if "/market-data/instruments" in url and "rates" not in url:
            return _FakeResponse(
                200,
                {
                    "instrumentDisplayDatas": [
                        {
                            "instrumentID": 100000,
                            "symbolFull": "BTC",
                            "instrumentTypeID": 10,
                        },
                    ],
                },
            )
        if "/market-data/instruments/rates" in url:
            return _FakeResponse(
                200,
                {"rates": [{"instrumentID": 100000, "bid": 1.0, "ask": 2.0, "lastExecution": 1.5}]},
            )
        raise AssertionError(f"unexpected request {method} {url}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    from src.trading.connectors.etoro.instruments import search_instruments

    result = search_instruments("crypto", cfg, limit=5, include_rates=True)
    assert result["instruments"][0]["quote"] == {"bid": 1.0, "ask": 2.0, "last": 1.5}
    assert any("/market-data/instruments/rates" in url for url in captured_urls)
    assert not any(url.endswith("/api/v1/instruments") for url in captured_urls)


def test_get_quote_uses_flat_rates_on_readonly_profile(monkeypatch) -> None:
    cfg = EtoroConfig(profile="live-readonly", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if "/market-data/search" in url:
            return _FakeResponse(200, {"items": [{"instrumentId": 100000, "internalSymbolFull": "BTC"}]})
        if "/market-data/instruments/rates" in url:
            return _FakeResponse(200, {"rates": [{"instrumentID": 100000, "bid": 1.0, "ask": 2.0}]})
        raise AssertionError(f"unexpected request {method} {url}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.get_quote("BTC", config=cfg)
    assert result["status"] == "ok"
    assert result["quote"]["bid"] == 1.0

    service_result = service.get_quote("BTC", "etoro-live-sdk-readonly", api_key="k", user_key="u")
    assert service_result["status"] == "ok"
    assert service_result["profile_id"] == "etoro-live-sdk-readonly"
    assert service_result["quote"]["ask"] == 2.0


def test_get_open_orders_reads_portfolio_orders(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if url.endswith("/me"):
            assert method == "GET"
            return _identity_response(cfg)
        assert method == "GET"
        assert info_root(cfg) + "/portfolio" in url
        return _FakeResponse(
            200,
            {
                "clientPortfolio": {
                    "ordersForOpen": [{"orderID": 99, "instrumentID": 100000}],
                    "ordersForClose": [],
                }
            },
        )

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.get_open_orders(cfg)
    assert result["status"] == "ok"
    assert result["orders"][0]["order_id"] == 99
    assert result["orders"][0]["order_kind"] == "ordersForOpen"


def test_get_open_orders_trade_history_path(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured_urls: list[str] = []

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if url.endswith("/me"):
            assert method == "GET"
            return _identity_response(cfg)
        captured_urls.append(url)
        if "/portfolio" in url:
            return _FakeResponse(200, {"clientPortfolio": {"ordersForOpen": []}})
        if "/trade/demo/history" in url:
            return _FakeResponse(200, [])
        raise AssertionError(f"unexpected {method} {url}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.get_open_orders(cfg, include_executions=True)
    assert result["status"] == "ok"
    assert "history" in result
    assert any("/trade/demo/history" in u for u in captured_urls)


def test_get_quote_reads_rates(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if "/market-data/search" in url:
            return _FakeResponse(200, {"items": [{"instrumentId": 100000, "internalSymbolFull": "BTC"}]})
        if "/instruments/rates" in url:
            return _FakeResponse(200, {"items": [{"instrumentID": 100000, "bid": 1.0, "ask": 2.0}]})
        raise AssertionError(f"unexpected {method} {url}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.get_quote("BTC", config=cfg)
    assert result["status"] == "ok"
    assert result["quote"]["bid"] == 1.0
    assert result["quote"]["ask"] == 2.0


def test_get_historical_bars_requests_candles_path(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured_url = ""

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        nonlocal captured_url
        captured_url = url
        if "/market-data/search" in url:
            return _FakeResponse(200, {"items": [{"instrumentId": 100000, "internalSymbolFull": "BTC"}]})
        return _FakeResponse(
            200,
            {
                "candles": [
                    {
                        "instrumentId": 100000,
                        "candles": [{"fromDate": "2026-08-05T00:00:00Z", "open": 1.0, "low": 1.0, "high": 2.0, "close": 2.0}],
                    }
                ]
            },
        )

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.get_historical_bars("BTC", config=cfg, period="1d", limit=5)
    assert result["status"] == "ok"
    assert "/history/candles/desc/OneDay/5" in captured_url
    assert result["bars"][0]["open"] == 1.0


def test_close_position_uses_market_close_path(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["method"] = method
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        return _FakeResponse(200, {"orderID": 55})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.close_position(cfg, position_id=10, instrument_id=100000)
    assert result["status"] == "ok"
    assert captured["method"] == "POST"
    assert "/market-close-orders/positions/10" in captured["url"]
    assert "/execution/demo/" in captured["url"]
    assert captured["json"] == {"InstrumentId": 100000}


def test_partial_close_uses_required_wire_contract(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["json"] = kwargs.get("json")
        return _FakeResponse(200, {"orderForClose": {"orderID": 56}})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))

    result = etoro_sdk.close_position(
        cfg,
        position_id=10,
        instrument_id=100000,
        units_to_close=2.5,
    )

    assert result["status"] == "ok"
    assert captured["json"] == {
        "InstrumentId": 100000,
        "UnitsToDeduct": 2.5,
    }


def test_close_position_refuses_missing_instrument_id() -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    result = etoro_sdk.close_position(cfg, position_id=10)

    assert result["status"] == "error"
    assert "instrument_id is required" in result["error"]


def test_cancel_close_order_uses_delete_path(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["method"] = method
        captured["url"] = url
        return _FakeResponse(200, {})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.cancel_close_order(cfg, order_id="77")
    assert result["status"] == "ok"
    assert captured["method"] == "DELETE"
    assert captured["url"].endswith("/market-close-orders/77")


def test_edit_position_stops_patches_position(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["method"] = method
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        return _FakeResponse(200, {})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.edit_position_stops(
        cfg,
        position_id=5,
        stop_loss=90.0,
        take_profit=110.0,
        trailing_stop_loss=True,
    )
    assert result["status"] == "ok"
    assert captured["method"] == "PATCH"
    assert "/positions/5" in captured["url"]
    assert captured["json"]["stopLossRate"] == 90.0
    assert captured["json"]["takeProfitRate"] == 110.0
    assert captured["json"]["stopLossType"] == "trailing"
    assert "isTslEnabled" not in captured["json"]


def test_edit_position_stops_supports_clear_contract(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["json"] = kwargs.get("json")
        return _FakeResponse(202, {"operationId": "op-1"})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))

    result = etoro_sdk.edit_position_stops(
        cfg,
        position_id=5,
        clear_stop_loss=True,
        clear_take_profit=True,
    )

    assert result["status"] == "ok"
    assert captured["json"] == {
        "clearStopLoss": True,
        "clearTakeProfit": True,
    }


def test_copy_rejected_on_paper_account() -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    from src.trading.connectors.etoro.copy_trading import COPY_TRADING_PAPER_UNSUPPORTED

    result = etoro_sdk.copy_precheck(cfg, parent_cid=123, amount=100.0)
    assert result["status"] == "error"
    assert result["error_code"] == "copy_unavailable_on_paper"
    assert COPY_TRADING_PAPER_UNSUPPORTED in result["error"]


def test_copy_precheck_posts_eligibility(monkeypatch) -> None:
    cfg = EtoroConfig(profile="live", api_key="k", user_key="u")
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["method"] = method
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        return _FakeResponse(200, {"eligible": True})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.copy_precheck(cfg, parent_cid=123, amount=100.0)
    assert result["status"] == "ok"
    assert captured["method"] == "POST"
    assert captured["url"].endswith("/eligibility")
    assert captured["json"]["parentCID"] == 123


def test_copy_start_posts_copy_root(monkeypatch) -> None:
    cfg = EtoroConfig(profile="live", api_key="k", user_key="u")
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        return _FakeResponse(200, {"token": "ack-token"})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.copy_start_or_adjust(
        cfg,
        parent_cid=123,
        amount=200.0,
        reference_id="ref-1",
    )
    assert result["status"] == "ok"
    assert result["reference_id"] == "ref-1"
    assert result["token"] == "ack-token"
    assert copy_root(cfg) in captured["url"]
    assert captured["json"]["amount"] == 200.0
    assert captured["json"]["referenceID"] == "ref-1"


@pytest.mark.parametrize("reference_id", ["contains/slash", "x" * 36, ""])
def test_copy_start_rejects_invalid_reference_id(reference_id: str) -> None:
    cfg = EtoroConfig(profile="live", api_key="k", user_key="u")

    result = etoro_sdk.copy_start_or_adjust(
        cfg,
        parent_cid=123,
        amount=200.0,
        reference_id=reference_id,
    )

    assert result["status"] == "error"
    assert "reference_id" in result["error"]


def test_copy_poll_gets_reference(monkeypatch) -> None:
    cfg = EtoroConfig(profile="live", api_key="k", user_key="u")
    captured_url = ""

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        nonlocal captured_url
        captured_url = url
        return _FakeResponse(200, {"isCompleted": True})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.copy_poll(cfg, reference_id="ref-1")
    assert result["status"] == "ok"
    assert captured_url.endswith("/ref-1")


def test_copy_close_posts_close(monkeypatch) -> None:
    cfg = EtoroConfig(profile="live", api_key="k", user_key="u")
    captured: dict[str, Any] = {}

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        return _FakeResponse(200, {"token": "close-token"})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = etoro_sdk.copy_close(cfg, mirror_id=99, unregister_type="Close")
    assert result["status"] == "ok"
    assert result["token"] == "close-token"
    assert captured["url"].endswith("/close")
    assert captured["json"]["mirrorID"] == 99


def test_normalize_candles_flattens_nested_instrument_buckets() -> None:
    from src.trading.connectors.etoro.sdk import _normalize_candles

    payload = {
        "interval": "OneDay",
        "candles": [
            {
                "instrumentId": 100000,
                "candles": [
                    {
                        "fromDate": "2026-08-05T00:00:00Z",
                        "open": 64297.8,
                        "high": 64499.9,
                        "low": 63828.87,
                        "close": 63855.8,
                    }
                ],
            }
        ],
    }
    rows = _normalize_candles(payload)
    assert len(rows) == 1
    assert rows[0]["open"] == 64297.8
    assert rows[0]["close"] == 63855.8


def test_service_dispatches_positions(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if url.endswith("/me"):
            assert method == "GET"
            return _identity_response(cfg)
        assert method == "GET"
        assert info_root(cfg) + "/portfolio" in url
        return _FakeResponse(200, {"positions": [{"positionID": 1, "instrumentDisplayName": "AAPL"}]})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = service.get_positions("etoro-paper-sdk", api_key="k", user_key="u")
    assert result["status"] == "ok"
    assert result["connector"] == "etoro"
    assert result["positions"][0]["symbol"] == "AAPL"


def test_service_search_instruments(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        params = kwargs.get("params") or {}
        if params.get("internalSymbolFull") == "BTC":
            return _FakeResponse(200, {"items": [{"instrumentId": 100000, "internalSymbolFull": "BTC"}]})
        if params.get("search"):
            return _FakeResponse(200, {"items": [{"instrumentId": 100000, "internalSymbolFull": "BTC"}]})
        return _FakeResponse(200, {"items": []})

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = service.search_instruments("BTC", "etoro-paper-sdk", api_key="k", user_key="u")
    assert result["status"] == "ok"
    assert result["instruments"][0]["instrument_id"] == 100000


def test_service_cancel_order_paper(monkeypatch) -> None:
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def _transport(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if method == "DELETE":
            return _FakeResponse(200, {})
        raise AssertionError(f"unexpected {method} {url}")

    set_client_factory(lambda c: EtoroClient(cfg, transport=_transport))
    result = service.cancel_order("42", "etoro-paper-trade", symbol="BTC", api_key="k", user_key="u")
    assert result["status"] == "ok"
    assert result["profile_id"] == "etoro-paper-trade"

@pytest.mark.parametrize("receipt", [
    {}, {"id": 10}, {"orderId": True}, {"orderId": -1}, {"orderId": 2**63},
    {"orderId": 1, "orderID": 2}, {"orderId": 1, "referenceId": "wrong"},
    {"orderId": 1, "errorCode": 4},
])
def test_uncertain_submission_never_claims_execution(receipt):
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def transport(method, url, **kwargs):
        return _FakeResponse(200, receipt)

    set_client_factory(lambda c: EtoroClient(cfg, transport=transport))
    result = etoro_sdk.place_order(cfg, symbol="AAPL", side="buy", notional=50, request_id="ref")
    assert result["status"] == "error"
    assert result["error_code"] == "order_outcome_unknown"
    assert result["request_id"] == "ref"


@pytest.mark.parametrize("profile,method,path", [
    ("live-readonly", "POST", "/api/v2/trading/execution/orders"),
    ("live-readonly", "POST", "/api/v2/trading/copy/close"),
    ("live-readonly", "DELETE", "/api/v2/trading/execution/orders/1"),
    ("paper", "POST", "/api/v2/trading/execution/orders"),
    ("paper", "POST", "/api/v2/trading/copy"),
    ("paper", "DELETE", "/api/v1/trading/execution/demo/market-close-orders/../42"),
    ("paper", "GET", "/api/v1/trading/info/portfolio"),
    ("live", "GET", "/api/v1/trading/info/demo/portfolio"),
    ("live", "POST", "/api/v2/trading/execution/demo/orders"),
    ("live", "PATCH", "/api/v2/trading/positions/123"),
    ("live", "DELETE", "/api/v1/trading/execution/market-close-orders/1"),
])
def test_http_boundary_pins_profile_and_operation(profile, method, path):
    from src.trading.connectors.etoro.client import EtoroAPIError

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected eToro transport call")

    cfg = EtoroConfig(profile=profile, api_key="k", user_key="u")
    with pytest.raises(EtoroAPIError, match="profile"):
        EtoroClient(cfg, transport=forbidden).request(method, path)


@pytest.mark.parametrize("status", [307, 429])
def test_write_never_redirects_or_retries(status):
    from src.trading.connectors.etoro.client import EtoroAPIError

    calls = []

    def transport(method, url, **kwargs):
        calls.append((method, kwargs.get("allow_redirects")))
        return _FakeResponse(status, {})

    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    with pytest.raises(EtoroAPIError):
        EtoroClient(cfg, transport=transport).request("POST", execution_root(cfg) + "/orders", allow_retry=True)
    assert calls == [("POST", False)]


@pytest.mark.parametrize("bad", [None, {}, {"error": "denied"}, {"positions": None},
                                 {"positions": [None]}, {"positions": [{}]},
                                 {"positions": [], "clientPortfolio": {"positions": []}}])
def test_missing_position_book_is_not_empty(bad):
    cfg = EtoroConfig(profile="live-readonly", api_key="k", user_key="u")
    set_client_factory(lambda c: EtoroClient(
        cfg, transport=lambda method, url, **kw: _identity_response(cfg) if url.endswith("/me") else _FakeResponse(200, bad)
    ))
    result = etoro_sdk.get_positions(cfg)
    assert result["status"] == "error" and "positions" not in result


@pytest.mark.parametrize("bad", [{}, {"positions": []}, {"orders": None}, {"orders": [None]},
                                 {"ordersForOpen": [], "ordersForClose": {}}, {"orders": [{}]}])
def test_missing_order_book_is_not_empty(bad):
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    set_client_factory(lambda c: EtoroClient(
        cfg, transport=lambda method, url, **kw: _identity_response(cfg) if url.endswith("/me") else _FakeResponse(200, {"clientPortfolio": bad})
    ))
    result = etoro_sdk.get_open_orders(cfg)
    assert result["status"] == "error" and "orders" not in result


@pytest.mark.parametrize("env", ["paper", "live"])
def test_etoro_account_uses_equity_and_directional_exposure(tmp_path, monkeypatch, env, capsys):
    import csv
    from cli.commands.portfolio import cmd_portfolio_show
    from src.tools.portfolio_tool import PortfolioSummaryTool
    from decimal import Decimal
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PortfolioService
    from src.portfolio.store import PortfolioStore
    from src.trading.credentials import CredentialStore

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(CredentialStore, "load", lambda *_: {})
    cfg = EtoroConfig(profile="paper" if env == "paper" else "live-readonly", api_key="k", user_key="u")
    settings = PortfolioSettingsStore()
    profile = "etoro-paper-sdk" if env == "paper" else "etoro-live-sdk-readonly"
    settings.connection_store.ensure("etoro-test", profile, "Test account")
    settings.save({"sources": [{"connection_id": "etoro-test", "label": "Test account"}]})
    position = dict(CID=123, positionID=4, instrumentID=17, symbol="AAA", isBuy=False, units=2, profit=0)
    book = {"positions": [position], "mirrors": [], "orders": []}
    exposure = dict(instrumentId=17, netUnits=-2, netCurrentExposureAccountCurrency=-260)
    aggregate = dict(cid=123, accountCurrency="USD", accountTotals={"accountTotalValue": 1000},
                     mirrors=[], instrumentAggregates=[exposure])

    login = 123
    next_login = None
    second = {}
    after_aggregate = False

    def transport(method, url, **kwargs):
        nonlocal after_aggregate
        if url.endswith("/me"):
            assert method == "GET"
            return _identity_response(cfg, next_login if after_aggregate and next_login else login)
        assert method == "GET" and kwargs["allow_redirects"] is False
        assert ("/demo/" in url) == (env == "paper")
        if url.endswith("/aggregate-portfolio"):
            after_aggregate = True
            return _FakeResponse(200, aggregate)
        assert url.endswith("/portfolio")
        payload = second if second and after_aggregate else book
        after_aggregate = False
        return _FakeResponse(200, {"clientPortfolio": payload})

    set_client_factory(lambda c: EtoroClient(cfg, transport=transport))
    svc = PortfolioService(PortfolioStore(), settings_store=settings,
                           fx_fetcher=lambda: (Decimal("7.2"), Decimal("7.8"), "2026-12-15T00:00:00+00:00"))
    snapshot = svc.refresh()
    assert snapshot["complete"], snapshot["accounts"]
    account, = snapshot["accounts"]
    assert account["total_usd"] == 1000 and account["environment"] == env
    row, = snapshot["positions"]
    assert row["quantity"] == -2 and row["contract_exposure_usd"] == -260
    assert not row["priced"] and row["market_value_usd"] == 0
    comparison, = svc.accounts()["accounts"]
    assert comparison["risk"]["short"] == .26 and comparison["risk"]["gross"] == .26
    sid = snapshot["snapshot_id"]
    exported, = csv.DictReader(svc.export_csv(sid).splitlines())
    assert float(exported["contract_exposure_usd"]) == -260 and exported["market_value_usd"] == ""
    assert cmd_portfolio_show(svc, sid) == 0
    assert "-260.00" in capsys.readouterr().out
    context = json.loads(PortfolioSummaryTool().execute(snapshot_id=sid))["context"]
    assert context["contract_positions"] == [
        dict(broker_alias="account_1", broker="etoro", symbol="AAA", contract_exposure_usd=-260),
    ]
    assert context["holdings"][0]["market_value_usd"] is None
    assert not context["risk_xray_args"]["symbols"] and context["totals"]["usd"] == 1000
    assert comparison["cash"] is None
    assert account["cash_usd"] is snapshot["valuation"]["cash_usd"] is None
    assert snapshot["valuation"]["identified_cash_usd"] == 0
    assert etoro_sdk.get_open_orders(cfg)["orders"] == []
    # Valuation errors on the same account must not split its history.
    exposure["netUnits"] = -1
    failed, = svc.refresh()["accounts"]
    assert failed["last_success_at"] == snapshot["created_at"]
    exposure["netUnits"] = -2
    assert svc.refresh()["complete"] and svc.snapshot_by_id(snapshot["snapshot_id"])
    # A different CID on either direct read must split the curve permanently,
    # even if the original aggregate login returns on the next refresh.
    for first in (False, True):
        before = svc.refresh()
        second.update(book, positions=[dict(position, CID=123 if first else 987654321)])
        position["CID"] = 987654321 if first else 123
        failed, = svc.refresh()["accounts"]
        assert not after_aggregate  # Opening conflicts now stop before aggregate access.
        assert failed["error_code"] == "AccountIdentityConflict"
        assert failed["last_success_at"] is None and "987654321" not in json.dumps(failed)
        position["CID"] = 123
        second.clear()
        recovered = svc.refresh()
        assert recovered["complete"]
        old = before["snapshot_id"]
        assert svc.snapshot_by_id(old) is None and svc.analysis_context(old) is None
        assert svc.export_csv(old) == "" and svc.changes(baseline_id=old)["status"] == "unavailable"
        assert len(svc.accounts()["accounts"][0]["history"]) == 1
        assert [r["id"] for r in svc.history()] == [recovered["snapshot_id"]]
    assert etoro_sdk.get_positions(cfg)["positions"][0]["pnl"] == 0
    for target, key, value in [
        (aggregate, "cid", 456), (aggregate, "cid", True), (position, "CID", 999), (position, "isBuy", None),
        (position, "units", 0), (book, "mirrors", [{}]), (aggregate, "mirrors", [{}]),
        (exposure, "netUnits", 2), (exposure, "netCurrentExposureAccountCurrency", 260),
        (aggregate, "instrumentAggregates", []), (aggregate, "accountTotals", {}),
    ]:
        original = target[key]
        target[key] = value
        invalid = svc.refresh()
        assert not invalid["complete"] and invalid["positions"] == [], key
        assert invalid["accounts"][0]["status"] == "error"
        target[key] = original
    book["positions"].append({**position, "positionID": 5, "units": 1})
    exposure.update(netUnits=-3, netCurrentExposureAccountCurrency=-390)
    assert svc.refresh()["positions"][0]["contract_exposure_usd"] == -390
    book["positions"][-1]["isBuy"] = True
    exposure.update(netUnits=-1, netCurrentExposureAccountCurrency=-130)
    assert not svc.refresh()["complete"]
    book["positions"] = []
    aggregate["instrumentAggregates"] = []
    empty = svc.refresh()
    assert empty["accounts"][0]["total_usd"] == 1000
    next_login = 456
    changed = svc.refresh()
    assert not changed["complete"]
    assert changed["accounts"][0]["error_code"] == "AccountIdentityConflict"
    assert changed["accounts"][0]["last_success_at"] is None
    next_login = None
    assert svc.refresh()["complete"]
    assert svc.snapshot_by_id(empty["snapshot_id"]) is None

    old_snapshot = snapshot["snapshot_id"]
    login = aggregate["cid"] = 999
    assert svc.refresh()["complete"]
    assert svc.snapshot_by_id(old_snapshot) is None


def test_etoro_position_metadata_respects_batch_limit():
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    positions = [dict(positionID=n, instrumentID=100+n) for n in range(1, 54)]
    sizes = []

    def transport(method, url, **kwargs):
        if url.endswith("/me"):
            assert method == "GET"
            return _identity_response(cfg)
        if url.endswith("/portfolio"):
            return _FakeResponse(200, {"clientPortfolio": {"positions": positions, "mirrors": []}})
        assert url.endswith("/market-data/instruments")
        ids = kwargs["params"]["instrumentIds"].split(",")
        sizes.append(len(ids))
        return _FakeResponse(200, {"items": [
            {"instrumentId": int(n), "internalSymbolFull": "T" + n} for n in ids
        ]})

    set_client_factory(lambda c: EtoroClient(cfg, transport=transport))
    result = etoro_sdk.get_positions(cfg)
    assert sizes == [50, 3]
    assert result["positions"][-1]["symbol"] == "T153"


@pytest.mark.parametrize("env", ["paper", "live"])
def test_closed_trades_are_not_fills_and_open_orders_reach_cli(env, monkeypatch, capsys):
    from datetime import datetime, timedelta, timezone
    from cli.commands.connectors import cmd_connector_orders
    from src.tools.trading_connector_tool import TradingOrdersTool

    profile = "etoro-paper-sdk" if env == "paper" else "etoro-live-sdk-readonly"
    cfg = EtoroConfig(profile="paper" if env == "paper" else "live-readonly", api_key="k", user_key="u")
    now = datetime.now(timezone.utc)
    closed = {"positionId": 42, "instrumentId": 77, "isBuy": False, "units": 2.5, "netProfit": 0,
              "closeTimestamp": now.isoformat(), "closeRate": 123, "private": "not-for-display"}
    calls = []

    def transport(method, url, **kwargs):
        if url.endswith("/me"):
            assert method == "GET"
            return _identity_response(cfg, 456)
        assert method == "GET"
        calls.append(url)
        if url.endswith(info_root(cfg) + "/portfolio"):
            return _FakeResponse(200, {"clientPortfolio": {"ordersForOpen": [
                {"orderID": 911, "instrumentID": 77, "statusID": 0, "isBuy": False, "units": 2, "CID": 456, "private": "not-for-display"}]}})
        assert url.endswith("/trade/demo/history" if cfg.is_paper else "/trade/history")
        assert kwargs["params"]["minDate"] == (now.date() - timedelta(days=6)).isoformat()
        return _FakeResponse(200, [closed])

    set_client_factory(lambda c: EtoroClient(c, transport=transport))
    monkeypatch.setattr(etoro_sdk, "build_config", lambda config, options: cfg)
    assert cmd_connector_orders(profile) == 0
    assert len(calls) == 1 and "911" in capsys.readouterr().out
    assert cmd_connector_orders(profile, include_executions=True) == 0
    output = capsys.readouterr().out
    assert "Closed trades" in output and "123" in output and "not-for-display" not in output
    result = json.loads(TradingOrdersTool().execute(connection=profile, include_executions=True))
    assert result["open_orders"][0]["status"] == 0 and "not-for-display" not in json.dumps(result)
    assert result["open_orders"][0]["direction"] == "short" and "CID" not in json.dumps(result)
    assert result["execution_scope"] == "etoro_closed_trades" and "executions" not in result
    assert result["history"][0]["netProfit"] == 0 and result["history_page_only"] is True
    assert len(calls) == 5


@pytest.mark.parametrize("bad", [None, {"items": []}, [None], [{}], {"error": "not-for-display"}, 403])
def test_closed_trades_fail_visibly(bad):
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")

    def transport(method, url, **kwargs):
        if url.endswith("/me"):
            assert method == "GET"
            return _identity_response(cfg)
        if url.endswith("/portfolio"):
            return _FakeResponse(200, {"clientPortfolio": {"orders": []}})
        return _FakeResponse(403, {"error": "not-for-display"}) if bad == 403 else _FakeResponse(200, bad)

    set_client_factory(lambda c: EtoroClient(c, transport=transport))
    result = etoro_sdk.get_open_orders(cfg, include_executions=True)
    assert result["status"] == "error" and "history" not in result and "not-for-display" not in str(result)


@pytest.mark.parametrize("change", [None, {"isBuy": "false"}, {"closeRate": float("inf")}, {"units": True},
                                    {"closeTimestamp": "2024-01-01"}, {"closeTimestamp": "2025-01-01T00:00:00Z"},
                                    {"closeTimestamp": "2999-01-01T00:00:00Z"}, {"instrumentId": 0}])
def test_closed_trades_reject_duplicate_or_invalid_rows(change):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    trade = dict(positionId=1, instrumentId=2, isBuy=True, units=1, closeTimestamp=now.isoformat(), closeRate=10)
    with pytest.raises(etoro_sdk.EtoroAPIError):
        etoro_sdk._closed_trades([trade, trade] if change is None else [{**trade, **change}], now.date().isoformat())


def test_unsupported_history_month_does_not_resolve_symbol(monkeypatch):
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    monkeypatch.setattr(etoro_sdk, "resolve_instrument_id", lambda *_: pytest.fail("unexpected lookup"))
    for period in ("1M", "5M", "", "3d"):
        with pytest.raises(etoro_sdk.EtoroAPIError, match="period"):
            etoro_sdk.get_historical_bars("BTC", config=cfg, period=period)


def test_exact_interval_and_candle_identity():
    cfg = EtoroConfig(profile="paper", api_key="k", user_key="u")
    candle = {"instrumentID": 12, "fromDate": "2025-03-05T10:30:00Z",
              "open": 1.70, "high": 1.71, "low": 1.69, "close": 1.70, "volume": 0}
    bucket = {"instrumentId": 12, "candles": [candle]}
    payload = {"interval": "TenMinutes", "candles": [bucket]}
    paths = []

    def transport(method, url, **kwargs):
        paths.append(url)
        return _FakeResponse(200, payload)

    set_client_factory(lambda c: EtoroClient(cfg, transport=transport))
    for token, interval in (("1m", "OneMinute"), ("1W", "OneWeek"), ("4H", "FourHours"), ("10m", "TenMinutes")):
        payload["interval"] = interval
        result = etoro_sdk.get_historical_bars("12", config=cfg, period=token)
        assert f"/desc/{interval}/90" in paths[-1]
        assert result["bars"][0]["close"] == 1.70
    for wrong in ({"interval": "OneMinute"}, {"candles": [dict(bucket, instrumentId=13)]},
                  {"candles": [dict(bucket, candles=[dict(candle, instrumentID=13)])]},
                  {"candles": [bucket, None]}, {"candles": None}):
        with pytest.raises(etoro_sdk.EtoroAPIError):
            set_client_factory(lambda c: EtoroClient(cfg, transport=lambda *a, **kw: _FakeResponse(200, {**payload, **wrong})))
            etoro_sdk.get_historical_bars("12", config=cfg, period="10m")


@pytest.mark.parametrize("bad", [
    {"low": 2}, {"high": 0}, {"open": True}, {"close": float("nan")}, {"volume": -1},
    {"fromDate": "2025-03-05"}, {"fromDate": "2025-03-05T11:30:00+01:00"},
])
def test_etoro_history_rejects_invalid_or_duplicate_bars(bad):
    first = {"fromDate": "2025-03-05T10:30:00Z", "open": 1, "low": 1, "high": 2, "close": 2}
    second = {**first, "fromDate": "2025-03-05T10:40:00Z", **bad}
    payload = {"candles": [{"instrumentId": 12, "candles": [first, second]}]}
    with pytest.raises(etoro_sdk.EtoroAPIError):
        etoro_sdk._normalize_candles(payload, instrument_id=12)


@pytest.mark.parametrize("payload", [
    {"instrumentID": 8, "last": 2}, {"last": 2},
    {"rates": [{"instrumentID": 8, "ask": 2}], "bid": 1},
    {"rates": [{"instrumentID": 7, "instrumentId": 8, "last": 1}]},
    {"rates": [{"instrumentID": 7.5, "last": 1}]},
    {"rates": [{"instrumentID": 7, "ask": True}]},
    {"rates": [{"instrumentID": 7, "ask": 2}, {"instrumentID": 7, "ask": 3}]},
])
def test_quote_rejects_ambiguous_etoro_instrument(payload):
    with pytest.raises(etoro_sdk.EtoroAPIError):
        etoro_sdk._first_rate(payload, 7)


@pytest.mark.parametrize("paper", [True, False])
@pytest.mark.parametrize("damage", [
    None, "empty_identity", "wrong_scope", "invalid_cid", "duplicate_cid", "alias", "no_book",
    "empty_book", "bad_credit", "wrong_position", "wrong_aggregate", "bad_scope", "wrong_order",
])
def test_status_requires_scoped_identity_and_matching_portfolio(paper, damage):
    from src.trading.verification import diagnostic_summary

    profile = profiles.profile_by_id("etoro-paper-sdk" if paper else "etoro-live-sdk-readonly")
    cfg = EtoroConfig(profile=profile.config["profile"], api_key="k", user_key="u")
    cid = 981234 if paper else 987654
    scope = "demo" if paper else "real"
    identity = {"realCid": 987654, "demoCid": 981234, "scopes": [f"etoro-public:{scope}:read"]}
    book = {"credit": 0, "positions": [{"CID": cid}], "orders": [{"CID": cid}]}
    aggregate = {"cid": cid, "accountTotals": {}}
    if damage == "empty_identity":
        identity.clear()
    elif damage == "wrong_scope":
        identity["scopes"] = ["etoro-public:trade.real:read" if paper else "etoro-public:trade.demo:read"]
    elif damage == "bad_scope":
        identity["scopes"] = identity["scopes"][0]
    elif damage == "invalid_cid":
        identity[scope + "Cid"] = True
    elif damage == "duplicate_cid":
        identity.update(realCid=cid, demoCid=cid)
    elif damage == "alias":
        identity[scope + "CID"] = cid + 1
    elif damage == "empty_book":
        book.clear()
    elif damage == "bad_credit":
        book["credit"] = False
    elif damage == "wrong_position":
        book["positions"][0]["CID"] = cid + 1
    elif damage == "wrong_order":
        book["orders"][0]["CID"] = cid + 1
    elif damage == "wrong_aggregate":
        aggregate["cid"] = cid + 1

    calls = []

    def transport(method, url, **kwargs):
        calls.append(url)
        assert method == "GET"
        if url.endswith("/me"):
            return _FakeResponse(200, identity)
        assert ("/demo/" in url) == paper
        if url.endswith("/aggregate-portfolio"):
            return _FakeResponse(200, aggregate)
        assert url.endswith("/portfolio")
        return _FakeResponse(200, {} if damage == "no_book" else {"clientPortfolio": book})

    set_client_factory(lambda c: EtoroClient(cfg, transport=transport))
    raw = etoro_sdk.check_status(cfg)
    report = diagnostic_summary(profile, dict(raw, profile_id=profile.id))
    assert report["connection_state"] == ("connected" if damage is None else "error")
    assert str(cid) not in json.dumps(report)
    if damage in {"empty_identity", "wrong_scope", "invalid_cid", "duplicate_cid", "alias", "bad_scope"}:
        assert len(calls) == 1


def test_etoro_read_check_surfaces_reject_changed_account(tmp_path, monkeypatch, capsys):
    from fastapi.testclient import TestClient
    import api_server
    from cli.commands.connectors import cmd_connector_check
    from src.tools.trading_connector_tool import TradingCheckTool
    from src.trading.connectors.etoro import client

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.setattr(client, "_environment_values", lambda: {"api_key": "stub", "user_key": "stub"})
    profile = "etoro-live-sdk-readonly"
    api = TestClient(api_server.app, client=("127.0.0.1", 50000))
    aggregate = {"cid": 987654321}

    def transport(method, url, **kwargs):
        assert method == "GET" and "/demo/" not in url
        if url.endswith("/me"):
            return _FakeResponse(200, {"realCid": 987654321, "demoCid": 123456789,
                                       "scopes": ["etoro-public:trade.real:read"]})
        if url.endswith("/aggregate-portfolio"):
            return _FakeResponse(200, aggregate)
        assert url.endswith("/portfolio")
        return _FakeResponse(200, {"clientPortfolio": {"credit": 0, "positions": []}})

    set_client_factory(lambda c: EtoroClient(c, transport=transport))
    for cid, expected in [(987654321, "connected"), (123456789, "error")]:
        aggregate["cid"] = cid
        result = api.post(f"/live/connectors/{profile}/verify", params={"force": True})
        assert result.status_code == 200
        status = api.get("/live/status", params={"broker": "etoro"}).json()["brokers"][0]["auth"]
        agent = json.loads(TradingCheckTool().execute(connection=profile))
        assert agent["order_access_verified"] is False
        for row in result.json(), status, agent:
            assert row["connection_state"] == expected
            assert str(cid) not in json.dumps(row)
        assert (cmd_connector_check(profile) == 0) == (expected == "connected")
        assert str(cid) not in capsys.readouterr().out


@pytest.mark.parametrize("profile", ["etoro-live-sdk-readonly", "etoro-paper-sdk"])
@pytest.mark.parametrize("operation", ["account", "positions", "orders"])
@pytest.mark.parametrize("damage", ["wrong_environment", "account_conflict", "broker_error", "partial_error"])
def test_etoro_private_tools_check_identity_before_returning_data(monkeypatch, profile, operation, damage, capsys):
    from cli.commands.connectors import cmd_connector_account, cmd_connector_orders, cmd_connector_positions
    from src.tools.trading_connector_tool import TradingAccountTool, TradingPositionsTool, TradingOrdersTool

    paper = profile == "etoro-paper-sdk"
    cfg = EtoroConfig(profile="paper" if paper else "live-readonly", api_key="k", user_key="u")
    monkeypatch.setattr(etoro_sdk, "build_config", lambda config, options: cfg)
    calls = []

    def transport(method, url, **kwargs):
        assert method == "GET"
        calls.append(url)
        if url.endswith("/me"):
            scope = "demo" if paper == (damage != "wrong_environment") else "real"
            return _FakeResponse(200, {"realCid": 412, "demoCid": 413, "scopes": [f"etoro-public:{scope}:read"]})
        assert ("/demo/" in url) == paper
        if damage == "broker_error":
            return _FakeResponse(403, {"message": "private-diagnostic"})
        if damage == "partial_error":
            return _FakeResponse(200, {"errorMessage": "private-diagnostic",
                                       "clientPortfolio": {"positions": [], "orders": [], "credit": 0}})
        if url.endswith("/aggregate-portfolio"):
            return _FakeResponse(200, {"cid": 413 if paper else 412})
        return _FakeResponse(200, {"clientPortfolio": {
            "positions": [{"CID": 987654321, "symbol": "AAPL", "positionID": 1}],
            "orders": [{"CID": 987654321, "orderID": 2}],
        }})

    set_client_factory(lambda c: EtoroClient(cfg, transport=transport))
    tool = {"account": TradingAccountTool, "positions": TradingPositionsTool, "orders": TradingOrdersTool}[operation]
    result = json.loads(tool().execute(connection=profile))
    assert result["status"] == "error"
    assert not ({"account", "positions", "orders", "open_orders"} & result.keys())
    assert "private-diagnostic" not in str(result) and "987654321" not in str(result)
    assert calls[0].endswith("/me")
    if damage == "wrong_environment":
        assert len(calls) == 1
    command = {"account": cmd_connector_account, "positions": cmd_connector_positions, "orders": cmd_connector_orders}
    assert command[operation](profile) != 0
    output = capsys.readouterr().out
    assert "private-diagnostic" not in output and "987654321" not in output


@pytest.mark.parametrize(("payload", "expected"), [
    ({"isCompleted": True, "isSuccess": False}, "failed"),
    ({"status": "failed", "completed": True}, "failed"),
    ({"isCompleted": True, "errorMessage": "private failure"}, "failed"),
    ({"isCompleted": False, "isSuccess": True}, "pending"),
    ({"status": "pending"}, "pending"),
    ({"isCompleted": True}, "completed"),
    ({"isCompleted": True, "isSuccess": True}, "succeeded"),
    ({"data": {"referenceID": "ref-1", "status": "success"}}, "succeeded"),
    ({"data": {"referenceID": "other", "status": "success"}}, "unknown"),
    ({"completed": True, "isCompleted": False}, "unknown"),
    ({"completed": "false", "isSuccess": True}, "unknown"),
    ({}, "unknown"),
])
def test_copy_poll_separates_completion_and_success(payload, expected):
    from src.trading.connectors.etoro import copy_trading
    cfg = EtoroConfig(profile="live-readonly", api_key="k", user_key="u")
    calls = []

    def transport(method, url, **kwargs):
        calls.append(method)
        return _FakeResponse(200, payload)

    set_client_factory(lambda c: EtoroClient(cfg, transport=transport))
    poll = copy_trading.copy_poll if expected == "pending" else copy_trading.copy_poll_until_complete
    result = poll(cfg, reference_id="ref-1")
    assert calls == ["GET"]
    assert result["copy_state"] == expected
    assert result["status"] == ("error" if expected in {"unknown", "failed"} else "ok")
    assert result["completed"] is (expected in {"completed", "succeeded", "failed"})
    assert "private failure" not in str(result)
