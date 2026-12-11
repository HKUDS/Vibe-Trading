"""Collect and slice the timestamped datasets used by Desk A/B snapshots."""

import json
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from zoneinfo import ZoneInfo

from src.config.limits import TOOL_RESULT_LIMIT
from src.tools._result_paging import fit_records
from src.tools._sec_filing_text import _MAX_EXCERPTS, extract_excerpts, item_number

from .snapshot import _decimal, _digest, _time

_UTC = timezone.utc
_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)
_EASTERN = ZoneInfo("America/New_York")
_CITATION_FIELDS = ("form", "filing_date", "available_at", "accession_number", "document_url")
# Reserve space for tool delivery metadata such as the Desk evidence marker.
_PRICE_PAGE_LIMIT = TOOL_RESULT_LIMIT - 128


def _midnight(day):
    return datetime.combine(day, time.min, tzinfo=_UTC)


def _window(case):
    end = _time(case["cutoff"]).astimezone(_UTC)
    previous_year = end.year - 1
    start = end.replace(year=previous_year, day=min(end.day, monthrange(previous_year, end.month)[1]))
    return start, end


def _bars(fetch, symbol, source, interval, start, end):
    args = {
        "codes": [symbol], "source": source, "interval": interval,
        "start_date": str(start), "end_date": str(end), "max_rows": 0, "export_csv": False,
    }
    if source == "sina":
        args["adjustment"] = "raw"
    result = fetch(**args)
    meta = result.get("_provenance", {}).get(symbol, {})
    currency = "USDT" if source == "okx" else "USD"
    if (
        not isinstance(result.get(symbol), list) or result.get("_unresolved")
        or meta.get("source") != source or meta.get("fallback_used")
        or meta.get("resolved_symbol", symbol) != symbol
        or meta.get("quote_currency", currency if source == "okx" else None) != currency
        or (source == "sina" and meta.get("adjustment") != "raw")
    ):
        raise ValueError(f"{symbol} {interval}: missing {source} bars or provenance")
    return result[symbol], {**meta, "quote_currency": currency}


def _series(start, end, meta, rows):
    return {"start_date": str(start), "end_date": str(end), "provenance": meta, "rows": rows}


def _ohlcv(row):
    fields = {key: _decimal(row[key]) for key in ("open", "high", "low", "close", "volume")}
    if (
        fields["volume"] < 0 or fields["low"] <= 0
        or not fields["low"] <= min(fields["open"], fields["close"])
        <= max(fields["open"], fields["close"]) <= fields["high"]
    ):
        raise ValueError(f"Invalid OHLCV for {row['trade_date']}")
    return {key: str(value) for key, value in fields.items()}


def _prices(case, symbol, fetch, hour_days, chunk_days):
    start, cutoff = _window(case)
    first_day = start.date()
    last_day = date.fromisoformat(case["day"])
    source = case["market_source"]
    if source == "sina":
        from src.data_gateway.calendars import schedule, validate

        rows, meta = _bars(fetch, symbol, source, "1D", first_day, last_day)
        prepared = schedule("us_equity", str(first_day), str(last_day))
        kept, _ = validate(rows, "us_equity", str(first_day), str(last_day), "1D", meta, prepared=prepared)
        closes = {stamp.date(): record["close"] for stamp, record in prepared[2].iterrows()}
        daily = []
        for row in kept:
            day = datetime.fromisoformat(row["trade_date"]).date()
            close = closes[day].to_pydatetime()
            if close <= cutoff:
                daily.append({"trade_date": str(day), "available_at": close.isoformat(), **_ohlcv(row)})
        return {"1D": _series(first_day, last_day, meta, daily)}

    if source != "okx" or cutoff != _midnight(last_day + _DAY) or start != _midnight(first_day):
        raise ValueError(f"{symbol}: unsupported replay source or UTC daily window")
    hours = []
    first = first_day
    while first <= last_day:
        last = min(first + timedelta(days=chunk_days - 1), last_day)
        raw, meta = _bars(fetch, symbol, source, "1H", first, last)
        raw = sorted(raw, key=lambda row: row["trade_date"])
        expected = [_midnight(first) + index * _HOUR for index in range((last - first + _DAY).days * 24)]
        observed = []
        for row in raw:
            stamp = datetime.fromisoformat(row["trade_date"])
            observed.append(stamp.replace(tzinfo=stamp.tzinfo or _UTC).astimezone(_UTC))
        if observed != expected:
            raise ValueError(f"{symbol} 1H {first}–{last}: OKX UTC grid mismatch, {len(observed)}/{len(expected)} rows")
        for stamp, row in zip(observed, raw, strict=True):
            hours.append({"trade_date": stamp.isoformat(), "available_at": (stamp + _HOUR).isoformat(), **_ohlcv(row)})
        first = last + _DAY
    daily = []
    for index in range(0, len(hours), 24):
        group = hours[index:index + 24]
        daily.append({
            "trade_date": group[0]["trade_date"][:10], "available_at": group[-1]["available_at"],
            "open": group[0]["open"], "close": group[-1]["close"],
            "low": str(min(_decimal(row["low"]) for row in group)),
            "high": str(max(_decimal(row["high"]) for row in group)),
            "volume": str(sum(_decimal(row["volume"]) for row in group)),
        })
    recent = cutoff - timedelta(days=hour_days)
    return {
        "1D": _series(first_day, last_day, {**meta, "aggregation": "24 OKX 1H candles per UTC session"}, daily),
        "1H": _series(recent.date(), last_day, meta, [row for row in hours if _time(row["trade_date"]) >= recent]),
    }


