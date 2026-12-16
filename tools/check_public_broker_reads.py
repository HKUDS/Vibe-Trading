"""Check keyless instrument, quote and historical-bar paths. Emit metadata only."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from importlib.metadata import version
import argparse
import json
import math
import os
import sys
from tempfile import TemporaryDirectory


def _positive(value):
    return not isinstance(value, bool) and math.isfinite(float(value)) and float(value) > 0


def _history_issue(data, profile, period):
    """Only expose bounded diagnostic labels and actual list lengths."""
    if profile.connector == "alpaca" and data.get("closed_only") is not (period != "1d"):
        return "history_window"
    bars = data.get("bars")
    if data.get("period") != period or not isinstance(bars, list):
        return "history_envelope"
    if any(
        type(data.get(key)) is not int or data[key] != expected
        for key, expected in (("requested_limit", 3), ("returned_count", len(bars)))
    ):
        return "history_count_mismatch"
    if len(bars) != 3:
        return f"history_count={len(bars)}/3"
    return None


def _valid(data, profile, symbol, operation, period="1d"):
    if (data.get("status") != "ok" or data.get("profile_id") != profile.id
            or data.get("environment") != profile.environment or data.get("connector") != profile.connector
            or data.get("transport") != profile.transport):
        return False
    if operation == "instruments.search":
        rows = data["instruments"]
        if profile.connector == "okx":
            return (data["query"] == symbol and len(rows) == 1 and rows[0]["symbol"] == symbol
                    and rows[0]["native_symbol"] == symbol and rows[0]["exchange"] == "OKX"
                    and rows[0]["active"] is True and [rows[0]["base"], rows[0]["quote"]] == symbol.split("-"))
        if profile.connector == "upbit":
            return (data["query"] == symbol and len(rows) == 1 and rows[0]["symbol"] == symbol
                    and rows[0]["native_symbol"] == symbol and rows[0]["exchange"] == "UPBIT"
                    and rows[0]["market"] == "crypto" and rows[0]["base_currency"] == "BTC"
                    and rows[0]["quote_currency"] == "KRW" and type(rows[0]["warning"]) is bool
                    and type(rows[0]["caution"]) is bool)
        if symbol == "247540.KQ":
            return (profile.connector == "kis" and data["query"] == symbol and len(rows) == 1
                    and rows[0]["symbol"] == symbol and rows[0]["exchange"] == "KOSDAQ"
                    and rows[0]["native_symbol"] == "247540" and rows[0]["isin"] == "KR7247540008"
                    and rows[0]["market"] == "kr_equity" and rows[0]["currency"] == "KRW")
        if symbol == "500325.BO":
            if (data["query"] != symbol or len(rows) != 1 or rows[0]["symbol"] != symbol
                    or rows[0]["exchange"] != "BSE" or rows[0]["market"] != "india_equity"):
                return False
            row = rows[0]
            if profile.connector == "dhan":
                return row["exchange_segment"] == "BSE_EQ" and row["security_id"] == "500325"
            if row["native_symbol"] != "RELIANCE":
                return False
            if profile.connector == "zerodha":
                return (row["instrument_token"] == "128083204" and row["exchange_token"] == "500325"
                        and row["series"] == "EQ")
            return (profile.connector in {"shoonya", "mstock"} and row["series"] == "A"
                    and row["instrument_token"] == "500325")
        if profile.connector == "kis":
            return (data["query"] == symbol and len(rows) == 1 and rows[0]["symbol"] == symbol
                    and rows[0]["exchange"] == "KOSPI" and rows[0]["native_symbol"] == "005930"
                    and rows[0]["isin"] == "KR7005930003" and rows[0]["market"] == "kr_equity"
                    and rows[0]["currency"] == "KRW")
        if profile.connector == "mstock":
            return (data["query"] == symbol and len(rows) == 1 and rows[0]["symbol"] == symbol
                    and rows[0]["exchange"] == "NSE" and rows[0]["series"] == "EQ"
                    and rows[0]["instrument_token"] == "2885" and rows[0]["native_symbol"] == "RELIANCE"
                    and rows[0]["market"] == "india_equity")
        if profile.connector == "zerodha":
            return (data["query"] == symbol and len(rows) == 1 and rows[0]["symbol"] == symbol
                    and rows[0]["exchange"] == "NSE" and rows[0]["series"] == "EQ"
                    and rows[0]["instrument_token"] == "738561" and rows[0]["exchange_token"] == "2885"
                    and rows[0]["native_symbol"] == "RELIANCE" and rows[0]["market"] == "india_equity")
        if profile.connector == "shoonya":
            return (data["query"] == symbol and len(rows) == 1 and rows[0]["symbol"] == symbol
                    and rows[0]["exchange"] == "NSE" and rows[0]["series"] == "EQ"
                    and rows[0]["instrument_token"] == "2885" and rows[0]["native_symbol"] == "RELIANCE-EQ"
                    and rows[0]["market"] == "india_equity")
        if profile.connector == "dhan":
            return (data["query"] == symbol and len(rows) == 1 and rows[0]["symbol"] == symbol
                    and rows[0]["exchange"] == "NSE" and rows[0]["exchange_segment"] == "NSE_EQ"
                    and rows[0]["security_id"] == "2885" and rows[0]["market"] == "india_equity")
        return (profile.connector == "binance" and data["query"] == symbol and len(rows) == 1
                and rows[0]["symbol"] == symbol and rows[0]["native_symbol"] == symbol.replace("-", "/")
                and rows[0]["exchange_symbol"] == symbol.replace("-", "") and rows[0]["exchange"] == "BINANCE"
                and rows[0]["active"] is True)
    if operation == "quotes.read":
        from src.trading.crypto_reads import valid_spot_quote

        if not valid_spot_quote(data["quote"]):
            return False
    if profile.connector == "alpaca":
        if data["symbol"] != symbol or data.get("market") != "crypto" or data.get("source") != "alpaca_crypto_us":
            return False
        if operation == "quotes.read":
            quote = data["quote"]
            return all(_positive(quote[key]) for key in ("bid", "ask", "bid_size", "ask_size"))
    elif data["symbol"].replace("/", "-") != symbol:
        return False
    if operation == "quotes.read":
        return _positive(data["quote"]["last"])
    bars = data["bars"]
    if _history_issue(data, profile, period):
        return False
    try:
        dates = [_bar_open(row, profile.connector) for row in bars]
    except (ValueError, TypeError):
        return False
    from src.trading.evidence import _public_session

    sessions = [_public_session(d, profile.connector, period) for d in dates]
    if any(d != opening for d, (_, opening) in zip(dates, sessions)):
        return False
    if any(b[0] - a[0] != 1 for a, b in zip(sessions, sessions[1:])):
        return False
    for row in bars:
        volume = row.get("volume")
        if volume is None or isinstance(volume, bool) or not math.isfinite(float(volume)) or Decimal(str(volume)) < 0:
            return False
        if not all(_positive(row[key]) for key in ("open", "high", "low", "close")):
            return False
        if not all(Decimal(str(row["low"])) <= Decimal(str(row[key])) <= Decimal(str(row["high"])) for key in ("open", "close")):
            return False
    return True


def _bar_open(row, connector):
    raw = row["time"]
    if connector == "upbit":
        return datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdigit() or len(raw) != 13:
        raise ValueError("Expected milliseconds since epoch")
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(raw))


def _market_clock(data, profile, operation, observed, period="1d"):
    from src.trading.evidence import public_market_clock

    if operation == "instruments.search":
        return {}
    if operation == "quotes.read" and profile.connector == "alpaca":
        stamp = datetime.fromisoformat(data["quote"]["time"])
    else:
        stamp = _bar_open(data["quote"] if operation == "quotes.read" else data["bars"][-1],
                          profile.connector if operation == "history.read" else None)
    clock = public_market_clock(profile.connector, operation, observed, stamp.isoformat(), period=period)
    if operation == "history.read":
        clock["bar_opens"] = [_bar_open(row, profile.connector).isoformat() for row in data["bars"]]
    return clock


def _route(profile, symbol, operation, period="1d"):
    """Independent expected HTTPS origin, endpoint and public query parameters."""
    from src.trading.evidence import _PERIODS

    if period != "1d" and (operation != "history.read" or period not in _PERIODS.get(profile.connector, ())):
        raise ValueError("Unsupported public period")
    venue = "BSE" if symbol.endswith(".BO") else "NSE"
    board = "kosdaq" if symbol.endswith(".KQ") else "kospi"
    if profile.connector == "alpaca":
        base = "/v1beta3/crypto/us/"
        if operation == "quotes.read":
            return "data.alpaca.markets", base + "latest/quotes", {"symbols": symbol}
        from src.trading.evidence import _public_session

        timeframe = {"1m": "1Min", "5m": "5Min", "15m": "15Min", "30m": "30Min",
                     "1h": "1Hour", "4h": "4Hour", "1d": "1Day", "1w": "1Week", "1M": "1Month"}[period]
        _, opening = _public_session(datetime.now(timezone.utc), "alpaca", period)
        cutoff = {}
        if period != "1d":
            last = opening - timedelta(seconds=1)
            cutoff["end"] = last.strftime("%Y-%m-%dT%H:%M:%SZ")
            _, opening = _public_session(last, "alpaca", period)
        for _ in range(2):
            _, opening = _public_session(opening - timedelta(seconds=1), "alpaca", period)
        start = opening.date()
        return "data.alpaca.markets", base + "bars", {
            "symbols": symbol, "timeframe": timeframe, "sort": "desc", "limit": "3", "start": start.isoformat(), **cutoff,
        }
    if profile.connector == "binance":
        host = "testnet.binance.vision" if profile.environment == "paper" else "api.binance.com"
        path, params = {
            "instruments.search": ("exchangeInfo", {"symbol": "BTCUSDT"}),
            "quotes.read": ("ticker/24hr", {"symbol": "BTCUSDT"}),
            "history.read": ("klines", {"symbol": "BTCUSDT", "interval": period, "limit": "3"}),
        }[operation]
        return host, "/api/v3/" + path, params
    if profile.connector == "okx":
        path, params = {
            "instruments.search": ("public/instruments", {"instType": "SPOT", "instId": symbol}),
            "quotes.read": ("market/ticker", {"instId": symbol}),
            "history.read": ("market/candles", {"instId": symbol, "bar": period if period.endswith("m") else period.upper(), "limit": "3"}),
        }[operation]
        return "www.okx.com", "/api/v5/" + path, params
    if profile.connector == "upbit":
        interval = {"1d": "days", "1w": "weeks", "1M": "months"}.get(period, "minutes/" + period[:-1])
        path, params = {
            "instruments.search": ("market/all", {"is_details": "true"}),
            "quotes.read": ("ticker", {"markets": symbol}),
            "history.read": ("candles/" + interval, {"market": symbol, "count": "3"}),
        }[operation]
        return "api.upbit.com", "/v1/" + path, params
    host, path = {
        "kis": ("new.real.download.dws.co.kr", f"/common/master/{board}_code.mst.zip"),
        "dhan": ("api.dhan.co", f"/v2/instrument/{venue}_EQ"),
        "shoonya": ("api.shoonya.com", f"/{venue}_symbols.txt.zip"),
        "zerodha": ("api.kite.trade", f"/instruments/{venue}"),
        "mstock": ("api.miraeassetmaps.in", "/openapi/typeb/instruments/OpenAPIScripMaster"),
    }[profile.connector]
    return host, path, {}


def _unique_fields(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Ambiguous public response fields")
    return values


def _directory_bytes(response, connector):
    """Observe decoded bytes as the adapter consumes its bounded directory stream."""
    limit = {"mstock": 48, "zerodha": 4, "kis": 2, "shoonya": 2, "dhan": 16}[connector] * 1024 * 1024
    buffer = bytearray()
    attr = "iter_content" if hasattr(response, "iter_content") else "iter_bytes"
    original = getattr(response, attr)

    def observe(*args, **kwargs):
        setattr(response, attr, original)
        for chunk in original(*args, **kwargs):
            if len(buffer) + len(chunk) > limit:
                raise ValueError("Public directory too large")
            buffer.extend(chunk)
            yield chunk

    setattr(response, attr, observe)
    return buffer


def _directory_text(blob, filename):
    from io import BytesIO
    from zipfile import ZipFile

    limit = 8 * 1024 * 1024
    with ZipFile(BytesIO(blob)) as archive:
        if archive.namelist() != [filename] or archive.getinfo(filename).file_size > limit:
            raise ValueError("Unexpected directory archive")
        with archive.open(filename) as stream:
            raw = stream.read(limit + 1)
    if len(raw) > limit or not raw.endswith(b"\n"):
        raise ValueError("Incomplete directory archive")
    return raw


def _india_rows(connector, blob, venue):
    """Yield exchange, native ticker, instrument ID, exchange ID and series."""
    import csv
    from io import StringIO

    if connector == "shoonya":
        blob = _directory_text(blob, venue + "_symbols.txt")
    text = blob.decode("utf-8-sig")
    if connector == "mstock":
        # The master includes derivatives. Decode one record at a time.
        decoder = json.JSONDecoder(object_pairs_hook=_unique_fields)
        text = text.strip()
        if not text.startswith("[") or not text.endswith("]"):
            raise ValueError("Invalid instrument master")
        pos = 1
        while True:
            while text[pos].isspace():
                pos += 1
            row, pos = decoder.raw_decode(text, pos)
            if (row["exch_seg"] == venue and row["instrumenttype"] == ("EQ" if venue == "NSE" else "Equity")
                    and row["expiry"] == row["strike"] == ""):
                ticker, _, series = row["name"].rpartition("-")
                if ticker == row["symbol"]:
                    yield venue, ticker, row["token"], None, series
            while text[pos].isspace():
                pos += 1
            if pos == len(text) - 1:
                return
            if text[pos] != ",":
                raise ValueError("Malformed master")
            pos += 1
    rows = csv.DictReader(StringIO(text), strict=True)
    if not rows.fieldnames or len(set(rows.fieldnames)) != len(rows.fieldnames):
        raise ValueError("Ambiguous directory columns")
    for row in rows:
        if connector == "zerodha" and row["segment"] == venue and not row["expiry"]:
            yield row["exchange"], row["tradingsymbol"], row["instrument_token"], row["exchange_token"], row["instrument_type"]
        elif connector == "shoonya":
            if row["TradingSymbol"] == row["Symbol"] + ("-EQ" if venue == "NSE" else ""):
                yield row["Exchange"], row["TradingSymbol"], row["Token"], None, row["Instrument"]
        elif connector == "dhan" and row["SEGMENT"] == "E" and row["INSTRUMENT"] == "EQUITY":
            yield row["EXCH_ID"], row["UNDERLYING_SYMBOL"].strip().upper(), row["SECURITY_ID"], None, "EQ"


def _listing_matches(connector, body, item, symbol):
    """Reconcile a public lookup with a single matching record in the observed directory."""
    if item["symbol"] != symbol:
        return False
    if connector in ("binance", "okx"):
        base, quote = symbol.split("-")
        if (item["exchange"] != connector.upper() or item["active"] is not True
                or (item["base"], item["quote"]) != (base, quote)):
            return False
        if connector == "binance":
            row, = body["symbols"]
            return (row["symbol"] == item["exchange_symbol"] == base + quote
                    and row["baseAsset"] == base and row["quoteAsset"] == quote
                    and row["status"] == "TRADING" and row["isSpotTradingAllowed"] is True)
        row, = body["data"]
        return (body["code"] == "0" and row["instId"] == item["exchange_symbol"] == symbol
                and row["baseCcy"] == base and row["quoteCcy"] == quote
                and row["instType"] == "SPOT" and row["state"] == "live")
    if connector == "upbit":
        row, = (r for r in body if r["market"] == symbol)
        event = row["market_event"]
        flags = event["caution"]
        return (item["exchange"] == "UPBIT" and type(event["warning"]) is bool and event["warning"] is item["warning"]
                and isinstance(flags, dict) and bool(flags) and all(type(v) is bool for v in flags.values())
                and any(flags.values()) is item["caution"])
    ticker, suffix = symbol.split(".")
    if connector == "kis":
        venue, width = ("KOSPI", 288) if suffix == "KS" else ("KOSDAQ", 282)
        raw = _directory_text(body, venue.lower() + "_code.mst")
        code, isin = ticker.encode("ascii") + b"   ", item["isin"].encode("ascii")
        row, = (r for r in raw.splitlines() if r[61:63] == b"ST" and (r[:9] == code or r[9:21] == isin))
        return (len(row) == width and row[:9] == code and item["exchange"] == venue and item["native_symbol"] == ticker
                and row[9:21].decode("ascii") == item["isin"] and row[21:61].decode("cp949").strip() == item["name"])
    venue = "NSE" if suffix == "NS" else "BSE"
    token = item["security_id"] if connector == "dhan" else item["instrument_token"]
    # The two Dhan probes select the same equity by NSE ticker and BSE code.
    native = ("RELIANCE" if suffix == "BO" else ticker) if connector == "dhan" else item["native_symbol"]
    expected = venue, native, token, item.get("exchange_token"), item.get("series", "EQ")
    match, = (row for row in _india_rows(connector, body, venue)
              if row[0] == venue and (row[2] == token or (suffix == "NS" and row[1] == native)
                                      or (row[3] is not None and row[3] == expected[3])))
    return item["exchange"] == venue and match == expected


def _quote_matches(connector, body, quote, symbol):
    """Compare the adapter's quote with the final HTTPS response, including its timestamp."""
    if connector == "alpaca":
        if set(body["quotes"]) != {symbol}:
            return False
        row = body["quotes"][symbol]
        fields = {"bid": "bp", "ask": "ap", "bid_size": "bs", "ask_size": "as"}
        stamp = row["t"]
    elif connector == "binance":
        if body["symbol"] != symbol.replace("-", "") or type(body["closeTime"]) is not int:
            return False
        row, stamp = body, body["closeTime"]
        fields = {"last": "lastPrice", "bid": "bidPrice", "ask": "askPrice",
                  "high": "highPrice", "low": "lowPrice", "volume": "volume"}
    elif connector == "okx":
        if body["code"] != "0" or not isinstance(body["data"], list) or len(body["data"]) != 1:
            return False
        row = body["data"][0]
        if row["instId"] != symbol or not isinstance(row["ts"], str):
            return False
        stamp = row["ts"]
        fields = {"last": "last", "ask": "askPx", "ask_size": "askSz", "bid": "bidPx", "bid_size": "bidSz",
                  "open_24h": "open24h", "high_24h": "high24h", "low_24h": "low24h", "volume_24h": "vol24h"}
    elif connector == "upbit":
        if not isinstance(body, list) or len(body) != 1 or body[0]["market"] != symbol:
            return False
        row = body[0]
        stamp = row["trade_timestamp"]
        if type(stamp) is not int:
            return False
        fields = {"last": "trade_price", "open": "opening_price", "high": "high_price", "low": "low_price",
                  "prev_close": "prev_closing_price", "change_rate": "signed_change_rate",
                  "volume_24h": "acc_trade_volume_24h"}
    else:
        return False
    if quote["time"] != str(stamp) or set(quote) != {*fields, "time"}:
        return False
    for label, key in fields.items():
        value, actual = row[key], quote[label]
        if (isinstance(value, bool) or isinstance(actual, bool)
                or not math.isfinite(float(value)) or Decimal(str(value)) != Decimal(str(actual))):
            return False
    return True


