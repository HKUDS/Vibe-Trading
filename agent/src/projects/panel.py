"""Dated local panel assembled from immutable project parts and cited research."""

from contextvars import ContextVar
from collections import defaultdict, Counter
from datetime import date
import json
import re
from typing import Literal
from pydantic import Field
from src.factors.universe_history import Action
from src.portfolio.review_history import Listing, Change
from .thesis_case import _Model, Text, FACTS
from .thesis_review import instant
from .trained import digest

PART = "panel-part/v1"
PANEL = "history-panel/v1"
BAR_FIELDS = ("open", "high", "low", "close", "volume")
FIELDS = ("fundamental", "estimate", "event", "member", "month_end", "pre_estimate", "surprise")


class Record(_Model):
    kind: Literal["member", "bar", "fundamental", "estimate", "event", "action", "listing", "identity"]
    security: Text
    symbol: Text
    day: Text = Field(description=(
        "Exchange session for a bar. For membership use the first effective date "
        "supported by the source. The state persists forward, never backward. "
        "Record disclosure and receipt separately in published and received."
    ))
    source: Text
    published: Text
    received: Text
    version: Text
    sector: str = ""
    member: bool | None = None
    exit_return: float | None = Field(None, ge=-1)
    value: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    volume: int | None = None
    unit: str = ""
    period: str = ""
    metric: str = ""
    action: Action | None = None
    listing: Listing | None = None
    change: Change | None = None


class Part(_Model):
    records: list[Record] = Field(min_length=1, max_length=240)


class Panel(_Model):
    parts: list[Text] = Field(min_length=1, max_length=200)
    clock: Literal["received", "published"]
    source: Text
    membership: Literal["historical", "current"]
    event_sessions: int = Field(default=1, ge=1, le=250)
    event_mode: Literal["state", "pulse"] = "state"
    freshness: dict[Text, int] = Field(default_factory=dict)
    metrics: dict[Text, Text] = Field(default_factory=dict)
    missing: Literal["hold", "pause", "exclude"] = "hold"
    units: dict[Text, Text]
    revisions: list[Text] = Field(default_factory=list, max_length=100)
    metric: Text
    previous: str = ""


def part(store, idea, data):
    from src.paper.prices import normalize

    p = Part.model_validate(data)
    for v in p.records:
        if normalize(v.symbol)[0] != v.symbol or instant(v.published) > instant(v.received):
            raise ValueError("check listing and receipt")
        date.fromisoformat(v.day)
        if v.kind == "listing":
            if not v.listing or (v.listing.symbol, v.listing.security, str(v.listing.start)) != (v.symbol, v.security, v.day):
                raise ValueError("pin matching sourced listing intervals")
        elif v.kind == "identity":
            if not v.change or v.change.before != v.symbol or str(v.change.day) != v.day:
                raise ValueError("pin matching native identity changes")
        elif v.kind == "action":
            if not v.action or (v.action.symbol, v.action.day) != (v.symbol, v.day):
                raise ValueError("pin native action terms with the same listing and effective day")
        elif v.kind == "bar":
            if (
                not all(n and n > 0 for n in (v.open, v.high, v.low, v.close))
                or v.volume is None
                or v.volume < 0
                or v.low > min(v.open, v.close)
                or v.high < max(v.open, v.close)
            ):
                raise ValueError("invalid raw bar")
        elif v.kind == "member":
            if v.member is None or v.member and not v.sector:
                raise ValueError("provide membership and sector. For a verified member use sector='unknown' "
                                 "when its historical sector is unverified. Do not backfill a current sector.")
        elif not v.unit:
            raise ValueError("freeze field units")
        if any(value is not None and v.kind != kind for kind, value in
               (("listing", v.listing), ("identity", v.change), ("action", v.action))):
            raise ValueError("native action or identity payload requires its matching record kind")
    return dict(version=digest(data), count=len(p.records))


