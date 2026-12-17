"""Tests for the read-only Trading 212 connector."""

from __future__ import annotations

import pytest

from src.live import registry
from src.live.classification import ToolClass, classify_tool
from src.trading import profiles, service
from src.trading.connectors.trading212 import sdk as t212
from src.trading.connectors.trading212.classification import TRADING212_TOOL_CLASS

pytestmark = pytest.mark.unit


def test_trading212_profiles_registered_readonly() -> None:
    ids = {profile.id for profile in profiles.list_profiles()}
    assert {"trading212-paper-sdk", "trading212-live-sdk-readonly"} <= ids

    for profile_id, environment in (
        ("trading212-paper-sdk", "paper"),
        ("trading212-live-sdk-readonly", "live"),
    ):
        profile = profiles.profile_by_id(profile_id)
        assert profile.connector == "trading212"
        assert profile.environment == environment
        assert profile.transport == "broker_sdk"
        assert profile.readonly is True
        assert "orders.place" not in profile.capabilities
        assert "orders.place.requires_mandate" not in profile.capabilities
        assert "instruments.read" in profile.capabilities
        assert "order_history.read" in profile.capabilities


def test_trading212_profiles_use_official_hosts() -> None:
    paper = profiles.profile_by_id("trading212-paper-sdk")
    live = profiles.profile_by_id("trading212-live-sdk-readonly")

    paper_cfg = t212.build_config(paper.config, {"api_key": "key"})
    live_cfg = t212.build_config(live.config, {"api_key": "key"})

    assert paper_cfg.base_url == "https://demo.trading212.com"
    assert live_cfg.base_url == "https://live.trading212.com"


def test_trading212_read_write_classification_registered() -> None:
    curated = registry._BROKER_CURATED_MAPS["trading212"]

    for name in (
        "get_account_cash",
        "get_positions",
        "get_open_orders",
        "get_order_history",
        "get_instrument_metadata",
        "equity_metadata_instruments",
    ):
        assert TRADING212_TOOL_CLASS[name] is ToolClass.READ
        assert classify_tool(name, None, curated) is ToolClass.READ

    for name in ("place_order", "cancel_order", "equity_order_market", "equity_order_cancel"):
        assert TRADING212_TOOL_CLASS[name] is ToolClass.WRITE
        assert classify_tool(name, None, curated) is ToolClass.WRITE

    assert classify_tool("brand_new_trading212_operation", None, curated) is ToolClass.UNKNOWN


def test_trading212_service_dispatches_positions(monkeypatch) -> None:
    def fake_request(config, method, path, *, params=None):
        assert method == "GET"
        assert path == "/api/v0/equity/positions"
        assert config.api_key == "key"
        return [
            {
                "instrument": {"ticker": "AAPL_US_EQ", "currency": "USD"},
                "quantity": 2,
                "averagePricePaid": 150.0,
                "currentPrice": 151.25,
                "walletImpact": {"currency": "EUR", "currentValue": 275, "unrealizedProfitLoss": 3},
            }
        ]

    monkeypatch.setattr(t212, "_request", fake_request)

    result = service.get_positions("trading212-live-sdk-readonly", api_key="key")
    assert result["status"] == "ok"
    assert result["connector"] == "trading212"
    assert result["environment"] == "live"
    assert result["positions"] == [
        {
            "symbol": "AAPL_US_EQ",
            "ticker": "AAPL_US_EQ",
            "quantity": 2,
            "average_price": 150.0,
            "current_price": 151.25,
            "pnl": 3,
            "fx_pnl": None,
            "currency": "USD",
            "initial_fill_date": None,
            "wallet_currency": "EUR",
            "wallet_value": 275,
            "name": None,
            "cash_invested": None,
        }
    ]


