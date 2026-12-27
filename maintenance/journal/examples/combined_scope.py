"""Replay fixed read grants over the current synthetic venue imports."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from . import combined_venue
from .scope_trial import CASES, _demo
from ..review_bundle import _read_bounded
from ..scope_receipt import render
from ..strategy_card import digest, encode
from ..venue_adapters import PROFILES

# Original five JSON projections, keyed by filename. HTML navigation is integration-specific.
FIXED_PROJECTIONS = "84be335b28198795d2c007b4b56d0a06a4bdefd08c1dd2b1d371cf37fb22cc1c"


def _fee_lines(report, imports):
    """Only the complete seven-fill projection has a matching full statement."""
    if not report["complete"]:
        raise ValueError("incomplete event evidence")
    links = {}
    scope = report["scope"]
    for panel, source in zip(report["venues"], imports, strict=True):
        venue = panel["venue"]
        if not (
            source["verified"]
            and source["scope"] == dict(venue=venue, account=scope["account"], month_utc=scope["month"])
            and source["trades"]["sha256"] == panel["files"]["trades"]
            and digest(encode(source["rules"]["profile"])) == panel["adapter_sha256"]
        ):
            raise ValueError("venue evidence differs")
        pairs = {pair["execution_id"]: pair for pair in source["pairs"]}
        for item, original in zip(panel["rows"], source["trades"]["rows"][1:], strict=True):
            trade = item["trade"]
            ref = item["refs"][0]
            ident = trade["execution_id"]
            pair = pairs.pop(ident)
            if not (
                trade == original["normalized"]
                and original["raw"] == ref["raw"]
                and original["line"] == ref["line"]
                and pair["fill_lines"] == [ref["line"]]
                and pair["state"] == "matched"
            ):
                raise ValueError("execution evidence differs")
            (line,) = pair["fee_lines"]
            links[venue, ident] = line
        if pairs:
            raise ValueError("unlinked fees")
    return links


def _reports(folder):
    trades = {v: _read_bounded(folder / "index" / f"{v}.csv") for v in PROFILES}
    imports = json.loads(_read_bounded(folder / "index.json"))
    files = {}
    with TemporaryDirectory() as tmp:
        for case in CASES:
            report = _demo(Path(tmp) / case, case, trades=trades)
            files[f"{case}.json"] = encode(report) + b"\n"
            fees = _fee_lines(report, imports) if case == "index" else None
            # Restricted views never link out to other grants or later evidence.
            files[f"{case}.html"] = render(report, case, CASES if fees else None, label=CASES[case], fees=fees)
    pins = {k: digest(v) for k, v in files.items() if k.endswith(".json")}
    if digest(encode(pins)) != FIXED_PROJECTIONS:
        raise ValueError("fixed grant, cutoff or identity evidence changed")
    return files


def _check(root, baseline, expected):
    if {p.name for p in root.iterdir()} != expected.keys() | {"venue"}:
        raise ValueError("missing or extra scope evidence")
    files = {"venue/" + k: v for k, v in baseline["files"].items()}
    for name, raw in expected.items():
        path = root / name
        if path.is_symlink() or _read_bounded(path) != raw:
            raise ValueError(f"scope evidence differs from recomputation: {name}")
        files[name] = digest(raw)
    return dict(venue_sha256=baseline["venue_sha256"], scope_sha256=digest(encode(files)), files=files)


def verify(root: Path):
    baseline = combined_venue.verify(root / "venue")
    return _check(root, baseline, _reports(root / "venue/venues"))


def trial(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    baseline = combined_venue.trial(root / "venue")
    expected = _reports(root / "venue/venues")
    for name, raw in expected.items():
        (root / name).write_bytes(raw)
    return _check(root, baseline, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify", action="store_true", help="recompute without updating existing evidence")
    args = parser.parse_args()
    try:
        result = (verify if args.verify else trial)(args.directory)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        print(f"scope trial: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
