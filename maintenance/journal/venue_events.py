"""Point-in-time projections with explicit settlement and instrument evidence."""

from collections import defaultdict
from datetime import datetime, timezone

from .portfolio_limits import _utc
from .strategy_card import digest, encode
from .venue_adapters import ID, PROFILES, fill, parse

EVENTS = {k: k for k in ("account", "execution_id", "kind", "event_at", "obtained_at")}
ASSETS = {
    k: k
    for k in ("venue", "symbol", "asset_class", "base_id", "quote", "valid_from", "valid_to", "obtained_at")
}
SPOT_QUOTES = ("USD", "EUR")


def _rows(raw, columns):
    doc = parse(raw, columns)
    if doc["issues"] or doc["unmapped_columns"]:
        raise ValueError("invalid or incomplete venue CSV")
    return doc["rows"][1:]


def _ref(resource, row):
    return dict(resource=resource, line=row["line"], end=row["end"], raw=row["raw"])


def _index_events(rows, account, cutoff):
    events = defaultdict(list)
    for row in rows:
        f = row["fields"]
        if f["account"] != account:
            raise PermissionError("scope_denied")
        if f["kind"] not in ("trade", "settlement") or not ID.fullmatch(f["execution_id"]):
            raise ValueError("invalid event")
        if _utc(f["obtained_at"]) <= cutoff:
            events[f["execution_id"], f["kind"]].append(row)
    return events


def _identity(rows, trade, venue, when, cutoff):
    candidates = []
    expired = []
    for row in rows:
        f = row["fields"]
        if f["venue"] != venue:
            raise PermissionError("scope_denied")
        if f["symbol"] != trade["symbol"] or _utc(f["obtained_at"]) > cutoff:
            continue
        start, end = _utc(f["valid_from"]), _utc(f["valid_to"])
        if start >= end:
            raise ValueError("invalid asset interval")
        if start <= when < end:
            candidates.append(row)
        elif end <= when:
            expired.append(row)
    refs = [_ref("assets", row) for row in (candidates or expired)]
    if len(candidates) != 1:
        return dict(state="ambiguous" if candidates else "unmapped", refs=refs)
    item = candidates[0]["fields"]
    kind = PROFILES[venue]["asset_class"]
    if item["quote"] != trade["currency"] or item["asset_class"] != kind or not ID.fullmatch(item["base_id"]):
        return dict(state="identity_conflict", refs=refs)
    return dict(
        state="mapped",
        base_id=item["base_id"],
        asset_class=kind,
        quote=item["quote"],
        key="/".join((kind, item["base_id"], item["quote"])),
        refs=refs,
    )


def _settlement(entries, when, cutoff):
    if not entries:
        return dict(state="pending", refs=[])
    visible = [r for r in entries if _utc(r["fields"]["event_at"]) <= cutoff]
    refs = [_ref("events", r) for r in visible]
    if len(entries) != 1 or not visible:
        return dict(state="invalid_settlement", refs=refs)
    data = entries[0]["fields"]
    if not when <= _utc(data["event_at"]) <= _utc(data["obtained_at"]):
        return dict(state="invalid_settlement", refs=refs)
    return dict(state="settled", settled_at=data["event_at"], obtained_at=data["obtained_at"], refs=refs)


def project(venue, files, scope):
    policy = PROFILES[venue]
    cutoff = _utc(scope["as_of"])
    trades = _rows(files["trades"], policy["columns"])
    assets = _rows(files["assets"], ASSETS)
    events = _index_events(_rows(files["events"], EVENTS), scope["account"], cutoff)
    results = []
    hidden = defaultdict(int)
    issues = []
    seen = set()
    for row in trades:
        f = row["fields"]
        if f["account"] != scope["account"]:
            raise PermissionError("scope_denied")
        identity = f["execution_id"]
        if not ID.fullmatch(identity) or identity in seen:
            raise ValueError("invalid or duplicate execution identity")
        seen.add(identity)
        trade = fill(f, policy, scope["month"], spot_quotes=SPOT_QUOTES)
        when = datetime.fromisoformat(trade["datetime"]).replace(tzinfo=timezone.utc)
        receipts = events[identity, "trade"]
        if when > cutoff or not receipts:
            hidden["unavailable"] += 1
            continue
        receipt = receipts[0]["fields"]
        reason = None
        if len(receipts) != 1:
            reason = "duplicate_receipt"
        elif when != _utc(receipt["event_at"]):
            reason = "different_timestamp"
        elif when > _utc(receipt["obtained_at"]):
            reason = "premature_receipt"
        if reason:
            hidden["invalid_receipt"] += 1
            issues.append(
                dict(
                    reason=reason,
                    trade_line=row["line"],
                    refs=[_ref("events", r) for r in receipts if _utc(r["fields"]["event_at"]) <= cutoff],
                )
            )
            continue
        asset = _identity(assets, trade, venue, when, cutoff)
        settlement = _settlement(events[identity, "settlement"], when, cutoff)
        results.append(
            dict(
                trade=trade,
                executed_at=receipt["event_at"],
                obtained_at=receipt["obtained_at"],
                asset=asset,
                settlement=settlement,
                refs=[_ref("trades", row), _ref("events", receipts[0])],
            )
        )
    if any(identity not in seen for identity, _ in events):
        raise ValueError("unlinked event")
    return dict(
        venue=venue,
        adapter=policy["version"],
        adapter_sha256=digest(encode(policy)),
        files={name: digest(raw) for name, raw in files.items()},
        issues=issues,
        rows=results,
        withheld=dict(hidden),
    )


def combine(scope, panels):
    groups = defaultdict(list)
    counts = dict(visible=0, withheld=0, settled=0, pending=0, invalid_settlement=0, unresolved=0)
    for panel in panels:
        counts["withheld"] += sum(panel["withheld"].values())
        for row in panel["rows"]:
            counts["visible"] += 1
            counts[row["settlement"]["state"]] += 1
            asset = row["asset"]
            if asset["state"] != "mapped":
                counts["unresolved"] += 1
                continue
            groups[asset["key"]].append(
                dict(
                    venue=panel["venue"],
                    execution_id=row["trade"]["execution_id"],
                    symbol=row["trade"]["symbol"],
                )
            )
    complete = (
        counts["visible"] > 0
        and counts["visible"] == counts["settled"]
        and not counts["withheld"]
        and not counts["unresolved"]
    )
    return dict(
        schema="journal.venue-events.v1",
        mode="synthetic",
        scope=scope,
        venues=panels,
        groups=dict(groups),
        counts=counts,
        complete=complete,
    )
