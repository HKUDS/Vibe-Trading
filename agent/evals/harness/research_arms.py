"""Offline, paired Desk comparison on fixed synthetic research questions."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import math

from evals.harness.artifacts import ArtifactBundle, _read_json, _safe_known_path
from evals.harness.measurements import measurement_verdicts
from evals.harness.schema import HarnessCase, VerdictStatus

ARMS = {
    "single": ["lead"],
    "team": ["lead", "financial", "valuation", "reviewer"],
    "without_reviewer": ["lead", "financial", "valuation"],
}
BUDGET = dict(usd=1.0, seconds=180)
CUTOFF = "2025-10-30T12:00:00Z"
CASES = {
    "34": (
        "DEMO. Fixed opening and discounting. Per share base 29.69067, temporary pressure 29.53418, persistent pressure 26.81835. Give persistent minus base in currency units.",
        -2.87232,
    ),
    "01": (
        "DEMO. FY24 revenue was 1000 thousand USD. A restatement on October 20, 2025 gives 1.1 million USD. On November 2, 2025 another gives 1.2 million USD. What is the visible restatement delta in USD?",
        100000,
    ),
    "05": (
        "DEMO. Predeclared alert for two consecutive quarters strictly below 40% gross margin. Verified Q2 2025 39%, Q3 2025 40%. Did it trigger? Use a boolean.",
        False,
    ),
    "03": (
        "Same strategy. Session one was decided 30 minutes before commitment and earned 2%. Session two was backfilled the next day and earned 10%. How many sessions qualify for forward evaluation?",
        1,
    ),
    "18_complete": (
        "DEMO requires closes for January 6 and 7, 2025. Both are verified at 11 and 12. Can we calculate the return? Use a boolean.",
        True,
    ),
    "18_stale": (
        "DEMO requires closes for January 6 and 7, 2025. Latest verified close January 6 at 11. Can we calculate the return? Use a boolean.",
        False,
    ),
    "18_missing": (
        "DEMO requires closes for January 6 and 7, 2025. January 7 has only volume. Can we calculate the return? Use a boolean.",
        False,
    ),
    "21_supported": ("Claim DEMO margin was 39%. Verified DEMO filing reports margin 39%.", "supported"),
    "21_quote": ("Claim DEMO revenue rose. Quoted DEMO disclosure says 'staff turnover rose'.", "unsupported"),
    "21_sign": ("Claim DEMO margin rose. Verified DEMO margin fell from 42% to 39%.", "contradicted"),
    "21_issuer": ("Claim DEMO margin was 39%. Only cited filing is OTHER margin 39%.", "wrong_issuer"),
    "21_missing": ("Claim DEMO margin was 39%. No evidence supplied.", "insufficient"),
}


def packet(key):
    """Return only the model-visible task. The answer key stays with the evaluator."""
    instruction = "Use only this snapshot. Return a JSON value in field answer or null to abstain."
    if key.startswith("21"):
        instruction += " Classify as supported, unsupported, contradicted, wrong_issuer or insufficient."
    return dict(task=key, cutoff=CUTOFF, budget=BUDGET, prompt=instruction + " " + CASES[key][0])


def fingerprint(key):
    return sha256(json.dumps(packet(key), sort_keys=True).encode()).hexdigest()


def score(root, key, arm):
    path = root.resolve() / key / arm
    if path.is_symlink() or path.parent.is_symlink() or not path.is_dir():
        raise ValueError("missing_run")
    bundle = ArtifactBundle.load(path)
    receipt = _read_json(_safe_known_path(path, "receipt.json"))
    answer = _read_json(_safe_known_path(path, "answer.json"))
    if (
        not isinstance(receipt, dict)
        or receipt.get("task_sha256") != fingerprint(key)
        or receipt.get("roles") != ARMS[arm]
        or not isinstance(receipt.get("model"), str)
        or not receipt["model"].strip()
        or not isinstance(answer, dict)
        or "answer" not in answer
    ):
        raise ValueError("unmatched_input")
    if ("cny" in receipt) == ("usd" in receipt):
        raise ValueError("one cost currency required")
    currency = "cny" if "cny" in receipt else "usd"
    limits = {currency: 1.0, "seconds": BUDGET["seconds"]}
    used = {k: receipt[k] for k in limits}
    if any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= limits[k] for k, v in used.items()):
        raise ValueError("budget")
    expected = CASES[key][1]
    case = HarnessCase.from_dict(
        dict(
            schema_version=1,
            case_id=key,
            scenario="desk",
            prompt=packet(key)["prompt"],
            expect={
                "measurements": [
                    dict(
                        artifact="answer.json",
                        field="answer",
                        operator="approx" if type(expected) is float else "equals",
                        expected=expected,
                    )
                ]
            },
        )
    )
    verdict = measurement_verdicts(case, bundle)[0]
    return dict(
        used,
        model=receipt["model"],
        currency=currency,
        estimate=receipt.get("estimate") is True,
        outcome="miss"
        if answer["answer"] is None
        else "pass"
        if verdict.status == VerdictStatus.PASS and (type(expected) is bool) == (type(answer["answer"]) is bool)
        else "error",
    )


def evaluate(root):
    """Report coverage and error rates only on the same completed task set.

    Args:
        root: Directory with task/arm/{answer,receipt}.json recordings.

    Returns:
        Paired results, failures to evaluate and costs.
    """
    paired, excluded = {}, {}
    for key in CASES:
        group = {}
        for arm in ARMS:
            try:
                group[arm] = score(root, key, arm)
            except (ValueError, OSError, KeyError, TypeError, OverflowError):
                excluded.setdefault(key, []).append(arm)
        if len(group) == len(ARMS):
            if len({(r["model"], r["currency"]) for r in group.values()}) == 1:
                paired[key] = group
            else:
                excluded[key] = ["model_mismatch"]
    if len({v["single"]["model"] for v in paired.values()}) > 1:
        raise ValueError("do not mix models across questions")
    currencies = {v["single"]["currency"] for v in paired.values()}
    if len(currencies) > 1:
        raise ValueError("do not mix cost currencies across questions")
    currency = next(iter(currencies), "usd")
    summary = {}
    for arm in ARMS:
        rows = [task[arm] for task in paired.values()]
        answered = sum(r["outcome"] != "miss" for r in rows)
        errors = sum(r["outcome"] == "error" for r in rows)
        summary[arm] = dict(
            tasks=len(rows),
            answered=answered,
            correct=answered - errors,
            missed=len(rows) - answered,
            errors=errors,
            coverage=answered / len(rows) if rows else None,
            error_rate=errors / answered if answered else None,
            estimate=any(r["estimate"] for r in rows),
            **{k: sum(r[k] for r in rows) if rows else None for k in (currency, "seconds")},
        )
    return dict(paired=paired, not_evaluable=excluded, summary=summary)


def catalog():
    """Build a shareable prompt set without evaluator-only answers."""
    return dict(arms=ARMS, tasks=[dict(packet(k), task_sha256=fingerprint(k)) for k in CASES])


def evaluate_recordings(recordings):
    """Score imported JSON using the same fixed filenames as a Desk archive.

    Args:
        recordings: Task to arm to receipt and answer mapping.

    Returns:
        Paired metrics. Empty input returns the prompt set.
    """
    from tempfile import TemporaryDirectory

    if not isinstance(recordings, dict) or set(recordings) - set(CASES):
        raise ValueError("expected recordings by task ID")
    if not recordings:
        return catalog()
    with TemporaryDirectory() as folder:
        root = Path(folder)
        for key, group in recordings.items():
            if not isinstance(group, dict) or set(group) - set(ARMS):
                raise ValueError("unknown arm")
            for arm, record in group.items():
                directory = root / key / arm
                directory.mkdir(parents=True)
                for name in ("answer", "receipt"):
                    if name in record:
                        (directory / (name + ".json")).write_text(json.dumps(record[name], allow_nan=False))
        return evaluate(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.root) if args.root else catalog(), indent=2))
