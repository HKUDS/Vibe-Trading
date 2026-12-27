"""Replay the nine fixed briefs against the verified simulation, using no private profile."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from . import combined_rebalance
from .brief_trial import PAGES, replay
from .portfolio_trial import CASES
from ..brief_receipt import render
from ..rebalance_receipt import STATUS, review_status
from ..review_bundle import _read_bounded
from ..strategy_card import digest, encode

# Canonical name-to-digest map of the nine original synthetic brief JSON files.
FIXED_JSON = "0dbbfa3b0dac500834f57b29db29f605002fb86c579ab5e0fe605116907e7f60"


def _reports(simulation):
    portfolio = simulation / "baseline/portfolio"
    plans = simulation / "rebalance"
    reports = replay(portfolio)
    files = {f"{key}.json": encode(data) + b"\n" for key, data in reports.items()}
    if digest(encode({k: digest(v) for k, v in files.items()})) != FIXED_JSON:
        raise ValueError("original brief evidence changed")
    for key, data in reports.items():
        # The three preference lifecycle pages all use the unchanged normal snapshot.
        case = key if key in CASES else "index"
        plan = json.loads(_read_bounded(plans / f"{case}.proposal.json"))
        if data["risk"] != plan["before"]:
            raise ValueError(f"brief does not match original portfolio: {key}")
        path = plans / f"{case}.decision.json"
        decision = json.loads(_read_bounded(path)) if path.exists() else None
        context = (case, STATUS[plan["state"]], review_status(plan, decision))
        files[f"{key}.html"] = render(data, key, PAGES, simulation=context)
    return files


def _check(root, baseline):
    files = {"simulation/" + name: value for name, value in baseline["files"].items()}
    expected = _reports(root / "simulation")
    if {p.name for p in root.iterdir()} != set(expected) | {"simulation"}:
        raise ValueError("missing or extra brief evidence")
    for name, raw in expected.items():
        if _read_bounded(root / name) != raw:
            raise ValueError(f"brief differs from recomputation: {name}")
        files[name] = digest(raw)
    return dict(
        pages=len(PAGES),
        rebalance_sha256=baseline["rebalance_sha256"],
        brief_sha256=digest(encode(files)),
        files=files,
    )


def verify(root: Path):
    """Verify the unmodified parent reports before comparing every brief and evidence link."""
    return _check(root, combined_rebalance.verify(root / "simulation"))


def trial(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    baseline = combined_rebalance.trial(root / "simulation")
    for name, raw in _reports(root / "simulation").items():
        (root / name).write_bytes(raw)
    return _check(root, baseline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify", action="store_true", help="replay without updating the supplied reports")
    args = parser.parse_args()
    try:
        result = (verify if args.verify else trial)(args.directory)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        print(f"brief trial: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
