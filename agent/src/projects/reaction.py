"""Align versioned information with the first later exchange mark before running Lab statistics."""

from datetime import date, timedelta
from typing import Literal
import json
import math
from pydantic import Field
from .thesis_case import _Model, Text
from .thesis_review import instant
from .updates import _subject


class Mark(_Model):
    day: Text
    asset: float
    benchmark: float
    suspended: bool = False
    at: str = ""


class Window(_Model):
    instrument: Text
    benchmark: Text
    source: Text = Field(description="Source for supplied return bars. For a get_market_data receipt, omit source and bars and pass its JSON _result_file.sha256 as market_result instead.")
    revisions: list[Text] = Field(min_length=1, max_length=100, description="Dated event revisions: news-editions, call-guidance, call-stream, consensus-history, ownership, or quarter-material. A filing-section or financial-facts source alone is not an event revision.")
    as_of: Text = Field(description="Study evaluation cutoff as an ISO timestamp with offset, covering the latest observed bar. This is not the event publication time; event times come from revisions and clock.")
    clock: Literal["published", "received"]
    frequency: Literal["daily", "intraday"] = "daily"
    model: Literal["market_adjusted"] = Field(default="market_adjusted", description="Fixed normal-return method: alpha=0, beta=1, AR=asset minus benchmark return. This research interface does not fit an OLS market model.")
    bars: list[Mark] = Field(min_length=1, max_length=1000, description="Observed paired returns, not prices or placeholder zeros. For complete daily prices use market_result so the host derives both series.")
    estimation: int = Field(default=40, ge=30, le=500, description="Pre-event return window required by the event-study engine. This wrapper fixes market_adjusted (alpha=0,beta=1); it does not fit an OLS market model.")
    horizon: int = Field(default=1, ge=1, le=30)


def materialize(data, run_dir, roots):
    """Build paired daily returns from one verified market-result receipt.

    Args:
        data: Event study fields with instrument, benchmark and market_result.
        run_dir: Current run holding the verified result.
        roots: Authorized host file roots.

    Returns:
        Event study input with aligned, consecutive daily returns and provenance.
    """
    from datetime import date, timedelta
    from .market_input import materialize as daily_result
    from src.paper.calendar import next_session
    from src.paper.prices import normalize

    if data.get("frequency", "daily") != "daily":
        raise ValueError("A daily market_result supports frequency=daily only.")
    instrument, benchmark = data.get("instrument"), data.get("benchmark")
    if not instrument or not benchmark or instrument == benchmark:
        raise ValueError("Choose distinct instrument and benchmark symbols from the same result.")
    symbol, market = normalize(instrument)
    index, index_market = normalize(benchmark)
    if (symbol, index) != (instrument, benchmark) or market != index_market:
        raise ValueError("For a daily receipt choose qualified instrument and benchmark in the same market.")
    result = daily_result("event-reaction/v1", data, run_dir, roots)
    series = {s: {} for s in (symbol, index)}
    for row in result["bars"]:
        if row["symbol"] not in series:
            raise ValueError("Fetch only the selected instrument and benchmark in one complete daily result.")
        series[row["symbol"]][row["day"]] = row["close"]
    if set(series[symbol]) != set(series[index]) or len(series[symbol]) < 2:
        raise ValueError("Instrument and benchmark need the same complete daily sessions, including a prior close.")
    days = sorted(series[symbol])
    returns = []
    for prior, current in zip(days, days[1:]):
        if next_session(market, date.fromisoformat(prior) + timedelta(days=1)).day.isoformat() != current:
            raise ValueError("Missing exchange sessions. Fetch complete consecutive daily bars before the study.")
        returns.append(dict(day=current, asset=series[symbol][current] / series[symbol][prior] - 1,
                            benchmark=series[index][current] / series[index][prior] - 1))
    result["bars"] = returns
    return result


def events(store, idea, refs, symbol, clock, cutoff):
    """Keep only one visible revision per issuer/source/event cluster."""
    for ref in set(refs):
        rev = store.get_revision(ref)
        if not rev or rev.project_id != idea.project_id:
            raise ValueError("unknown event revision")
        doc = json.loads(rev.content)
        d = doc["input"]
        if d.get("instrument") != symbol:
            raise ValueError("event identity mismatch")
        if rev.schema == "call-stream/v1":
            records = [
                (p["event"] + ":" + p["locator"], p["revision"], p["published"], p["retrieved"])
                for p in doc["result"]["history"]
                if p.get("alert")
            ]
        elif rev.schema == "call-guidance/v1":
            usable = {r["index"] for r in doc["result"]["rows"]
                      if r.get("reader_check") in (None, "provided_excerpt", "verified")}
            records = [
                (p["event"], p["revision"], p["published"], p["retrieved"])
                for i, p in enumerate(d["passages"])
                if p["role"] == "management" and i in usable
            ]
        elif rev.schema == "news-editions/v1":
            records = [
                (d["source"] + ":" + d["event"], p["version"], p["published"], p["received"])
                for p in doc["result"]["editions"]
            ]
        elif rev.schema == "ownership/v1":
            records = [
                (p.get("replaces") or p["accession"], p["accession"], p["published"], p["received"])
                for p in d["filings"]
            ]
        elif rev.schema == "consensus-history/v1":
            records = [
                (d["source"] + ":" + p["vintage"], p["vintage"], p.get("published"), p.get("retrieved"))
                for p in d["rows"]
            ]
        elif rev.schema == "quarter-material/v1":
            records = [
                (d["period_end"] + ":" + p["kind"], p["version"], p["published"], p["received"])
                for p in doc["result"]["materials"]
            ]
        else:
            raise ValueError(
                f"Revision {ref} ({rev.schema}) is source material, not a dated event record. "
                "Select a news-editions, call-guidance, call-stream, consensus-history, ownership "
                "or quarter-material revision carrying the event publication/receipt clocks."
            )
        for event, version, pub, receipt in records:
            row = dict(event=event, version=version, revision=ref, published=pub, received=receipt)
            try:
                at = instant(row[clock])
            except (TypeError, ValueError, AttributeError):
                yield dict(row, reason="unknown_precision")
                continue
            yield dict(row, at=at.isoformat(), reason="future" if at > cutoff else None)


