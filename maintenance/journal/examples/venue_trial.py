"""Four scenarios using separate export and statement fixtures for each synthetic venue."""

import argparse
from pathlib import Path

from ..strategy_card import encode
from ..venue_fees import PROFILES, reconcile
from ..venue_receipt import render

CASES = dict(index="正常", missing="字段缺失", mismatch="费用不一致", insufficient="证据不足")
FIXTURES = Path(__file__).resolve().parent / "venue_fees"


def example(venue, case):
    if venue not in PROFILES or case not in CASES:
        raise ValueError("unknown fixture")
    source = (FIXTURES / f"{venue}.csv").read_bytes()
    ledger = (FIXTURES / f"{venue}.fees.csv").read_bytes()
    if case == "missing":
        if venue == "north":
            source = source.replace(b",Total Fees,", b",").replace(b",0.12,", b",").replace(b",0.08,", b",")
        elif venue == "harbor":
            source = source.replace(b",0.05,0.04", b",0.05,")
        else:
            source = source.replace(b",-0.00025,XCO", b",-0.00025,")
    elif case == "mismatch":
        if venue == "north":
            ledger = ledger.replace(b",0.080,", b",0.090,").replace(b",0.120,", b",0.110,")
        elif venue == "harbor":
            ledger = ledger.replace(b",0.090,", b",0.100,")
        else:
            ledger = ledger.replace(b",0.000250,", b",0.000240,")
    elif case == "insufficient":
        if venue == "north":
            ledger = ledger.replace(b"T1,USD,0.120,final", b"T1,USD,0.120,pending")
        elif venue == "harbor":
            ledger = None
        else:
            ledger = ledger.split(b"orbit,demo,2026-01,O-JAN,T3")[0]
    return source, ledger


def replay(case):
    """Reconcile each venue separately, preserving its own pair of input files."""
    files = {}
    reports = []
    for venue in PROFILES:
        source, statement = example(venue, case)
        files[f"{venue}.csv"] = source
        if statement is not None:
            files[f"{venue}.fees.csv"] = statement
        result, normalized = reconcile(venue, source, statement, account="demo", month="2026-01")
        if normalized:
            files[f"{venue}.normalized.csv"] = normalized
        reports.append(result)
    return reports, files


def trial(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    for case in CASES:
        folder = root / case
        folder.mkdir()
        reports, files = replay(case)
        for name, raw in files.items():
            (folder / name).write_bytes(raw)
        for result in reports:
            print(case, result["scope"]["venue"], result["verified"], result["mismatches"], result["unknown"])
        (root / f"{case}.json").write_bytes(encode(reports) + b"\n")
        (root / f"{case}.html").write_bytes(render(reports, case, CASES))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    trial(parser.parse_args().directory)