def test_trading212_check_connection_missing_api_key(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(t212, "get_runtime_root", lambda: tmp_path)
    result = service.check_connection("trading212-live-sdk-readonly")
    assert result["status"] == "error"
    assert "missing api_key" in result["error"]
    assert result["connector"] == "trading212"
    assert result["transport"] == "broker_sdk"


def test_trading212_check_connection_invalid_api_key_surfaces_clean_error(monkeypatch) -> None:
    def invalid_auth(config, method, path, *, params=None):
        raise t212.Trading212APIError("Trading 212 API authentication failed: check api_key.")

    monkeypatch.setattr(t212, "_request", invalid_auth)

    result = service.check_connection("trading212-live-sdk-readonly", api_key="bad")
    assert result["status"] == "error"
    assert "authentication failed" in result["error"]
    assert result["connector"] == "trading212"


class _FakeResponse:
    status_code = 200
    content = b"{}"
    text = ""
    reason = "OK"

    def json(self):
        return {}


def test_trading212_request_uses_basic_auth_when_api_secret_is_present(monkeypatch) -> None:
    seen = {}

    def fake_request(method, url, *, headers, auth, params, timeout, allow_redirects):
        assert allow_redirects is False
        seen.update(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "auth": auth,
                "params": params,
                "timeout": timeout,
            }
        )
        return _FakeResponse()

    monkeypatch.setattr(t212.requests, "request", fake_request)

    t212._request(
        t212.Trading212Config(api_key="key", api_secret="secret"),
        "GET",
        "/api/v0/equity/account/summary",
        params={"limit": 1},
    )

    assert seen == {
        "method": "GET",
        "url": "https://live.trading212.com/api/v0/equity/account/summary",
        "headers": {"Accept": "application/json"},
        "auth": ("key", "secret"),
        "params": {"limit": 1},
        "timeout": 15.0,
    }


def test_trading212_request_uses_legacy_authorization_without_api_secret(monkeypatch) -> None:
    seen = {}

    def fake_request(method, url, *, headers, auth, params, timeout, allow_redirects):
        assert allow_redirects is False
        seen.update({"headers": headers, "auth": auth})
        return _FakeResponse()

    monkeypatch.setattr(t212.requests, "request", fake_request)

    t212._request(t212.Trading212Config(api_key="legacy-key"), "GET", "/api/v0/equity/account/summary")

    assert seen["headers"] == {"Accept": "application/json", "Authorization": "legacy-key"}
    assert seen["auth"] is None


def test_trading212_public_config_redacts_api_secret() -> None:
    pub = t212._public_config(t212.Trading212Config(api_key="KEY12345", api_secret="SECRET"))
    assert pub["api_key"] == "KEY1***"
    assert pub["api_secret"] == "***redacted***"
    assert "SECRET" not in str(pub)


def test_trading212_nonpaper_order_attempts_refused_before_config_checks() -> None:
    cfg = t212.Trading212Config(profile="live-readonly")

    placed = t212.place_order(cfg, symbol="AAPL_US_EQ", side="buy", quantity=1)
    cancelled = t212.cancel_order(cfg, "order-1", symbol="AAPL_US_EQ")

    assert placed["status"] == "error"
    assert cancelled["status"] == "error"
    assert "not supported for live/read-only profiles" in placed["error"]
    assert "not supported for live/read-only profiles" in cancelled["error"]
    assert "not configured" not in placed["error"]
    assert "not configured" not in cancelled["error"]


def test_trading212_service_order_attempts_refuse_readonly_profile() -> None:
    placed = service.place_order("AAPL_US_EQ", "trading212-live-sdk-readonly", side="buy", quantity=1)
    cancelled = service.cancel_order("order-1", "trading212-live-sdk-readonly", symbol="AAPL_US_EQ")

    assert placed["status"] == "error"
    assert cancelled["status"] == "error"
    assert "does not support orders.place" in placed["error"]
    assert "does not support orders.cancel" in cancelled["error"]


def test_trading212_paper_order_attempts_still_readonly() -> None:
    cfg = t212.Trading212Config(profile="paper", api_key="practice-key")
    result = t212.place_order(cfg, symbol="AAPL_US_EQ", side="buy", quantity=1)
    assert result["status"] == "error"
    assert "read-only" in result["error"]


