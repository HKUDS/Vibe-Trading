"""Blend explicit sleeves on one pinned book. No implied capital or currency swaps."""

from collections import defaultdict
from datetime import date, timedelta
from typing import Literal
from pydantic import Field

from .review_market import Evidence, Fraction, Text, identity
from .review_research import Selection, linked


class Sleeve(Evidence):
    label: Text
    share: Fraction
    day: date
    symbol: Text = Field(description="Exchange-qualified ticker such as MSFT.US. Use US:MSFT only as a targets/caps key.")
    mode: Literal["absolute", "increment"]
    weight: float = Field(ge=-1, le=1, strict=True)
    pin: Selection | None = None


class Budget(Evidence):
    inactive: Literal["block", "cash"] = "block"
    sleeves: list[Sleeve] = Field(min_length=2, max_length=30)
    caps: dict[Text, Fraction]
    groups: dict[Text, list[Text]] = Field(default_factory=dict)
    study: Text | None = None
    report: Text | None = None


def _expiries(rows, day):
    """Show contract expiry only, keeping the decision and its snapshot unchanged."""
    dates = {day}
    for row in rows:
        if row.get("valid_until"):
            end = date.fromisoformat(row["valid_until"])
            if day <= end < date.max:
                dates.add(end + timedelta(days=1))
    if len(dates) == 1:
        return []
    result = []
    for when in sorted(dates):
        for key in sorted({r["id"] for r in rows}):
            group = [r for r in rows if r["id"] == key]
            active = [r for r in group if not r.get("reason")
                      and (not r.get("valid_until") or r["valid_until"] >= str(when))]
            result.append(dict(day=str(when), symbol=group[0]["symbol"],
                               weight=sum(r["contribution"] for r in active),
                               unused=sum(r["share"] for r in group if r not in active),
                               conflicts=len({(r["mode"], r["weight"]) for r in active}) > 1,
                               expired=[r["label"] for r in group if r not in active and not r.get("reason")]))
    return result