def _filing_time(row):
    if not row.get("filing_date"):
        return None
    try:
        filed = date.fromisoformat(row["filing_date"])
        if accepted := row.get("accepted_at"):
            return _time(accepted)
    except (TypeError, ValueError):
        return None
    # The index only exposes a US filing date. The following local midnight
    # is a conservative upper bound on availability.
    return datetime.combine(filed + _DAY, time.min, tzinfo=_EASTERN)


def _filings_before(rows, cutoff):
    seen = set()
    eligible = []
    for row in rows:
        stamp = _filing_time(row)
        accession = row.get("accession_number")
        if stamp is None or stamp > cutoff or not accession or accession in seen or not row.get("document_url"):
            continue
        seen.add(accession)
        eligible.append({**row, "available_at": stamp.isoformat()})
    return sorted(eligible, key=lambda row: (row["filing_date"], row["accession_number"]), reverse=True)


def _index(symbol, form, count, cutoff, fetch):
    ticker = symbol.removesuffix(".US")
    offset = 0
    eligible = []
    while True:
        response = fetch(ticker=ticker, form=form, offset=offset)
        data = response.get("data", {})
        if (
            not response.get("ok") or response.get("source") != "sec_edgar"
            or data.get("ticker") != ticker or not isinstance(data.get("filings"), list)
        ):
            raise ValueError(f"{ticker} {form}: SEC filing index unavailable")
        rows = [row for row in data["filings"] if row.get("form") == form]
        eligible = _filings_before([*eligible, *rows], cutoff)
        following = response["paging"]["next_offset"]
        if len(eligible) >= count or following is None:
            return {"cik": data.get("cik"), "retrieved_at": datetime.now(_UTC).isoformat(), "rows": eligible[:count]}
        if following <= offset:
            raise ValueError(f"{ticker} {form}: SEC filing index pagination stalled")
        offset = following


def _primary_text(row, items, fetch_document):
    accession = row["accession_number"]
    try:
        html = fetch_document(row["document_url"])
        first = extract_excerpts(html)
        sections = {}
        if first["paging"]["complete"]:
            sections[""] = first["excerpts"]
        for item in items:
            page = extract_excerpts(html, item)
            total = page["paging"]["total"]
            passages = list(page["excerpts"])
            while (offset := page["paging"]["next_offset"]) is not None:
                if offset != len(passages) or not page["excerpts"]:
                    raise ValueError(f"Item {item}: inconsistent passage offset")
                page = extract_excerpts(html, item, offset=offset)
                passages.extend(page["excerpts"])
            if len(passages) != total:
                raise ValueError(f"Item {item}: incomplete passage sequence")
            sections[item] = passages
    except (OSError, ValueError) as exc:
        raise ValueError(f"{accession}: SEC primary document unavailable: {exc}") from exc
    return {"html_sha256": sha256(html.encode()).hexdigest(), "sections": sections}


