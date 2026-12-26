"""Build and recheck fixed portfolio reports alongside the independent AAA overview."""

import argparse
import json
from pathlib import Path
import sys

from .combined_overview import trial as overview_trial
from .portfolio_trial import AS_OF, CASES, trial as portfolio_trial
from ..paired_suite import frozen
from ..portfolio_limits import evaluate
from ..portfolio_matrix import render as matrix
from ..portfolio_receipt import render
from ..review_bundle import _read_bounded
from ..strategy_card import digest, encode

# SHA256 of the canonical name-to-digest map for the original six input/result pairs.
FIXED_JSON = "80febaf53c8c28ef10c3697d0e0dadcd77b3a2aeddd220625b6a1b82e2890b7b"


def _check_card(card, raw, report):
    question = card["input"]
    doc = json.loads(raw)
    expected = card["expected"]
    reason = "limit" if report["breaches"] else "ok"
    if report["unknown"]:
        reason = "both" if report["breaches"] else "gap"
    if (
        card["source_sha256"] != digest(encode(doc))
        or question["cutoff"] != AS_OF
        or question["evidence"][expected["cite"]] != dict(report["policy"], sources=doc["sources"])
        or reason != expected["reason"]
        or expected["decision"] != ("allow" if report["passed"] else "block")
    ):
        raise ValueError(f"portfolio evidence differs from frozen evaluation: {card['id']}")


def verify(root: Path):
    """Recompute from the six original inputs. No trading or model access."""
    suite = frozen()
    cards = {c["id"]: c for c in suite["cards"] if c["group"] == "portfolio"}
    files, reports = {}, {}

    def check_file(name, expected=None):
        raw = _read_bounded(root / name)
        if expected is not None and raw != expected:
            raise ValueError(f"report differs from recomputation: {name}")
        files[name] = digest(raw)
        return raw

    for key in CASES:
        stem = "portfolio/" + key
        raw = check_file(stem + ".input.json")
        result = evaluate(raw, as_of=AS_OF)
        _check_card(cards["portfolio-" + key], raw, result)
        check_file(stem + ".json", encode(result) + b"\n")
        check_file(stem + ".html", render(result, key, CASES, comparison=True))
        reports[key] = result
    pins = {Path(k).name: v for k, v in files.items() if k.endswith(".json")}
    if digest(encode(pins)) != FIXED_JSON:
        raise ValueError("fixed portfolio inputs or results changed")
    check_file("index.html", matrix(CASES, reports))
    # The independent paper case has time-dependent event heads. It is not part
    # of the fixed portfolio hash and must never supply a portfolio balance.
    overview = json.loads(_read_bounded(root / "overview/summary.json"))
    if digest(_read_bounded(root / "overview/index.html")) != overview["sha256"]["index.html"]:
        raise ValueError("overview does not match its local summary")
    return dict(
        portfolio_sha256=digest(encode(files)),
        policy_sha256=suite["portfolio_policy"],
        checks=sum(len(r["checks"]) for r in reports.values()),
        breaches=sum(r["breaches"] for r in reports.values()),
        unknown=sum(r["unknown"] for r in reports.values()),
        files=files,
    )


def trial(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    reports = portfolio_trial(root / "portfolio", comparison=True)
    overview_trial(root / "overview")
    (root / "index.html").write_bytes(matrix(CASES, reports))
    return verify(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify", action="store_true", help="recheck existing fixed reports without writing")
    args = parser.parse_args()
    try:
        result = (verify if args.verify else trial)(args.directory)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"portfolio trial: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