def listing_history(records, bars):
    """Validate explicitly sourced intervals with the existing identity service."""
    from .thesis_review import instant
    from src.portfolio.review_history import History, history

    listings = [v for v in records if v.kind == "listing"]
    changes = [v for v in records if v.kind == "identity"]
    if not listings and not changes:
        return {}
    for v in [*listings, *changes]:
        if instant(v.published) > instant(v.received):
            raise ValueError("identity receipt precedes publication")
    for i, current in enumerate(listings):
        if not current.listing:
            raise ValueError("supply a sourced listing interval")
        if any(v.symbol == current.symbol and v.security != current.security
               and max(v.listing.start, current.listing.start) <= min(v.listing.end, current.listing.end)
               for v in listings[:i]):
            raise ValueError("ambiguous listing interval for a reused ticker")
    for security in {v.security for v in [*listings, *changes]}:
        selected = [v for v in listings if v.security == security]
        dates = [day for (name, day) in bars if name == security]
        if not dates or not selected or any(not v.listing for v in selected):
            raise ValueError("supply effective listing intervals and raw bars for the same security")
        from src.paper.prices import normalize
        currency = {"us": "USD", "cn_a": "CNY", "hk": "HKD"}.get(normalize(selected[0].symbol)[1])
        case = History.model_validate(dict(security=security, currency=currency, source="pinned panel identities",
            through=max(dates), adjustment="raw", listings=[v.listing.model_dump() for v in selected],
            changes=[v.change.model_dump() for v in changes if v.security == security and v.change]), strict=False)
        history(case, None)
        for (name, day), bar in bars.items():
            if name == security and len([v for v in selected if v.listing.symbol == bar.symbol
                                        and str(v.listing.start) <= day <= str(v.listing.end)]) != 1:
                raise ValueError("listing not effective for raw panel bar")
    return dict(listings=[v.model_dump(mode="json", exclude_none=True) for v in listings],
                identity_changes=[dict(v.model_dump(mode="json", exclude_none=True, exclude={"change"}),
                                       **v.change.model_dump(mode="json")) for v in changes])


def _version(data, rows, actions, identities):
    return digest([data, rows, actions, identities] if actions or identities else [data, rows])


def corporate_actions(records, bars):
    """Audit sourced native terms without inventing a bar on a closed listing.

    Args:
        records: Immutable panel observations, including native company actions.
        bars: Actual bars indexed by stable security and exchange day.

    Returns:
        Dated terms with the last observed price and both knowledge clocks.
    """
    from src.paper.calendar import next_session
    from src.paper.prices import normalize
    from datetime import timedelta

    entries = [v for v in records if v.kind == "action"]
    if len(entries) > 500 or len({(v.security, v.day) for v in entries}) != len(entries):
        raise ValueError("use at most 500 unambiguous native actions; preserve corrected versions in a successor panel")
    result = []
    for record in entries:
        terms = record.action
        if not terms or (terms.symbol, terms.day) != (record.symbol, record.day):
            raise ValueError("check native action listing and effective day")
        if instant(record.published) > instant(record.received):
            raise ValueError("action receipt precedes publication")
        before = sorted((bar for (security, day), bar in bars.items()
                         if security == record.security and day < record.day), key=lambda bar: bar.day)
        if not before or before[-1].symbol != record.symbol:
            raise ValueError("supply a raw reference bar for this security and effective listing")
        last = before[-1]
        market = normalize(record.symbol)[1]
        cutoff = next_session(market, date.fromisoformat(record.day)).closes
        if terms.delist and any(security == record.security and day >= record.day for security, day in bars):
            raise ValueError("activity after sourced delisting; do not join a reused ticker to the retired security")
        adjacent = next_session(market, date.fromisoformat(last.day) + timedelta(days=1)).day.isoformat() == record.day
        row = dict(record.model_dump(exclude_none=True, exclude={"action"}),
                   **terms.model_dump(mode="json"),
                   last_day=last.day, last_close=last.close, reference_source=last.source,
                   published_visible=instant(record.published) <= cutoff,
                   received_visible=instant(record.received) <= cutoff,
                   exit_return=float(terms.cash) / last.close - 1 if terms.delist and adjacent else None,
                   status="cash_consideration" if terms.delist and adjacent else "unknown_reference_close"
                   if terms.delist else "native_action",
                   return_basis="gross_terms", settlement="receipt_unverified",
                   execution="requires_native_action_replay")
        result.append(row)
    return sorted(result, key=lambda row: (row["day"], row["security"]))