def _price_slice(book, args):
    from src.market_data import DEFAULT_MAX_ROWS, RAW_ADJUSTMENT, _UNADJUSTED_CALIBERS
    from src.tools.market_data_tool import _canonicalize_interval

    keys = {"codes", "interval", "start_date", "end_date", "warmup_start_date", "source", "adjustment",
            "max_rows", "offset", "export_csv"}
    if args.keys() - keys or args.get("export_csv", False) is not False:
        raise ValueError("market argument or export outside frozen pack")
    codes = args["codes"]
    if not isinstance(codes, list) or not codes or not all(isinstance(code, str) and code.strip() for code in codes):
        raise ValueError("codes must be a non-empty symbol list")
    codes = list(dict.fromkeys(code.strip().upper() for code in codes))
    interval = _canonicalize_interval(args.get("interval", "1D"))
    start = date.fromisoformat(args["start_date"])
    end = date.fromisoformat(args["end_date"])
    warmup = date.fromisoformat(args.get("warmup_start_date", args["start_date"]))
    if start > end or warmup > start:
        raise ValueError("invalid market date window")
    cap = _nonnegative_int(args.get("max_rows", DEFAULT_MAX_ROWS))
    offset = _nonnegative_int(args.get("offset", 0))
    query_args = {key: value for key, value in args.items() if key != "offset"}
    provenance, windows, recent, history = {}, {}, [], []
    for code in codes:
        entry = book.get(code, {}).get(interval)
        if entry is None:
            raise ValueError(f"{code} {interval}: symbol or interval outside frozen pack")
        start_in_pack = max(str(warmup), entry["start_date"])
        end_in_pack = min(str(end), entry["end_date"])
        if start_in_pack > end_in_pack:
            raise ValueError(f"{code} {interval}: date window outside frozen pack")
        meta = entry["provenance"]
        adjustment = args.get("adjustment")
        unadjusted = adjustment == RAW_ADJUSTMENT and meta["adjustment"] in _UNADJUSTED_CALIBERS
        if args.get("source", "auto") not in ("auto", meta["source"]) or not (adjustment is None or unadjusted):
            raise ValueError(f"{code} {interval}: source or adjustment outside frozen pack")
        provenance[code] = meta
        windows[code] = {"start_date": start_in_pack, "end_date": end_in_pack}
        rows = [(code, row) for row in entry["rows"] if start_in_pack <= row["trade_date"][:10] <= end_in_pack]
        if len(codes) > 1:
            # Deliver the latest pair for each listing before the older history.
            recent.extend(rows[-2:])
            rows = rows[:-2]
        history.extend(rows)

    if len(codes) > 1:
        # Distinguish these offsets from the original symbol-major stream.
        query_args["order"] = "recent_then_history"
    query = {"sha256": _digest(query_args), "symbols": codes, "interval": interval}
    page_cap = cap or None
    if offset < len(recent):
        # Each page must flatten in query symbol order for Desk compute to map
        # rows to stable offsets, including when callers request overlapping pages.
        remaining = len(recent) - offset
        page_cap = min(cap, remaining) if cap else remaining

    def build(page, paging):
        result = {code: [] for code in codes}
        for code, row in page:
            result[code].append(row)
        return {**result, "_provenance": provenance, "_coverage": windows, "_paging": paging, "_query": query}

    return json.loads(fit_records(recent + history, offset, build, limit=_PRICE_PAGE_LIMIT, max_records=page_cap))


def _nonnegative_int(value):
    if type(value) is not int or value < 0:
        raise ValueError("offset and row limits must be non-negative integers")
    return value


def _sec_slice(book, args, *, collection: bool = False):
    from src.tools.sec_filings_tool import _clamp_limit

    if args.keys() - {"ticker", "form", "offset", "limit", "accession_number", "item"}:
        raise ValueError("only the SEC index and primary text are in the frozen pack")
    ticker = args["ticker"].strip().upper().removesuffix(".US")
    entries = book.get(f"{ticker}.US", {})
    if "form" in args:
        form = args["form"].strip().upper()
        entries = {form: entries[form]} if form in entries else {}
    if not entries:
        raise ValueError("SEC ticker or form outside frozen pack")
    rows = sorted(
        (row for entry in entries.values() for row in entry["rows"]),
        key=lambda row: (row["filing_date"], row["accession_number"]), reverse=True,
    )
    if not rows:
        raise ValueError("SEC records outside frozen pack")
    offset = _nonnegative_int(args.get("offset", 0))
    limit = _clamp_limit(args.get("limit", 20))
    identity = {"ticker": ticker, "cik": next(iter(entries.values()))["cik"]}

    def envelope(data, paging):
        return {"ok": True, "market": "US", "source": "sec_edgar", "data": {**identity, **data}, "paging": paging}

    accession = args.get("accession_number")
    if accession is None:
        if "item" in args:
            raise ValueError("item requires accession_number")
        return json.loads(fit_records(
            rows, offset, lambda page, paging: envelope({"filings": page}, paging), max_records=limit,
        ))
    row = next((row for row in rows if row["accession_number"] == accession), None)
    if row is None or accession not in entries[row["form"]].get("documents", {}):
        raise ValueError("SEC accession outside frozen pack")
    sections = entries[row["form"]]["documents"][accession]["sections"]
    item = item_number(args["item"]) if args.get("item") is not None else None
    if item is not None and item not in sections:
        raise ValueError(f"SEC Item {item} outside frozen pack")
    # Stored items are numeric section identifiers in document order.
    retained_items = sorted(sections) if "" not in sections else []
    selection = [item] if item is not None else retained_items or [""]
    passages = [passage for key in selection for passage in sections[key]]
    citation = {key: row[key] for key in _CITATION_FIELDS}

    def document_page(page, paging):
        return envelope({
            "filing": citation, "item": item, "retained_items": retained_items,
            "excerpts": page, "truncated": not paging["complete"],
        }, paging)

    page_cap = (limit if "limit" in args else None) if collection else min(limit, _MAX_EXCERPTS)
    return json.loads(fit_records(passages, offset, document_page, max_records=page_cap))


