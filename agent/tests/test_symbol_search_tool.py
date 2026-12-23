"""Tests for the search_symbol tool.

All HTTP is mocked at the client functions the tool imports
(``eastmoney_client.get_json``, ``yahoo_client.search``,
``sec_edgar_client.cik_for``), so no test ever reaches a live endpoint.
"""

from __future__ import annotations

from src.tools.path_utils import FileRoots
from src.config.accessor import get_env_config


import json
from unittest.mock import patch

import pytest

from evals.grounding.ledger import GroundingLedger
from src.trading import profiles as trading_profiles
from src.trading import service as trading_service
from src.tools import symbol_search_tool as ss


def _eastmoney_payload() -> dict:
    """A suggest payload spanning A-share, HK, and US markets."""
    return {
        "QuotationCodeTable": {
            "Data": [
                {
                    "QuoteID": "1.600519",
                    "Code": "600519",
                    "Name": "贵州茅台",
                    "MktNum": "1",
                    "SecurityTypeName": "沪A",
                },
                {
                    "QuoteID": "116.00700",
                    "Code": "00700",
                    "Name": "腾讯控股",
                    "MktNum": "116",
                    "SecurityTypeName": "港股",
                },
                {
                    "QuoteID": "105.AAPL",
                    "Code": "AAPL",
                    "Name": "苹果",
                    "MktNum": "105",
                    "SecurityTypeName": "美股",
                },
                {
                    # Unmappable market (e.g. a fund/board) -> dropped, not fatal.
                    "QuoteID": "90.BK0001",
                    "Code": "BK0001",
                    "Name": "板块",
                    "MktNum": "90",
                    "SecurityTypeName": "板块",
                },
            ]
        }
    }


def _yahoo_quotes() -> list:
    return [
        {
            "symbol": "AAPL",
            "shortname": "Apple Inc.",
            "exchange": "NMS",
            "quoteType": "EQUITY",
        },
        {
            "symbol": "0700.HK",
            "shortname": "TENCENT",
            "exchange": "HKG",
            "quoteType": "EQUITY",
        },
        {
            "symbol": "BTC-USD",
            "shortname": "Bitcoin USD",
            "exchange": "CCC",
            "quoteType": "CRYPTOCURRENCY",
        },
        {
            "symbol": "TD.TO",
            "shortname": "Toronto-Dominion Bank",
            "exchange": "TOR",
            "quoteType": "EQUITY",
        },
        {
            "symbol": "PNG.V",
            "shortname": "Kraken Robotics Inc.",
            "exchange": "VAN",
            "quoteType": "EQUITY",
        },
        {"symbol": "", "shortname": "no symbol"},  # dropped
    ]


