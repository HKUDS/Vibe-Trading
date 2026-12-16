"""Documented Type B transport replay, without assuming cash or ticker semantics."""

from __future__ import annotations

import cli.commands.connectors as _cmd_connectors

import httpx
import pytest

from src.live.classification import ToolClass
from src.trading.connectors.mstock.classification import MSTOCK_TOOL_CLASS
from src.trading import profiles, service
from src.trading.connections import is_portfolio_connection_profile
from src.trading.connectors.mstock import sdk
from src.trading.onboarding import onboarding_for_profile

pytestmark = pytest.mark.unit
PROFILE = "mstock-live-rest-readonly"


def test_readonly_profile_withholds_unmapped_portfolio_valuation():
    profile = profiles.profile_by_id(PROFILE)
    assert profile.readonly and profile.environment == "live"
    assert profile.capabilities == ("positions.read", "instruments.search")
    assert MSTOCK_TOOL_CLASS["search_instruments"] is ToolClass.READ
    assert not is_portfolio_connection_profile(profile)
    onboarding = onboarding_for_profile(profile)
    assert [field.name for field in onboarding.credential_fields] == ["api_key", "access_token"]
    assert onboarding.test_operation == "positions.read"
    assert MSTOCK_TOOL_CLASS["get_positions"] is ToolClass.READ
    assert MSTOCK_TOOL_CLASS["place_order"] is ToolClass.WRITE


@pytest.mark.parametrize("operation", ["place_order", "cancel_order"])
def test_orders_refused_before_network(monkeypatch, operation):
    monkeypatch.setattr(sdk.httpx, "Client", lambda **kwargs: pytest.fail("order made a network call"))
    result = getattr(service, operation)("RELIANCE", PROFILE, side="buy", quantity=1)
    assert result["status"] == "error"
    for config in (None, sdk.MStockConfig("key", "token"), sdk.MStockConfig("key", "token", environment="paper")):
        with pytest.raises(sdk.MStockAPIError):
            getattr(sdk, operation)(config=config)


def _transport(monkeypatch, handler):
    original = httpx.Client
    monkeypatch.setattr(
        sdk.httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)
    )


def test_actual_requests_keep_broker_books_and_fund_limits_separate(monkeypatch):
    requests = []
    holdings = [
        {
            "tradingsymbol": "BANK OF MAHARASHTRA",
            "exchange": None,
            "isin": "INE457A01014",
            "quantity": 10,
            "averageprice": 30,
            "ltp": 84.7,
        }
    ]
    net = [
        {
            "symboltoken": "50374",
            "exchange": "NSE",
            "tradingsymbol": "",
            "symbolname": "NIFTY-07Nov2024-24000-CE",
            "instrumenttype": "OPTIDX",
            "netqty": "-500",
        }
    ]
    funds = [{"AVAILABLE_BALANCE": "1234.56", "COLLATERALS": "500", "SEG": "A"}]

    def handle(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.url.host == "api.mstock.trade"
        assert request.headers["X-Mirae-Version"] == "1"
        assert request.headers["X-PrivateKey"] == "key"
        assert request.headers["Authorization"] == "Bearer token"
        data = {"holdings": holdings, "positions": net, "fundsummary": funds}[request.url.path.rsplit("/", 1)[1]]
        return httpx.Response(200, json={"status": "true", "errorcode": None, "data": data})

    _transport(monkeypatch, handle)
    result = service.get_positions(PROFILE, api_key="key", access_token="token")
    assert result["holdings"] == holdings and result["net_positions"] == net
    assert "positions" not in result
    account = service.get_account(PROFILE, api_key="key", access_token="token")
    assert account["fund_limits"] == funds
    assert "account_summary" not in account and "cash" not in account
    assert not account["portfolio_eligible"]
    assert len(requests) == 3


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"status": "false", "data": []},
        {"status": "true", "data": None},
        {"status": "true", "data": "None"},
        {"status": "true", "data": [None]},
        {"status": "true", "errorcode": "MA500", "data": []},
    ],
)
def test_bad_replies_are_not_empty_accounts(monkeypatch, body):
    _transport(monkeypatch, lambda request: httpx.Response(200, json=body))
    with pytest.raises(sdk.MStockAPIError):
        sdk.get_positions(sdk.MStockConfig("key", "token"))


