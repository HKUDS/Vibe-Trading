"""Check public Kite identities independently from account and trading access."""

from io import BytesIO
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import connection_routes
from src.tools.symbol_search_tool import SymbolSearchTool
from src.trading import profiles, service
from src.trading.connectors.zerodha import directory, sdk
from src.trading.evidence import public_listing

HEADER = ("instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,"
          "tick_size,lot_size,instrument_type,segment,exchange\n")
NSE = '738561,2885,RELIANCE,"Synthetic, NSE",0,,0,0.1,1,EQ,NSE,NSE\n'
BSE = '128083204,500325,RELIANCE,"Synthetic BSE",0,,0,0.05,1,EQ,BSE,BSE\n'
INDEX = '256265,1001,NIFTY,"Index",0,,0,0,0,EQ,INDICES,NSE\n'


@pytest.fixture
def masters(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("Unexpected private configuration or account access")

    monkeypatch.setattr(service, "_sdk_config", denied)
    monkeypatch.setattr(sdk, "_require_kite", denied)
    monkeypatch.setattr(sdk, "load_config", denied)
    rows = {"NSE": HEADER + INDEX + NSE, "BSE": HEADER + BSE}

    def get(url, *, stream, timeout, allow_redirects):
        venue = url.split("/")[-1]
        assert url == f"https://api.kite.trade/instruments/{venue}"
        assert stream and timeout > 0 and not allow_redirects
        buf = BytesIO(rows[venue].encode())
        buf.status_code = 200
        buf.iter_content = lambda size: (buf.getvalue(),)
        return buf

    monkeypatch.setattr(directory.requests, "get", get)
    return rows


@pytest.mark.parametrize("profile", ["zerodha-paper-sdk", "zerodha-live-sdk-readonly"])
@pytest.mark.parametrize(("symbol", "venue", "token", "exchange"), [
    ("RELIANCE.NS", "NSE", "738561", "2885"),
    ("RELIANCE.BO", "BSE", "128083204", "500325"),
    ("500325.BO", "BSE", "128083204", "500325"),
])
def test_kite_identities_in_agent_and_api(masters, monkeypatch, profile, symbol, venue, token, exchange):
    data = public_listing(profile, symbol.lower())
    row, = data["instruments"]
    assert (row["exchange"], row["instrument_token"], row["exchange_token"]) == (venue, token, exchange)
    assert row["native_symbol"] == "RELIANCE"
    monkeypatch.setattr(profiles, "load_selected_profile_id", lambda: profile)
    candidates = json.loads(SymbolSearchTool().execute(query=symbol))["data"]["candidates"]
    assert candidates == [{**row, "profile_id": profile, "source": "zerodha"}]
    app = FastAPI()
    connection_routes.register_connection_routes(app)
    app.dependency_overrides[connection_routes.require_auth] = lambda: None
    with TestClient(app) as client:
        response = client.post("/api/connections/public-listing", json={"profile_id": profile, "symbol": symbol})
        assert response.json() == data


@pytest.mark.parametrize("data", [
    HEADER, HEADER + BSE, HEADER + NSE + NSE, HEADER + INDEX, HEADER + NSE.replace("2885", "0"),
    HEADER + NSE.replace("738561", "null"), HEADER + NSE.replace(",EQ,", ",FUT,"),
    HEADER + NSE + NSE.replace("738561", "1").replace("2885", "2"),
    HEADER + NSE.rstrip(), HEADER.replace("exchange_token", "unknown") + NSE, HEADER + NSE + "broken\n",
])
def test_unusable_kite_master(masters, data):
    masters["NSE"] = data
    with pytest.raises(ValueError, match="directory unavailable"):
        public_listing("zerodha-paper-sdk", "RELIANCE.NS")


def test_no_indices_fallback_account_or_overrides(masters, monkeypatch):
    profile = "zerodha-live-sdk-readonly"
    monkeypatch.setattr(profiles, "load_selected_profile_id", lambda: profile)
    for query in ("NIFTY.NS", "500325.NS", "2885.NS", "128083204.BO", "UNKNOWN.BO"):
        assert not json.loads(SymbolSearchTool().execute(query=query))["data"]["candidates"]
    with pytest.raises(ValueError):
        public_listing("zerodha-paper-trade", "RELIANCE.NS")
    assert service.search_instruments("RELIANCE.NS", profile, api_key="unused")["status"] == "error"
    monkeypatch.setattr(directory, "_LIMIT", 1)
    with pytest.raises(ValueError):
        public_listing(profile, "RELIANCE.NS")