def test_trading212_instrument_metadata_filter(monkeypatch) -> None:
    def fake_request(config, method, path, *, params=None):
        assert path == "/api/v0/equity/metadata/instruments"
        return [
            {"ticker": "AAPL_US_EQ", "name": "Apple", "currencyCode": "USD", "isin": "US0378331005"},
            {"ticker": "VODl_EQ", "name": "Vodafone", "currencyCode": "GBP", "isin": "GB00BH4HKS39"},
        ]

    monkeypatch.setattr(t212, "_request", fake_request)

    result = t212.get_instrument_metadata(t212.Trading212Config(api_key="key"), ticker="aapl_us_eq")
    assert result["status"] == "ok"
    assert result["instruments"] == [
        {
            "ticker": "AAPL_US_EQ",
            "name": "Apple",
            "short_name": None,
            "isin": "US0378331005",
            "type": None,
            "currency": "USD",
            "exchange": None,
            "working_schedule_id": None,
            "max_open_quantity": None,
            "min_trade_quantity": None,
            "added_on": None,
        }
    ]


@pytest.mark.parametrize("profile,host", [
    ("trading212-paper-sdk", "demo.trading212.com"),
    ("trading212-live-sdk-readonly", "live.trading212.com"),
])
def test_summary_to_portfolio(profile, host, tmp_path, monkeypatch):
    import json
    from decimal import Decimal

    from src.portfolio.fx import FxQuote
    from src.portfolio.service import PortfolioService
    from src.tools.portfolio_tool import PortfolioSummaryTool

    from src.portfolio.accounts import account_overview
    from src.portfolio.compatibility import current_account_valuation
    from src.trading.credentials import CredentialStore
    from src.trading.evidence import capability_evidence

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(CredentialStore, "load", lambda *_: {})
    t212.save_config(t212.Trading212Config(api_key="fixture"))
    summary = {
        "id": 7654321, "currency": "EUR", "totalValue": 300,
        "cash": {"availableToTrade": 60, "reservedForOrders": 10, "inPies": 5},
        "investments": {"currentValue": 225},
    }
    position = {
        "instrument": {"ticker": "AAPL_US_EQ", "currency": "USD"},
        "quantity": 2, "currentPrice": 125, "averagePricePaid": 110,
        "walletImpact": {"currency": "EUR", "currentValue": 225, "unrealizedProfitLoss": 18},
    }
    book = [position]
    seen = []

    def replay(self, request, **kwargs):
        assert request.method == "GET"
        assert request.url.startswith(f"https://{host}/api/v0/equity/")
        assert request.headers["Authorization"] == "fixture"
        seen.append(request.url.split("/equity/")[1])
        response = t212.requests.Response()
        response.status_code = 200
        response._content = json.dumps({"account/summary": summary, "positions": book}[seen[-1]]).encode()
        return response

    monkeypatch.setattr(t212.requests.Session, "send", replay)
    portfolio = PortfolioService(fx_fetcher=lambda: FxQuote(
        {"USD": Decimal(1), "EUR": Decimal("0.9"), "CNY": Decimal(7), "HKD": Decimal(8)},
        "2026-12-01T00:00:00+00:00",
    ))
    settings = portfolio.settings_store
    settings.connection_store.ensure("stocks", profile, "Stocks")
    settings.save({"sources": [{"connection_id": "stocks", "label": "Stocks"}]})
    snapshot = portfolio.refresh()
    assert seen == ["account/summary", "positions"]
    assert snapshot["complete"], snapshot["accounts"]
    assert snapshot["totals"]["usd"] == pytest.approx(300 / .9)
    assert snapshot["accounts"][0]["cash_usd"] == pytest.approx(75 / .9)
    assert snapshot["positions"][0]["market_value_usd"] == 250
    assert snapshot["positions"][0]["unrealized_pnl_usd"] == 20
    overview = json.loads(PortfolioSummaryTool().execute(account_overview=True))
    assert overview["accounts"][0]["nav"] == snapshot["totals"]["usd"]
    assert "7654321" not in str((snapshot, overview))

    # A changed summary is still evidence of a switch when the subsequent
    # positions page fails, even if the original account is back on retry.
    summary["id"] += 1
    book = None
    failed = portfolio.refresh()
    assert not failed["complete"] and failed["accounts"][0]["last_success_at"] is None
    assert "7654322" not in str(failed) and not failed["positions"]
    summary["id"] -= 1
    book = [position]
    restored = portfolio.refresh()
    assert restored["complete"] and not portfolio.snapshot_by_id(snapshot["snapshot_id"])
    assert [r["id"] for r in portfolio.history()] == [restored["snapshot_id"]]
    summary["id"] += 1
    second = portfolio.refresh()
    assert not portfolio.snapshot_by_id(restored["snapshot_id"])
    assert second["complete"] and not portfolio.snapshot_by_id(snapshot["snapshot_id"])
    assert [r["id"] for r in portfolio.history()] == [second["snapshot_id"]]
    # Reconcile in wallet currency before FX. A non-empty subset can still
    # omit an entire holding, even when all returned rows have valid prices.
    other = {**position, "instrument": {"ticker": "MSFT_US_EQ", "currency": "EUR"},
             "quantity": 1, "currentPrice": 50, "averagePricePaid": 45,
             "walletImpact": {"currency": "EUR", "currentValue": 50, "unrealizedProfitLoss": 5}}
    summary["investments"]["currentValue"] = 275
    summary["totalValue"] = 350
    partial = portfolio.refresh()
    assert not partial["complete"] and not partial["positions"]
    assert partial["totals"]["usd"] == 0
    assert partial["accounts"][0]["status"] == "error"
    # Injected FX cannot supply private broker evidence, even on recovery.
    assert not capability_evidence(profile)[0]["portfolio_reads"]
    book = [position, other]
    assert portfolio.refresh()["complete"]
    assert not capability_evidence(profile)[0]["portfolio_reads"]
    # A wallet reconciliation does not validate an exposure computed at
    # independent reference rates. Keep the NAV and both signed residuals.
    aligned = portfolio.latest()
    assert account_overview(aligned)["accounts"][0]["risk"] is not None
    for price in (124, 126):
        position["currentPrice"] = price
        moved = portfolio.refresh()
        detail = portfolio.accounts(moved["snapshot_id"])["accounts"][0]
        assert detail["nav"] == pytest.approx(350 / .9)
        assert detail["risk"] is None and detail["exposure"] is None
        report = portfolio.changes(moved["snapshot_id"], aligned["snapshot_id"])
        assert report["change_usd"] == 0
        assert report["price_usd"] == 2 * (price - 125)
        assert report["residual_usd"] == -report["price_usd"]
    position["currentPrice"] = 125
    row = portfolio.latest()["accounts"][0]
    assert current_account_valuation(row)
    assert not current_account_valuation(dict(row, portfolio_compatibility={"contract_version": 3}))
    settings.save({"sources": [{"connection_id": "stocks", "label": "Stocks", "include_cash": False}]})
    book = [position]
    assert not portfolio.refresh()["complete"]
    book = [position, other]
    # The wallet reconciliation is independent of reference FX valuation.
    position["currentPrice"] = 126
    holdings = portfolio.refresh()
    assert holdings["complete"]
    assert holdings["totals"]["usd"] == pytest.approx(275 / .9)
    assert sum(item["market_value_usd"] for item in holdings["positions"]) == pytest.approx(252 + 50 / .9)
    position["currentPrice"] = 125
    for amount, complete in [(49.99, True), (50.01, True), (49.98, False), (50.02, False)]:
        other["walletImpact"]["currentValue"] = amount
        assert portfolio.refresh()["complete"] is complete
    summary["investments"]["currentValue"] = 225
    summary["totalValue"] = 300
    for book in (None, {}, [None], [position, position], [], [dict(position, quantity="NaN")],
                 [dict(position, walletImpact={**position["walletImpact"], "currency": "USD"})]):
        assert not portfolio.refresh()["complete"]
    book = []
    summary["investments"]["currentValue"] = 0
    assert not portfolio.refresh()["complete"]
    summary["totalValue"] = 75
    assert portfolio.refresh()["complete"]