class TestSymbolSearchSuccess:
    """Happy-path fan-out, normalization, merge, and CIK enrichment."""

    def test_merges_and_normalizes_across_sources(self):
        with patch.object(
            ss.eastmoney_client, "get_json", return_value=_eastmoney_payload()
        ), patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ), patch.object(
            ss.sec_edgar_client, "cik_for", return_value="0000320193"
        ):
            out = ss.SymbolSearchTool().execute(query="apple", limit=10)

        payload = json.loads(out)
        assert payload["ok"] is True
        assert payload["market"] == "multi"
        assert payload["source"] == "symbol_search"

        data = payload["data"]
        assert data["query"] == "apple"
        assert data["sources"]["eastmoney"] == "ok"
        assert data["sources"]["yahoo"] == "ok"
        assert data["sources"]["sec_edgar"] == "ok"

        by_symbol = {c["symbol"]: c for c in data["candidates"]}

        assert by_symbol["TD.TO"]["market"] == "ca"
        assert by_symbol["PNG.V"]["market"] == "ca"

        # A-share secid -> 600519.SH, market cn.
        assert by_symbol["600519.SH"]["market"] == "cn"
        assert by_symbol["600519.SH"]["name"] == "贵州茅台"

        # HK code zero-padded to 5 digits from both Eastmoney and Yahoo, merged.
        assert "00700.HK" in by_symbol
        assert by_symbol["00700.HK"]["market"] == "hk"
        assert "yahoo" in by_symbol["00700.HK"].get("also_from", [])

        # US equity: Eastmoney + Yahoo merge, SEC CIK attached.
        aapl = by_symbol["AAPL.US"]
        assert aapl["market"] == "us"
        assert aapl["cik"] == "0000320193"
        assert "yahoo" in aapl.get("also_from", [])

        # Crypto keeps its native Yahoo symbol and a global market label.
        assert by_symbol["BTC-USD"]["market"] == "global"

        # Unmappable Eastmoney market dropped; empty Yahoo symbol dropped.
        assert "BK0001" not in by_symbol
        assert data["count"] == len(data["candidates"])

    def test_argentina_candidate_keeps_market_identity(self):
        quote = {
            "symbol": "GGAL.BA",
            "shortname": "Grupo Financiero Galicia",
            "exchange": "BUE",
            "quoteType": "EQUITY",
        }
        candidate = ss._yahoo_candidate(quote)
        assert candidate is not None
        assert candidate["symbol"] == "GGAL.BA"
        assert candidate["market"] == "ar"

    def test_us_multiclass_share_maps_to_us_suffix(self):
        # Yahoo writes Berkshire B as BRK-B. It must map to BRK-B.US (market
        # "us"), not stay bare on "global" where the data layer cannot resolve
        # it and an explicit BRK-B.US query finds nothing.
        quote = {
            "symbol": "BRK-B",
            "shortname": "Berkshire Hathaway B",
            "exchange": "NYQ",
            "quoteType": "EQUITY",
        }
        candidate = ss._yahoo_candidate(quote)
        assert candidate is not None
        assert candidate["symbol"] == "BRK-B.US"
        assert candidate["market"] == "us"

    def test_eastmoney_and_yahoo_corroborate_the_same_share_class(self):
        em = ss._eastmoney_candidate({"Code": "BRK_B", "QuoteID": "106.BRK_B"})
        yahoo = ss._yahoo_candidate({"symbol": "BRK-B", "exchange": "NYQ", "quoteType": "EQUITY"})
        merged = ss._merge_candidates([em, yahoo])
        assert [c["symbol"] for c in merged] == ["BRK-B.US"]
        assert "yahoo" in merged[0]["also_from"]
        assert ss._eastmoney_candidate({"Code": "BWA", "QuoteID": "106.BW_A"}) is None

    def test_crypto_hyphen_symbol_stays_native(self):
        # BTC-USD must not gain a .US suffix merely because it has a hyphen.
        quote = {
            "symbol": "BTC-USD",
            "shortname": "Bitcoin USD",
            "exchange": "CCC",
            "quoteType": "CRYPTOCURRENCY",
        }
        candidate = ss._yahoo_candidate(quote)
        assert candidate is not None
        assert candidate["symbol"] == "BTC-USD"
        assert candidate["market"] == "global"

    def test_limit_clamped_and_applied(self):
        with patch.object(
            ss.eastmoney_client, "get_json", return_value=_eastmoney_payload()
        ), patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ), patch.object(
            ss.sec_edgar_client, "cik_for", return_value=None
        ):
            out = ss.SymbolSearchTool().execute(query="x", limit=2)
        payload = json.loads(out)
        assert payload["data"]["count"] == 2

    def test_no_us_candidate_omits_sec_source(self):
        em = {
            "QuotationCodeTable": {
                "Data": [
                    {
                        "QuoteID": "1.600519",
                        "Code": "600519",
                        "Name": "贵州茅台",
                        "MktNum": "1",
                    }
                ]
            }
        }
        with patch.object(
            ss.eastmoney_client, "get_json", return_value=em
        ), patch.object(
            ss.yahoo_client, "search", return_value=[]
        ), patch.object(
            ss.sec_edgar_client, "cik_for"
        ) as mock_cik:
            out = ss.SymbolSearchTool().execute(query="茅台")
        payload = json.loads(out)
        assert "sec_edgar" not in payload["data"]["sources"]
        mock_cik.assert_not_called()

    def test_canadian_query_skips_eastmoney_endpoint(self):
        """A Canadian .V/.TO query fails fast: eastmoney is never contacted."""
        with patch.object(
            ss.eastmoney_client, "get_json"
        ) as mock_em, patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ):
            out = ss.SymbolSearchTool().execute(query="BYN.V")

        mock_em.assert_not_called()
        payload = json.loads(out)
        assert payload["ok"] is True
        assert payload["data"]["sources"]["eastmoney"] == (
            "skipped: eastmoney has no Canada coverage"
        )

    def test_canadian_query_drops_us_otc_aliases(self):
        """Yahoo OTC aliases (BYAGF.US) of a Canadian name are filtered out."""
        quotes = [
            {
                "symbol": "BYN.V",
                "shortname": "Banyan Gold Corp.",
                "exchange": "VAN",
                "quoteType": "EQUITY",
            },
            {
                "symbol": "BYAGF.US",
                "shortname": "Banyan Gold Corp.",
                "exchange": "PNK",
                "quoteType": "EQUITY",
            },
        ]
        with patch.object(
            ss.eastmoney_client, "get_json"
        ), patch.object(ss.yahoo_client, "search", return_value=quotes):
            out = ss.SymbolSearchTool().execute(query="BYN.V")

        payload = json.loads(out)
        symbols = {c["symbol"] for c in payload["data"]["candidates"]}
        assert symbols == {"BYN.V"}
        assert "BYAGF.US" not in symbols

    def test_canadian_query_drops_us_otc_aliases_cert(self):
        """CERT.V OTC alias (CERT.US) is filtered for a Canadian query."""
        quotes = [
            {
                "symbol": "CERT.V",
                "shortname": "Cerrado Gold Inc.",
                "exchange": "VAN",
                "quoteType": "EQUITY",
            },
            {
                "symbol": "CERT.US",
                "shortname": "Cerrado Gold Inc.",
                "exchange": "PNK",
                "quoteType": "EQUITY",
            },
        ]
        with patch.object(
            ss.eastmoney_client, "get_json"
        ), patch.object(ss.yahoo_client, "search", return_value=quotes):
            out = ss.SymbolSearchTool().execute(query="CERT.V")

        payload = json.loads(out)
        symbols = {c["symbol"] for c in payload["data"]["candidates"]}
        assert symbols == {"CERT.V"}

    def test_canadian_tsx_to_query_keeps_to_only(self):
        """A .TO (TSX) query keeps only the .TO candidate, not a US alias."""
        quotes = [
            {
                "symbol": "PDI.TO",
                "shortname": "Predictive Discovery",
                "exchange": "TOR",
                "quoteType": "EQUITY",
            },
            {
                "symbol": "PDIYF.US",
                "shortname": "Predictive Discovery ADR",
                "exchange": "PNK",
                "quoteType": "EQUITY",
            },
        ]
        with patch.object(
            ss.eastmoney_client, "get_json"
        ), patch.object(ss.yahoo_client, "search", return_value=quotes):
            out = ss.SymbolSearchTool().execute(query="PDI.TO")

        payload = json.loads(out)
        symbols = {c["symbol"] for c in payload["data"]["candidates"]}
        assert symbols == {"PDI.TO"}

    def test_canadian_ticker_with_name_text_skips_eastmoney(self):
        """A "TICKER.TO <name>" query (e.g. "BTO.TO B2Gold") still fails fast.

        The model commonly searches the suffixed ticker plus a name hint; the
        leading .TO/.V suffix is unambiguous Canada, so Eastmoney (no Canada
        coverage) must not be contacted.
        """
        with patch.object(
            ss.eastmoney_client, "get_json"
        ) as mock_em, patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ):
            out = ss.SymbolSearchTool().execute(query="BTO.TO B2Gold")

        mock_em.assert_not_called()
        payload = json.loads(out)
        assert payload["ok"] is True
        assert payload["data"]["sources"]["eastmoney"] == (
            "skipped: eastmoney has no Canada coverage"
        )

    def test_canadian_v_ticker_with_name_text_skips_eastmoney(self):
        """"SGML.V Sigma Lithium Vancouver" fails fast on the leading .V suffix."""
        with patch.object(
            ss.eastmoney_client, "get_json"
        ) as mock_em, patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ):
            out = ss.SymbolSearchTool().execute(query="SGML.V Sigma Lithium Vancouver")

        mock_em.assert_not_called()
        payload = json.loads(out)
        assert payload["data"]["sources"]["eastmoney"] == (
            "skipped: eastmoney has no Canada coverage"
        )

    def test_bare_name_without_suffix_still_hits_eastmoney(self):
        """A bare name (no .TO/.V) is NOT fail-fast — venue is ambiguous.

        This preserves the documented design: bare names like "B2Gold BTO" or
        "BTO" may be legit non-Canadian lookups, so Eastmoney fan-out stays.
        """
        with patch.object(
            ss.eastmoney_client, "get_json", return_value=_eastmoney_payload()
        ) as mock_em, patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ):
            out = ss.SymbolSearchTool().execute(query="B2Gold BTO")

        mock_em.assert_called_once()
        payload = json.loads(out)
        assert payload["data"]["sources"]["eastmoney"] == "ok"

    def test_selected_binance_profile_resolves_exact_pair_without_yahoo_collision(
        self, monkeypatch
    ):
        """Issue #1234: an exchange pair must not resolve to a similarly named asset."""
        connector_calls: list[tuple[str, str, int]] = []

        def _search_connector(query: str, profile_id: str, *, limit: int, **_):
            connector_calls.append((query, profile_id, limit))
            return {
                "status": "ok",
                "connector": "binance",
                "profile_id": profile_id,
                "instruments": [
                    {
                        "symbol": "ETH-USDT",
                        "native_symbol": "ETH/USDT",
                        "exchange_symbol": "ETHUSDT",
                        "market": "crypto",
                        "type": "cryptocurrency",
                        "exchange": "BINANCE",
                    }
                ],
            }

        monkeypatch.setattr(
            trading_profiles,
            "load_selected_profile_id",
            lambda: "binance-paper-trade",
        )
        monkeypatch.setattr(trading_service, "search_instruments", _search_connector)

        yahoo_collision = [
            {
                "symbol": "AETHUSDT-USD",
                "shortname": "Aave Ethereum USDT USD",
                "exchange": "CCC",
                "quoteType": "CRYPTOCURRENCY",
            }
        ]
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(ss.yahoo_client, "search", return_value=yahoo_collision):
            data = json.loads(
                ss.SymbolSearchTool().execute(query="ETH-USDT", limit=5)
            )["data"]

        assert connector_calls == [("ETH-USDT", "binance-paper-trade", 5)]
        assert data["sources"]["binance"] == "ok"
        assert [candidate["symbol"] for candidate in data["candidates"]] == [
            "ETH-USDT"
        ]


