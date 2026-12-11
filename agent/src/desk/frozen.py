"""Validate the availability of frozen replay rows."""

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

from src.tools.market_data_tool import _canonicalize_interval


_UTC = timezone.utc
_EASTERN = ZoneInfo("America/New_York")


def _at(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Frozen availability must be timezone-aware")
    return stamp.astimezone(_UTC)


@lru_cache(maxsize=512)
def _us_close(day: str) -> datetime:
    from src.data_gateway.calendars import schedule

    _, _, sessions = schedule("us_equity", day, day)
    if len(sessions) != 1:
        raise ValueError("Frozen US equity bar is outside an exchange session")
    return sessions.iloc[0]["close"].to_pydatetime()


def _bar_time(row: Mapping, source: str, interval: str) -> datetime:
    available = _at(row["available_at"])
    trade_date = row["trade_date"]
    start = datetime.fromisoformat(trade_date)
    start = start.replace(tzinfo=start.tzinfo or _UTC).astimezone(_UTC)
    if source == "sina" and interval == "1D":
        expected = _us_close(trade_date[:10])
    elif source == "okx" and interval in {"1H", "1D"}:
        if start.minute or start.second or start.microsecond or (interval == "1D" and start.hour):
            raise ValueError("Frozen OKX bar start is off its UTC interval grid")
        expected = start + (timedelta(hours=1) if interval == "1H" else timedelta(days=1))
    else:
        raise ValueError("Unsupported frozen market availability contract")
    if available != expected or start > expected:
        raise ValueError("Frozen bar availability differs from its close")
    return available


def _filing_time(row: Mapping) -> datetime:
    available = _at(row["available_at"])
    filed = datetime.strptime(row["filing_date"], "%Y-%m-%d").date()
    midnight = datetime.combine(filed, datetime.min.time(), tzinfo=_EASTERN)
    if accepted := row.get("accepted_at"):
        if available != _at(accepted) or available < midnight:
            raise ValueError("Frozen filing availability differs from acceptance")
    elif available != midnight + timedelta(days=1):
        raise ValueError("A filing without acceptance time requires the conservative next local midnight")
    return available


def _availability(
    tool: str, payload: Mapping, arguments: Mapping, *, market_contracts: frozenset[tuple[str, str]] = frozenset(),
) -> datetime | None:
    if tool == "get_market_data":
        provenance = payload.get("_provenance", {})
        interval = _canonicalize_interval(arguments.get("interval", "1D"))
        query = payload.get("_query")
        if query is not None and query["interval"] != interval:
            raise ValueError("Frozen market page interval differs from the request")
        symbols = {key for key in payload if not key.startswith("_") and key != "available_at"}
        if not symbols or not isinstance(provenance, Mapping) or provenance.keys() != symbols:
            raise ValueError("Frozen market pages require provenance for each returned symbol")
        stamps = []
        for symbol in symbols:
            source = provenance[symbol]["source"]
            if (source, interval) not in market_contracts or arguments.get("source", "auto") not in ("auto", source):
                raise ValueError("Frozen market source or interval differs from the handler contract")
            rows = payload[symbol]
            stamps.extend(_bar_time(row, source, interval) for row in (
                rows["data"] if isinstance(rows, Mapping) else rows
            ))
    elif tool == "get_sec_filings":
        data = payload["data"]
        # Passages are from a single filed document and inherit its availability.
        stamps = [_filing_time(data["filing"])] if "filing" in data else [_filing_time(row) for row in data["filings"]]
    elif tool == "get_macro_series":
        stamps = [_at(row["available_at"]) for row in payload["data"]["observations"]]
    elif tool == "search_symbol":
        # A signed, exact symbol lookup is catalog metadata, with a dated envelope.
        stamps = [_at(payload["available_at"])]
    else:
        def rows(value):
            if isinstance(value, Mapping):
                for item in value.values():
                    yield from rows(item)
            elif isinstance(value, (tuple, list)):
                for item in value:
                    if not isinstance(item, Mapping):
                        raise ValueError("Frozen list entries need row availability")
                    yield item
                    yield from rows(item)

        stamps = [_at(row["available_at"]) for row in rows(payload)] or [_at(payload["available_at"])]
    return max(stamps, default=None)