def execution_compatible(panel, symbols=None):
    """Keep a research-only action audit out of consumers lacking cash settlement."""
    if symbols is not None:
        symbols = {symbols} if isinstance(symbols, str) else set(symbols)
    actions = panel["result"].get("corporate_actions", [])
    if any(symbols is None or row["symbol"] in symbols for row in actions):
        raise ValueError("native corporate-action replay required for this listing. "
                         "Keep the research panel read-only; use the existing raw-action backtest/Paper path, "
                         "or select a separate action-free panel. Do not substitute a zero or invented terminal quote.")
    if any(symbols is None or symbols & {row["before"], row["after"]}
           for row in panel["result"].get("identity_changes", [])):
        raise ValueError("native identity-change replay required. Keep the sourced history read-only, "
                         "or select an unchanged listing window; do not silently rewrite the historical ticker.")


def read(store, idea, revision, schema):
    ref = store.get_revision(revision)
    if not ref or ref.project_id != idea.project_id or ref.schema != schema:
        raise ValueError("choose a pinned source from this project")
    return json.loads(ref.content)


def observations(store, idea, p, ids):
    from .reaction import events
    from datetime import datetime, UTC

    for ref in p.revisions:
        rev = store.get_revision(ref)
        if not rev or rev.project_id != idea.project_id:
            raise ValueError("unavailable evidence")
        doc = json.loads(rev.content)
        entry = doc.get("input", doc)
        ticker = entry.get("subject", entry.get("instrument"))
        if rev.schema == "evidence-grid/v1":
            for cell in doc["result"]["rows"]:
                instrument = cell["symbol"]
                if cell["status"] != "verified" or len(ids.get(instrument, set())) != 1:
                    continue
                if not cell["answer"]:
                    continue
                evidence = [v for v in cell["evidence"] if v["quote"] in cell["answer"]]
                at = max((v.get("published") or entry["as_of"] for v in evidence), key=instant, default=entry["as_of"])
                received = max(
                    (v.get("received") or entry["as_of"] for v in evidence), key=instant, default=entry["as_of"]
                )
                yield Record(
                    kind="event",
                    security=next(iter(ids[instrument])),
                    symbol=instrument,
                    day=str(instant(at).date()),
                    source=ref,
                    published=at,
                    received=received,
                    version=cell["key"],
                    value=1.0,
                    unit="flag",
                    period=cell["question"],
                )
            continue
        if len(ids.get(ticker, set())) != 1:
            raise ValueError("resolve historical security identity first")
        security = next(iter(ids[ticker]))

        def row(kind, pub, receipt, version, value, unit, period, metric=None):
            return Record(
                kind=kind,
                security=security,
                symbol=ticker,
                day=str(instant(pub).date()),
                source=ref,
                published=pub,
                received=receipt,
                version=version,
                value=value,
                unit=unit,
                period=period,
                metric=metric or entry.get("metric", p.metric),
            )

        if rev.schema == FACTS:
            sources = {r["id"]: r for r in entry["sources"]}
            for v in entry["facts"]:
                if v["metric"] in {p.metric, *p.metrics} and v["verification_status"] == "verified":
                    src = sources[v["source_id"]]
                    if not src.get("available_at") or not src.get("retrieved_at"):
                        raise ValueError("historical features require exact release and receipt instants. "
                                         "Use date-only evidence for disclosure comparisons instead.")
                    yield row(
                        "fundamental",
                        src["available_at"],
                        src["retrieved_at"],
                        ref,
                        float(v["value"]),
                        v["unit"],
                        v.get("period_end") or v["as_of_date"],
                        v["metric"],
                    )
        elif rev.schema == "consensus-history/v1":
            for v in entry["rows"]:
                if v.get("published") and v.get("retrieved") and v.get("value") is not None:
                    yield row(
                        "estimate",
                        v["published"],
                        v["retrieved"],
                        v["vintage"],
                        v["value"],
                        entry["unit"],
                        entry["period_end"],
                    )
        else:
            for v in events(store, idea, [ref], ticker, p.clock, datetime.now(UTC)):
                if v.get("published") and v.get("received"):
                    yield row("event", v["published"], v["received"], v["version"], 1.0, "flag", v["event"])


def _latest_period(items):
    """Keep restatements within the latest comparable fiscal period."""
    if len(items) < 2:
        return items
    try:
        periods = [date.fromisoformat(item[-1].period) for item in items]
    except ValueError:
        # Legacy local panels also allow free-form labels without an ordering.
        return items
    end = max(periods)
    return [item for item, period in zip(items, periods) if period == end]