def study(store, idea, data):
    from src.paper.prices import normalize
    from src.paper.calendar import session, next_session, local_day
    from src.quantlib.eventstudy import event_study
    import pandas as pd

    d = Window.model_validate(data)
    _subject(idea, d.instrument)
    symbol, market = normalize(d.instrument)
    if symbol != d.instrument:
        raise ValueError("use a qualified listing")
    cutoff = instant(d.as_of)
    bars = {}
    suspended = set()
    for b in d.bars:
        day = date.fromisoformat(b.day)
        s = session(market, day)
        if not s or not s.scheduled:
            raise ValueError("non-session")
        stamp = s.closes if d.frequency == "daily" else instant(b.at)
        if stamp in bars or not s.opens <= stamp <= s.closes:
            raise ValueError(f"Duplicate or out-of-session return mark for {b.day}; use one mark inside the exchange session.")
        if stamp > cutoff:
            raise ValueError(
                f"Return mark {stamp.isoformat()} is later than study as_of={d.as_of}. "
                "Use the actual study evaluation cutoff covering the observed return window; "
                "the event publication/receipt time is read separately from revisions via clock. "
                "For get_market_data pass market_result=_result_file.sha256, not a hash inside source."
            )
        bars[stamp] = b
        if b.suspended:
            suspended.add(day)
    rows = list(events(store, idea, d.revisions, symbol, d.clock, cutoff))
    chosen = {}
    for r in sorted(rows, key=lambda r: (r.get("at", ""), r["version"])):
        if r["reason"]:
            continue
        if r["event"] in chosen:
            chosen[r["event"]]["reason"] = "superseded"
        chosen[r["event"]] = r
    index = sorted(t for t, b in bars.items() if not b.suspended)
    samples = []
    for r in chosen.values():
        at = instant(r["at"])
        day = local_day(market, at)
        s = session(market, day)
        if not s or not s.scheduled or at >= s.closes:
            s = next_session(market, day + timedelta(days=1))
        while s.day in suspended:
            s = next_session(market, s.day + timedelta(days=1))
        entry = s if at < s.opens else next_session(market, s.day + timedelta(days=1))
        while entry.day in suspended:
            entry = next_session(market, entry.day)
        mark = next((t for t in index if at < t <= s.closes and t >= s.opens), None)
        r.update(entry=entry.opens.isoformat(), reaction=mark and mark.isoformat(), partial=s.opens <= at < s.closes)
        if not mark:
            r["reason"] = "missing_price"
        else:
            samples.append((symbol, mark))
    result = dict(
        rows=rows, samples=0, benchmark=d.benchmark, clock=d.clock, frequency=d.frequency,
        model=d.model, alpha=0.0, beta=1.0, estimation=d.estimation, horizon=d.horizon,
        definition="AR = asset return - benchmark return; CAR is the arithmetic sum of AR. No OLS alpha/beta is fitted.",
    )
    if not samples:
        return result
    try:
        report = event_study(
            pd.DataFrame({symbol: [bars[t].asset for t in index]}, index=pd.DatetimeIndex(index)),
            pd.Series([bars[t].benchmark for t in index], index=pd.DatetimeIndex(index)),
            samples,
            event_window=(0, d.horizon - 1),
            estimation_window=d.estimation,
            estimation_gap=0,
            model=d.model,
        )
    except ValueError as exc:
        result["reason"] = str(exc)
        return result
    for r in chosen.values():
        if not r.get("reaction"):
            continue
        event = next((e for e in report.events if pd.Timestamp(e.event_date) == pd.Timestamp(r["reaction"])), None)
        if event:
            r.update(car=event.car, abnormal=event.abnormal_returns.tolist())
        else:
            r["reason"] = next(
                (msg for _, stamp, msg in report.dropped if pd.Timestamp(stamp) == pd.Timestamp(r["reaction"])),
                "excluded",
            )
    return dict(
        result,
        samples=len(report.events),
        overlap=[str(v) for v in report.shared_event_dates],
        distribution=[float(v.car) for v in report.events],
        caar=report.caar_total,
        p_value=report.t_p_value if math.isfinite(report.t_p_value) else None,
    )
