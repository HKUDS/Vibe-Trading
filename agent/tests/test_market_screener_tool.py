"""Tests for market_screener_tool: envelope shape, sorting params, validation.

All HTTP is mocked at the Eastmoney client function the tool imports
(:func:`get_json`), so no test touches a live endpoint.
"""

from __future__ import annotations

import json
from unittest.mock import patch

from src.tools.market_screener_tool import MarketScreenerTool

_CLIST_PAYLOAD = {
    "data": {
        "total": 2,
        "diff": [
            {
                "f12": "600519",
                "f14": "贵州茅台",
                "f2": 1688.0,
                "f3": 9.98,
                "f4": 153.0,
                "f5": 1234567.0,
                "f6": 2.08e9,
                "f8": 1.23,
            },
            {
                "f12": "000001",
                "f14": "平安银行",
                "f2": 11.5,
                "f3": 5.01,
                "f4": 0.55,
                "f5": 9876543.0,
                "f6": 1.1e8,
                "f8": "-",
            },
        ],
    }
}


class TestSuccessEnvelope:
    """A successful screen yields the ok envelope with shaped rows."""

    def test_change_pct_screen_parses_rows(self):
        with patch(
            "src.tools.market_screener_tool.get_json", return_value=_CLIST_PAYLOAD
        ):
            text = MarketScreenerTool().execute(
                market="a", sort_by="change_pct", top_n=20
            )

        payload = json.loads(text)
        assert payload["ok"] is True
        assert payload["market"] == "a"
        assert payload["source"] == "eastmoney"
        # The row list nests under data:{...} like every other tool's envelope,
        # never a bare list directly under "data".
        data = payload["data"]
        assert isinstance(data, dict)
        assert data["market"] == "a"
        assert data["sort_by"] == "change_pct"

        rows = data["rows"]
        assert len(rows) == 2
        assert rows[0] == {
            "code": "600519",
            "name": "贵州茅台",
            "price": 1688.0,
            "change_pct": 9.98,
            "change": 153.0,
            "volume": 1234567.0,
            "amount": 2.08e9,
            "turnover_rate": 1.23,
        }
        # The "-" sentinel turnover rate becomes None, not 0.0.
        assert rows[1]["turnover_rate"] is None

    def test_sort_by_maps_to_eastmoney_fid(self):
        with patch(
            "src.tools.market_screener_tool.get_json", return_value=_CLIST_PAYLOAD
        ) as mock_get:
            MarketScreenerTool().execute(market="us", sort_by="amount", top_n=5)

        params = mock_get.call_args.kwargs["params"]
        assert params["fid"] == "f6"  # amount
        assert params["po"] == "1"  # descending
        assert params["pz"] == "5"
        assert params["fs"] == "m:105,m:106,m:107"  # US universe

    def test_requests_decimal_prices_and_percents(self):
        # The row parser reads f2/f3/f4/f8 as decimals (1688.0, 9.98). push2
        # only sends them that way with fltt=2; otherwise 3.03 arrives as 303.
        with patch(
            "src.tools.market_screener_tool.get_json", return_value=_CLIST_PAYLOAD
        ) as mock_get:
            MarketScreenerTool().execute(market="a", sort_by="change_pct", top_n=5)

        assert mock_get.call_args.kwargs["params"]["fltt"] == "2"

    def test_diff_as_dict_is_normalized(self):
        dict_diff = {"data": {"diff": {"0": _CLIST_PAYLOAD["data"]["diff"][0]}}}
        with patch(
            "src.tools.market_screener_tool.get_json", return_value=dict_diff
        ):
            text = MarketScreenerTool().execute(market="hk")

        rows = json.loads(text)["data"]["rows"]
        assert len(rows) == 1
        assert rows[0]["code"] == "600519"

    def test_top_n_caps_returned_rows(self):
        with patch(
            "src.tools.market_screener_tool.get_json", return_value=_CLIST_PAYLOAD
        ):
            text = MarketScreenerTool().execute(market="a", top_n=1)

        assert len(json.loads(text)["data"]["rows"]) == 1

    def test_rowless_payload_yields_empty_data(self):
        with patch(
            "src.tools.market_screener_tool.get_json", return_value={"data": None}
        ):
            text = MarketScreenerTool().execute(market="a")

        payload = json.loads(text)
        assert payload["ok"] is True
        # Rowless payload still yields the nested data:{...} envelope, not a
        # bare list, with an empty "rows".
        assert payload["data"]["rows"] == []
        assert payload["data"]["sort_by"] == "change_pct"