def blend(d, snapshot, book):
    """Verify each immutable recommendation and fund changes out of captured cash."""
    targets = defaultdict(float)
    for row in book["rows"]:
        targets[row["id"]] += row["weight"]
    for key in book.get("candidate_ids", []):
        targets.setdefault(key, 0)
    targets["CASH"] = book["cash_weight"]
    if (
        any(s.share <= 0 for s in d.sleeves)
        or abs(sum(s.share for s in d.sleeves) - 1) > 1e-9
        or len({s.label for s in d.sleeves}) != len(d.sleeves)
        or len({s.day for s in d.sleeves}) != 1
        or str(d.sleeves[0].day) > snapshot["created_at"][:10]
    ):
        raise ValueError("align dates, unique sleeves and fully allocated capital")
    rows = []
    mixed = defaultdict(float)
    runs = []
    seen = set()
    for s in d.sleeves:
        key = identity(s.symbol)
        if not key:
            raise ValueError("unheld_sleeve: use symbol TICKER.US (not US:TICKER, which is for caps and targets)")
        if key not in targets:
            raise ValueError("unheld_sleeve: select an existing holding or include the qualified candidate with its evidence")
        valid_until = None
        if s.pin:
            data = linked(s.pin, snapshot, book)
            ref = (s.pin.idea, s.pin.revision, s.pin.binding, s.pin.day, s.symbol)
            if ref in seen:
                raise ValueError("duplicate_sleeve")
            seen.add(ref)
            if not s.pin.revision and not (s.pin.binding and s.pin.version and s.pin.day):
                raise ValueError("pin a revision or dated Paper decision")
            invalid = next(
                (
                    v
                    for v in data["targets"]
                    if v.get("revision") == s.pin.revision
                    and v["id"] == key
                    and v.get("reason") in ("expired", "replaced", "revoked", "future", "cooldown")
                ),
                None,
            )
            if invalid and d.inactive == "cash" and s.pin.day == str(s.day) and not d.study:
                rows.append(
                    dict(**s.model_dump(mode="json"), id=key, contribution=0, unused=s.share, reason=invalid["reason"])
                )
                mixed[key] += 0
                continue
            if invalid:
                raise ValueError("inactive target: " + invalid["reason"])
            match = [
                v
                for v in data["targets"]
                if v["eligible"]
                and v["id"] == key
                and v["as_of"][:10] == str(s.day)
                and (v.get("revision") == s.pin.revision and v.get("binding") == s.pin.binding)
            ]
            if (
                len(match) != 1
                or abs(match[0].get("raw_weight", match[0]["weight"]) - s.weight) > 1e-9
                or s.mode != match[0].get("mode", "absolute")
            ):
                raise ValueError("target_mismatch")
            valid_until = match[0].get("valid_until")
            runs.append((match[0].get("run"), match[0].get("report")))
        elif snapshot["snapshot_id"] != "sample":
            raise ValueError("pin project evidence")
        target = s.weight + (targets[key] if s.mode == "increment" else 0)
        if not 0 <= target <= 1:
            raise ValueError("invalid_sleeve_weight")
        mixed[key] += target * s.share
        rows.append(dict(**s.model_dump(mode="json"), id=key, valid_until=valid_until, contribution=target * s.share))
    for key, weight in mixed.items():
        targets["CASH"] += targets[key] - weight
        targets[key] = weight
    if targets["CASH"] < -1e-9:
        raise ValueError("cash_shortfall")
    targets["CASH"] = max(targets["CASH"], 0)
    result = dict(
        rows=rows,
        expiry_preview=_expiries(rows, d.sleeves[0].day) if d.inactive == "cash" else [],
        targets=dict(targets),
        unused=sum(r.get("unused", 0) for r in rows),
        conflicts=[k for k in mixed if len({r["weight"] for r in rows if r["id"] == k and not r.get("reason")}) > 1],
    )
    if d.study or d.report:
        from src.research_lab.service import review_job

        if not d.report or not d.study:
            raise ValueError("pin shared cash study and report")
        state = review_job(d.study, d.report)
        request = state.get("request") or {}
        policy = request.get("reporting") or {}
        allocations = (policy.get("shared_cash") or {}).get("allocations", [])
        if len(allocations) != len(rows) or any(abs(s.share - w) > 1e-10 for s, w in zip(d.sleeves, allocations)):
            raise ValueError("shared_cash_allocation_mismatch")
        accounts = [(request.get("run_dir"), None)] + [
            (a["run_id"], a["report_sha256"]) for a in policy.get("accounts", [])
        ]
        if len(runs) != len(accounts) or any(
            not run or run != account or pin and report != pin for (run, report), (account, pin) in zip(runs, accounts)
        ):
            raise ValueError("match pinned backtests in Lab account order")
        choices = [
            x["consolidated"]
            for x in state["result"].get("rows", [])
            if x.get("consolidated", {}).get("mode") == "shared_cash"
        ]
        if not choices:
            raise ValueError("shared_cash_study_required")
        result.update(
            study=d.study,
            report=d.report,
            settlements=[
                {k: v.get(k) for k in ("base", "settled_cash", "unsettled", "fx_cost", "total_return")} for v in choices
            ],
        )
    return result


def check_caps(d, book, allocation):
    """Revalue disclosed constituents on each hypothetical path, without renormalization."""
    sizes = defaultdict(float)
    for row in book["rows"]:
        sizes[row["id"]] += row["usd"]
    for plan in allocation["plans"]:
        w = plan["weights"]
        held = defaultdict(float)
        for key, value in w.items():
            if key != "CASH" and not sizes[key]:
                held[key] = value
        for row in book["lookthrough"]:
            for part in row["contributions"]:
                fund = part.get("fund", row["id"])
                if sizes[fund] > 0:
                    held[row["id"]] += w[fund] * part["usd"] / sizes[fund]
        unknown = sum(
            w.get(v.get("fund", v.get("id")), 0) * v["usd"] / sizes[v.get("fund", v.get("id"))]
            for v in book["residual"]
            if sizes.get(v.get("fund", v.get("id")))
        )
        checks = []
        for group, cap in d.caps.items():
            keys = d.groups.get(group, [group])
            if not keys or len(keys) != len(set(keys)) or any(k not in held for k in keys):
                raise ValueError("unknown_exposure_group")
            exposure = sum(held[k] for k in keys)
            reason = (
                "cap_exceeded" if exposure > cap + 1e-9 else "undisclosed" if exposure + unknown > cap + 1e-9 else None
            )
            if reason:
                plan["violations"].append(group + " " + reason)
            checks.append(dict(group=group, weight=exposure, cap=cap, unknown=unknown, reason=reason))
        plan.update(checks=checks, feasible=not plan["violations"])