def _edition_changes(records, bars, panel):
    """Audit revisions on both clocks without changing the investable rows."""
    from src.paper.calendar import session
    from src.paper.prices import normalize

    series = defaultdict(list)
    days = defaultdict(list)
    for record in records:
        if record.kind not in {"fundamental", "estimate"} or not record.period:
            continue
        key = (record.security, record.kind, record.metric or panel.metric, record.unit, record.period)
        series[key].append(record)
    for (security, day), bar in bars.items():
        market = normalize(bar.symbol)[1]
        days[security].append((day, session(market, date.fromisoformat(day)).closes))
    changes = []
    for (security, kind, metric, unit, period), entries in series.items():
        if len(entries) < 2:
            continue
        ordered = sorted(entries, key=lambda v: (instant(v.published), instant(v.received)))
        for prior, revised in zip(ordered, ordered[1:]):
            if instant(prior.published) >= instant(revised.published):
                continue
            visible = next(((day, close) for day, close in sorted(days[security])
                            if day >= revised.day and instant(revised.published) <= close), None)
            if not visible:
                continue
            day, close = visible
            known = [v for v in ordered if v.day <= day and instant(v.received) <= close]
            local = known[-1] if known else None
            changes.append(dict(symbol=revised.symbol, security=security, kind=kind, metric=metric, unit=unit,
                                period=period, day=day, published=revised.published, received=revised.received,
                                previous=prior.version, prior=prior.value, version=revised.version, value=revised.value,
                                local_value=local.value if local else None, local_version=local.version if local else None,
                                source=revised.source))
    return sorted(changes, key=lambda r: (r["day"], r["symbol"], r["metric"]))