@pytest.mark.parametrize("status", [301, 401, 403, 429, 500])
def test_transport_errors_never_echo_secret_response(monkeypatch, status):
    _transport(
        monkeypatch,
        lambda request: httpx.Response(status, headers={"Location": "https://unexpected.test"}, text="key token"),
    )
    result = sdk.check_status(sdk.MStockConfig("key", "token"))
    assert result["status"] == "error"
    assert "key token" not in result["error"]


def test_missing_credentials_make_no_network_call(monkeypatch):
    monkeypatch.setattr(sdk.httpx, "Client", lambda **kwargs: pytest.fail("missing credentials reached network"))
    assert sdk.check_status()["status"] == "error"
    assert "key" not in repr(sdk.MStockConfig("key", "token"))
    with pytest.raises(ValueError, match="only live"):
        sdk.MStockConfig.from_mapping({"environment": "paper"})


def test_cli_reads_use_named_vault_connection_and_render_raw_books(monkeypatch, capsys, tmp_path):
    from src.trading import connections

    class Vault:
        def load(self, connection_id, fields):
            assert connection_id == "mstock-main"
            assert set(fields) == {"api_key", "access_token"}
            return {"api_key": "vault-key", "access_token": "vault-token"}

    registry = connections.ConnectionStore(tmp_path / "connections.json", credential_store=Vault())
    registry.create("mstock-main", PROFILE, "mstock")
    monkeypatch.setattr(connections, "ConnectionStore", lambda: registry)

    def handle(request):
        assert request.headers["Authorization"] == "Bearer vault-token"
        data = [{"AVAILABLE_BALANCE": "123.45"}] if request.url.path.endswith("fundsummary") else []
        return httpx.Response(200, json={"status": "true", "data": data})

    _transport(monkeypatch, handle)
    assert _cmd_connectors.cmd_connector_positions(PROFILE, connection_id="mstock-main") == 0
    output = capsys.readouterr().out
    assert "net_positions" in output and "broker_books_unaggregated" in output
    assert _cmd_connectors.cmd_connector_account(PROFILE, connection_id="mstock-main") == 0
    output = capsys.readouterr().out
    assert "fund_limits" in output and "123.45" in output
    assert "vault-token" not in output and "vault-key" not in output


def test_real_connection_store_accepts_reads_but_portfolio_rejects_them(tmp_path):
    from src.trading.connections import ConnectionStore, readonly_profile_catalog
    from src.portfolio.config import PortfolioSettings, parse_settings, source_catalog

    store = ConnectionStore(tmp_path / "connections.json")
    connection = store.create("mstock-main", PROFILE, "mStock account")
    assert connection.profile_id == PROFILE
    row = next(row for row in readonly_profile_catalog() if row.get("id") == PROFILE)
    assert row["portfolio_eligible"] is False
    assert source_catalog(PortfolioSettings(), connection_store=store) == []
    with pytest.raises(ValueError, match="not eligible"):
        parse_settings({"sources": [{"connection_id": "mstock-main"}]}, connection_store=store)


def _listing(**updates):
    return {"exch_seg": "NSE", "token": "2885", "symbol": "RELIANCE", "name": "RELIANCE-EQ",
            "instrumenttype": "EQ", "strike": "", "expiry": "", **updates}


@pytest.fixture
def directory_gateway(monkeypatch, tmp_path):
    from src import data_gateway

    gateway = data_gateway.MarketDataGateway(data_gateway.Config(cache_dir=tmp_path / "public"))
    monkeypatch.setattr(data_gateway, "_instance", gateway)
    yield gateway
    gateway.close()