def test_trading212_refuses_wrong_host_before_transport(monkeypatch):
    monkeypatch.setattr(t212.requests, "request", lambda *a, **kw: pytest.fail("unexpected HTTP"))
    for profile, host in (("paper", t212.DEFAULT_BASE_URL), ("live", t212.DEMO_BASE_URL)):
        with pytest.raises(t212.Trading212ConfigError, match="host mismatch"):
            t212.get_positions(t212.Trading212Config(api_key="fixture", profile=profile, base_url=host))


def test_history_only_reports_actual_trades_and_exposes_remaining_pages(monkeypatch):
    endpoint = "/api/v0/equity/history/orders"
    next_page = endpoint + "?limit=50&cursor=123"
    order = dict(id=42, ticker="AAPL_US_EQ", side="SELL", status="CANCELLED", filledQuantity=-2)
    fill = dict(id=17, type="TRADE", price=100, quantity=-1, filledAt="2026-12-10T14:55:00Z")
    page = {"items": [
        {"order": order, "fill": fill},
        {"order": dict(order, id=43, filledQuantity=0)},
        {"order": dict(order, id=44), "fill": dict(fill, type="FOP")},
    ], "nextPagePath": next_page}

    def replay(config, method, path, *, params=None):
        assert method == "GET"
        if path == endpoint:
            return page
        if path == next_page:
            assert not params
            return {"items": [], "nextPagePath": None}
        assert path == "/api/v0/equity/orders"
        return []

    monkeypatch.setattr(t212, "_request", replay)
    result = service.get_open_orders("trading212-live-sdk-readonly", api_key="fixture", include_executions=True)
    assert not result["executions_complete"] and result["next_page_path"] == next_page
    trade, = result["executions"]
    assert trade["fill_id"] == 17 and trade["fill_quantity"] == -1 and trade["filled_quantity"] == -2
    assert trade["price"] == 100 and trade["executed_at"] == fill["filledAt"]
    assert t212.get_order_history(cursor=next_page)["orders"] == []
    page["nextPagePath"] = "https://example.org/other"
    with pytest.raises(t212.Trading212APIError):
        t212.get_order_history()
    page["nextPagePath"] = None
    for bad in (None, {}, {"order": order}, {"order": order, "fill": dict(fill, price=None)}):
        page["items"] = [bad]
        with pytest.raises(t212.Trading212APIError):
            t212.get_order_history()