def build(store, idea, p, *, period_order=True, audit=None, actions=None, identities=None):
    from src.paper.calendar import session, next_session
    from src.paper.prices import normalize
    from datetime import timedelta

    if len(set(p.parts)) != len(p.parts):
        raise ValueError("duplicate part")
    records = [v for ref in p.parts for v in Part.model_validate(read(store, idea, ref, PART)["input"]).records]
    ids = defaultdict(set)
    for v in records:
        ids[v.symbol].add(v.security)
    records.extend(observations(store, idea, p, ids))
    grouped = defaultdict(lambda: defaultdict(list))
    bars = {}
    for v in records:
        if v.kind in {"action", "listing", "identity"}:
            continue
        pub = instant(v.published)
        at = instant(getattr(v, p.clock))
        if v.kind == "bar":
            k = v.security, v.day
            if k in bars:
                raise ValueError("duplicate raw bar")
            bars[k] = v
        else:
            if v.kind != "member" and v.unit != (p.metrics.get(v.metric) or p.units.get(v.kind)):
                raise ValueError("field unit mismatch")
            grouped[v.security][v.kind].append((v.day, pub, at, v))
    native = corporate_actions(records, bars)
    if actions is not None:
        actions.extend(native)
    identity = listing_history(records, bars)
    if identities is not None:
        identities.update(identity)
    listing_records = defaultdict(list)
    for v in records:
        if v.kind == "listing":
            listing_records[v.security].append(v)
    rows = []
    seen = set()
    for (security, day), bar in sorted(bars.items(), key=lambda i: (i[0][1], i[0][0])):
        _, market = normalize(bar.symbol)
        stamp = date.fromisoformat(day)
        s = session(market, stamp)
        if not s or not s.scheduled or (bar.symbol, day) in seen:
            raise ValueError("ambiguous listing or non-session")
        seen.add((bar.symbol, day))
        cutoff = s.closes
        if instant(getattr(bar, p.clock)) > cutoff:
            raise ValueError("late bar for decision")
        row = dict(
            security=security,
            symbol=bar.symbol,
            day=day,
            at=cutoff.isoformat(),
            month_end=float(next_session(market, stamp + timedelta(days=1)).day.month != stamp.month),
            gaps=[],
            provenance={},
            **{k: getattr(bar, k) for k in ("open", "high", "low", "close", "volume")},
        )
        applicable = [v for v in listing_records[security] if v.symbol == bar.symbol
                      and str(v.listing.start) <= day <= str(v.listing.end)]
        if applicable:
            listing = applicable[0]
            if instant(getattr(listing, p.clock)) <= cutoff:
                row["provenance"]["listing"] = listing.model_dump(mode="json", exclude_none=True)
            else:
                row["gaps"].append("listing")
        for kind in FIELDS[:4]:
            choices = [
                item
                for item in grouped[security][kind]
                if item[0] <= day
                and item[2] <= cutoff
                and (kind not in ("estimate", "fundamental") or (item[3].metric or p.metric) == p.metric)
            ]
            if not choices:
                row["gaps"].append(kind)
                row[kind] = None
                continue
            if kind == "fundamental" and period_order:
                choices = _latest_period(choices)
            choices.sort(key=lambda item: item[:3])
            v = choices[-1][-1]
            if (
                len(choices) > 1
                and choices[-2][:3] == choices[-1][:3]
                and v != choices[-2][-1]
                and not (kind == "event" and v.value == choices[-2][-1].value)
            ):
                raise ValueError("ambiguous edition")
            row["provenance"][kind] = v.model_dump(exclude_none=True)
            if kind == "member":
                if v.symbol != bar.symbol:
                    raise ValueError("listing not effective")
                row.update(member=float(v.member), sector=v.sector, exit_return=v.exit_return if day == v.day else None)
                if not v.member and day == v.day and v.exit_return is None:
                    row["gaps"].append("exit_return")
            else:
                row[kind] = v.value
                if v.value is None:
                    row["gaps"].append(kind)
        for name, unit in p.metrics.items():
            reserved = set(Record.model_fields) - {"action", "listing", "change"}
            if name in row or name in FIELDS or name in reserved or name == "listing" and identity:
                raise ValueError("reserved metric")
            items = [
                v
                for v in grouped[security]["fundamental"]
                if v[0] <= day and v[2] <= cutoff and v[-1].metric == name and v[-1].unit == unit
            ]
            if period_order:
                items = _latest_period(items)
            items.sort(key=lambda t: t[:3])
            if len(items) > 1 and items[-1][:3] == items[-2][:3]:
                raise ValueError("ambiguous metric")
            row[name] = items[-1][-1].value if items else None
            if items:
                row["provenance"][name] = items[-1][-1].model_dump(exclude_none=True)
            if row[name] is None:
                row["gaps"].append(name)
        for k, v in row["provenance"].items():
            age = (stamp - date.fromisoformat(v["day"])).days
            if k in p.freshness and age > p.freshness[k]:
                row[k] = None
                row["gaps"].append(k)
            elif k == "event" and p.event_mode == "pulse":
                when = instant(v[p.clock])
                first = next_session(market, max(when.astimezone(s.closes.tzinfo).date(), date.fromisoformat(v["day"])))
                if first.closes < when:
                    first = next_session(market, first.day + timedelta(days=1))
                for _ in range(p.event_sessions - 1):
                    if first.day >= stamp:
                        break
                    first = next_session(market, first.day + timedelta(days=1))
                if first.day < stamp:
                    row[k] = 0.0
        fact = row["provenance"].get("fundamental")
        row.update(pre_estimate=None, surprise=None)
        if fact and fact.get("period") and row["fundamental"] is not None:
            release = min(
                t[1]
                for t in grouped[security]["fundamental"]
                if t[3].period == fact["period"] and (t[3].metric or p.metric) == p.metric
            )
            estimates = [
                t
                for t in grouped[security]["estimate"]
                if t[2] < release
                and t[1] < release
                and t[3].period == fact["period"]
                and t[3].unit == fact["unit"]
                and (t[3].metric or p.metric) == p.metric
            ]
            if estimates:
                latest = max(estimates, key=lambda t: (t[1], t[2]))
                if sum(t[1:3] == latest[1:3] for t in estimates) > 1:
                    raise ValueError("ambiguous pre-release estimate")
                forecast = latest[3]
                if forecast.value is not None:
                    row.update(pre_estimate=forecast.value, surprise=row["fundamental"] - forecast.value)
                    row["provenance"]["pre_estimate"] = dict(
                        **forecast.model_dump(exclude_none=True), release=release.isoformat()
                    )
        if row["pre_estimate"] is None:
            row["gaps"].append("pre_estimate")
        rows.append(row)
    if not rows:
        raise ValueError("supply historical bars")
    if audit is not None:
        audit.extend(_edition_changes(records, bars, p))
    return rows


