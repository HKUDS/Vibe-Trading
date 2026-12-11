"""Evaluate the paired Desk A/B gate using blind scores, audits and paid usage."""

from __future__ import annotations

import argparse
from decimal import Decimal
from pathlib import Path

from .judge_pack import JUDGES, score_reports
from .recompute import audit
from .run_arms import ARMS
from .snapshot import _decimal, _digest, _json, _read, load_plan, read_snapshot, run_path


SCORE_MARGIN = Decimal("0.5")
PAID_RATIO = Decimal("0.30")


def evaluate(root, cases, state, key=None, scores=None):
    """Evaluate all preregistered case pairs and report each family gate.

    Args:
        root: Directory of verified frozen snapshots.
        cases: Preregistered case schedule.
        state: Experiment state with reports and per-attempt accounting.
        key: Private unblinding record for the two graders, if available.
        scores: Both independent blind score responses, if available.
    Returns:
        Pass/fail, completeness, per-family gate and paired report audits.
    """
    families = dict.fromkeys(case["family"] for case in cases)
    if not cases or state["plan"] != _digest(cases):
        raise ValueError("State does not match preregistered cases")
    grades = {}
    issues = []
    if state["status"] != "complete":
        issues.append(f"Experiment state: {state['status']}")
    elif key is None or scores is None:
        issues.append("Missing two-judge scores or unblinding key")
    else:
        try:
            grades = score_reports(key, scores, state)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            issues.append(f"Invalid blind scores: {exc}")
    usage = {}
    for receipt in state["usage"]:
        usage.setdefault(receipt["job"], []).append(receipt)
    if state["mode"] == "confirmed" and scores is not None and scores != state.get("judge_scores"):
        issues.append("Scores differ from the two recorded judge responses")
    if state["mode"] == "confirmed" and any(
        not any("tokens" in receipt and "paid" in receipt for receipt in usage.get(judge, ()))
        or any("tokens" not in receipt for receipt in usage.get(judge, ()))
        for judge in JUDGES
    ):
        issues.append("Missing accounted provider usage for the two judges")

    days = {}
    for case in cases:
        pair = {}
        for arm in state.get("arms", ARMS):
            job_id = f"{case['id']}/{arm}"
            job = state["jobs"].get(job_id, {})
            receipts = usage.get(job_id, [])
            settled = receipts and all("tokens" in receipt and "paid" in receipt
                                       and receipt["currency"] == state["identity"][2] for receipt in receipts)
            details = {
                "status": job.get("status", "missing"),
                "score": str(grades[job_id]) if job_id in grades else None,
                "tokens": sum(receipt["tokens"] for receipt in receipts) if settled else None,
                "paid": str(sum(_decimal(receipt["paid"]) for receipt in receipts)) if settled else None,
                "elapsed_seconds": job.get("elapsed_seconds"),
                "outcome": job.get("outcome"),
                "unverified_count": job.get("unverified_count"),
                "subagents": job.get("subagents"),
                "calls": sum(receipt["llm_usage"].get("calls", 0) for receipt in receipts) if settled else None,
                "audit": None,
            }
            if details["status"] == "complete" and job.get("report"):
                snapshot = read_snapshot(root, case)
                if job["snapshot"] != snapshot["sha256"]:
                    raise ValueError(f"Report and evidence differ for {job_id}")
                details["audit"] = audit(job["report"], snapshot)
            pair[arm] = details
        days[case["id"]] = pair

    for family in families:
        pairs = [days[case["id"]] for case in cases if case["family"] == family]
        complete = {"S", "D2"}.issubset(state.get("arms", ARMS)) and all(
            row[arm]["status"] == "complete" and row[arm]["paid"] is not None
            and row[arm]["score"] is not None and row[arm]["audit"] is not None
            for row in pairs for arm in ("S", "D2")
        )
        row = {"passed": False, "complete": complete, "cases": len(pairs)}
        if complete:
            desk = [pair["D2"] for pair in pairs]
            swarm = [pair["S"] for pair in pairs]
            desk_score = sum(_decimal(day["score"]) for day in desk) / len(pairs)
            swarm_score = sum(_decimal(day["score"]) for day in swarm) / len(pairs)
            desk_paid = sum(_decimal(day["paid"]) for day in desk)
            swarm_paid = sum(_decimal(day["paid"]) for day in swarm)
            major = sum(len(day["audit"]["major_errors"]) for day in desk)
            leaks = sum(len(day["audit"]["tool_leaks"]) for day in desk)
            # A zero baseline is evaluable only when the receipts establish zero in both arms.
            score_ok = desk_score >= swarm_score - SCORE_MARGIN
            paid_ok = desk_paid <= swarm_paid * PAID_RATIO
            row.update(
                passed=score_ok and paid_ok and major == 0 and leaks == 0,
                desk_mean=str(desk_score), swarm_mean=str(swarm_score),
                desk_paid=str(desk_paid), swarm_paid=str(swarm_paid),
                desk_major_errors=major, desk_tool_leaks=leaks, score_ok=score_ok, paid_ok=paid_ok,
            )
        families[family] = row
    return {
        "passed": not issues and all(row["passed"] for row in families.values()),
        "mode": state["mode"], "currency": state["identity"][2], "issues": issues, "tasks": families, "cases": days,
        "tokens": sum(receipt.get("tokens", receipt.get("observed", {}).get("llm_usage", {}).get("total_tokens", 0))
                      for receipt in state["usage"]),
        "paid": str(sum(_decimal(amount) for receipt in state["usage"]
                        if (amount := receipt.get("paid", receipt.get("observed", {}).get("paid"))) is not None)),
    }


def main() -> None:
    """Print the per-task gate as JSON and exit nonzero when it does not pass."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("--scores", type=Path, help="JSON object keyed by judge_1 and judge_2")
    args = parser.parse_args()
    root = run_path(args.run_id)
    cases, _ = load_plan()
    state = _read(root / "state.json")
    scores = args.scores
    if scores is None and (root / "judge_scores.json").exists():
        scores = root / "judge_scores.json"
    key = _read(root / "judge_private" / "key.json") if scores else None
    result = evaluate(root, cases, state, key, _read(scores) if scores else None)
    print(_json(result))
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