@pytest.mark.parametrize(("profile", "base"), [
    ("trading212-paper-sdk", t212.DEMO_BASE_URL),
    ("trading212-live-sdk-readonly", t212.DEFAULT_BASE_URL),
])
def test_history_continuation_across_cli_and_agent(profile, base, monkeypatch, capsys, tmp_path):
    import json
    from types import SimpleNamespace
    from cli.commands.connectors import _dispatch_connector
    from cli.commands.parser import build_parser
    from src.tools.trading_connector_tool import TradingOrdersTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(t212, "load_config", lambda: t212.Trading212Config(api_key="offline"))
    endpoint = "/api/v0/equity/history/orders"
    path = endpoint + "?cursor=123&limit=50"
    calls = []
    order = dict(id=47, ticker="AAPL_US_EQ", side="SELL", status="CANCELLED", filledQuantity=-3)
    fill = dict(id=21, type="TRADE", price=100, quantity=-1, filledAt="2026-12-10T14:55:00Z")

    def replay(method, url, **options):
        assert method == "GET" and options["allow_redirects"] is False
        calls.append(url)
        if url == base + "/api/v0/equity/orders":
            data = []
        elif url == base + endpoint:
            assert options["params"] == {"limit": 50}
            data = {"items": [{"order": order, "fill": fill}], "nextPagePath": path}
        else:
            assert url == base + path and not options["params"]
            data = {"items": [{"order": order, "fill": dict(fill, id=20, quantity=-2)}], "nextPagePath": None}
        return SimpleNamespace(status_code=200, content=json.dumps(data).encode(), json=lambda: data)

    monkeypatch.setattr(t212.requests, "request", replay)
    tool = TradingOrdersTool()
    first = json.loads(tool.execute(connection=profile, include_executions=True))
    assert first["status"] == "ok", first.get("error")
    assert first["next_page_path"] == path and not first["executions_complete"]
    assert len(calls) == 2
    second = json.loads(tool.execute(connection=profile, include_executions=True, execution_cursor=path))
    assert second["executions_complete"] and not second["next_page_path"]
    trades = first["executions"] + second["executions"]
    assert [row["fill_id"] for row in trades] == [21, 20]
    assert sum(row["fill_quantity"] for row in trades) == -3
    parser = build_parser()
    args = ["connector", "orders", profile, "--include-executions"]
    assert _dispatch_connector(parser.parse_args(args)) == 0
    assert f"--execution-cursor '{path}'" in capsys.readouterr().out
    assert _dispatch_connector(parser.parse_args(args + ["--execution-cursor", path])) == 0
    out = capsys.readouterr().out
    assert "Last history page" in out and "fill_quantity=-2" in out and "fill_id=20" in out


