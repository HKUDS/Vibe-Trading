"""Build six paper briefs and independent preference lifecycle snapshots."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from .. import preference_store as memory
from ..brief_receipt import render
from ..strategy_card import encode
from ..trader_brief import build
from .portfolio_trial import AS_OF, CASES, trial as baseline

PAGES = {**CASES, "conflict": "偏好冲突", "corrected": "更正后", "cleared": "清除后"}


def trial(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    with TemporaryDirectory() as tmp:
        portfolio = Path(tmp) / "portfolio"
        baseline(portfolio)
        for page, data in replay(portfolio).items():
            (root / f"{page}.json").write_bytes(encode(data) + b"\n")
            (root / f"{page}.html").write_bytes(render(data, page, PAGES))
            print(page, data["risk"]["breaches"], data["risk"]["unknown"], len(data["personal"]["conflicts"]))


def replay(portfolio):
    """Read the six portfolio snapshots and replay the original edits in a disposable store."""
    samples = Path(__file__).resolve().parent
    reports = {}
    with TemporaryDirectory() as tmp:
        store = Path(tmp) / "memory"
        memory.initialize(store)
        trader = "paper-01"

        def edit(action, n, entry=None, kind=None, pct=None):
            memory.change(
                store,
                trader,
                action,
                revision=n,
                entry=entry,
                kind=kind,
                pct=pct,
                source=f"declared-{n + 1}" if kind else None,
                at=f"2026-01-30T14:{45 + n}:00Z",
            )

        def emit(page, case="index"):
            reports[page] = build(
                store,
                trader,
                (portfolio / f"{case}.input.json").read_bytes(),
                (samples / "strategy_fills.csv").read_bytes(),
                (samples / "strategy_allocations.json").read_bytes(),
                as_of=AS_OF,
                opening_flat=True,
            )

        edit("add", 0, "single", "max_symbol_pct", 25)
        edit("add", 1, "reserve", "min_cash_pct", 35)
        for key in CASES:
            emit(key, key)
        edit("add", 2, "second", "max_symbol_pct", 32)
        edit("add", 3, "floor", "min_invested_pct", 70)
        edit("add", 4, "strategy", "max_strategy_pct", 55)
        emit("conflict")
        edit("clear", 5, "second")
        edit("correct", 6, "floor", "min_invested_pct", 60)
        edit("correct", 7, "strategy", "max_strategy_pct", 40)
        edit("correct", 8, "single", "max_symbol_pct", 30)
        edit("correct", 9, "reserve", "min_cash_pct", 30)
        emit("corrected")
        edit("clear-all", 10)
        emit("cleared")
    return reports


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    trial(parser.parse_args().directory)
