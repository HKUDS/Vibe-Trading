"""Evidence-bound, offline briefs for the fixed demo/core book."""

import argparse
from datetime import datetime
from pathlib import Path
import sqlite3
import sys

from . import preference_store as memory
from .brief_preferences import assess
from .exception_cases import _read
from .portfolio_limits import _utc, evaluate
from .strategy_card import encode
from .strategy_overview import build as overview


def _history(source, manifest, risk, opening_flat):
    cutoff = _utc(risk["as_of"]).strftime("%Y-%m-%d %H:%M:%S")
    view = overview(source, manifest, as_of=cutoff, time_zone="UTC", opening_flat=opening_flat)
    report = view["report"]
    if any(report[k] != risk["identity"][k] for k in ("account_id", "portfolio_id", "mode")):
        raise ValueError("history must match the synthetic account and portfolio")
    account = report["account"]
    cycles = []
    rounds = {r["account"]["fills"][0]["id"]: r for r in view["rounds"]}
    for trade in account["closed"]:
        group = rounds[trade["fills"][0]["id"]]
        portions = []
        for part in group["portions"]:
            strategy = report["strategies"][part["strategy"]]
            version = strategy["versions"][part["version"]]["version"]
            portions.append(
                dict(
                    strategy=strategy["strategy_id"] + "@" + version,
                    net_usd=part["trade"]["realized_net_usd"],
                    lines=[f["line"] for f in part["trade"]["fills"]],
                )
            )
        days = (
            datetime.fromisoformat(trade["closed_at"]).date()
            - datetime.fromisoformat(trade["opened_at"]).date()
        ).days
        cycles.append(
            dict(
                symbol=trade["symbol"],
                days=days,
                portions=portions,
                net_usd=trade["realized_net_usd"],
                buys=sum(f["side"] == "buy" for f in trade["fills"]),
                sells=sum(f["side"] == "sell" for f in trade["fills"]),
                lines=[f["line"] for f in trade["fills"]],
                closed_at=trade["closed_at"],
            )
        )
    versions = {}
    for item in report["strategies"]:
        for book in item["versions"]:
            key = item["strategy_id"] + "@" + book["version"]
            periods = {}
            for period in ("recent_30_days", "history"):
                stats = book[period]
                trades = [t for t in book["closed"] if t["closed_at"][:10] >= stats.get("start_date", "")]
                periods[period] = dict(**stats, lines=[f["line"] for t in trades for f in t["fills"]])
            versions[key] = periods
    return dict(
        coverage=report["coverage"],
        source_coverage=account["coverage"],
        withheld=report["withheld"],
        source_sha256=account["source_sha256"],
        manifest_sha256=report["manifest_sha256"],
        recent_start=account["recent_30_days"]["start_date"],
        versions=versions,
        cycles=cycles,
        fills=sorted(view["fills"].values(), key=lambda f: f["line"]),
    )


def build(root, trader, snapshot, source, manifest, *, as_of, opening_flat):
    risk = evaluate(snapshot, as_of=as_of)
    history = _history(source, manifest, risk, opening_flat)
    profile = memory.read(root, trader, as_of=as_of)
    personal = assess(profile, risk)
    return dict(
        schema="journal.trader-brief.v1", risk=risk, history=history, profile=profile, personal=personal
    )


def export(directory, data):
    from .brief_receipt import render

    page = render(data)
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    (directory / "brief.json").write_bytes(encode(data) + b"\n")
    (directory / "index.html").write_bytes(page)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("init", "show", "add", "correct", "clear", "clear-all", "export"):
        sub = commands.add_parser(action)
        sub.add_argument("root", type=Path)
        if action == "init":
            continue
        sub.add_argument("trader")
        if action == "export":
            for name in ("snapshot", "fills", "allocations", "output"):
                sub.add_argument("--" + name, type=Path, required=True)
            sub.add_argument("--as-of", required=True)
            sub.add_argument("--opening-flat", action="store_true", required=True)
        elif action == "show":
            sub.add_argument("--as-of")
        else:
            sub.add_argument("--revision", type=int, required=True)
            sub.add_argument("--at", required=True)
            if action != "clear-all":
                sub.add_argument("entry")
            if action in ("add", "correct"):
                sub.add_argument("--kind", choices=memory.KINDS, required=True)
                sub.add_argument("--pct", type=int, required=True)
                sub.add_argument("--source", required=True)
    args = vars(parser.parse_args(argv))
    action = args.pop("action")
    root = args.pop("root")
    try:
        if action == "init":
            memory.initialize(root)
        elif action == "show":
            print(encode(memory.read(root, **args)).decode())
        elif action == "export":
            data = build(
                root,
                args["trader"],
                _read(args["snapshot"]),
                _read(args["fills"]),
                _read(args["allocations"]),
                as_of=args["as_of"],
                opening_flat=args["opening_flat"],
            )
            export(args["output"], data)
        else:
            print(memory.change(root, action=action, **args))
        return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
