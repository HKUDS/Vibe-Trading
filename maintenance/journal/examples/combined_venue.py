"""Verify fixed venue receipts and replay only eligible stock imports alongside the existing briefs."""

import argparse
from fractions import Fraction
import json
from pathlib import Path
import sqlite3
import sys

from . import combined_brief
from .venue_trial import CASES, replay
from ..review_bundle import _read_bounded
from ..strategy_card import digest, encode
from ..trade_performance import performance
from ..venue_matrix import render as matrix
from ..venue_receipt import render

# Original 23 inputs, four JSON receipts and two standard trade CSVs, keyed by relative path.
FIXED_RECORDS = "bdbd576388fa196b03e4b44aec33a579b76517bf782020bcbfac8ae21d6155af"


def _import_equity(report, raw):
    """Link the two sides of each closed fixture trade to their standard records."""
    check = report["equity_preflight"]
    if not report["verified"] or not check or check["status"] != "ready" or check["normalized_sha256"] != digest(raw):
        raise ValueError("unverified stock import")
    result = performance(raw, as_of="2026-01-31 23:59:59", time_zone="UTC", opening_flat=True)
    fills = {f["line"]: f for cycle in result["closed"] for f in cycle["fills"]}
    if result["open"] or len(fills) != len(report["pairs"]) or len(fills) != len(report["lineage"]):
        raise ValueError("incomplete stock import")
    trades = {r["line"]: r["normalized"] for r in report["trades"]["rows"][1:]}
    ledger = {r["line"]: r["fields"] for r in report["ledger"]["rows"][1:]}
    for ref in report["lineage"]:
        fill = fills[ref["normalized_record"]]
        trade = trades[ref["source_line"]]
        fee = ledger[ref["fee_line"]]
        if not (
            fill["id"] == trade["execution_id"] == fee["execution_id"]
            and fill["time"] == trade["datetime"]
            and Fraction(fill["fee"]) == Fraction(trade["fee"]) == Fraction(fee["total_fee"])
        ):
            raise ValueError("stock execution or fee lineage differs")
    return result


def _reports():
    files, scenarios, cycles = {}, {}, {}
    for case in CASES:
        reports, inputs = replay(case)
        scenarios[case] = reports
        files.update({f"venues/{case}/{name}": raw for name, raw in inputs.items()})
        files[f"venues/{case}.json"] = encode(reports) + b"\n"
        files[f"venues/{case}.html"] = render(reports, case, CASES, integrated=True)
    pins = {name.removeprefix("venues/"): digest(raw) for name, raw in files.items() if not name.endswith(".html")}
    if digest(encode(pins)) != FIXED_RECORDS:
        raise ValueError("fixed venue records changed")
    for report in scenarios["index"]:
        venue = report["scope"]["venue"]
        if report["rules"]["profile"]["asset_class"] == "equity":
            stem = f"venues/index/{venue}"
            cycles[venue] = _import_equity(report, files[stem + ".normalized.csv"])
            files[stem + ".cycles.json"] = encode(cycles[venue]) + b"\n"
    files["index.html"] = matrix(CASES, scenarios, cycles)
    return files


def _check(root, baseline):
    files = {"brief/" + name: value for name, value in baseline["files"].items()}
    expected = _reports()
    actual = {p.relative_to(root).as_posix() for p in (root / "venues").rglob("*") if p.is_file()}
    if actual != expected.keys() - {"index.html"} or {p.name for p in root.iterdir()} != {
        "index.html",
        "brief",
        "venues",
    }:
        raise ValueError("missing or extra venue evidence")
    for name, raw in expected.items():
        if _read_bounded(root / name) != raw:
            raise ValueError(f"venue evidence differs from recomputation: {name}")
        files[name] = digest(raw)
    return dict(brief_sha256=baseline["brief_sha256"], venue_sha256=digest(encode(files)), files=files)


def verify(root: Path):
    return _check(root, combined_brief.verify(root / "brief"))


def trial(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    baseline = combined_brief.trial(root / "brief")
    for name, raw in _reports().items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    return _check(root, baseline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify", action="store_true", help="recompute without updating existing evidence")
    args = parser.parse_args()
    try:
        result = (verify if args.verify else trial)(args.directory)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        print(f"venue trial: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
