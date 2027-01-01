"""Read-only market clocks, news and SEC filings for the home research panel."""

import asyncio
from threading import Lock
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
import json
import re
from time import monotonic
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backtest.engines._market_hooks import _detect_market
from src.api.security import require_auth
from src.data_gateway import calendars
from src.tools.stock_news_tool import StockNewsTool
from src.tools.symbol_search_tool import SymbolSearchTool

router = APIRouter(prefix="/api/market", dependencies=[Depends(require_auth)])
_ZONES = {
    "a_share": "Asia/Shanghai",
    "us_equity": "America/New_York",
    "hk_equity": "Asia/Hong_Kong",
    "crypto": "UTC",
}


def _loader_symbol(symbol):
    """Qualify bare US tickers for the public loaders while keeping the wire symbol."""
    return f"{symbol}.US" if symbol.isalpha() and _detect_market(symbol) == "us_equity" else symbol


@lru_cache(maxsize=12)
def _transitions(market, today):
    """Return local session changes through the next two weeks.

    Args:
        market: An equity market in the public sessions contract.
        today: Current local market date.

    Returns:
        Chronological changes and whether weekday estimates were needed.
    """
    zone = ZoneInfo(_ZONES[market])
    end = today + timedelta(days=14)
    changes = []
    if market == "a_share":
        from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar

        # Do not extend the vendor's precomputed holiday coverage into a new year.
        holidays = XSHGExchangeCalendar.precomputed_holidays()
        covered = holidays.min().year <= today.year <= holidays.max().year
        excluded = set(holidays.date)
        for offset in range((end - today).days + 1):
            day = today + timedelta(days=offset)
            if covered and day.year > holidays.max().year:
                break
            if day.weekday() < 5 and day not in excluded:
                for at, state in [
                    (time(9, 30), "open"),
                    (time(11, 30), "break"),
                    (time(13), "open"),
                    (time(15), "closed"),
                ]:
                    changes.append((datetime.combine(day, at, zone), state))
        return changes, not covered

    import pandas as pd

    _, _, frame = calendars.schedule(market, today.isoformat(), end.isoformat())
    for _, session in frame.iterrows():
        opening, closing = session["open"], session["close"]
        if market == "us_equity":
            day = opening.astimezone(zone).date()
            changes.append((datetime.combine(day, time(4), zone), "pre"))
        changes.append((opening, "open"))
        if pd.notna(session["break_start"]):
            changes.extend([(session["break_start"], "break"), (session["break_end"], "open")])
        if market == "us_equity":
            changes.extend([(closing, "post"), (closing + timedelta(hours=4), "closed")])
        else:
            changes.append((closing, "closed"))
    return changes, False


def _sessions(now):
    """Describe the current session and its next transition at a given instant."""
    rows = []
    for market, zone in _ZONES.items():
        local = now.astimezone(ZoneInfo(zone))
        state = "open" if market == "crypto" else "closed"
        next_change = None
        estimated = False
        if market != "crypto":
            try:
                transitions, estimated = _transitions(market, local.date())
            except (ImportError, ValueError, OverflowError):
                # Never turn missing calendar data into a closed session.
                continue
            for stamp, new_state in transitions:
                if stamp > local:
                    next_change = stamp.isoformat()
                    break
                state = new_state
        rows.append(
            dict(market=market, state=state, estimated=estimated, local_time=local.strftime("%H:%M"), timezone=zone, next_change=next_change)
        )
    return rows


@router.get("/sessions")
def market_sessions():
    """Return market-local clocks and session states without network access."""
    return {"sessions": _sessions(datetime.now(timezone.utc))}


def _headline(row, provider):
    """Project provider search hits onto a small plain-text news contract."""
    if not isinstance(row, dict):
        return None
    title, url = row.get("title"), row.get("url")
    if not isinstance(title, str) or not title.strip() or not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None
                or "\\" in url or any(c.isspace() or ord(c) < 32 for c in url)):
            return None
    except ValueError:
        return None
    try:
        stamp = datetime.strptime(row["published"], "%Y-%m-%d %H:%M:%S")
        zone = timezone.utc if provider == "yahoo" else ZoneInfo("Asia/Shanghai")
        published = stamp.replace(tzinfo=zone).astimezone(timezone.utc).isoformat()
    except (KeyError, TypeError, ValueError):
        published = None
    title = re.sub(r"</?em>", "", title, flags=re.I).strip()
    if not title:
        return None
    source = row.get("source")
    snippet = row.get("snippet")
    if isinstance(snippet, str):
        snippet = " ".join(re.sub(r"<[^>]{1,200}>", "", snippet).split())
    return dict(snippet=snippet[:300] if isinstance(snippet, str) and snippet and snippet != title else None,
                title=" ".join(title.split())[:500], url=url, published=published,
                source=source.strip()[:120] if isinstance(source, str) and source.strip() else parts.hostname)


