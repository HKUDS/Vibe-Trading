"""Public Shoonya identity checks without login, local credentials or market cache."""

from io import BytesIO
import json
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import connection_routes
from src.tools.symbol_search_tool import SymbolSearchTool
from src.trading import profiles, service
from src.trading.connectors.shoonya import directory, sdk
from src.trading.evidence import public_listing

HEADER = "Exchange,Token,LotSize,Symbol,TradingSymbol,Instrument,TickSize,\n"
NSE = "NSE,2885,1,RELIANCE,RELIANCE-EQ,EQ,0.1,\n"
BSE = "BSE,500325,1,RELIANCE,RELIANCE,A,0.05,\n"


@pytest.fixture
def masters(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("Public masters must never access broker configuration or login")

    monkeypatch.setattr(service, "_sdk_config", denied)
    monkeypatch.setattr(sdk, "_login", denied)
    monkeypatch.setattr(sdk, "load_config", denied)
    rows = {"NSE": HEADER + NSE, "BSE": HEADER + BSE}

    def get(url, *, stream, timeout, allow_redirects):
        venue = url.split("/")[-1][:3]
        assert url == f"https://api.shoonya.com/{venue}_symbols.txt.zip"
        assert stream and timeout > 0 and not allow_redirects
        buf = BytesIO()
        with ZipFile(buf, "w") as z:
            z.writestr(f"{venue}_symbols.txt", rows[venue])
        buf.seek(0)
        buf.status_code = 200
        buf.iter_content = lambda size: (buf.getvalue(),)
        return buf

    monkeypatch.setattr(directory.requests, "get", get)
    return rows


@pytest.mark.parametrize("profile", ["shoonya-paper-sdk", "shoonya-live-sdk-readonly"])
@pytest.mark.parametrize(("symbol", "venue", "token", "native"), [
    ("RELIANCE.NS", "NSE", "2885", "RELIANCE-EQ"),
    ("RELIANCE.BO", "BSE", "500325", "RELIANCE"),
    ("500325.BO", "BSE", "500325", "RELIANCE"),
])
def test_listing_matches_agent_and_api_without_account(masters, monkeypatch, profile, symbol, venue, token, native):
    data = public_listing(profile, symbol.lower())
    row, = data["instruments"]
    assert (row["exchange"], row["instrument_token"], row["native_symbol"]) == (venue, token, native)
    monkeypatch.setattr(profiles, "load_selected_profile_id", lambda: profile)
    candidates = json.loads(SymbolSearchTool().execute(query=symbol))["data"]["candidates"]
    assert candidates == [{**row, "profile_id": profile, "source": "shoonya"}]
    app = FastAPI()
    connection_routes.register_connection_routes(app)
    app.dependency_overrides[connection_routes.require_auth] = lambda: None
    with TestClient(app) as client:
        response = client.post("/api/connections/public-listing", json={"profile_id": profile, "symbol": symbol})
        assert response.json() == data


@pytest.mark.parametrize("data", [
    HEADER, HEADER + BSE, HEADER + NSE + NSE, HEADER + NSE + NSE.replace("2885", "2886"),
    HEADER + NSE.replace("2885", "0"), HEADER + NSE.replace("-EQ", "-BE"),
    HEADER + NSE.rstrip(), HEADER.replace("Token", "Unknown") + NSE, HEADER + NSE + "broken\n",
])
def test_corrupt_or_ambiguous_directory_never_confirms_listing(masters, data):
    masters["NSE"] = data
    with pytest.raises(ValueError, match="directory unavailable"):
        public_listing("shoonya-paper-sdk", "RELIANCE.NS")


def test_no_substitution_or_trade_profile_and_bounded_archive(masters, monkeypatch):
    profile = "shoonya-live-sdk-readonly"
    assert not public_listing(profile, "500325.NS")["instruments"]
    assert not public_listing(profile, "2885.BO")["instruments"]
    with pytest.raises(ValueError):
        public_listing(profile, "RELIANCE")
    with pytest.raises(ValueError):
        public_listing("shoonya-paper-trade", "RELIANCE.NS")
    with pytest.raises(ValueError):
        service.search_instruments("RELIANCE.NS", "shoonya-paper-trade")
    assert service.search_instruments("RELIANCE.NS", profile, host="unused")["status"] == "error"
    for name in ("_ARCHIVE_LIMIT", "_TEXT_LIMIT"):
        with monkeypatch.context() as patch:
            patch.setattr(directory, name, 1)
            with pytest.raises(ValueError, match="directory unavailable"):
                public_listing(profile, "RELIANCE.NS")