@pytest.mark.parametrize("bad", ["", 2, "https://example.org/orders", "/api/v0/equity/orders?cursor=1",
                                  t212._HISTORY + "?cursor=123&cursor=234", t212._HISTORY + "?limit=51&cursor=2",
                                  t212._HISTORY + "?cursor=2&ticker=MSFT", t212._HISTORY + "?cursor=1#other"])
def test_invalid_history_continuation_refused_before_io(monkeypatch, bad):
    monkeypatch.setattr(t212, "_get", lambda *a, **kw: pytest.fail("unexpected broker request"))
    with pytest.raises(t212.Trading212APIError):
        t212.get_open_orders(t212.Trading212Config(), include_executions=True, execution_cursor=bad)
    with pytest.raises(ValueError):
        service.get_open_orders("okx-paper-sdk", include_executions=True, execution_cursor=bad)
    with pytest.raises(ValueError):
        service.get_open_orders("trading212-paper-sdk", execution_cursor=bad)


def test_history_repeated_cursor_and_duplicate_trade_refused(monkeypatch):
    item = dict(order=dict(id=42, ticker="AAPL_US_EQ", side="BUY", status="FILLED"),
                fill=dict(id=80, type="TRADE", price=100, quantity=1, filledAt="2026-12-10T14:55:00Z"))
    page = dict(items=[], nextPagePath=t212._HISTORY + "?limit=50&cursor=123")
    monkeypatch.setattr(t212, "_get", lambda *a, **kw: page)
    with pytest.raises(t212.Trading212APIError, match="repeated a cursor"):
        t212.get_order_history(cursor=t212._HISTORY + "?cursor=123&limit=50")
    page.update(items=[item, item], nextPagePath=None)
    with pytest.raises(t212.Trading212APIError, match="Repeated Trading 212 fill"):
        t212.get_order_history()


def test_empty_trade_page_does_not_end_the_history(monkeypatch, capsys, tmp_path):
    from cli.commands.connectors import cmd_connector_orders

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    next_page = t212._HISTORY + "?limit=50&cursor=100"
    cancelled = dict(id=10, ticker="AAPL_US_EQ", status="CANCELLED", side="BUY", filledQuantity=0)
    page = dict(items=[{"order": cancelled}], nextPagePath=next_page)
    monkeypatch.setattr(t212, "_get", lambda cfg, path, **kw: page if path == t212._HISTORY else [])
    assert cmd_connector_orders("trading212-paper-sdk", include_executions=True) == 0
    text = capsys.readouterr().out
    assert "No trades on this page" in text and next_page in text and "Last history page" not in text


