"""KIS exact listing lookup across public paths without private credentials."""

from io import BytesIO
import json
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.api import connection_routes
from src.tools.symbol_search_tool import SymbolSearchTool
from src.trading import profiles, service
from src.trading.connectors.kis import directory, sdk
from src.trading.evidence import public_listing


def _row(code, isin, name, width=288, kind=b"ST"):
    return ((code.ljust(9) + isin).encode() + name.encode("cp949").ljust(40) + kind).ljust(width) + b"\n"


@pytest.fixture
def masters(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("Public lookup must not use the private KIS API or config")

    monkeypatch.setattr(service, "_sdk_config", deny)
    monkeypatch.setattr(sdk, "load_config", deny)
    monkeypatch.setattr(sdk, "_request", deny)
    rows = {
        "kospi": _row("005930", "KR7005930003", "삼성전자") + _row("000087", "KR7000082008", "우선주"),
        "kosdaq": _row("247540", "KR7247540008", "에코프로비엠", 282),
    }

    def get(self, url, *, stream, timeout, allow_redirects):
        venue = url.rsplit("/", 1)[-1].split("_")[0]
        name = f"{venue}_code.mst"
        assert url == f"https://new.real.download.dws.co.kr/common/master/{name}.zip"
        assert not self.trust_env and not allow_redirects and stream and timeout > 0
        response = BytesIO()
        with ZipFile(response, "w") as archive:
            archive.writestr(name, rows[venue])
        response.status_code = 200
        response.iter_content = lambda size: (response.getvalue(),)
        return response

    monkeypatch.setattr(directory.requests.Session, "get", get)
    return rows


@pytest.mark.parametrize("profile", ["kis-live-sdk-readonly", "kis-paper-sdk"])
@pytest.mark.parametrize(("symbol", "venue", "isin"), [
    ("005930.KS", "KOSPI", "KR7005930003"),
    ("000087.KS", "KOSPI", "KR7000082008"),
    ("247540.KQ", "KOSDAQ", "KR7247540008"),
])
def test_exact_krx_lookup_across_surfaces(masters, monkeypatch, profile, symbol, venue, isin):
    data = public_listing(profile, symbol.lower())
    row, = data["instruments"]
    assert (row["exchange"], row["isin"], row["native_symbol"]) == (venue, isin, symbol[:6])
    monkeypatch.setattr(profiles, "load_selected_profile_id", lambda: profile)
    result = json.loads(SymbolSearchTool().execute(query=symbol))["data"]
    assert result["candidates"] == [{**row, "profile_id": profile, "source": "kis"}]
    assert result["sources"] == {profile: "ok"}
    app = FastAPI()
    connection_routes.register_connection_routes(app)
    app.dependency_overrides[connection_routes.require_auth] = lambda: None
    with TestClient(app) as client:
        params = {"profile_id": profile, "symbol": symbol}
        assert client.post("/api/connections/public-listing", json=params).json() == data
        assert client.post("/api/connections/public-listing", json={**params, "app_key": "unused"}).status_code == 422


def test_no_market_fallback_or_private_dispatch(masters, monkeypatch):
    profile = "kis-live-sdk-readonly"
    monkeypatch.setattr(profiles, "load_selected_profile_id", lambda: profile)
    masters["kosdaq"] += _row("005930", "KR7005930003", "제외", 282, b"EF")
    result = json.loads(SymbolSearchTool().execute(query="005930.KQ"))["data"]
    assert not result["candidates"] and result["sources"] == {profile: "ok"}
    for query in ("5930.KS", "005930", "005930.KS.KQ", "005930.HK", "٠٠٥٩٣٠.KS"):
        with pytest.raises(ValueError):
            public_listing(profile, query)
    with pytest.raises(ValueError):
        public_listing("kis-paper-trade", "005930.KS")
    with pytest.raises(ValueError):
        service.search_instruments("005930.KS", "kis-paper-trade")
    assert service.search_instruments("005930.KS", profile, app_key="ignored")["status"] == "error"


def test_kis_rejects_corrupt_or_oversized_masters(masters, monkeypatch):
    data = masters["kospi"]
    for bad in (data + data, data[:-1], data[1:], data.replace(b"KR7005930003", b"KR7005930004"),
                data.replace(b"KR7000082008", b"KR7005930003"), data.replace(b"ST", b"EF")):
        masters["kospi"] = bad
        with pytest.raises(ValueError, match="directory unavailable"):
            public_listing("kis-paper-sdk", "005930.KS")
    masters["kospi"] = data
    for name in ("_ARCHIVE_LIMIT", "_TEXT_LIMIT"):
        with monkeypatch.context() as patch:
            patch.setattr(directory, name, 1)
            with pytest.raises(ValueError, match="directory unavailable"):
                public_listing("kis-paper-sdk", "005930.KS")