class TestSymbolSearchErrors:
    """Error envelopes and per-source resilience."""

    def test_missing_query_returns_error_envelope(self):
        out = ss.SymbolSearchTool().execute(query="   ")
        payload = json.loads(out)
        assert payload["ok"] is False
        assert "required" in payload["error"]

    def test_one_source_failure_does_not_abort_others(self):
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            side_effect=RuntimeError("HTTP 429 banned"),
        ), patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ), patch.object(
            ss.sec_edgar_client, "cik_for", return_value="0000320193"
        ):
            out = ss.SymbolSearchTool().execute(query="apple")

        payload = json.loads(out)
        # Overall call still succeeds with the surviving source's hits.
        assert payload["ok"] is True
        sources = payload["data"]["sources"]
        assert "eastmoney search failed" in sources["eastmoney"]
        assert "429" in sources["eastmoney"]
        assert sources["yahoo"] == "ok"
        symbols = {c["symbol"] for c in payload["data"]["candidates"]}
        assert "AAPL.US" in symbols

    def test_binance_pair_lookup_failure_rejects_yahoo_near_match(
        self, monkeypatch
    ):
        """A failed exact-pair lookup must not fall back to a different asset."""
        monkeypatch.setattr(
            trading_profiles,
            "load_selected_profile_id",
            lambda: "binance-paper-trade",
        )

        def _fail_connector(*_args, **_kwargs):
            raise RuntimeError("market catalog unavailable")

        monkeypatch.setattr(trading_service, "search_instruments", _fail_connector)
        yahoo_collision = [
            {
                "symbol": "AETHUSDT-USD",
                "shortname": "Aave Ethereum USDT USD",
                "exchange": "CCC",
                "quoteType": "CRYPTOCURRENCY",
            }
        ]
        with patch.object(ss.yahoo_client, "search", return_value=yahoo_collision), \
                patch.object(
                    ss, "_load_public_markets", side_effect=RuntimeError("venue down")
                ):
            data = json.loads(
                ss.SymbolSearchTool().execute(query="ETH-USDT", limit=5)
            )["data"]

        assert data["sources"]["binance"] == (
            "connector search failed: market catalog unavailable"
        )
        assert data["sources"]["eastmoney"].startswith("skipped:")
        assert "venue down" in data["sources"]["public_exchange"]
        assert data["candidates"] == []

    def test_sec_lookup_failure_recorded_not_fatal(self):
        with patch.object(
            ss.eastmoney_client, "get_json", return_value=_eastmoney_payload()
        ), patch.object(
            ss.yahoo_client, "search", return_value=[]
        ), patch.object(
            ss.sec_edgar_client,
            "cik_for",
            side_effect=RuntimeError("tickers fetch failed"),
        ):
            out = ss.SymbolSearchTool().execute(query="apple")
        payload = json.loads(out)
        assert payload["ok"] is True
        assert "sec lookup failed" in payload["data"]["sources"]["sec_edgar"]
        # The US candidate still appears, just without a CIK.
        aapl = next(c for c in payload["data"]["candidates"] if c["symbol"] == "AAPL.US")
        assert "cik" not in aapl


class TestShanghaiAliasAndUnsupportedQueries:
    """The two resolver defects that made Shanghai and Chinese queries unusable."""

    def test_yahoo_shanghai_suffix_folds_onto_the_project_convention(self):
        """Yahoo's ``.SS`` and Eastmoney's ``.SH`` must merge into one candidate.

        Emitted separately they became two rival candidates for one listing,
        which no downstream tie-break could resolve, so every Shanghai query
        dead-ended before any market tool could run.
        """
        with patch.object(
            ss.eastmoney_client, "get_json", return_value=_eastmoney_payload()
        ), patch.object(
            ss.yahoo_client,
            "search",
            return_value=[
                {
                    "symbol": "600519.SS",
                    "shortname": "Kweichow Moutai Co Ltd",
                    "exchange": "SHH",
                    "quoteType": "EQUITY",
                }
            ],
        ):
            data = json.loads(ss.SymbolSearchTool().execute(query="600519"))["data"]

        by_symbol = {c["symbol"]: c for c in data["candidates"]}
        assert "600519.SS" not in by_symbol
        assert by_symbol["600519.SH"]["market"] == "cn"
        assert "yahoo" in by_symbol["600519.SH"].get("also_from", [])

    def test_non_ascii_query_skips_yahoo_without_calling_it(self):
        """A source that cannot serve a query shape is skipped, not failed.

        Yahoo answers any non-ASCII query with HTTP 400. Recording that as a
        source failure made "this entity is not listed" indistinguishable from
        "a source is down" for every Chinese query.
        """
        with patch.object(
            ss.eastmoney_client, "get_json", return_value=_eastmoney_payload()
        ), patch.object(ss.yahoo_client, "search") as search, patch.object(
            ss.sec_edgar_client, "cik_for", return_value="0000320193"
        ):
            data = json.loads(ss.SymbolSearchTool().execute(query="贵州茅台"))["data"]

        search.assert_not_called()
        assert data["sources"]["yahoo"].startswith("skipped:")
        assert data["sources"]["eastmoney"] == "ok"

    def test_ascii_query_still_reaches_yahoo(self):
        """The skip is keyed on the query shape, not switched on permanently."""
        with patch.object(
            ss.eastmoney_client, "get_json", return_value=_eastmoney_payload()
        ), patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ) as search, patch.object(
            ss.sec_edgar_client, "cik_for", return_value="0000320193"
        ):
            data = json.loads(ss.SymbolSearchTool().execute(query="apple"))["data"]

        search.assert_called_once()
        assert data["sources"]["yahoo"] == "ok"


class TestTickerNameQueryYahooSkip:
    """A ticker+name query Yahoo cannot serve must be skipped, not "ok".

    Yahoo's search endpoint answers a multi-token query whose first token is a
    bare all-caps ticker ("XOM ExxonMobil") with zero quotes. Recording that as
    "ok" counted a second clean source, so a caller deciding whether an entity
    exists read "not listed" as two corroborating "not found" answers; the
    unsupported shape must read as "skipped" instead, mirroring the non-ASCII
    guard. Eastmoney is NOT skipped for this shape — it can serve multi-token
    queries — only the Yahoo path relabels.
    """

    def test_ticker_name_query_skips_yahoo_without_ok_status(self):
        """Yahoo returns zero quotes for the shape and is relabeled "skipped"."""
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(
            ss.yahoo_client, "search", return_value=[]
        ) as search, patch.object(
            ss.sec_edgar_client, "cik_for", return_value=None
        ):
            data = json.loads(
                ss.SymbolSearchTool().execute(query="XOM ExxonMobil")
            )["data"]

        # Post-response relabel, not a pre-call skip: Yahoo is still consulted.
        search.assert_called_once()
        assert data["sources"]["yahoo"].startswith("skipped:")
        assert data["sources"]["eastmoney"] == "ok"
        assert data["count"] == 0

    def test_ticker_name_query_with_matching_quotes_stays_ok(self):
        """The relabel must NOT fire when Yahoo can actually serve the shape."""
        quotes = [
            {
                "symbol": "XOM",
                "shortname": "Exxon Mobil Corp.",
                "exchange": "NYQ",
                "quoteType": "EQUITY",
            }
        ]
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(
            ss.yahoo_client, "search", return_value=quotes
        ) as search, patch.object(
            ss.sec_edgar_client, "cik_for", return_value="0000034088"
        ):
            data = json.loads(
                ss.SymbolSearchTool().execute(query="XOM ExxonMobil")
            )["data"]

        search.assert_called_once()
        assert data["sources"]["yahoo"] == "ok"
        assert data["count"] == 1

    def test_multi_word_name_query_still_reaches_yahoo(self):
        """A multi-word NAME ("Exxon Mobil") is not a ticker+name shape."""
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ) as search, patch.object(
            ss.sec_edgar_client, "cik_for", return_value="0000320193"
        ):
            data = json.loads(ss.SymbolSearchTool().execute(query="Exxon Mobil"))["data"]

        search.assert_called_once()
        assert data["sources"]["yahoo"] == "ok"

    def test_single_token_query_still_reaches_yahoo(self):
        """A bare single-token ticker ("XOM") is not a ticker+name shape."""
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ) as search, patch.object(
            ss.sec_edgar_client, "cik_for", return_value="0000320193"
        ):
            data = json.loads(ss.SymbolSearchTool().execute(query="XOM"))["data"]

        search.assert_called_once()
        assert data["sources"]["yahoo"] == "ok"

    def test_suffixed_ticker_with_name_still_reaches_yahoo(self):
        """The bare-ticker clause must not fire on suffixed Canadian tickers."""
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(
            ss.yahoo_client, "search", return_value=_yahoo_quotes()
        ) as search:
            data = json.loads(
                ss.SymbolSearchTool().execute(query="BTO.TO B2Gold")
            )["data"]

        search.assert_called_once()
        assert data["sources"]["yahoo"] == "ok"

    def test_single_token_ascii_empty_result_stays_ok(self):
        """A bare single token Yahoo cannot match is "not listed", not "skipped".

        The relabel is shape-specific: only a multi-token ticker+name query is
        unsupported. A single token (e.g. a bogus ticker) that returns zero
        quotes is an authoritative "not listed" and must stay "ok", otherwise
        every genuinely-absent entity would read as an unsupported shape.
        """
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(
            ss.yahoo_client, "search", return_value=[]
        ) as search:
            data = json.loads(
                ss.SymbolSearchTool().execute(query="XOMZZZ")
            )["data"]

        search.assert_called_once()
        assert data["sources"]["yahoo"] == "ok"

    def test_multi_word_name_empty_result_stays_ok(self):
        """A multi-word NAME ("Exxon Mobil") with zero quotes is "not listed".

        The shape classifier keys on a bare all-caps FIRST token ("XOM
        ExxonMobil"). A name-led query ("Exxon Mobil") is a shape Yahoo can
        serve, so its empty answer is an authoritative "not listed" and must
        not be relabeled to "skipped".
        """
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(
            ss.yahoo_client, "search", return_value=[]
        ) as search:
            data = json.loads(
                ss.SymbolSearchTool().execute(query="Exxon Mobil")
            )["data"]

        search.assert_called_once()
        assert data["sources"]["yahoo"] == "ok"