@pytest.mark.parametrize("profile,host", [
    ("trading212-paper-sdk", "demo.trading212.com"),
    ("trading212-live-sdk-readonly", "live.trading212.com"),
])
def test_portfolio_pins_one_vault_read_per_refresh(profile, host, tmp_path, monkeypatch):
    import json
    from decimal import Decimal

    from src.portfolio.service import PortfolioService
    from src.trading.credentials import CredentialStore

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    keys = iter(["fixture-first", "fixture-next"])
    monkeypatch.setattr(CredentialStore, "load", lambda *_: {"api_key": next(keys)})
    requests = []

    def replay(self, request, **kwargs):
        assert request.method == "GET" and request.url.startswith(f"https://{host}/api/v0/equity/")
        key = request.headers["Authorization"]
        requests.append((request.url.split("/equity/")[1], key))
        payload = {
            "id": 1234567 if key == "fixture-first" else 7654321,
            "currency": "USD", "totalValue": 100,
            "cash": {"availableToTrade": 100, "reservedForOrders": 0, "inPies": 0},
            "investments": {"currentValue": 0},
        } if request.url.endswith("/summary") else []
        response = t212.requests.Response()
        response.status_code = 200
        response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(t212.requests.Session, "send", replay)
    portfolio = PortfolioService(fx_fetcher=lambda: (Decimal(7), Decimal(8), "2026-12-01T00:00:00+00:00"))
    portfolio.settings_store.connection_store.ensure("stocks", profile, "Stocks")
    portfolio.settings_store.save({"sources": [{"connection_id": "stocks"}]})
    first, second = portfolio.refresh(), portfolio.refresh()
    assert first["complete"] and second["complete"]
    assert requests == [(endpoint, key) for key in ("fixture-first", "fixture-next")
                        for endpoint in ("account/summary", "positions")]
    assert portfolio.snapshot_by_id(first["snapshot_id"]) is None
    assert all(value not in str((first, second)) for value in ("fixture-", "1234567", "7654321"))


def test_large_history_page_reaches_agent_before_next_broker_cursor(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from src.product.result_artifacts import deliver_tool_result
    from src.tools.trading_connector_tool import TradingOrdersTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(t212, "load_config", lambda: t212.Trading212Config(api_key="offline"))
    endpoint = "/api/v0/equity/history/orders"
    path = endpoint + "?cursor=123&limit=50"
    calls = []
    order = dict(id=47, ticker="AAPL_US_EQ", side="SELL", status="CANCELLED", filledQuantity=-50)

    def replay(method, url, **options):
        assert method == "GET"
        calls.append(url)
        if url.endswith(endpoint):
            items = [{"order": order, "fill": dict(id=i, type="TRADE", price=100, quantity=-1,
                                                    filledAt="2026-12-10T14:55:00Z")} for i in range(1, 51)]
            data = {"items": items, "nextPagePath": path}
        else:
            assert url.endswith("/equity/orders")
            data = []
        return SimpleNamespace(status_code=200, content=json.dumps(data).encode(), json=lambda: data)

    monkeypatch.setattr(t212.requests, "request", replay)
    tool = TradingOrdersTool()

    def read(**options):
        raw = tool.execute(connection="trading212-paper-sdk", include_executions=True, **options)
        return json.loads(deliver_tool_result(raw, None, None, tool_name=tool.name))

    page = read()
    cursor = page["next_page_cursor"]
    assert "next_page_path" not in page and page["page"]["totals"]["executions"] == 50
    assert read(page_cursor=cursor, execution_cursor=path)["status"] == "error"
    rows = list(page["executions"])
    while "next_page_cursor" in page:
        page = read(page_cursor=page["next_page_cursor"])
        assert page["page"]["offsets"]["executions"] == len(rows)
        rows.extend(page["executions"])
    assert page["next_page_path"] == path and page["executions_complete"] is False
    assert [r["fill_id"] for r in rows] == list(range(1, 51))
    assert len(calls) == 2