class TestErrorEnvelope:
    """Validation and request failures return the ok=false envelope."""

    def test_missing_market_rejected(self):
        payload = json.loads(MarketScreenerTool().execute())
        assert payload["ok"] is False
        assert "market" in payload["error"]

    def test_invalid_market_rejected(self):
        payload = json.loads(MarketScreenerTool().execute(market="jp"))
        assert payload["ok"] is False
        assert "market" in payload["error"]

    def test_invalid_sort_by_rejected(self):
        payload = json.loads(
            MarketScreenerTool().execute(market="a", sort_by="price")
        )
        assert payload["ok"] is False
        assert "sort_by" in payload["error"]

    def test_non_positive_top_n_rejected(self):
        payload = json.loads(MarketScreenerTool().execute(market="a", top_n=0))
        assert payload["ok"] is False
        assert "top_n" in payload["error"]

    def test_bool_top_n_rejected(self):
        payload = json.loads(MarketScreenerTool().execute(market="a", top_n=True))
        assert payload["ok"] is False
        assert "top_n" in payload["error"]

    def test_http_failure_surfaces_as_error_envelope(self):
        with patch(
            "src.tools.market_screener_tool.get_json",
            side_effect=RuntimeError("HTTP 429"),
        ):
            text = MarketScreenerTool().execute(market="a")

        payload = json.loads(text)
        assert payload["ok"] is False
        assert "429" in payload["error"]


class TestHongKongUniverse:
    """The HK screen once listed SHFE/DCE/CZCE futures (沪金主连) as HK stocks."""

    def test_hk_selector_names_no_futures_exchange(self):
        with patch("src.tools.market_screener_tool.get_json", return_value={"data": None}) as mock_get:
            MarketScreenerTool().execute(market="hk", sort_by="amount", top_n=10)
        fs = mock_get.call_args.kwargs["params"]["fs"]
        assert fs == "m:128 t:3,m:128 t:4,m:128 t:1,m:128 t:2"
        assert not {"m:113", "m:114", "m:115"} & set(fs.replace(" ", ",").split(","))
        assert "f13" in mock_get.call_args.kwargs["params"]["fields"]

    def test_rows_from_another_market_are_dropped(self):
        payload = {"data": {"diff": [
            {"f12": "aum", "f14": "沪金主连", "f13": 113, "f6": 9.9e10},
            {"f12": "MAM", "f14": "甲醇主连", "f13": 115, "f6": 5.0e10},
            {"f12": "00700", "f14": "腾讯控股", "f13": 116, "f6": 1.2e10},
        ]}}
        with patch("src.tools.market_screener_tool.get_json", return_value=payload):
            rows = json.loads(MarketScreenerTool().execute(market="hk", sort_by="amount", top_n=10))["data"]["rows"]
        assert [r["code"] for r in rows] == ["00700"]

    def test_a_share_rows_keep_their_market_ids(self):
        payload = {"data": {"diff": [
            {"f12": "600519", "f14": "贵州茅台", "f13": 1},
            {"f12": "000001", "f14": "平安银行", "f13": 0},
        ]}}
        with patch("src.tools.market_screener_tool.get_json", return_value=payload):
            rows = json.loads(MarketScreenerTool().execute(market="a"))["data"]["rows"]
        assert [r["code"] for r in rows] == ["600519", "000001"]