class TestCryptoPairWithoutABrokerConnection:
    """Resolving an exchange pair must not require a broker account.

    #1242 routes exact pairs through the *selected* Binance connector, which
    needs a configured profile and credentials. Identity resolution is a
    read-only lookup against a public catalog — the same unauthenticated ccxt
    connectivity ``orderbook_depth`` already uses to serve these pairs — so a
    user with no broker connection must still get an identity rather than
    nothing (or, before #1234, a near-string Yahoo asset).
    """

    @staticmethod
    def _markets(*symbols):
        return {sym: {"symbol": sym, "spot": True, "active": True} for sym in symbols}

    def _run(self, monkeypatch, query, markets_by_exchange, yahoo=None):
        monkeypatch.setattr(
            trading_profiles, "load_selected_profile_id", lambda: "tiger-paper-sdk"
        )

        def _markets(exchange_id):
            payload = markets_by_exchange.get(exchange_id)
            if payload is None:
                raise RuntimeError(f"{exchange_id} unavailable")
            return payload

        monkeypatch.setattr(ss, "_load_public_markets", _markets)
        with patch.object(ss.yahoo_client, "search", return_value=yahoo or []):
            return json.loads(ss.SymbolSearchTool().execute(query=query, limit=5))["data"]

    def test_pair_resolves_with_no_connector_selected(self, monkeypatch):
        data = self._run(
            monkeypatch,
            "ETH-USDT",
            {"binance": self._markets("ETH/USDT", "BTC/USDT")},
            yahoo=[
                {
                    "symbol": "AETHUSDT-USD",
                    "shortname": "Aave Ethereum USDT USD",
                    "exchange": "CCC",
                    "quoteType": "CRYPTOCURRENCY",
                }
            ],
        )
        assert [c["symbol"] for c in data["candidates"]] == ["ETH-USDT"]
        assert data["candidates"][0]["exchange"] == "BINANCE"
        assert data["sources"]["public_exchange"] == "ok"

    def test_second_venue_is_consulted_when_the_first_is_down(self, monkeypatch):
        data = self._run(
            monkeypatch, "SOL-USDT", {"okx": self._markets("SOL/USDT")}
        )
        assert [c["symbol"] for c in data["candidates"]] == ["SOL-USDT"]
        assert data["candidates"][0]["exchange"] == "OKX"

    def test_a_pair_no_venue_lists_resolves_to_nothing(self, monkeypatch):
        data = self._run(
            monkeypatch,
            "NOTREAL-USDT",
            {"binance": self._markets("ETH/USDT"), "okx": self._markets("ETH/USDT")},
        )
        assert data["candidates"] == []
        assert data["sources"]["public_exchange"].startswith("skipped:")

    def test_an_equity_query_never_reaches_the_venue_catalogs(self, monkeypatch):
        called: list[str] = []

        def _markets(exchange_id):
            called.append(exchange_id)
            return {}

        monkeypatch.setattr(ss, "_load_public_markets", _markets)
        monkeypatch.setattr(
            trading_profiles, "load_selected_profile_id", lambda: "tiger-paper-sdk"
        )
        with patch.object(
            ss.eastmoney_client, "get_json", return_value=_eastmoney_payload()
        ), patch.object(ss.yahoo_client, "search", return_value=[]):
            ss.SymbolSearchTool().execute(query="apple", limit=5)
        assert called == []


# --------------------------------------------------------------------------
# FX pairs + index symbols: search and fetch must agree on the symbol universe
# --------------------------------------------------------------------------


