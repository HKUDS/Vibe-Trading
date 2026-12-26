"""Replay all six existing cases. Only the multi-breach fixture includes a mock approval."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from ..case_store import initialize
from ..rebalance_receipt import render
from ..rebalance_review import decide, propose
from .portfolio_trial import AS_OF, CASES, trial as baseline, write_report


def trial(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    baseline(root / "before")
    for key, (plan, review) in stages(root, root / "before").items():
        print(key, plan["state"], review["decision"] if review else "-")


def stages(root: Path, before: Path, *, integrated=False):
    """Consume the existing portfolio inputs without changing or copying them."""
    (root / "after").mkdir()
    with TemporaryDirectory() as temporary:
        desk = Path(temporary) / "desk"
        initialize(desk)

        def token(actor):
            return (desk / "keys" / f"{actor}.key").read_bytes()

        results = {}
        for key in CASES:
            raw = (before / f"{key}.input.json").read_bytes()
            path, plan, projected = propose(desk, token("lead"), raw, at=AS_OF)
            (root / f"{key}.proposal.json").write_bytes(path.read_bytes())
            review = None
            if key == "breach":
                receipt, review = decide(
                    desk,
                    token("check"),
                    raw,
                    proposal_sha256=path.parent.name,
                    at="2026-01-30T15:01:00Z",
                    decision="approve",
                    note="演练复核。四项超限均解除，九项复算通过，净值守恒。",
                )
                (root / f"{key}.decision.json").write_bytes(receipt.read_bytes())
            results[key] = (plan, projected, review)
        available = {k: CASES[k] for k, (_, raw, _) in results.items() if raw is not None}
        for key, (plan, projected, review) in results.items():
            if projected is not None:
                after = write_report(root / "after", key, projected, available, projected=True)
                if after != plan["after"]:
                    raise ValueError("projected report changed")
            (root / f"{key}.html").write_bytes(render(key, CASES, plan, review, integrated=integrated))
        return {key: (plan, review) for key, (plan, _, review) in results.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    trial(parser.parse_args().directory)
