"""Evaluate the paired Desk A/B gate using blind scores, audits and paid usage."""

from __future__ import annotations

import argparse
from decimal import Decimal
from pathlib import Path

from .judge_pack import FAILED_SCORE, JUDGES, _failed, score_reports
from .recompute import audit
from .run_arms import ARMS
from .snapshot import _decimal, _digest, _json, _read, load_plan, read_snapshot, run_path


SCORE_MARGIN = Decimal("0.5")
PAID_RATIO = Decimal("0.30")
_REQUEST_STATES = ("submitted", "receipts", "unsent", "unknown")


def _request_counts(receipts):
    counts = [receipt.get("llm_usage", receipt.get("observed", {}).get("llm_usage", {})).get("request_counts", {})
              for receipt in receipts]
    return {key: sum(row[key] for row in counts) if counts and all(row.get(key) is not None for row in counts) else None
            for key in _REQUEST_STATES}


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
    if state["mode"] == "confirmed" and any(not _failed(job) for job in state["jobs"].values()) and any(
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
            terminal = job.get("status") == "complete"
            failed = job.get("status") == "failed" or job.get("outcome") == "failed" or terminal and _failed(job)
            score = FAILED_SCORE if failed else grades.get(job_id)
            known_tokens = sum(receipt.get("tokens", receipt.get("observed", {}).get("llm_usage", {})
                                           .get("total_tokens", 0))
                               - receipt.get("llm_usage", {}).get("estimated_tokens", 0) for receipt in receipts)
            known_paid = sum(_decimal(amount) for receipt in receipts
                             if (amount := receipt.get("paid", receipt.get("observed", {}).get("paid"))) is not None
                             and not receipt.get("llm_usage", {}).get("estimated_tokens"))
            details = {
                "status": job.get("status", "missing"),
                "score": str(score) if score is not None else None, "failed": failed,
                "tokens": sum(receipt["tokens"] for receipt in receipts) if settled else None,
                "paid": str(sum(_decimal(receipt["paid"]) for receipt in receipts)) if settled else None,
                "known_tokens_lower_bound": known_tokens if receipts else None,
                "known_paid_lower_bound": str(known_paid) if receipts else None,
                "usage_unknown": (not settled or any(receipt.get("llm_usage", {}).get("estimated_tokens")
                                                     for receipt in receipts)) if receipts else None,
                "elapsed_seconds": job.get("elapsed_seconds"),
                "cold_start_seconds": job.get("cold_start_seconds"),
                "run_seconds": job.get("run_seconds"),
                "outcome": job.get("outcome"),
                "unverified_count": job.get("unverified_count"),
                "subagents": job.get("subagents"),
                "unique_workers": job.get("subagents") if "worker_attempts" in job else None,
                "worker_attempts": job.get("worker_attempts"),
                "requests": _request_counts(receipts),
                "calls": sum(receipt["llm_usage"].get("calls", 0) for receipt in receipts) if settled else None,
                "audit": None,
            }
            if terminal and not failed:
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
    arm_results = {}
    for arm in ARMS:
        rows = [day[arm] for day in days.values() if arm in day]
        failures = sum(row["failed"] for row in rows)
        delivered = sum(row["status"] == "complete" and not row["failed"] for row in rows)
        arm_results[arm] = {
            "selected": bool(rows), "scheduled": len(rows), "delivered": delivered, "failed": failures,
            "pending_or_missing": len(rows) - delivered - failures,
            "failure_rate": str(Decimal(failures) / len(rows)) if rows else None,
            "mean_score": str(sum(_decimal(row["score"]) for row in rows) / len(rows))
            if rows and all(row["score"] is not None for row in rows) else None,
        }
    four_arms = set(ARMS).issubset(state.get("arms", ARMS))
    four_arm_complete = four_arms and all(
        row["status"] == "complete" and not row["failed"] and row["score"] is not None
        and row["paid"] is not None and row["usage_unknown"] is False and row["audit"] is not None
        for pair in days.values() for arm, row in pair.items() if arm in ARMS
    )
    release_passed = not issues and all(row["passed"] for row in families.values())
    four_arm_passed = not issues and four_arm_complete
    return {
        "passed": release_passed and (four_arm_passed if four_arms else True),
        "release_passed": release_passed,
        "four_arm_gate": {"complete": four_arm_complete, "passed": four_arm_passed, "arms": arm_results},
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