def _coverage_row(tool, symbol, selection, rows, date_field):
    dates = sorted(row[date_field] for row in rows)
    return {
        "tool": tool, "symbol": symbol, "selection": selection, "count": len(rows),
        "first": dates[0] if dates else None, "last": dates[-1] if dates else None,
    }


def _pack_requirements(case, settings):
    market = "us_equity" if case["market_source"] == "sina" else "crypto"
    symbols = dict.fromkeys([*case["symbols"], settings["benchmarks"][market]])
    requirements = {symbol: settings["requirements"][settings["symbol_types"][symbol]] for symbol in symbols}
    exclusions = {**settings[market]["excluded"], "get_stock_news": settings["news_exclusion"]}
    return requirements, [
        {"tool": tool, "symbol": symbol, "reason": reason}
        for tool, reason in exclusions.items() for symbol in symbols
    ]


def _collect(case, settings, fetch_bars, fetch_filings, fetch_document):
    from src.tools.sec_filings_tool import SEC_RECENT_INDEX_LIMITATION

    from .snapshot import PACK_ACQUISITION, market_evidence

    requirements, exclusions = _pack_requirements(case, settings)
    symbols = list(requirements)
    coverage = {"included": [], "excluded": exclusions, "missing": []}
    if any(required.get("primary_filings") for required in requirements.values()):
        coverage["limitations"] = [
            {"tool": "get_sec_filings", "reason": SEC_RECENT_INDEX_LIMITATION},
        ]
    prices, filings = {}, {}
    for symbol, required in requirements.items():
        try:
            series = _prices(case, symbol, fetch_bars, settings["crypto_hour_days"], settings["crypto_chunk_days"])
            if set(series) != set(required["prices"]):
                raise ValueError(f"{symbol}: expected price intervals {required['prices']}")
            prices[symbol] = series
        except (OSError, KeyError, TypeError, ValueError) as exc:
            coverage["missing"].append({"tool": "get_market_data", "symbol": symbol, "reason": str(exc)})
        for interval, entry in prices.get(symbol, {}).items():
            coverage["included"].append(_coverage_row("get_market_data", symbol, interval, entry["rows"], "trade_date"))
        for form, filing in required.get("primary_filings", {}).items():
            selection = f"{form} primary text"
            missing = {"tool": "get_sec_filings", "symbol": symbol, "selection": selection}
            try:
                entry = _index(symbol, form, filing["count"], _time(case["cutoff"]), fetch_filings)
            except (OSError, KeyError, TypeError, ValueError) as exc:
                coverage["missing"].append({**missing, "reason": str(exc)})
                continue
            filings.setdefault(symbol, {})[form] = entry
            rows = entry["rows"]
            coverage["included"].append(_coverage_row("get_sec_filings", symbol, form, rows, "filing_date"))
            entry["documents"] = documents = {}
            if len(rows) != filing["count"]:
                coverage["missing"].append({
                    **missing, "reason": f"requires {filing['count']} eligible filings. {SEC_RECENT_INDEX_LIMITATION}",
                })
                continue
            for row in rows:
                accession = row["accession_number"]
                try:
                    documents[accession] = fetch_document(row, filing["items"])
                except (OSError, ValueError) as exc:
                    coverage["missing"].append({**missing, "reason": str(exc)})
            coverage["included"].append(_coverage_row(
                "get_sec_filings", symbol, selection, [row for row in rows if row["accession_number"] in documents],
                "filing_date",
            ))

    bundle = {"acquisition": PACK_ACQUISITION, "coverage": coverage, "prices": prices, "filings": filings}
    if not all(symbol in prices for symbol in symbols):
        return bundle

    # Derive the preregistered facts and identity receipts from these same bars.
    def closes(**args):
        symbol, = args["codes"]
        series = prices[symbol][args["interval"]]
        return {symbol: series["rows"], "_provenance": {symbol: series["provenance"]}}

    facts_and_receipts = market_evidence({**case, "symbols": symbols}, closes)
    bundle.update(facts=facts_and_receipts["facts"], tools=facts_and_receipts["tools"])
    for symbol in symbols:
        coverage["included"].append({
            "tool": "search_symbol", "symbol": symbol, "selection": "identity", "count": 1,
            "first": case["cutoff"], "last": case["cutoff"],
        })
    return bundle
