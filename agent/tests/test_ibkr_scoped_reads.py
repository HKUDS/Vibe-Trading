"""Exercise local IBKR account scope through real ib_async requests without a socket."""

import json
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from src.trading import service
from src.trading.connectors.ibkr import local


@pytest.fixture
def gateway(monkeypatch, tmp_path):
    ib = pytest.importorskip("ib_async")
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    managed = ["DU12345", "DU67890"]
    monkeypatch.setattr(local, "tcp_port_open", lambda *a, **kw: True)

    def connect(self, host, port, **kwargs):
        assert kwargs["readonly"] and kwargs["raiseSyncErrors"]
        assert self.RaiseRequestErrors
        self.wrapper.accounts = list(managed)
        self.client.getReqId = lambda: 42
        contract = ib.Stock("AAPL", "SMART", "USD", conId=123)

        def summary(req_id, group, tags):
            for index, number in enumerate(managed, 1):
                self.wrapper.accountSummary(req_id, number, "NetLiquidation", str(100 * index), "USD")
                self.wrapper.accountSummary(req_id, number, "TotalCashValue", str(10 * index), "USD")
            self.wrapper.accountSummaryEnd(req_id)

        def positions():
            for index, number in enumerate(managed, 1):
                self.wrapper.position(number, contract, Decimal(index), Decimal("75.25"))
            self.wrapper.positionEnd()

        def orders():
            for index, number in enumerate(managed, 1):
                order = ib.Order(
                    orderId=index, account=number, permId=index, clientId=42, action="BUY",
                    totalQuantity=Decimal(index), lmtPrice=Decimal("90.25"),
                )
                self.wrapper.openOrder(index, contract, order, ib.OrderState(status="Submitted"))
            self.wrapper.openOrderEnd()

        def executions(req_id, filters):
            assert filters.acctCode == managed[1]
            for index, number in enumerate(managed, 1):
                self.wrapper.execDetails(req_id, contract, ib.Execution(
                    orderId=index, clientId=42, acctNumber=number, execId=str(index), shares=index, price=72,
                    side="BOT", time=datetime(2026, 12, 1, 15, tzinfo=timezone.utc),
                ))
            self.wrapper.execDetailsEnd(req_id)

        def details(req_id, requested):
            assert requested.symbol == "AAPL" and requested.currency == "USD"
            self.wrapper.contractDetails(req_id, ib.ContractDetails(contract=contract))
            self.wrapper.contractDetailsEnd(req_id)

        def price(req_id, requested, *args):
            assert requested.conId == 123
            self.wrapper.priceSizeTick(req_id, 4, 90, 1)

        def bars(req_id, requested, *args):
            assert requested.conId == 123
            self.wrapper.historicalData(req_id, ib.BarData(
                date="20261201", open=Decimal("89.5"), high=Decimal(91), low=Decimal(88),
                close=Decimal(90), volume=Decimal("500.25"), average=Decimal("89.75"),
            ))
            self.wrapper.historicalDataEnd(req_id, "", "")

        self.client.reqMarketDataType = lambda tier: None
        self.client.reqContractDetails = details
        self.client.reqMktData = price
        self.client.reqHistoricalData = bars
        self.client.reqAccountSummary = summary
        self.client.reqPositions = positions
        self.client.reqAllOpenOrders = orders
        self.client.reqExecutions = executions

    monkeypatch.setattr(ib.IB, "connect", connect)
    return managed


