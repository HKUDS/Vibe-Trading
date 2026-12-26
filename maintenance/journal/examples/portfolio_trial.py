"""Generate inspectable offline cases for the fixed paper-v1 portfolio."""

import argparse
import json
from pathlib import Path

from ..portfolio_limits import IDENTITY, evaluate
from ..portfolio_receipt import render
from ..strategy_card import encode

AS_OF = "2026-01-30T15:00:00Z"
CASES = {
    "index": "正常",
    "shared": "共同持仓超限",
    "breach": "多项超限",
    "missing": "缺少报价",
    "stale": "报价过期",
    "mixed": "超限且缺证",
}


def _record(value, stamp="2026-01-30T14:59:00Z"):
    return dict(observed_at=stamp, available_at=stamp, value=value)


def snapshot(case):
    """The account totals are supplied independently from attributed quantities."""
    if case not in CASES:
        raise ValueError("unknown scenario")
    sources = dict(
        inventory=_record(dict(AAA=30, BBB=40, CCC=20)),
        allocation=_record({"Alpha@2": dict(AAA=20, BBB=40, CCC=0), "Beta@1": dict(AAA=10, BBB=0, CCC=20)}),
        cash=_record(300000),
        AAA=_record(10000),
        BBB=_record(5000),
        CCC=_record(10000),
    )
    if case == "shared":
        sources["inventory"]["value"].update(AAA=40, CCC=10)
        sources["allocation"]["value"]["Beta@1"].update(AAA=20, CCC=10)
    if case in ("breach", "mixed"):
        sources["inventory"]["value"]["AAA"] = 50
        sources["allocation"]["value"]["Alpha@2"]["AAA"] = 40
        sources["cash"] = _record(100000)
    if case in ("missing", "mixed"):
        del sources["CCC"]
    if case == "stale":
        sources["CCC"] = _record(10000, "2026-01-30T14:54:59Z")
    return dict(IDENTITY, sources=sources)


def write_report(root, key, raw, cases, *, projected=False, comparison=False):
    data = evaluate(raw, as_of=AS_OF)
    (root / f"{key}.input.json").write_bytes(raw)
    (root / f"{key}.json").write_bytes(encode(data) + b"\n")
    (root / f"{key}.html").write_bytes(render(data, key, cases, projected=projected, comparison=comparison))
    return data


def trial(root: Path, *, comparison=False):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    reports = {}
    for key in CASES:
        raw = (json.dumps(snapshot(key), indent=2, sort_keys=True) + "\n").encode()
        data = write_report(root, key, raw, CASES, comparison=comparison)
        reports[key] = data
        if not comparison:
            print(key, data["breaches"], data["unknown"])
    return reports


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    trial(parser.parse_args().directory)