def test_public_master_is_profile_scoped_and_never_reads_private_settings(tmp_path, monkeypatch, directory_gateway):
    import json
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api import connection_routes
    from src.tools.symbol_search_tool import SymbolSearchTool
    from src.trading.evidence import public_listing

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(service, "_sdk_config", lambda *a, **kw: pytest.fail("credential lookup"))
    monkeypatch.setattr(profiles, "load_selected_profile_id", lambda: PROFILE)
    requests = []

    def handle(request):
        requests.append(request)
        assert request.method == "GET"
        assert str(request.url) == "https://api.miraeassetmaps.in/openapi/typeb/instruments/OpenAPIScripMaster"
        assert not {"authorization", "x-privatekey", "cookie"} & set(request.headers)
        return httpx.Response(200, json=[
            _listing(), _listing(exch_seg="BSE", token="500325", instrumenttype="Equity", name="RELIANCE-A"),
            _listing(token="7", symbol="OTHER"), _listing(token="7", symbol="OPTION", instrumenttype="OPTCUR"),
        ])

    _transport(monkeypatch, handle)
    lookup = public_listing(PROFILE, "reliance.ns")
    assert lookup["environment"] == "live" and lookup["instruments"][0]["instrument_token"] == "2885"
    app = FastAPI()
    connection_routes.register_connection_routes(app)
    app.dependency_overrides[connection_routes.require_auth] = lambda: None
    body = {"profile_id": PROFILE, "symbol": "500325.BO"}
    with TestClient(app) as client:
        url = "/api/connections/public-listing"
        row, = client.post(url, json=body).json()["instruments"]
        assert (row["exchange"], row["native_symbol"], row["series"]) == ("BSE", "RELIANCE", "A")
        assert client.post(url, json={**body, "access_token": "invalid"}).status_code == 422
    result = json.loads(SymbolSearchTool().execute(query="RELIANCE.NS"))["data"]
    assert result["candidates"] == [{**lookup["instruments"][0], "profile_id": PROFILE, "source": "mstock"}]
    assert json.loads(SymbolSearchTool().execute(query="MISSING.NS"))["data"]["candidates"] == []
    assert service.search_instruments("RELIANCE.NS", PROFILE, api_key="invalid")["status"] == "error"
    assert len(requests) == 1


@pytest.mark.parametrize("conflict", [
    _listing(token="999"), _listing(symbol="FX", instrumenttype="OPTCUR"), _listing(name="OTHER-EQ"),
    _listing(expiry="2026-12-31"), _listing(instrumenttype="BE"), _listing(token="0"),
])
def test_public_master_rejects_conflicts_on_either_side(monkeypatch, conflict, directory_gateway):
    from src.trading.evidence import public_listing

    samples = [[conflict, _listing()], [_listing(), conflict]]
    if conflict["symbol"] == "RELIANCE" and conflict["token"] == "2885":
        samples.append([conflict])
    for rows in samples:
        with monkeypatch.context() as patch:
            _transport(patch, lambda request: httpx.Response(200, json=rows))
            with pytest.raises(ValueError, match="directory unavailable"):
                public_listing(PROFILE, "RELIANCE.NS")


@pytest.mark.parametrize("status,content", [(302, b"[]"), (200, b"[]"), (200, b'[{"exch_seg":"NSE"}'),
                                             (200, b"[" + b" " * 1024 + b"]")])
def test_unavailable_or_oversized_directory_never_claims_no_match(monkeypatch, status, content, directory_gateway):
    from src.trading.connectors.mstock import directory
    from src.trading.evidence import public_listing

    monkeypatch.setattr(directory, "_MAX_BYTES", 1024)
    _transport(monkeypatch, lambda request: httpx.Response(status, content=content))
    with pytest.raises(ValueError, match="directory unavailable"):
        public_listing(PROFILE, "RELIANCE.NS")


def test_timeout_retry_reuses_only_completed_master(monkeypatch, directory_gateway):
    from dataclasses import replace
    from threading import Event
    from src.trading.evidence import public_listing

    started, release, stored = Event(), Event(), Event()
    calls = []
    cache = directory_gateway.cache
    put = cache.put

    def store(key, payload):
        put(key, payload)
        stored.set()

    def slow(request):
        calls.append(request)
        started.set()
        assert release.wait(5)
        return httpx.Response(200, json=[
            _listing(), _listing(exch_seg="BSE", token="500325", instrumenttype="Equity", name="RELIANCE-A"),
            _listing(token="9", symbol="OTHER"), _listing(token="9", symbol="FX", instrumenttype="OPTCUR"),
        ])

    monkeypatch.setattr(cache, "put", store)
    directory_gateway.config = replace(directory_gateway.config, source_timeout=0.15)
    _transport(monkeypatch, slow)
    try:
        with pytest.raises(ValueError, match="directory unavailable"):
            public_listing(PROFILE, "RELIANCE.NS")
        assert started.is_set() and not stored.is_set()
        with pytest.raises(ValueError, match="directory unavailable"):
            public_listing(PROFILE, "500325.BO")
        assert len(calls) == 1
    finally:
        release.set()
    assert stored.wait(2)
    assert public_listing(PROFILE, "500325.BO")["instruments"][0]["instrument_token"] == "500325"
    assert public_listing(PROFILE, "RELIANCE.NS")["instruments"][0]["instrument_token"] == "2885"
    with pytest.raises(ValueError, match="directory unavailable"):
        public_listing(PROFILE, "OTHER.NS")
    assert len(calls) == 1