@pytest.mark.parametrize("environment", ["paper", "live"])
def test_read_only_selection_through_api_cli_tool_and_portfolio(gateway, environment):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from cli.commands.connectors import cmd_connector_select_account
    from src.api.connection_routes import register_connection_routes
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PortfolioService
    from src.tools.trading_connector_tool import TradingPositionsTool

    profile = "ibkr-paper-local"
    if environment == "live":
        gateway[:] = ["U12345", "U67890"]
        profile = "ibkr-live-local-readonly"
    other, selected = gateway
    settings = PortfolioSettingsStore()
    settings.connection_store.ensure("desk", profile, "Desk")
    app = FastAPI()
    register_connection_routes(app)
    client = TestClient(app)
    url = "/api/connections/desk"
    with pytest.raises(local.IBKRProfileMismatchError, match="Select one"):
        service.get_account(profile, connection_id="desk")
    choices = client.get(url + "/accounts").json()["accounts"]
    assert [c["account_ref"] for c in choices] == gateway
    assert not any(c["agentic_allowed"] or c["is_default"] for c in choices)
    assert client.put(url + "/account", json={"account_ref": "U999"}).status_code == 400
    assert client.put(url + "/account", json={"account_ref": selected}).status_code == 200
    with pytest.raises(ValueError, match="saved IBKR"):
        service.get_positions(profile, connection_id="desk", account=other)
    with pytest.raises(ValueError, match="saved IBKR"):
        service.get_positions(profile, connection_id="desk", host="other.local")
    summary = service.get_account(profile, connection_id="desk")
    positions = json.loads(TradingPositionsTool().execute(connection=profile, connection_id="desk"))
    orders = service.get_open_orders(profile, connection_id="desk", include_executions=True)
    assert other not in json.dumps([summary, positions, orders])
    assert summary["accounts"] == [selected]
    assert [row["position"] for row in positions["positions"]] == [2]
    assert positions["positions"][0]["avg_cost"] == 75.25
    assert orders["open_orders"][0]["order"]["total_quantity"] == 2
    assert orders["open_orders"][0]["order"]["limit_price"] == 90.25
    assert [row["order"]["order_id"] for row in orders["open_orders"]] == [2]
    assert [row["exec_id"] for row in orders["executions"]] == ["2"]

    quote = service.get_quote("AAPL", profile, connection_id="desk")
    bars = service.get_history("AAPL", profile, connection_id="desk")
    assert quote["quote"]["last"] == bars["bars"][0]["close"] == 90
    assert bars["bars"][0]["volume"] == 500.25
    assert bars["bars"][0]["open"] == 89.5
    json.dumps([quote, bars, positions, orders], allow_nan=False)
    settings.save({"sources": [{"connection_id": "desk", "label": "Desk"}]})
    portfolio = PortfolioService(settings_store=settings, fx_fetcher=lambda: (
        Decimal(7), Decimal(8), "2026-12-01T00:00:00+00:00",
    ))
    saved = portfolio.refresh()
    assert saved["complete"] and selected not in json.dumps(saved)
    assert saved["totals"]["usd"] == 200 and saved["accounts"][0]["cash_usd"] == 20
    assert saved["positions"][0]["market_value_usd"] == 180
    assert cmd_connector_select_account("desk", account=other) == 0
    assert portfolio.snapshot_by_id(saved["snapshot_id"]) is None
    assert portfolio.refresh()["totals"]["usd"] == 100
    assert len(portfolio.history()) == 1
    gateway.remove(other)
    with pytest.raises(local.IBKRProfileMismatchError):
        service.get_positions(profile, connection_id="desk")
    assert client.get(url + "/accounts").json()["accounts"][0]["account_ref"] == selected


@pytest.mark.parametrize("bad", [[], ["U123"], ["DU123", "U123"], ["DU123", "DU123"], ["unknown"]])
def test_unverified_gateway_never_reads_paper(bad, gateway):
    gateway[:] = bad
    with pytest.raises(local.IBKRProfileMismatchError):
        local.get_positions(local.IBKRLocalConfig())


def test_live_rejects_paper_gateway(gateway):
    with pytest.raises(local.IBKRProfileMismatchError):
        local.get_account_snapshot(local.IBKRLocalConfig(profile="live-readonly"))


def _replay_fills(monkeypatch, rows, *, live=()):
    import ib_async as ib

    def replay(self, filters=None):
        def dispatch(req_id, filters):
            assert filters.acctCode == "DU12345"
            for callback_id, batch in ((-1, live), (req_id, rows)):
                for fields in batch:
                    execution = dict(orderId=9, clientId=42, acctNumber="DU12345", execId="abc.01.01",
                                     shares=2, price=72, side="BOT", time=datetime(2026, 12, 1, 15, tzinfo=timezone.utc))
                    self.wrapper.execDetails(callback_id, ib.Stock("AAPL", "SMART", "USD", conId=123),
                                             ib.Execution(**(execution | fields)))
            self.wrapper.execDetailsEnd(req_id)

        self.client.reqExecutions = dispatch
        return original(self, filters)

    original = ib.IB.reqExecutions
    monkeypatch.setattr(ib.IB, "reqExecutions", replay)


def test_tws_execution_corrections_keep_partial_fills_separate(gateway, monkeypatch, capsys):
    from cli.commands.connectors import cmd_connector_orders
    from src.tools.trading_connector_tool import TradingOrdersTool

    _replay_fills(monkeypatch, [
        {"execId": "abc.01.10", "price": 74},
        {"execId": "abc.01.02", "price": 73, "pendingPriceRevision": True},
        {"execId": "abc.02.01", "shares": 1},
        {"execId": "abc.01.01"}, {"execId": "abc.01.01"},
        {"execId": "abc.01.11", "acctNumber": "DU67890"},
    ])
    options = dict(account=gateway[0], include_executions=True)
    report = service.get_open_orders("ibkr-paper-local", **options)
    assert report["execution_scope"] == "ibkr_session_fills"
    first, second = report["executions"]
    assert first["exec_id"] == "abc.01.10" and first["price"] == 74
    assert first["superseded_exec_ids"] == ["abc.01.01", "abc.01.02"]
    assert first["time"] == "2026-12-01T15:00:00+00:00"
    assert second["exec_id"] == "abc.02.01" and second["shares"] == 1
    tool = json.loads(TradingOrdersTool().execute(connection="ibkr-paper-local", **options))
    assert tool["executions"] == report["executions"]
    assert cmd_connector_orders("ibkr-paper-local", **options) == 0
    assert "Trade Log" in capsys.readouterr().out


