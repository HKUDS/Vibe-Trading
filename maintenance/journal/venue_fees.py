"""Match explicit synthetic venue exports against separately supplied fee statements."""

import argparse
from collections import defaultdict
from copy import deepcopy
import csv
from datetime import datetime
from fractions import Fraction
import io
from pathlib import Path
import sys

from .exception_cases import _read
from .preflight_trades import preflight
from .review_trades import _COLUMNS
from .strategy_card import digest, encode
from .venue_adapters import ASSET, ID, LEDGER, PROFILES, decimal, exact, fill, parse


def _index(doc, scope, profile=None):
    index = defaultdict(list)
    for row in doc["rows"][1:]:
        fields = row.get("fields")
        if not fields:
            continue
        identity = fields["execution_id"]
        if not ID.fullmatch(identity):
            if identity.strip():
                doc["issues"].append(dict(code="invalid_id", line=row["line"]))
            continue
        index[identity].append(row)
        if not all(x.strip() for x in fields.values()):
            continue
        try:
            if fields["account"] != scope["account"]:
                raise ValueError("wrong_scope")
            if profile:
                row["normalized"] = fill(fields, profile, scope["month_utc"])
            else:
                if any(fields[k] != scope[k] for k in scope):
                    raise ValueError("wrong_scope")
                if not ID.fullmatch(fields["statement_id"]) or not ASSET.fullmatch(fields["fee_asset"]):
                    raise ValueError("invalid_statement")
                if fields["status"] != "final":
                    raise ValueError("not_final")
                if (
                    not fields["fill_count"].isdigit()
                    or not fields["fill_count"].isascii()
                    or len(fields["fill_count"]) > 8
                ):
                    raise ValueError("invalid_statement")
                row["normalized"] = dict(
                    fee=exact(decimal(fields["total_fee"])), fee_asset=fields["fee_asset"]
                )
        except ValueError as exc:
            doc["issues"].append(dict(code=str(exc), line=row["line"]))
    return index


def _pair(identity, records, entries):
    result = dict(
        execution_id=identity,
        fill_lines=[r["line"] for r in records],
        fee_lines=[r["line"] for r in entries],
        delta=None,
    )
    if len(records) > 1 or len(entries) > 1:
        return dict(result, state="unknown", reason="duplicate_id")
    if not records or not entries:
        return dict(result, state="unknown", reason="statement_only" if not records else "missing_evidence")
    left, right = records[0].get("normalized"), entries[0].get("normalized")
    if not left or not right:
        return dict(result, state="unknown", reason="unverified_row")
    if left["fee_asset"] != right["fee_asset"]:
        return dict(result, state="unknown", reason="currency_mismatch")
    delta = Fraction(left["fee"]) - Fraction(right["fee"])
    result.update(delta=exact(delta), fee_asset=left["fee_asset"])
    return dict(result, state="mismatch" if delta else "matched", reason="fee_mismatch" if delta else "equal")


def _totals(pairs, left, right):
    totals = defaultdict(lambda: [Fraction(), Fraction()])
    for pair in pairs:
        if pair["delta"] is None:
            continue
        k = pair["execution_id"]
        amounts = totals[pair["fee_asset"]]
        amounts[0] += Fraction(left[k][0]["normalized"]["fee"])
        amounts[1] += Fraction(right[k][0]["normalized"]["fee"])
    return {
        asset: dict(export=exact(a), statement=exact(b), delta=exact(a - b))
        for asset, (a, b) in totals.items()
    }


def _equity_csv(rows):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=_COLUMNS, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row["normalized"])
    return preflight(stream.getvalue().encode())


def reconcile(venue, source, statement, *, account, month):
    """A match is per venue, account, UTC month, execution and fee asset."""
    if (
        venue not in PROFILES
        or not ID.fullmatch(account)
        or datetime.strptime(month, "%Y-%m").strftime("%Y-%m") != month
    ):
        raise ValueError("expected a fixed venue, account alias and UTC month YYYY-MM")
    scope = dict(venue=venue, account=account, month_utc=month)
    profile = deepcopy(PROFILES[venue])
    rules = dict(profile=profile, statement_version="paper.fees.v1", statement_columns=dict(LEDGER))
    trades = parse(source, profile["columns"])
    ledger = parse(statement, LEDGER)
    left = _index(trades, scope, profile)
    if source and source == statement:
        ledger["issues"].append(dict(code="same_source", line=1))
        right = {}
    else:
        right = _index(ledger, scope)
    # A ledger must declare one consistent identity and cover the two full inputs.
    entries = ledger["rows"][1:]
    valid = [r for r in entries if "normalized" in r]
    names = {r["fields"]["statement_id"] for r in valid}
    if len(names) > 1:
        ledger["issues"].append(dict(code="mixed_statements", line=valid[0]["line"]))
        for r in valid:
            r.pop("normalized")
    for row in valid:
        count = int(row["fields"]["fill_count"])
        if count != len(entries) or count != len(trades["rows"]) - 1:
            ledger["issues"].append(dict(code="incomplete_scope", line=row["line"]))
    pairs = [_pair(k, left.get(k, []), right.get(k, [])) for k in sorted(left.keys() | right.keys())]
    mismatches = sum(p["state"] == "mismatch" for p in pairs)
    unknown = sum(p["state"] == "unknown" for p in pairs)
    verified = bool(pairs) and not (trades["issues"] or ledger["issues"] or mismatches or unknown)
    normalized = None
    check = None
    lineage = []
    if verified and profile["asset_class"] == "equity":
        check, normalized = _equity_csv(trades["rows"][1:])
        for original, line in zip(trades["rows"][1:], check["row_map"]):
            lineage.append(
                dict(
                    normalized_record=line["normalized_record"],
                    source_line=original["line"],
                    source_end_line=original["end"],
                    fee_line=right[original["fields"]["execution_id"]][0]["line"],
                )
            )
        normalized = normalized or None
    result = dict(
        schema="journal.venue-fees.v1",
        mode="synthetic",
        scope=scope,
        rules=rules,
        rules_sha256=digest(encode(rules)),
        trades=trades,
        ledger=ledger,
        pairs=pairs,
        compared_totals=_totals(pairs, left, right),
        mismatches=mismatches,
        unknown=unknown,
        verified=verified,
        equity_preflight=check,
        lineage=lineage,
    )
    return result, normalized


def export(directory, result, normalized):
    from .venue_receipt import render

    page = render([result])
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    (directory / "index.html").write_bytes(page)
    (directory / "result.json").write_bytes(encode(result) + b"\n")
    if normalized:
        (directory / "normalized.csv").write_bytes(normalized)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("venue", choices=PROFILES)
    parser.add_argument("source", type=Path)
    parser.add_argument("--statement", type=Path)
    parser.add_argument("--account", required=True)
    parser.add_argument("--month", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result, normalized = reconcile(
            args.venue,
            _read(args.source),
            _read(args.statement) if args.statement else None,
            account=args.account,
            month=args.month,
        )
        export(args.output, result, normalized)
        return 0 if result["verified"] else 1
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