@lru_cache(maxsize=96)
def _news(code, bucket):
    """Share successful searches within a short monotonic clock bucket."""
    try:
        result = json.loads(StockNewsTool().execute(
            scope="stock" if code else "global", code=code, limit=20))
        provider = result["source"]
        rows = result["data"]["articles"]
        if result["ok"] is not True or provider not in ("yahoo", "eastmoney") or not isinstance(rows, list):
            raise ValueError
        hits = filter(None, (_headline(row, provider) for row in rows))
        articles = {}
        for hit in sorted(hits, key=lambda a: a["published"] or "", reverse=True):
            articles.setdefault(hit["url"], hit)
        if rows and not articles:
            raise ValueError
    except Exception:
        raise HTTPException(502, "news_unavailable") from None
    return dict(source=provider, fetched_at=datetime.now(timezone.utc).isoformat(),
                articles=list(articles.values()))


@router.get("/news")
def market_news(symbol: str = Query("", max_length=40)):
    """Read the existing news tool without exposing provider diagnostics.

    Args:
        symbol: Exchange-qualified security, bare US ticker or empty for China news.

    Returns:
        Timestamped search results in descending publication order.

    Raises:
        HTTPException: Unsupported symbol or unavailable upstream feed.
    """
    code = _loader_symbol(symbol.strip().upper()) if symbol.strip() else ""
    if code and not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]*\.(US|HK|SA|SH|SZ|BJ)", code):
        raise HTTPException(422, "unsupported_news_symbol")
    return _news(code, int(monotonic() // 20))


@router.get("/filings")
def market_filings(symbol: str = Query(pattern=r"^[A-Z]{1,6}(\.US)?$")):
    """Return recent SEC financial and current reports, dated by filing day.

    Args:
        symbol: US ticker, optionally qualified with .US.

    Returns:
        Recent annual, quarterly and current report dates and original SEC documents.

    Raises:
        HTTPException: If EDGAR cannot serve the request.
    """
    from src.tools.sec_filings_tool import _parse_filings, cik_for, get_submissions

    try:
        cik = cik_for(symbol.removesuffix(".US"))
        if not cik:
            return {"filings": []}
        index = get_submissions(cik)
        filings = []
        for form in ("10-K", "10-Q", "8-K", "6-K", "20-F"):
            for row in _parse_filings(index, form, cik):
                stamp = row.get("filing_date")
                url = row.get("document_url") or ""
                if stamp and re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d+/[\w.-]+", url):
                    try:
                        day = date.fromisoformat(stamp)
                    except (TypeError, ValueError):
                        continue
                    filings.append({"form": form, "date": day.isoformat(), "url": url})
        return {"filings": sorted(filings, key=lambda row: row["date"], reverse=True)[:20]}
    except Exception:
        raise HTTPException(503, "SEC unavailable") from None


_voice_lock = Lock()


@lru_cache(maxsize=1)
def _speech_model():
    from faster_whisper import WhisperModel

    return WhisperModel("small", device="cpu", compute_type="int8", local_files_only=True, cpu_threads=4)


def _transcribe(pcm, language):
    import numpy as np

    if not _voice_lock.acquire(blocking=False):
        raise HTTPException(429, "Transcription busy")
    try:
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        segments, _ = _speech_model().transcribe(
            audio, language=language, beam_size=3, condition_on_previous_text=False, vad_filter=True
        )
        text = "".join(part.text for part in segments).strip()
        if text and language == "zh":
            from opencc import OpenCC

            text = OpenCC("t2s").convert(text)
        return text
    except (ImportError, RuntimeError, OSError, ValueError) as exc:
        raise HTTPException(503, "Install the voice extra and cache Whisper small on the server") from exc
    finally:
        _voice_lock.release()


@router.post("/transcribe")
async def transcribe_chart(request: Request, language: str = Query(pattern="^(en|zh|ja|ko|ar|es|de|pt|id|fa|tr)$")):
    """Decode one short voice query without saving or forwarding audio.

    Args:
        request: Mono 16 kHz signed little-endian PCM.
        language: Current UI language.

    Returns:
        Plain transcript for editing a chat draft or searching for an instrument.

    Raises:
        HTTPException: Invalid audio, busy worker or unavailable local model.
    """
    pcm = bytearray()
    async for chunk in request.stream():
        if len(pcm) + len(chunk) > 12 * 16000 * 2:
            raise HTTPException(413, "Recording exceeds 12 seconds")
        pcm.extend(chunk)
    if len(pcm) < 6400 or len(pcm) % 2:
        raise HTTPException(422, "Invalid or empty recording")
    return {"text": await asyncio.to_thread(_transcribe, pcm, language)}


@router.post("/symbols")
def chart_symbols(payload: dict[str, str]):
    """Find instruments for an explicitly submitted name or ticker.

    Args:
        payload: Editable search query.

    Returns:
        Only the display fields needed to choose a chart.

    Raises:
        HTTPException: Invalid query or unavailable symbol search.
    """
    query = payload.get("query", "").strip()
    if not 1 <= len(query) <= 64:
        raise HTTPException(422, "Expected a search term")
    try:
        result = json.loads(SymbolSearchTool().execute(query=query, limit=6))
        rows = result["data"]["candidates"]
        if result.get("ok") is False or not isinstance(rows, list):
            raise ValueError
        return {"results": [
            {key: row.get(key) for key in ("symbol", "name", "market", "exchange")}
            for row in rows[:6] if row.get("symbol")
        ]}
    except Exception:
        raise HTTPException(502, "symbol_search_unavailable") from None