def freeze(store, idea, data):
    p = Panel.model_validate(data)
    audit = []
    actions = []
    identities = {}
    rows = build(store, idea, p, audit=audit, actions=actions, identities=identities)
    if p.previous:
        old = read(store, idea, p.previous, PANEL)
        before = Panel.model_validate(old["input"])
        changed = [key for key in Panel.model_fields if key not in {"parts", "previous", "revisions"}
                   and getattr(p, key) != getattr(before, key)]
        if changed:
            raise ValueError("different panel definition: " + ", ".join(changed) +
                             ". Copy the previous definition verbatim, including source. For a continuation "
                             "include the complete parts and revisions lists with both old and new inputs.")
    gaps = Counter(k for row in rows for k in row["gaps"])
    return dict(
        version=_version(data, rows, actions, identities),
        period_order=True,
        edition_changes=audit[-12:],
        edition_count=len(audit),
        **(dict(corporate_actions=actions, corporate_count=len(actions), execution="requires_native_action_replay")
           if actions else {}),
        **identities,
        count=len(rows),
        symbols=sorted({r["symbol"] for r in rows}),
        start=rows[0]["day"],
        end=rows[-1]["day"],
        gaps=dict(gaps),
        missing_rate={k: v / len(rows) for k, v in gaps.items()},
        status="survivorship" if p.membership == "current" else "incomplete" if gaps else "historical",
        rows=rows if len(rows) <= 24 else rows[:12] + rows[-12:],
    )


def resolve(store, idea, revision):
    d = read(store, idea, revision, PANEL)
    actions = []
    identities = {}
    rows = build(store, idea, Panel.model_validate(d["input"]),
                 period_order=d["result"].get("period_order", False), actions=actions, identities=identities)
    if _version(d["input"], rows, actions, identities) != d["result"]["version"]:
        raise ValueError("panel changed")
    if actions and d["result"].get("corporate_actions") != actions or any(
        d["result"].get(key) != value for key, value in identities.items()
    ):
        raise ValueError("panel action or identity audit changed")
    return d, rows


EDITION_CLOCK = (
    "edition_changes.day is the first available session close on or after the revision day "
    "with published <= close. local_value=null means no receipt for that security, metric, unit "
    "and fiscal period by that close. It is the received-time view of the same data, not a second "
    "provider. A later received time does not backfill it. Pulse duration applies only to event "
    "values and never controls financial revisions. A period date alone gives no duration or "
    "fiscal year label. Quote only the end date unless the source verifies the reporting interval, "
    "fiscal year and amendment form. A December date can be a first-quarter end."
)


def slice_rows(store, idea, revision, symbol="", offset=0, limit=20):
    """Read bounded computed rows after the existing owner and version checks."""
    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 200:
        raise ValueError("use a nonnegative offset and a limit from 1 through 200")
    document, rows = resolve(store, idea, revision)
    if symbol and symbol not in document["result"]["symbols"]:
        raise ValueError("choose a symbol in this pinned historical panel")
    selected = [row for row in rows if not symbol or row["symbol"] == symbol]
    return dict(schema=PANEL, revision=revision, version=document["result"]["version"], edition_clock=EDITION_CLOCK,
                clock=document["input"]["clock"], metric=document["input"]["metric"],
                metrics=document["input"].get("metrics", {}), source=document["input"]["source"],
                symbol=symbol or None, total=len(selected), offset=offset, limit=limit,
                rows=selected[offset:offset + limit],
                next_offset=offset + limit if offset + limit < len(selected) else None)