@pytest.mark.parametrize("damage", ["expired", "future", "truncated"])
def test_no_stale_or_incomplete_master(monkeypatch, directory_gateway, damage):
    from src.trading.evidence import public_listing

    requests = []

    def replay(request):
        requests.append(request)
        if len(requests) > 1:
            return httpx.Response(503)
        return httpx.Response(200, json=[
            _listing(), _listing(exch_seg="BSE", token="500325", instrumenttype="Equity", name="RELIANCE-A"),
        ])

    _transport(monkeypatch, replay)
    assert public_listing(PROFILE, "RELIANCE.NS")["instruments"]
    cache = directory_gateway.cache
    entry = cache.get(next(iter(cache.memory)))
    if damage == "truncated":
        entry["payload"]["index"]["NSE"].clear()
    else:
        entry["stored_at"] += 600 if damage == "future" else -600
    monkeypatch.setattr(cache, "get", lambda key: entry)
    with pytest.raises(ValueError, match="directory unavailable"):
        public_listing(PROFILE, "RELIANCE.NS")
    assert len(requests) == 2


@pytest.mark.parametrize("book", ["holdings", "positions", "fundsummary"])
@pytest.mark.parametrize("extra", [
    {"partial": True}, {"complete": False}, {"truncated": True},
    {"hasMore": True}, {"next_cursor": "private-token"}, {"nextPageToken": "private-token"},
    {"success": False}, {"error": "private-token"}, {"error_code": "private-token"},
    {"data": [{}]}, {"data": [{"status": "error", "error": "private-token"}]},
])
def test_incomplete_book_is_never_verified(monkeypatch, book, extra):
    def handle(request):
        body = {"status": True, "data": []}
        if request.url.path.endswith("/" + book):
            body.update(extra)
        return httpx.Response(200, json=body)

    _transport(monkeypatch, handle)
    creds = dict(api_key="key", access_token="token")
    if book == "fundsummary":
        with pytest.raises(sdk.MStockAPIError) as error:
            service.get_account(PROFILE, **creds)
        assert "private-token" not in str(error.value)
    else:
        report = service.check_connection(PROFILE, **creds)
        assert report["status"] == "error" and not report.get("read_verified")
        assert "private-token" not in str(report)


@pytest.mark.parametrize("partial", [True, False])
def test_named_mstock_check_requires_both_books(monkeypatch, tmp_path, capsys, partial):
    import json
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api import connection_routes
    from src.tools.trading_connector_tool import TradingCheckTool
    from src.trading import connections

    class Vault:
        def load(self, connection_id, fields):
            return {"api_key": "vault-key", "access_token": "vault-token"}

    store = connections.ConnectionStore(tmp_path / "connections.json", credential_store=Vault())
    store.create("mstock-main", PROFILE, "mstock")
    monkeypatch.setattr(connections, "ConnectionStore", lambda: store)
    monkeypatch.setattr(connection_routes, "ConnectionStore", lambda: store)
    app = FastAPI()
    connection_routes.register_connection_routes(app)
    seen = []

    def handle(request):
        seen.append(request.url.path.rsplit("/", 1)[1])
        body = {"status": "true", "data": []}
        if partial and seen[-1] == "positions":
            body["nextCursor"] = "private-cursor"
        return httpx.Response(200, json=body)

    _transport(monkeypatch, handle)
    response = TestClient(app).post("/api/connections/mstock-main/check")
    tool = TradingCheckTool().execute(connection=PROFILE, connection_id="mstock-main")
    code = _cmd_connectors.cmd_connector_check(PROFILE, connection_id="mstock-main")
    output = capsys.readouterr().out
    assert seen == ["holdings", "positions"] * 3
    assert all(value not in output + tool + response.text for value in ("private-cursor", "vault-token", "vault-key"))
    for summary in (response.json()["report"], json.loads(tool)):
        assert summary["connection_state"] == ("error" if partial else "positions_checked")
        assert summary["order_access_verified"] is False
    assert (code != 0) == partial
    assert ("Positions read succeeded" in output) != partial