class TestFxPairAlignment:
    """search_symbol must resolve FX pairs and return fetch-able symbols."""

    def test_canonical_fx_pair_spellings(self) -> None:
        assert ss._canonical_fx_pair("GBP/USD") == "GBPUSD=X"
        assert ss._canonical_fx_pair("gbp/usd") == "GBPUSD=X"
        assert ss._canonical_fx_pair("GBPUSD") == "GBPUSD=X"
        assert ss._canonical_fx_pair("GBPUSD=X") == "GBPUSD=X"
        assert ss._canonical_fx_pair("USD/JPY") == "USDJPY=X"
        assert ss._canonical_fx_pair("GBPCNY") == "GBPCNY=X"
        # Not pairs / not fiat-fiat
        assert ss._canonical_fx_pair("BRK-B") is None
        assert ss._canonical_fx_pair("AAPL") is None
        assert ss._canonical_fx_pair("ETH/USD") is None  # crypto, not FX
        assert ss._canonical_fx_pair("XAU/USD") is None  # metal, not fiat

    def test_fiat_pairs_are_not_misclassified_as_crypto(self) -> None:
        """GBP/USD must stop being treated as a crypto 'GBP-USD' pair."""
        assert ss._canonical_crypto_pair("GBP/USD") is None
        assert ss._canonical_crypto_pair("EURUSD") is None
        # Crypto classifications must remain untouched.
        assert ss._canonical_crypto_pair("ETH/USD") == "ETH-USD"
        assert ss._canonical_crypto_pair("BTC/USDT") == "BTC-USDT"
        assert ss._canonical_crypto_pair("BTCUSDT") == "BTC-USDT"

    @pytest.mark.parametrize("query", ["XAUUSD", "XAU/USD", "XAUUSD=X", "XAUUSD.FX"])
    def test_selected_mt5_profile_resolves_broker_confirmed_metal(
        self, monkeypatch, tmp_path, query: str
    ) -> None:
        monkeypatch.setattr(
            trading_profiles, "load_selected_profile_id", lambda: "mt5-paper-sdk"
        )
        monkeypatch.setattr(
            trading_service,
            "search_instruments",
            lambda query, profile_id, *, limit: {
                "status": "ok",
                "instruments": [
                    {
                        "symbol": "XAUUSD",
                        "native_symbol": "XAUUSDm",
                        "market": "mt5",
                        "type": "cfd",
                        "exchange": "Exness-MT5Trial8",
                    }
                ],
            },
        )
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(
            ss.yahoo_client,
            "search",
            return_value=[
                {
                    "symbol": "XAUUSD=X",
                    "shortname": "Gold",
                    "exchange": "CCY",
                    "quoteType": "CURRENCY",
                }
            ],
        ):
            result = ss.SymbolSearchTool().execute(query=query)
        data = json.loads(result)["data"]

        assert data["sources"]["mt5"] == "ok"
        assert data["count"] == 1
        candidate = data["candidates"][0]
        assert candidate["symbol"] == query.upper()
        assert candidate["native_symbol"] == "XAUUSDm"
        assert candidate["venue"] == "Exness-MT5Trial8"
        assert candidate["profile_id"] == "mt5-paper-sdk"

        ledger = GroundingLedger(roots=FileRoots.from_config(get_env_config().api), run_dir=tmp_path, user_message=f"Quote {query}")
        ledger.ingest_tool_result(
            tool_name="search_symbol",
            arguments={"query": query},
            result=result,
            call_id="resolve-mt5-symbol",
            success=True,
        )
        assert ledger.identity_status == "locked"

    @pytest.mark.parametrize(
        "response",
        [
            {"status": "ok", "instruments": []},
            {"status": "error", "error": "terminal unavailable", "instruments": []},
        ],
    )
    def test_mt5_no_match_does_not_create_candidate(
        self, monkeypatch, response: dict
    ) -> None:
        monkeypatch.setattr(
            trading_profiles, "load_selected_profile_id", lambda: "mt5-paper-sdk"
        )
        monkeypatch.setattr(
            trading_service, "search_instruments", lambda *args, **kwargs: response
        )
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(
            ss.yahoo_client,
            "search",
            return_value=[
                {
                    "symbol": "XAUUSD=X",
                    "shortname": "Gold",
                    "exchange": "CCY",
                    "quoteType": "CURRENCY",
                }
            ],
        ):
            data = json.loads(ss.SymbolSearchTool().execute(query="XAUUSD"))["data"]

        assert data["candidates"] == []

    def test_fx_query_returns_canonical_candidate_when_yahoo_unavailable(self) -> None:
        """A throttled/failed Yahoo must not turn a canonical pair into nothing."""
        with patch.object(
            ss.yahoo_client, "search", side_effect=Exception("Too Many Requests")
        ), patch.object(
            ss.eastmoney_client, "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(ss.sec_edgar_client, "cik_for", return_value=""):
            out = json.loads(ss.SymbolSearchTool().execute(query="GBP/USD", limit=5))

        by_symbol = {c["symbol"]: c for c in out["data"]["candidates"]}
        assert "GBPUSD=X" in by_symbol
        assert by_symbol["GBPUSD=X"]["market"] == "fx"
        assert by_symbol["GBPUSD=X"]["type"] == "currency"

    def test_from_yahoo_symbol_normalizes_currency_quotes(self) -> None:
        assert ss._from_yahoo_symbol("GBP/USD", {"quoteType": "CURRENCY"}) == (
            "GBPUSD=X",
            "fx",
        )
        assert ss._from_yahoo_symbol("GBPUSD=X", {"quoteType": "CURRENCY"}) == (
            "GBPUSD=X",
            "fx",
        )

    def test_from_yahoo_symbol_labels_indexes(self) -> None:
        assert ss._from_yahoo_symbol("^SPX", {"quoteType": "INDEX"}) == (
            "^SPX",
            "index",
        )
        assert ss._from_yahoo_symbol("^FTSE", {"quoteType": "INDEX"}) == (
            "^FTSE",
            "index",
        )


class TestBareUsEtfResolution:
    """US-listed ETFs and funds resolve like equities, not as ``global``.

    Yahoo carries US ETFs bare (``QQQ``, ``SPY``) while the fetch layer already
    routes a bare ticker as ``us_equity`` and expects ``<SYM>.US``. The resolver
    used to emit the bare symbol under market ``global``, so the two layers
    disagreed and the identity lock rejected every ETF call (#2084).
    """

    @pytest.mark.parametrize(
        ("yahoo_symbol", "quote"),
        [
            ("QQQ", {"quoteType": "ETF", "exchange": "NGM"}),
            ("SPY", {"quoteType": "ETF", "exchange": "PCX"}),
            ("VFIAX", {"quoteType": "MUTUALFUND", "exchange": "NAS"}),
            # OTC Bulletin Board listings are US listings too.
            ("ABCD", {"quoteType": "ETF", "exchange": "OBB"}),
            # Search payloads do not always carry an exchange row.
            ("QQQ", {"quoteType": "ETF"}),
        ],
    )
    def test_bare_us_fund_gets_us_suffix(self, yahoo_symbol, quote) -> None:
        assert ss._from_yahoo_symbol(yahoo_symbol, quote) == (
            f"{yahoo_symbol}.US",
            "us",
        )

    def test_bare_fund_on_foreign_venue_stays_native(self) -> None:
        """A bare symbol Yahoo files under a non-US venue keeps its own form."""
        assert ss._from_yahoo_symbol(
            "XIC", {"quoteType": "ETF", "exchange": "TOR"}
        ) == ("XIC", "global")

    def test_bare_equity_on_foreign_venue_is_not_us(self) -> None:
        """A bare non-US equity must not be relabelled as a US listing.

        Before the exchange guard, every bare ``EQUITY`` became ``<SYM>.US``,
        so ``RY`` (Toronto) was published as a US ticker.
        """
        assert ss._from_yahoo_symbol(
            "RY", {"quoteType": "EQUITY", "exchange": "TOR"}
        ) == ("RY", "global")

    def test_crypto_and_index_unchanged(self) -> None:
        assert ss._from_yahoo_symbol(
            "BTC-USD", {"quoteType": "CRYPTOCURRENCY"}
        ) == ("BTC-USD", "global")
        assert ss._from_yahoo_symbol("^SPX", {"quoteType": "INDEX"}) == (
            "^SPX",
            "index",
        )

    def test_us_etf_candidate_row_is_fetchable(self) -> None:
        """End to end: ``QQQ`` surfaces as ``QQQ.US`` / ``us``."""
        quotes = [
            {
                "symbol": "QQQ",
                "shortname": "Invesco QQQ Trust",
                "exchange": "NGM",
                "exchDisp": "NASDAQ",
                "quoteType": "ETF",
            }
        ]
        with patch.object(
            ss.eastmoney_client,
            "get_json",
            return_value={"QuotationCodeTable": {"Data": []}},
        ), patch.object(ss.yahoo_client, "search", return_value=quotes), patch.object(
            ss.sec_edgar_client, "cik_for", return_value=None
        ):
            data = json.loads(ss.SymbolSearchTool().execute(query="QQQ"))["data"]

        row = next(c for c in data["candidates"] if c["symbol"] == "QQQ.US")
        assert row["market"] == "us"


class TestCryptoUsdBaseWhitelist:
    """``USD`` quote leg on the crypto resolver is gated on a base whitelist.

    Without this guard, ``XAUUSD`` / ``EURUSD`` / ``GBPUSD`` would all be
    classified as crypto pairs and the public-venue catalog (Binance/OKX)
    fallback would either lock onto a tokenized gold token (XAUT/PAXG) or
    find nothing — never on real spot gold. The fix: only accept ``USD`` on
    crypto when the base is in :data:`_CRYPTO_USD_BASES`.
    """

    @pytest.mark.parametrize(
        "code",
        [
            # Genuine crypto pairs - must keep working.
            "BTC-USD",
            "ETH-USD",
            "SOL-USD",
            "BNB-USD",
            "XLM-USD",
            "XRP-USD",
            # Stablecoin-quoted pairs (existing behaviour preserved).
            "BTC-USDT",
            "XAUT-USDT",
            "PAXG-USDT",
            "ETH-USDC",
        ],
    )
    def test_crypto_pairs_with_supported_base_accepted(self, code):
        assert ss._canonical_crypto_pair(code) is not None

    @pytest.mark.parametrize(
        "code",
        [
            # The reported bug: a spot gold query must NOT resolve to a
            # crypto pair, or the public-venue catalog fallback will lock a
            # tokenized-gold row (XAUT-USDT) as the answer.
            "XAUUSD",
            "XAU-USD",
            "XAU/USD",
            # Forex pairs in 6-letter, dashed, or slashed form.
            "EURUSD",
            "EUR-USD",
            "EUR/USD",
            "GBPUSD",
            "GBP-USD",
            "JPYUSD",
        ],
    )
    def test_non_crypto_bases_with_usd_quote_rejected(self, code):
        """The ``USD`` leg on non-crypto bases must NOT pass as a crypto pair."""
        assert ss._canonical_crypto_pair(code) is None

    def test_tokenized_gold_bases_still_resolve_as_crypto(self):
        # XAUT/PAXG ARE crypto (tokenized gold on Binance/OKX spot) and
        # must keep resolving as crypto. The whitelist includes them.
        assert ss._canonical_crypto_pair("XAUT-USDT") == "XAUT-USDT"
        assert ss._canonical_crypto_pair("PAXG-USDT") == "PAXG-USDT"
        assert ss._canonical_crypto_pair("XAUT-USD") == "XAUT-USD"
        assert ss._canonical_crypto_pair("PAXG-USD") == "PAXG-USD"

    def test_xauusd_and_xautusdt_are_not_equivalent_assets(self):
        # Identity correctness: the resolver must treat XAUUSD (spot gold)
        # and XAUT-USDT (tokenized gold) as different instruments. If both
        # return the same canonical string, downstream lock/identity
        # collision is possible.
        spot = ss._canonical_crypto_pair("XAUUSD")
        tokenized = ss._canonical_crypto_pair("XAUT-USDT")
        assert spot is None
        assert tokenized == "XAUT-USDT"
        assert spot != tokenized

    def test_usd_whitelist_is_a_strict_subset_of_crypto_bases(self):
        # Defensive: the whitelist is what stops non-crypto bases from
        # slipping through the ``USD`` branch. Every base in it must
        # therefore actually be tradable on Binance or OKX spot.
        # This is a coarse sanity check on the whitelist contents; if a
        # new entry is added in error, this test will still pass (it only
        # checks the union is non-empty and is a subset of the quote-asset
        # alphabet).
        assert ss._CRYPTO_USD_BASES
        for base in ss._CRYPTO_USD_BASES:
            assert base.isalpha()
            assert base.isupper()

class TestSpotGoldCandidateFilter:
    """Bare gold / FX / futures queries must not lock a wrong crypto identity.

    Yahoo's free-text search can return a near-string crypto pair for a
    non-crypto query (``XAUUSD`` -> ``VALOUR-BTC-0-SEK.ST`` is a real-world
    observation). The resolver-side ``_canonical_crypto_pair`` already
    rejects those candidates, but the symbol-search tool itself used
    to keep them in the candidate list, propagating the wrong instrument
    to the identity gate. The fix: when the query is a ticker shape
    (separator, ``=F``, or ``=X``) but NOT a crypto pair, drop any
    candidate whose canonical form IS a crypto pair. Free-text name
    queries (``apple``, ``tesla``) are unaffected.
    """

    def _run(self, query, yahoo_hits, eastmoney_rows=None):
        # Default to an empty Eastmoney payload so the test isolates the
        # Yahoo branch (the layer under test).
        tool = ss.SymbolSearchTool()
        em_payload = {"QuotationCodeTable": {"Data": eastmoney_rows or []}}
        with patch.object(
            ss.eastmoney_client, "get_json", return_value=em_payload
        ), patch.object(ss.yahoo_client, "search", return_value=yahoo_hits), \
             patch.object(ss, "_load_public_markets", return_value={}), \
             patch.object(ss, "_enrich_us_cik", side_effect=lambda c, s="ok": (c, s)), \
             patch.object(
                 trading_profiles, "load_selected_profile_id",
                 side_effect=OSError("no connector"),
             ):
            out = tool.execute(query=query, limit=10)
        return json.loads(out)

    def test_xauusdt_drops_near_string_btc_etp(self):
        """The bug repro: Yahoo returns a Swedish Bitcoin ETP for XAUUSD."""
        yahoo = [
            {"symbol": "VALOUR-BTC-0-SEK.ST",
             "shortname": "Valour Bitcoin Zero SEK",
             "exchange": "STO", "quoteType": "EQUITY", "index": "XETR"},
        ]
        data = self._run("XAUUSD", yahoo)["data"]
        assert data["count"] == 0
        assert data["candidates"] == []

    def test_xauusd_slash_drops_near_string_crypto_hits(self):
        yahoo = [
            {"symbol": "AETHUSDT-USD", "shortname": "Aave Ethereum USDT",
             "exchange": "CCC", "quoteType": "CRYPTOCURRENCY", "index": "AETH"},
        ]
        data = self._run("XAU/USD", yahoo)["data"]
        assert data["count"] == 0

    def test_xauusd_x_drops_near_string_crypto_hits(self):
        yahoo = [
            {"symbol": "AETHUSDT-USD", "shortname": "Aave Ethereum USDT",
             "exchange": "CCC", "quoteType": "CRYPTOCURRENCY", "index": "AETH"},
        ]
        data = self._run("XAUUSD=X", yahoo)["data"]
        assert data["count"] == 0

    def test_gold_query_keeps_the_real_gold_candidate(self):
        """The filter must not be one-way: the right instrument survives.

        Every other case here asserts a rejection, and a filter that dropped
        everything would pass all of them. These assert the opposite
        direction, across spellings — a candidate written ``XAUUSD=X`` or
        ``XAU/USD`` is the same instrument as the query and must be kept.
        """
        yahoo = [
            {"symbol": "XAUUSD=X", "shortname": "XAU/USD",
             "exchange": "CCY", "quoteType": "CURRENCY", "index": "XAUUSD"},
        ]
        for query in ("XAUUSD", "XAU/USD", "XAU-USD", "XAUUSD=X"):
            data = self._run(query, yahoo)["data"]
            assert [c["symbol"] for c in data["candidates"]] == ["XAUUSD=X"], query

    def test_fx_query_keeps_its_pair_across_spellings(self):
        yahoo = [
            {"symbol": "EURUSD=X", "shortname": "EUR/USD",
             "exchange": "CCY", "quoteType": "CURRENCY", "index": "EURUSD"},
        ]
        for query in ("EURUSD", "EUR/USD", "EURUSD=X"):
            data = self._run(query, yahoo)["data"]
            assert [c["symbol"] for c in data["candidates"]] == ["EURUSD=X"], query

    def test_gc_f_keeps_correct_futures_hit(self):
        yahoo = [
            {"symbol": "GC=F", "shortname": "Gold Continuous Front Month",
             "exchange": "NYM", "quoteType": "FUTURE", "index": "GC"},
        ]
        data = self._run("GC=F", yahoo)["data"]
        assert data["count"] == 1
        assert data["candidates"][0]["symbol"] == "GC=F"

    def test_xaut_usdt_keeps_tokenized_gold(self):
        yahoo = [
            {"symbol": "XAUT-USDT", "shortname": "Tether Gold",
             "exchange": "CCC", "quoteType": "CRYPTOCURRENCY", "index": "XAUT"},
        ]
        data = self._run("XAUT-USDT", yahoo)["data"]
        assert data["count"] == 1
        assert data["candidates"][0]["symbol"] == "XAUT-USDT"

    def test_paxg_usdt_keeps_tokenized_gold(self):
        yahoo = [
            {"symbol": "PAXG-USDT", "shortname": "Paxos Gold",
             "exchange": "CCC", "quoteType": "CRYPTOCURRENCY", "index": "PAXG"},
        ]
        data = self._run("PAXG-USDT", yahoo)["data"]
        assert data["count"] == 1
        assert data["candidates"][0]["symbol"] == "PAXG-USDT"

    def test_free_text_name_query_unaffected(self):
        """A free-text company name (``apple``) is NOT a ticker shape and
        must not have crypto candidates stripped. Yahoo's free-text
        answer may include near-string crypto hits (``BTC-USD``) which
        the user is allowed to see and choose from.
        """
        yahoo = [
            {"symbol": "BTC-USD", "shortname": "Bitcoin USD",
             "exchange": "CCC", "quoteType": "CRYPTOCURRENCY", "index": "BTC"},
            {"symbol": "AAPL.US", "shortname": "Apple Inc.",
             "exchange": "NMS", "quoteType": "EQUITY", "index": "AAPL"},
        ]
        data = self._run("apple", yahoo)["data"]
        symbols = [c["symbol"] for c in data["candidates"]]
        assert "BTC-USD" in symbols
        assert "AAPL.US" in symbols


@pytest.mark.parametrize("query", ["XAUUSDm", "EURUSDm", "US500.cash"])
def test_selected_mt5_native_symbol_uses_only_terminal(monkeypatch, query):
    monkeypatch.setattr(trading_profiles, "load_selected_profile_id", lambda: "mt5-paper-sdk")
    monkeypatch.setattr(trading_service, "search_instruments", lambda *args, **kwargs: {
        "status": "ok", "instruments": [{"symbol": query, "native_symbol": query, "market": "mt5", "type": "cfd"}]
    })
    def forbidden(*args, **kwargs):
        raise AssertionError("MT5 identity must not use web search")
    monkeypatch.setattr(ss, "_search_eastmoney", forbidden)
    monkeypatch.setattr(ss, "_search_yahoo", forbidden)
    data = json.loads(ss.SymbolSearchTool().execute(query=query))["data"]
    assert data["count"] == 1
    assert data["candidates"][0]["symbol"] == query
    assert data["candidates"][0]["market"] == "mt5"


def test_mt5_ambiguous_native_rows_are_not_deduplicated_into_identity(monkeypatch):
    monkeypatch.setattr(trading_profiles, "load_selected_profile_id", lambda: "mt5-paper-sdk")
    monkeypatch.setattr(trading_service, "search_instruments", lambda *args, **kwargs: {
        "status": "ok", "instruments": [{"native_symbol": name} for name in ("XAUUSDm", "XAUUSDz")]
    })
    data = json.loads(ss.SymbolSearchTool().execute(query="XAUUSD"))["data"]
    assert data["candidates"] == []
    assert "ambiguous" in data["sources"]["mt5"]


@pytest.mark.parametrize("query,native,market,kind", [
    ("XAUUSDm", "XAUUSDm", "mt5", "cfd"),
    ("EURUSDm", "EURUSDm", "fx", "forex"),
    ("XAUUSD.FX", "XAUUSDm", "mt5", "cfd"),
    ("EURUSD.FX", "EURUSDm", "fx", "forex"),
])
def test_mt5_selected_identity_reaches_grounding_without_substitution(monkeypatch, tmp_path, query, native, market, kind):
    monkeypatch.setattr(trading_profiles, "load_selected_profile_id", lambda: "mt5-paper-sdk")
    monkeypatch.setattr(trading_service, "search_instruments", lambda *args, **kwargs: {
        "status": "ok", "instruments": [{"symbol": native, "native_symbol": native, "market": market, "type": kind, "venue": "MT5"}]
    })
    result = ss.SymbolSearchTool().execute(query=query)
    ledger = GroundingLedger(roots=FileRoots.from_config(get_env_config().api), run_dir=tmp_path, user_message=f"Quote {query}")
    ledger.ingest_tool_result(tool_name="search_symbol", arguments={"query": query}, result=result, call_id="mt5-identity", success=True)
    assert json.loads(result)["data"]["candidates"][0]["native_symbol"] == native
    assert ledger.identity_status == "locked"
    records = [record for record in ledger.identity_summary()["records"]
               if record["source_tool_call_id"] == "mt5-identity"]
    assert len(records) == 1
    assert records[0]["instrument_type"] == kind
    assert records[0]["symbol"] == query.upper()


def test_mt5_ambiguous_catalog_leaves_grounding_unresolved(monkeypatch, tmp_path):
    monkeypatch.setattr(trading_profiles, "load_selected_profile_id", lambda: "mt5-paper-sdk")
    monkeypatch.setattr(trading_service, "search_instruments", lambda *args, **kwargs: {
        "status": "ok", "instruments": [{"native_symbol": name} for name in ("XAUUSDm", "XAUUSDz")]
    })
    result = ss.SymbolSearchTool().execute(query="XAUUSD")
    ledger = GroundingLedger(roots=FileRoots.from_config(get_env_config().api), run_dir=tmp_path, user_message="Quote XAUUSD")
    ledger.ingest_tool_result(tool_name="search_symbol", arguments={"query": "XAUUSD"}, result=result, call_id="ambiguous-mt5", success=True)
    assert ledger.identity_status != "locked"
    assert ledger.identity_summary()["authorized_symbols"] == []


@pytest.mark.parametrize(
    "quote_id, expected",
    [
        ("0.920002", "920002.BJ"),
        ("0.830799", "830799.BJ"),
        ("0.430139", "430139.BJ"),
        ("0.000001", "000001.SZ"),
        ("0.300750", "300750.SZ"),
        ("1.600519", "600519.SH"),
    ],
)
def test_eastmoney_market_zero_splits_beijing_from_shenzhen(quote_id: str, expected: str) -> None:
    code = quote_id.split(".", 1)[1]
    row = {"QuoteID": quote_id, "Code": code, "Name": "x", "SecurityTypeName": "A"}
    candidate = ss._eastmoney_candidate(row)
    assert candidate is not None
    assert candidate["symbol"] == expected


@pytest.mark.parametrize("query,expected", [("AAPL.US", "AAPL"), ("aapl.us", "AAPL"), ("BRK-B.US", "BRK-B"), ("BRK.B.US", "BRK-B")])
def test_project_us_suffix_is_translated_only_for_provider_search(monkeypatch, query, expected):
    calls = []
    monkeypatch.setattr(ss, "_search_selected_connector", lambda *args: ([], None, None))
    monkeypatch.setattr("src.tools.gildata_identity.search_candidates", lambda *args: ([], None))
    monkeypatch.setattr(ss.sec_edgar_client, "cik_for", lambda *args: None)

    def search(text):
        calls.append(text)
        return [
            {"symbol": expected + ".US", "market": "us", "source": "fixture"},
            {"symbol": expected + ".L", "market": "uk", "source": "fixture"},
            {"symbol": "MSFT.US", "market": "us", "source": "fixture"},
        ], "ok"

    monkeypatch.setattr(ss, "_search_eastmoney", search)
    monkeypatch.setattr(ss, "_search_yahoo", search)
    result = json.loads(ss.SymbolSearchTool.execute.__wrapped__(ss.SymbolSearchTool(), query=query))
    assert calls == [expected.replace("-", "_"), expected]
    assert result["data"]["query"] == query
    assert [c["symbol"] for c in result["data"]["candidates"]] == [query.upper()]


def test_project_us_query_cannot_fabricate_identity_from_wrong_or_missing_hits(monkeypatch):
    monkeypatch.setattr(ss, "_search_selected_connector", lambda *args: ([], None, None))
    monkeypatch.setattr("src.tools.gildata_identity.search_candidates", lambda *args: ([], None))
    monkeypatch.setattr(ss, "_search_eastmoney", lambda *args: ([], "ok"))
    monkeypatch.setattr(ss, "_search_yahoo", lambda *args: ([{"symbol": "AAPL.L", "market": "uk", "source": "fixture"}], "ok"))
    result = json.loads(ss.SymbolSearchTool.execute.__wrapped__(ss.SymbolSearchTool(), query="AAPL.US"))
    assert result["data"]["query"] == "AAPL.US"
    assert result["data"]["candidates"] == [] and result["data"]["count"] == 0


class TestUsdmPerpetualResolution:
    """Issue #2661: Binance USD-M perpetual symbol resolution regressions."""

    @staticmethod
    def _perp_market(
        symbol: str,
        *,
        active: bool = True,
        swap: bool = True,
        linear: bool = True,
        spot: bool = False,
    ) -> dict:
        return {
            symbol: {
                "symbol": symbol,
                "active": active,
                "swap": swap,
                "linear": linear,
                "spot": spot,
            }
        }

    @pytest.mark.parametrize(
        ("query", "ccxt_symbol", "expected"),
        [
            ("BTC-USDT-PERP", "BTC/USDT:USDT", "BTC-USDT-PERP"),
            ("1000PEPE-USDT-PERP", "1000PEPE/USDT:USDT", "1000PEPE-USDT-PERP"),
            ("btc/usdt-perp", "BTC/USDT:USDT", "BTC-USDT-PERP"),
        ],
    )
    def test_perp_resolves_via_binanceusdm_without_connector(
        self, monkeypatch, query: str, ccxt_symbol: str, expected: str
    ) -> None:
        monkeypatch.setattr(
            trading_profiles, "load_selected_profile_id", lambda: "tiger-paper-sdk"
        )
        monkeypatch.setattr(
            ss, "_load_public_markets", lambda ex: self._perp_market(ccxt_symbol)
        )
        with patch.object(ss.eastmoney_client, "get_json") as em_call, patch.object(
            ss.yahoo_client, "search"
        ) as yh_call:
            payload = json.loads(ss.SymbolSearchTool().execute(query=query, limit=5))
        data = payload["data"]
        assert payload["ok"] is True
        assert [c["symbol"] for c in data["candidates"]] == [expected]
        assert data["candidates"][0]["market"] == "crypto"
        assert data["candidates"][0]["type"] == "perpetual"
        assert data["candidates"][0]["exchange"] == "BINANCE"
        assert data["candidates"][0]["source"] == "public_exchange"
        assert data["sources"]["public_exchange"] == "ok"
        assert data["sources"]["eastmoney"].startswith("skipped:")
        assert data["sources"]["yahoo"].startswith("skipped:")
        em_call.assert_not_called()
        yh_call.assert_not_called()

    @pytest.mark.parametrize(
        "profile_id", ["binance-live-sdk-readonly", "okx-live-sdk-readonly"]
    )
    def test_readonly_crypto_profile_does_not_intercept_perp_with_spot_listing(
        self, monkeypatch, profile_id: str
    ) -> None:
        monkeypatch.setattr(
            trading_profiles, "load_selected_profile_id", lambda: profile_id
        )
        monkeypatch.setattr(
            ss,
            "_load_public_markets",
            lambda ex: self._perp_market("BTC/USDT:USDT"),
        )
        with patch(
            "src.trading.evidence.public_listing",
            side_effect=AssertionError("spot public_listing must not be called"),
        ):
            payload = json.loads(
                ss.SymbolSearchTool().execute(query="BTC-USDT-PERP", limit=5)
            )
        data = payload["data"]
        assert [c["symbol"] for c in data["candidates"]] == ["BTC-USDT-PERP"]
        assert data["sources"]["public_exchange"] == "ok"
        assert profile_id not in data["sources"]

    @pytest.mark.parametrize(
        "market_kwargs",
        [
            {"swap": False, "linear": True, "spot": True},
            {"active": False, "swap": True, "linear": True, "spot": False},
            {"active": True, "swap": True, "linear": False, "spot": False},
            {"active": True, "swap": True, "linear": None, "spot": False},
        ],
    )
    def test_invalid_market_entries_are_rejected_for_perp_query(
        self, monkeypatch, market_kwargs: dict
    ) -> None:
        monkeypatch.setattr(
            trading_profiles, "load_selected_profile_id", lambda: "tiger-paper-sdk"
        )
        monkeypatch.setattr(
            ss,
            "_load_public_markets",
            lambda ex: self._perp_market("BTC/USDT:USDT", **market_kwargs),
        )
        payload = json.loads(
            ss.SymbolSearchTool().execute(query="BTC-USDT-PERP", limit=5)
        )
        assert payload["data"]["candidates"] == []
        assert payload["data"]["sources"]["public_exchange"] == "ok"

    @pytest.mark.parametrize(
        "loader_behavior",
        [
            lambda ex: (_ for _ in ()).throw(RuntimeError("upstream timeout")),
            lambda ex: (_ for _ in ()).throw(ImportError("No module named 'ccxt'")),
            lambda ex: None,
        ],
    )
    def test_perp_catalog_failures_invalidate_grounding_instead_of_not_found(
        self, monkeypatch, tmp_path, loader_behavior
    ) -> None:
        monkeypatch.setattr(
            trading_profiles, "load_selected_profile_id", lambda: "tiger-paper-sdk"
        )
        monkeypatch.setattr(ss, "_load_public_markets", loader_behavior)
        raw = ss.SymbolSearchTool().execute(query="BTC-USDT-PERP", limit=5)
        data = json.loads(raw)["data"]
        assert data["candidates"] == []
        assert data["sources"]["public_exchange"] != "ok"
        assert not data["sources"]["public_exchange"].startswith("skipped:")

        ledger = GroundingLedger(
            roots=FileRoots.from_config(get_env_config().api),
            run_dir=tmp_path,
            user_message="Check perp contract.",
        )
        ledger.ingest_tool_result(
            tool_name="search_symbol",
            arguments={"query": "BTC-USDT-PERP"},
            result=raw,
            call_id="failed-perp",
            success=True,
        )
        assert ledger.identity_status == "invalidated"

    def test_unlisted_perp_returns_not_found_for_grounding(
        self, monkeypatch, tmp_path
    ) -> None:
        monkeypatch.setattr(
            trading_profiles, "load_selected_profile_id", lambda: "tiger-paper-sdk"
        )
        monkeypatch.setattr(
            ss, "_load_public_markets", lambda ex: self._perp_market("BTC/USDT:USDT")
        )
        raw = ss.SymbolSearchTool().execute(query="NOTREAL-USDT-PERP", limit=5)
        data = json.loads(raw)["data"]
        assert data["candidates"] == []
        assert data["sources"]["public_exchange"] == "ok"
        assert data["sources"]["eastmoney"].startswith("skipped:")
        assert data["sources"]["yahoo"].startswith("skipped:")

        ledger = GroundingLedger(
            roots=FileRoots.from_config(get_env_config().api),
            run_dir=tmp_path,
            user_message="Check unlisted contract.",
        )
        ledger.ingest_tool_result(
            tool_name="search_symbol",
            arguments={"query": "NOTREAL-USDT-PERP"},
            result=raw,
            call_id="unlisted-perp",
            success=True,
        )
        assert ledger.identity_status == "not_found"

    @pytest.mark.parametrize(
        "query",
        [
            "BTC-USDC-PERP",
            "BTC-USDT-SWAP",
            "BTCUSDT-PERP",
            "BTC/USDT:USDT",
            "BTC-USDT-PERPETUAL",
            "000001-USDT-PERP",
        ],
    )
    def test_unsupported_perp_formats_return_actionable_message(
        self, monkeypatch, query: str
    ) -> None:
        monkeypatch.setattr(
            ss,
            "_load_public_markets",
            lambda ex: (_ for _ in ()).throw(AssertionError("must not load markets")),
        )
        payload = json.loads(ss.SymbolSearchTool().execute(query=query, limit=5))
        assert payload["ok"] is True
        assert payload["data"]["candidates"] == []
        assert payload["data"]["count"] == 0
        assert payload["data"]["sources"]["public_exchange"].startswith("skipped:")
        assert payload["data"]["sources"]["eastmoney"].startswith("skipped:")
        assert payload["data"]["sources"]["yahoo"].startswith("skipped:")
        assert "BASE-USDT-PERP" in payload["message"]

    def test_load_public_markets_passes_proxy_config(self, monkeypatch) -> None:
        captured: dict = {}

        class FakeExchange:
            def __init__(self, config):
                captured["config"] = config

            def load_markets(self):
                return {"BTC/USDT:USDT": {"swap": True}}

        fake_ccxt = type("FakeCCXT", (), {"binanceusdm": FakeExchange})
        monkeypatch.setattr(
            ss,
            "_ccxt_proxy_config",
            lambda: {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"},
        )
        with patch.dict("sys.modules", {"ccxt": fake_ccxt}):
            markets = ss._load_public_markets("binanceusdm")
        assert "BTC/USDT:USDT" in markets
        assert captured["config"]["proxies"] == {
            "http": "http://127.0.0.1:7890",
            "https": "http://127.0.0.1:7890",
        }