def _endpoint_rows(connector, body, symbol):
    """Select only the requested listing from the original public response."""
    if connector == "okx":
        if body["code"] != "0":
            raise ValueError("Candle request failed")
        return body["data"]
    if connector == "alpaca":
        if set(body["bars"]) != {symbol}:
            raise ValueError("Unexpected listing")
        return body["bars"][symbol]
    return body


def _candle_fields(connector, row, symbol):
    if connector == "upbit":
        if row["market"] != symbol:
            raise ValueError("Unexpected listing")
        return row["candle_date_time_utc"], [row[k] for k in (
            "opening_price", "high_price", "low_price", "trade_price", "candle_acc_trade_volume",
        )]
    if connector == "alpaca":
        stamp = datetime.strptime(row["t"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return str(int(stamp.timestamp()) * 1000), [row[k] for k in "ohlcv"]
    if (not isinstance(row, list) or len(row) < 6
            or connector == "binance" and type(row[0]) is not int
            or connector == "okx" and not isinstance(row[0], str)):
        raise ValueError("Invalid candle row")
    return str(row[0]), row[1:6]


def _history_matches(connector, rows, bars, symbol):
    """Reconcile opens and values independently of the SDK's ordering."""
    if connector == "okx":
        details = {}
        for row in rows:
            if (not isinstance(row, list) or len(row) != 9 or row[8] not in ("0", "1")
                    or any(not isinstance(v, str) or not math.isfinite(float(v)) or Decimal(v) < 0
                           for v in row[6:8])):
                return False
            details[row[0]] = (row[6], row[8])
        for bar in bars:
            if details.get(bar["time"]) != (bar.get("volume_ccy"), bar.get("confirm")):
                return False
    originals = dict(_candle_fields(connector, row, symbol) for row in rows)
    if len(originals) != len(rows):
        return False
    for bar in bars:
        values = originals.pop(bar["time"], None)
        if values is None:
            return False
        for key, value in zip(("open", "high", "low", "close", "volume"), values, strict=True):
            if (isinstance(value, bool) or isinstance(bar[key], bool)
                    or not math.isfinite(float(value)) or Decimal(str(value)) != Decimal(str(bar[key]))):
                return False
    return not originals


class _PublicTransport:
    """Check the prepared request at the HTTP transport boundary in this isolated process."""

    def __init__(self, profile, symbol, operation, period="1d"):
        self.period = period
        self.profile = profile
        self.symbol = symbol
        self.operation = operation
        self._reset()

    def _reset(self):
        self.host, self.path, self.params = _route(self.profile, self.symbol, self.operation, self.period)
        self.signed_query = None
        self.mirror = None
        if self.profile.connector == "dhan":
            segment = self.path.rsplit("/", 1)[1]
            self.mirror = f"https://s3.ap-south-1.amazonaws.com/dhan-prod-images/api-data/scrip-master_{segment}.csv"
        self.http_error = None
        self.received = False
        self.refused = False
        self.market_data = None
        self.responses = 0

    def send(self, transport, request, **kwargs):
        from urllib.parse import parse_qsl, urlsplit

        url = urlsplit(str(request.url))
        headers = {key.lower(): value for key, value in request.headers.items()}
        allowed = {"accept", "accept-encoding", "connection", "host", "user-agent", "content-type", "content-length"}
        if self.profile.connector == "okx":
            allowed.add("x-simulated-trading")
        # Requests exposes body, HTTPX exposes content. Never consume a streaming GET.
        try:
            body = request.body if hasattr(request, "body") else request.content
        except RuntimeError:
            body = True
        query = sorted(parse_qsl(url.query, keep_blank_values=True))
        target = url.path == self.path and query == (
            self.signed_query if self.signed_query is not None else sorted(self.params.items())
        )
        # A quote or candle request may first resolve only its own spot listing.
        setup = (self.profile.connector == "binance" and url.path == "/api/v3/exchangeInfo"
                 and query == [("symbol", self.params["symbol"])])
        expected_flag = "1" if self.profile.environment == "paper" else "0"
        if (request.method != "GET" or url.scheme != "https" or url.netloc != self.host
                or headers.get("host", self.host) != self.host or url.fragment or not (target or setup)
                or headers.keys() - allowed or headers.get("content-length", "0") != "0"
                or body not in (None, b"", "")
                or self.profile.connector == "okx" and headers.get("x-simulated-trading") != expected_flag):
            self.refused = True
            raise ValueError("Unexpected public request")
        response = transport(request, **kwargs)
        if self.mirror and response.status_code == 302:
            location = response.headers.get("Location", "")
            from src.trading.connectors.dhan.sdk import _directory_location

            try:
                valid = _directory_location(location, self.path.rsplit("/", 1)[1])
            except ValueError:
                valid = False
            if not valid or location.partition("?")[0] != self.mirror:
                self.refused = True
                response.close()
                raise ValueError("Unexpected directory location")
            destination = urlsplit(location)
            self.signed_query = sorted(parse_qsl(destination.query, keep_blank_values=True))
            self.host, self.path = destination.netloc, destination.path
            self.mirror = None
            return response
        if response.status_code != 200:
            if type(response.status_code) is int and 100 <= response.status_code <= 599:
                self.http_error = response.status_code
            self.refused = True
            response.close()
            raise ValueError("Public endpoint did not return HTTP 200")
        if target:
            # Alpaca may re-read a slightly future-dated quote after waiting.
            self.responses += 1
            limit = 2 if self.operation == "quotes.read" and self.profile.connector == "alpaca" else 1
            if self.responses > limit:
                self.refused = True
                response.close()
                raise ValueError("Ambiguous market response")
            if self.operation == "instruments.search" and self.profile.connector not in ("binance", "okx", "upbit"):
                self.market_data = _directory_bytes(response, self.profile.connector)
            else:
                if not hasattr(request, "body"):
                    response.read()  # HTTPX exposes a stream at the transport boundary.
                self.market_data = json.loads(response.content, object_pairs_hook=_unique_fields, parse_float=Decimal)
        self.received |= target
        return response

    @contextmanager
    def observe(self):
        import httpx
        import requests
        from unittest.mock import patch

        self._reset()
        http_send = requests.adapters.HTTPAdapter.send
        httpx_send = httpx.HTTPTransport.handle_request

        def send(adapter, request, **kwargs):
            return self.send(lambda req, **kw: http_send(adapter, req, **kw), request, **kwargs)

        def handle(adapter, request):
            return self.send(lambda req: httpx_send(adapter, req), request)

        with patch.object(requests.adapters.HTTPAdapter, "send", send), patch.object(httpx.HTTPTransport, "handle_request", handle):
            yield
        if self.refused or not self.received:
            raise ValueError("No matching public HTTP response")


def _check(periods=False, *, profile_id=None, interval=None, failures_only=False, report=False, quotes_only=False, listings_only=False):
    from src.trading.evidence import _PERIODS, PUBLIC_PROBES, SECONDARY_LISTINGS, public_listing, public_source_hash

    if listings_only and (periods or quotes_only or interval is not None):
        raise ValueError("Choose a single operation for directory checks")
    if quotes_only and (periods or interval is not None):
        raise ValueError("Quote checks cannot select a bar period")
    if interval is not None and (not periods or not profile_id):
        raise ValueError("Select a public history profile and --periods for a single interval")
    if report and failures_only:
        raise ValueError("Select either a full report or failures only")
    # Dispatch modules can stay imported while another checkout operation
    # changes files on disk. Pin all selected adapters before the first call.
    fingerprints = {
        name: public_source_hash(name) for name in PUBLIC_PROBES
        if (not periods or name in _PERIODS) and (profile_id is None or profile_id.startswith(name + "-"))
    }
    from src.trading import service

    unavailable = []
    results = []
    failures = []
    expected = 0
    for connector, (symbol, package, operations) in PUBLIC_PROBES.items():
        if periods and connector not in _PERIODS:
            continue
        profiles = ("mstock-live-rest-readonly",) if connector == "mstock" else (
            f"{connector}-paper-sdk", f"{connector}-live-sdk-readonly",
        )
        if profile_id is not None:
            if profile_id not in profiles:
                continue
            profiles = (profile_id,)
        source_hash = fingerprints[connector]
        checks = [(operation, symbol, "1d") for operation in operations]
        if periods:
            checks = [("history.read", symbol, period) for period in _PERIODS[connector]
                      if interval is None or period == interval]
        elif report:
            checks.extend(("history.read", symbol, period) for period in _PERIODS.get(connector, ())
                          if period != "1d")
        if connector in SECONDARY_LISTINGS:
            checks.append(("instruments.search", SECONDARY_LISTINGS[connector], "1d"))
        if quotes_only or listings_only:
            operation = "quotes.read" if quotes_only else "instruments.search"
            checks = [check for check in checks if check[0] == operation]
            if not checks:
                continue
        expected += len(profiles) * len(checks)
        for identifier in profiles:
            profile = service.profile_by_id(identifier)
            if not profile.readonly or profile.transport != "broker_sdk" or profile.connector != connector:
                raise ValueError("Check the read-only profile before running a public probe")
            cfg = service._sdk_config(profile, service._sdk_module(connector), {})
            if any(getattr(cfg, key, "") for key in ("api_key", "api_secret", "passphrase", "access_key", "secret_key", "client_id", "access_token", "user_id", "password", "totp_secret", "app_key", "app_secret", "account_no")):
                raise ValueError("A public probe cannot use credentials")
            for operation, symbol, period in checks:
                if operation not in profile.capabilities:
                    raise ValueError("Undeclared public operation")
                explicit_period = periods or period != "1d"
                probe = None
                counts = {}
                stage = "client"
                try:
                    sdk = version(package)
                    if connector == "binance":
                        # Import the optional SDK in the client stage. Its first
                        # import can outlive a source deadline and send a late
                        # request during the next interval's observation.
                        service._sdk_module(connector)._require_ccxt()
                    stage = "request"
                    probe = _PublicTransport(profile, symbol, operation, period)
                    with probe.observe():
                        if operation == "quotes.read":
                            data = service.get_quote(symbol, profile.id)
                        elif operation == "instruments.search":
                            data = public_listing(profile.id, symbol)
                        else:
                            data = service.get_history(symbol, profile.id, period=period, limit=3)
                    observed = datetime.now(timezone.utc)
                    stage = "payload"
                    if operation == "instruments.search":
                        item, = data["instruments"]
                        if not _listing_matches(connector, probe.market_data, item, symbol):
                            raise ValueError("Listing differs from directory")
                    if operation == "quotes.read" and not _quote_matches(connector, probe.market_data, data["quote"], symbol):
                        raise ValueError("Quote differs from endpoint")
                    if operation == "history.read":
                        rows = _endpoint_rows(connector, probe.market_data, symbol)
                        bars = data.get("bars")
                        if not isinstance(rows, list) or not isinstance(bars, list):
                            raise ValueError("Missing kline list")
                        counts = dict(endpoint_count=len(rows), adapter_count=len(bars))
                        if len(rows) != len(bars):
                            stage = "history_count_mismatch"
                            raise ValueError("Kline count changed")
                        if not _history_matches(connector, rows, bars, symbol):
                            raise ValueError("Kline data changed")
                    if not _valid(data, profile, symbol, operation, period):
                        if operation == "history.read" and data.get("status") == "ok":
                            stage = _history_issue(data, profile, period) or stage
                        raise ValueError("invalid public data")
                    stage = "market_clock"
                    clock = _market_clock(data, profile, operation, observed, period)
                except Exception as exc:
                    if probe is not None and probe.http_error is not None:
                        stage = f"http_status={probe.http_error}"
                    if stage == "client":
                        unavailable.append(dict(profile_id=profile.id, operation=operation, symbol=symbol,
                                                package=package, **({"period": period} if explicit_period else {})))
                    else:
                        failures.append(dict(profile_id=profile.id, environment=profile.environment, connector=connector,
                                             transport=profile.transport, operation=operation, symbol=symbol,
                                             source_sha256=source_hash, client=f"{package} {sdk}",
                                             at=datetime.now(timezone.utc).isoformat(), failure=stage, **counts,
                                             **({"period": period} if explicit_period else {})))
                    print(profile.id, operation, symbol, period if explicit_period else "", stage, type(exc).__name__, file=sys.stderr)
                    continue
                results.append(dict(profile_id=profile.id, environment=profile.environment, connector=connector,
                                    transport=profile.transport, operation=operation, symbol=symbol,
                                    source_sha256=source_hash, client=f"{package} {sdk}", at=observed.isoformat(), **clock))
                if explicit_period:
                    results[-1]["period"] = period
    if not expected:
        raise ValueError("No matching public checks. Check the read-only profile and interval.")
    for connector, original in fingerprints.items():
        if public_source_hash(connector) != original:
            raise ValueError(f"{connector} source changed during the public check. Retry from a stable checkout.")
    output = failures if failures_only else results
    if report:
        output = dict(expected=expected, reads=results, failures=failures, unavailable=unavailable)
    print(json.dumps(output, indent=2))
    return int(len(results) != expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listings-only", action="store_true", help="Check listings against the original public directories")
    parser.add_argument("--quotes-only", action="store_true", help="Reconcile public tickers with the original quote responses")
    parser.add_argument("--periods", action="store_true", help="Check crypto candle periods separately")
    parser.add_argument("--profile", help="Only check this built-in public read-only profile")
    parser.add_argument("--interval", help="With --profile and --periods, select one interval (1m or 1M)")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--report", action="store_true", help="Include all intervals and separate reads, failures and missing clients")
    modes.add_argument("--failures-only", action="store_true", help="Emit only sanitized failed read metadata")
    args = parser.parse_args()
    with TemporaryDirectory() as home:
        os.environ.update(VIBE_GATEWAY_DISK_MB="0", VIBE_GATEWAY_MEMORY_MB="0", HOME=home, VIBE_TRADING_HOME=home, VIBE_GATEWAY_CACHE_DIR=os.path.join(home, "gateway"))
        try:
            sys.exit(_check(args.periods, profile_id=args.profile, interval=args.interval, failures_only=args.failures_only,
                            report=args.report, quotes_only=args.quotes_only, listings_only=args.listings_only))
        except ValueError as exc:
            parser.error(str(exc))