def adapt(store, idea, data, kind):
    """Materialize compact consumers after reference validation, preserving inline limits."""
    d = dict(data)
    panel, rows = resolve(store, idea, d.pop("panel"))
    if panel["input"]["membership"] != "historical":
        raise ValueError("current-only roster cannot enter historical research")
    research = ordered_fields(panel["input"].get("metrics", {}))
    fields = [*research, *BAR_FIELDS]
    if kind == "theme":
        selected = ({t["metric"] for t in d["tests"]} & set(fields)) | {"member"}
        d["rows"] = [
            dict(symbol=r["symbol"], day=r["day"], available_at=r["at"], values={k: r[k] for k in sorted(selected)}) for r in rows
        ]
        d["tests"] = [*d["tests"], dict(metric="member", op="eq", value=1.0)]
    elif kind == "search":
        execution_compatible(panel)
        d.setdefault("source", panel["input"]["source"])
        d["bars"] = [
            dict(
                **{k: r[k] for k in ("symbol", "day", "open", "high", "low", "close", "volume")},
                **{"local:" + k: r[k] for k in research if r[k] is not None},
            )
            for r in rows
        ]
        days = defaultdict(list)
        for r in rows:
            days[r["day"]].append(r)
        symbols = {r["symbol"] for r in rows}
        membership = []
        for day, entries in days.items():
            unknown = symbols - {r["symbol"] for r in entries}
            known = []
            members = []
            for row in entries:
                evidence = row["provenance"].get("member")
                if row["member"] is None or not evidence:
                    unknown.add(row["symbol"])
                    continue
                known.append(instant(evidence[panel["input"]["clock"]]))
                if row["member"]:
                    members.append(row["symbol"])
            # Membership is an effective-dated fact, independent of that day's
            # price. Keep its actual disclosure/receipt clock for signal checks.
            at = max(known) if known else instant(entries[0]["at"])
            membership.append(dict(day=day, known_on=at.date().isoformat(), known_at=at.isoformat(),
                                   members=sorted(members), unknown=sorted(unknown)))
        d["membership"] = membership
    else:
        from datetime import timedelta
        from src.paper.calendar import next_session
        from src.paper.prices import normalize

        symbol = d.pop("symbol", "")
        if not symbol or symbol not in panel["result"]["symbols"]:
            raise ValueError("choose a symbol in this historical panel")
        execution_compatible(panel, {symbol})
        if d.get("label") not in ("return", "next_close_return") or "samples" in d:
            raise ValueError("panel training computes next_close_return; omit samples")
        if not d.get("features") or any(k not in fields for k in d["features"]):
            raise ValueError("select ordered panel features from " + ", ".join(fields))
        d.setdefault("source", panel["input"]["source"])
        market = normalize(symbol)[1]
        series = [r for r in rows if r["symbol"] == symbol]
        d["samples"] = [
            dict(at=x["at"], label_at=y["at"], label=y["close"] / x["close"] - 1, values=[x[k] for k in d["features"]])
            for x, y in zip(series, series[1:])
            if instant(y["at"]) <= instant(d["through"])
            and x["security"] == y["security"] and x["member"] and y["member"]
            and str(next_session(market, date.fromisoformat(x["day"]) + timedelta(days=1)).day) == y["day"]
            and all(x[k] is not None for k in d["features"])
        ]
    return d


def ordered_fields(metrics):
    """Limit daily strategy features to named, immutable observations, never code fragments."""
    extra = set(metrics) - set(FIELDS)
    if len(extra) > 8 or any(not isinstance(k, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", k) for k in extra):
        raise ValueError("use at most eight lowercase metric identifiers for the daily strategy")
    return [*FIELDS, *sorted(extra)]


def field_checksum(fields, values):
    """Preserve old fixed-schema checksums and bind the names of any additional columns."""
    return digest(values if fields == list(FIELDS) else [fields, values])


def contract(config):
    """Validate the ordered, versioned extra columns of a native daily strategy."""
    meta = config["research_panel"]
    if (
        "cash_execution" not in config
        or not isinstance(meta, dict)
        or meta.get("schema") != PANEL
        or not isinstance(meta.get("fields"), list)
        or not all(isinstance(k, str) for k in meta["fields"])
        or meta["fields"] != ordered_fields(meta["fields"])
        or not re.fullmatch("[0-9a-f]{64}", meta.get("version", ""))
    ):
        raise ValueError("invalid frozen research contract")
    if set(meta["values"]) != set(config["codes"]) or field_checksum(meta["fields"], meta["values"]) != meta["checksum"]:
        raise ValueError("panel symbols or checksum changed")
    return meta


def enrich(config, frames):
    from math import nan

    meta = contract(config)
    for symbol, frame in frames.items():
        for i, k in enumerate(meta["fields"]):
            frame["research_" + k] = [
                meta["values"][symbol][str(t.date())][i]
                if meta["values"][symbol][str(t.date())][i] is not None
                else nan
                for t in frame.index
            ]
    return frames


def append_inputs(config, inputs):
    """Extend a pre-open history only with explicitly bound immutable observations."""
    meta = contract(config)
    extra = _extension.get()
    for symbol, rows in inputs.items():
        for row in rows:
            values = meta["values"][symbol].get(row[0])
            if values is None and extra and extra[0] == meta["version"]:
                values = extra[1][symbol].get(row[0])
            if not values or len(values) != len(meta["fields"]):
                raise ValueError("missing research panel session: " + row[0])
            row.extend(values)
    return ["research_" + k for k in meta["fields"]]


_extension = ContextVar("project_panel", default=None)