@pytest.mark.parametrize("bad", [
    {"execId": ""}, {"side": ""}, {"time": datetime(2026, 1, 1)}, {"shares": True},
    {"shares": 0}, {"price": float("nan")}, {"price": 0}, {"pendingPriceRevision": True},
    {"execId": "abc.01.01", "price": 99},
])
def test_tws_rejects_unusable_or_conflicting_fills(gateway, monkeypatch, bad):
    rows = [{}, bad] if bad.get("price") == 99 else [bad]
    _replay_fills(monkeypatch, rows)
    with pytest.raises(local.IBKRConnectionError):
        service.get_open_orders("ibkr-paper-local", account=gateway[0], include_executions=True)


def test_tws_history_uses_current_request_even_if_exec_id_was_cached(gateway, monkeypatch):
    selected = {"price": Decimal("72.25"), "shares": Decimal("0.125")}
    _replay_fills(monkeypatch, [
        {"acctNumber": gateway[1], "price": 25}, selected, selected,
    ], live=[{"price": 100}, {"execId": "unsolicited"}])
    report = service.get_open_orders("ibkr-paper-local", account=gateway[0], include_executions=True)
    fill, = json.loads(json.dumps(report, allow_nan=False))["executions"]
    assert fill["exec_id"] == "abc.01.01" and fill["account"] == gateway[0]
    assert fill["price"] == 72.25 and fill["shares"] == 0.125


def test_tws_duplicate_prices_do_not_round_to_the_same_float(gateway, monkeypatch):
    _replay_fills(monkeypatch, [{"price": Decimal("72.0000000000000001")}, {"price": Decimal("72")}])
    with pytest.raises(local.IBKRConnectionError, match="Conflicting"):
        service.get_open_orders("ibkr-paper-local", account=gateway[0], include_executions=True)


def test_tws_decimal_status_and_missing_values_are_json_safe(gateway):
    import ib_async as ib

    status = ib.OrderStatus(filled=Decimal("0.1"), remaining=Decimal("0.9"), avgFillPrice=Decimal("72.25"))
    row = json.loads(json.dumps(local._order_status_to_dict(status), allow_nan=False))
    assert (row["filled"], row["remaining"], row["avg_fill_price"]) == (0.1, 0.9, 72.25)
    assert local._optional_number({"bid": Decimal("NaN")}, "bid") is None
    price = Decimal("72.0000000000000001")
    assert local._optional_number({"ask": price}, "ask") == str(price)


def test_tws_restores_callback_after_request_failure(gateway, monkeypatch):
    import ib_async as ib

    client = ib.IB()
    callback = client.wrapper.execDetails

    def fail(filters):
        raise TimeoutError

    monkeypatch.setattr(client, "reqExecutions", fail)
    with pytest.raises(TimeoutError):
        local._request_fills(client, ib.ExecutionFilter(acctCode=gateway[0]))
    assert client.wrapper.execDetails == callback


def test_tws_equivalent_precise_fills_collapse_without_rounding(gateway, monkeypatch):
    price = "72.0000000000000001"
    _replay_fills(monkeypatch, [{"price": Decimal(price)}, {"price": Decimal(price + "0")}])
    report = service.get_open_orders("ibkr-paper-local", account=gateway[0], include_executions=True)
    fill, = json.loads(json.dumps(report, allow_nan=False))["executions"]
    assert Decimal(fill["price"]) == Decimal(price)


def test_tws_rejects_sdk_with_shared_thread_loop(gateway, monkeypatch):
    import ib_async as ib

    monkeypatch.setattr(ib, "__version_info__", (2, 0, 1))
    with pytest.raises(local.IBKRDependencyError, match="ib_async>=2.1"):
        local.get_positions(local.IBKRLocalConfig(account=gateway[0]))


def test_disconnect_does_not_cancel_another_worker(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    sdk = pytest.importorskip("ib_async")

    def connect(ib, *args, **kwargs):
        # Bypass only the socket handshake. Let each SDK perform its real
        # disconnect, including the global error broadcast since ib_async 2.2.
        ib.client.connState = ib.client.CONNECTED
        ib.client._apiReady = True

    monkeypatch.setattr(local, "tcp_port_open", lambda *a: True)
    monkeypatch.setattr(sdk.IB, "connect", connect)
    pool = local._TwsPool()
    config = local.IBKRLocalConfig()
    ready = Event()

    def read():
        ib = pool.acquire(config)
        try:
            sdk.util.getLoop().call_soon(ready.set)
            return ib.sleep(0.2)
        finally:
            pool.release()

    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(read)
        assert ready.wait(5)
        second = pool.acquire(config)
        assert second.isConnected()
        pool.release()
        assert not second.isConnected()
        assert first.result(timeout=5)
