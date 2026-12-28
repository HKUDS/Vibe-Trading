"""Owner-scoped incremental sources for immutable history-panel revisions."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
import csv
import json
from typing import Literal
from pydantic import Field
from .panel import Record, Panel, Part, PANEL, PART, read, resolve
from .thesis_case import Text, _Model, write, _ref
from .thesis_review import instant
from src.paper.calendar import session

FEED = "panel-feed/v1"
_result = ContextVar("feed_result")


class Feed(_Model):
    panel: Text
    directory: bool = False
    history: str = ""
    yahoo_native: str = ""
    parts: list[Text] = Field(default_factory=list, max_length=200)
    sources: dict[Text, Text] = Field(default_factory=dict)
    missing: Literal["hold", "pause", "exclude"] = "hold"
    event_sessions: int = Field(default=1, ge=1, le=250)
    event_mode: Literal["state", "pulse"] = "pulse"
    freshness: dict[Text, int] = Field(default_factory=dict)
    metrics: dict[Text, Text] = Field(default_factory=dict)
    through: str = ""


def local(store, idea):
    folder = store.project_dir(idea.project_id) / "panel-imports"
    if folder.is_symlink():
        raise ValueError("choose an ordinary project directory")
    folder.mkdir(exist_ok=True)
    for path in sorted(folder.glob("*.csv")):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8_000_000:
            raise ValueError("use ordinary panel CSV files")
        with path.open(encoding="utf-8-sig") as stream:
            for row in csv.DictReader(stream):
                for key in ("action", "listing", "change"):
                    if row.get(key):
                        row[key] = json.loads(row[key])
                yield Record.model_validate({k: v for k, v in row.items() if v}, strict=False)


def _provenance_for_day(entries, day):
    """Resolve one bar to its chunk provenance by date range.

    A page may contain several chunks for one ticker (e.g. from different
    providers); using the first entry for every row silently mislabels the
    rest. Overlapping chunks that agree on the validated metadata are
    interchangeable, but a missing or conflicting match must fail closed
    instead of falling back to the first provider.
    """
    matches = [
        entry
        for entry in entries
        if entry.get("start_date")
        and entry.get("end_date")
        and str(entry["start_date"])[:10] <= day <= str(entry["end_date"])[:10]
    ]
    if not matches:
        raise ValueError("history row has no matching chunk provenance")
    keys = ("source", "quote_currency", "volume_unit", "adjustment")
    first = matches[0]
    if any(tuple(entry.get(key) for key in keys) != tuple(first.get(key) for key in keys) for entry in matches[1:]):
        raise ValueError("history row matches conflicting chunk provenance")
    return first


def history(job, ids, clock, at):
    from src.data_gateway.history_store import get_history_store

    service = get_history_store()
    offset = 0
    while offset is not None:
        page = service.read(job, offset)
        if page["interval"].lower() not in ("1d", "daily", "day") or clock != "published":
            raise ValueError("gateway backfills require daily published reconstruction")
        for v in page["rows"]:
            ticker = v["symbol"]
            day = v["time"][:10]
            info = _provenance_for_day(page["provenance"].get(ticker) or [], day)
            if (
                info.get("quote_currency") != "USD"
                or info.get("volume_unit") != "shares"
                or not info.get("source")
                or ticker not in ids
                or not ticker.endswith(".US")
                or info.get("adjustment") not in ("none", "raw", "unadjusted")
            ):
                raise ValueError("use raw US history with pinned identity")
            stamp = session("us", date.fromisoformat(day)).closes.isoformat()
            yield Record(
                kind="bar",
                security=ids[ticker],
                symbol=ticker,
                source=str(info["source"]),
                day=day,
                version=job,
                published=stamp,
                received=at.isoformat(),
                volume=int(v["volume"]) if v.get("volume") is not None and v["volume"] == int(v["volume"]) else None,
                **{k: v[k] for k in ("open", "high", "low", "close")},
            )
        offset = page["next_offset"]


def quotes(symbol, items, clock, at, through):
    """Fetch native closes only for the explicitly selected listing, after its last bar."""
    from datetime import timedelta
    from src.paper.prices import last_completed_day, normalize
    from src.paper.corporate import yahoo_history

    bars = [r for r in items if r.symbol == symbol and r.kind == "bar"]
    if not bars or normalize(symbol) != (symbol, "us") or clock != "published":
        raise ValueError("choose a pinned US listing and a published reconstruction")
    last = max(bars, key=lambda v: v.day)
    start = date.fromisoformat(last.day) + timedelta(days=1)
    end = last_completed_day("us", at)
    if through:
        end = min(end, date.fromisoformat(through))
    if start > end:
        return
    prices, events = yahoo_history(symbol, "us", start, end, at)
    if events:
        raise ValueError("verify intervening corporate actions and import the matching native rows")
    for day, bar in sorted(prices.items()):
        current = session("us", day)
        if not current or current.closes > at or bar.volume != int(bar.volume):
            raise ValueError("check session and share units")
        yield Record(
            kind="bar",
            security=last.security,
            symbol=symbol,
            source=bar.source,
            day=str(day),
            version=bar.source + "-" + str(day),
            published=current.closes.isoformat(),
            received=at.isoformat(),
            open=round(float(bar.open), 8),
            close=round(float(bar.close), 8),
            high=round(float(bar.high), 8),
            low=round(float(bar.low), 8),
            volume=int(bar.volume),
        )


def records(store, idea, refs):
    for ref in refs:
        yield from Part.model_validate(read(store, idea, ref, PART)["input"]).records


def refresh(store, idea, d, prior, source, at):
    base = prior.get("panel", d.panel)
    doc = read(store, idea, base, PANEL)
    p = Panel.model_validate(doc["input"])
    if any(n < 0 for n in d.freshness.values()):
        raise ValueError("negative validity")
    items = list(records(store, idea, p.parts))
    ids = {v.symbol: v.security for v in items}
    if any(v.security != ids[v.symbol] for v in items):
        raise ValueError("resolve reused tickers")

    def key(v):
        return (
            (v.security, v.kind, v.day)
            if v.kind == "bar"
            else (v.security, v.kind, v.day, v.metric, v.period, v.source, v.version, v.published)
        )

    seen = {key(v): v for v in items}
    incoming = list(records(store, idea, d.parts))
    if d.directory:
        incoming.extend(local(store, idea))
    if d.history:
        incoming.extend(history(d.history, ids, p.clock, at))
    if d.yahoo_native:
        incoming.extend(quotes(d.yahoo_native, items, p.clock, at, d.through))
    changed = []
    for v in incoming:
        allowed = d.sources.get(v.metric or v.kind)
        if allowed and allowed != v.source:
            raise ValueError("source changed: " + v.kind)
        if v.symbol in ids and ids[v.symbol] != v.security:
            raise ValueError("changed security")
        if instant(v.received) > at:
            continue
        prev = seen.get(key(v))
        if prev:
            if v.model_dump(exclude={"received"}) != prev.model_dump(exclude={"received"}):
                raise ValueError("conflicting edition, supply a distinct correction")
            continue
        seen[key(v)] = v
        ids[v.symbol] = v.security
        changed.append(v.model_dump(mode="json", exclude_none=True))
    config = dict(
        doc["input"],
        metrics=d.metrics or p.metrics,
        freshness=d.freshness,
        missing=d.missing,
        event_mode=d.event_mode,
        event_sessions=d.event_sessions,
    )
    if changed or Panel.model_validate(config) != p:
        # Re-use immutable material when the same preview is retried from
        # its original base. New generated IDs would change the panel digest.
        from .trained import digest

        existing = {}
        for note in store.list_notes(idea.project_id):
            if note.idea_id == idea.idea_id and note.schema in (PART, PANEL) and store.verify_revision(note):
                entry = json.loads(note.content)
                existing[note.schema, digest(entry["input"])] = note.revision_id

        def pin(schema, payload):
            ref = existing.get((schema, digest(payload)))
            if ref:
                return ref
            return write(store, idea, dict(schema=schema, input=payload), source)["revision"]

        parts = list(p.parts)
        if len(parts) + (len(changed) + 199) // 200 > 200:
            parts = []
            changed = [v.model_dump(mode="json", exclude_none=True) for v in seen.values()]
        for i in range(0, len(changed), 200):
            parts.append(pin(PART, dict(records=changed[i : i + 200])))
        config.update(parts=parts, previous=base if Panel.model_validate(config) == p else "")
        base = pin(PANEL, config)
    elif prior and not d.through:
        return {
            k: prior[k]
            for k in ("panel", "cursor", "rows", "late", "changed", "coverage", "missing", "version", "sources")
        }
    final, rows = resolve(store, idea, base)
    cursor = final["result"]["end"]
    expected = d.through or cursor
    last = {r["symbol"]: r for r in rows if r["day"] <= expected}
    trading = session("us", date.fromisoformat(expected))
    out = []
    for sym in sorted(ids):
        r = last.get(sym)
        gaps = ["bar"] if not r or r["day"] != expected else r["gaps"]
        status = "holiday" if not trading else d.missing if gaps else "suspended" if not r["volume"] else "ready"
        out.append(
            dict(
                symbol=sym,
                day=r and r["day"],
                status=status,
                gaps=gaps,
                fields={
                    k: dict(
                        day=v["day"],
                        known=v[p.clock],
                        source=v["source"],
                        version=v["version"],
                        status="missing"
                        if k in gaps
                        else "expired"
                        if k == "event" and v["value"] != r[k]
                        else "ready",
                    )
                    for k, v in r["provenance"].items()
                }
                if r
                else {},
            )
        )
    return dict(
        panel=base,
        cursor=cursor,
        rows=out,
        late=sum(v["day"] <= doc["result"]["end"] for v in changed),
        changed=len(changed),
        coverage=sum(v["status"] == "ready" for v in out) / len(out),
        missing=d.missing,
        version=final["result"]["version"],
        sources=d.sources,
    )


@contextmanager
def prepare(store, idea, data, source, at):
    prior = {}
    from .cadence import Control

    misplaced = (set(data) - set(Control.model_fields)) & set(Feed.model_fields)
    if misplaced:
        raise ValueError("panel-feed/v1 preview uses input={action:preview,rule:{panel:revision,directory:true,...}}. "
                         "Put feed settings under rule; keep scheduling controls outside it. Misplaced: "
                         + ", ".join(sorted(misplaced)))
    control = Control.model_validate(data)
    action = control.action
    if action == "preview" and control.previous:
        raise ValueError("new feed preview required")
    if action == "pause":
        yield
        return
    rule = data.get("rule")
    if action != "preview":
        prior = json.loads(_ref(store, idea, data["previous"], FEED).content)["result"]
        if (
            action == "enable"
            and (control.rule or prior["status"] not in ("preview", "paused"))
            or action == "tick"
            and prior["status"] != "enabled"
        ):
            raise ValueError("verify feed status")
        from .store import idea_definition_sha256

        if prior["definition"] != idea_definition_sha256(idea):
            raise ValueError("review changed strategy")
        rule = prior["rule"]
        if action == "update":
            raise ValueError("supply a successor preview for changed sources")
    d = Feed.model_validate(rule)
    if source != "user" and (d.directory or d.history or d.yahoo_native):
        raise ValueError("choose local sources as owner")
    token = _result.set(refresh(store, idea, d, prior, source, at))
    try:
        yield
    finally:
        _result.reset(token)


def evaluate(*args):
    return _result.get()
