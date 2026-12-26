"""Local role-separated records for portfolio simulations. No execution path."""

import argparse
from pathlib import Path
import re
import sys

from .case_store import authenticate
from .portfolio_limits import _utc
from .portfolio_rebalance import simulate
from .replay_thesis_evidence import _read_object
from .review_bundle import _publish_new_file, _read_bounded
from .strategy_card import digest, encode


def _role(desk, key, expected):
    team, actor, team_sha = authenticate(desk, key)
    if team[actor]["role"] != expected:
        raise ValueError(f"{expected} required")
    return actor, desk / "rebalance" / team_sha, team


def _proposal(raw, at, actor):
    plan, projected = simulate(raw, as_of=at)
    return dict(schema="journal.rebalance.v1", proposed_by=actor, proposed_at=at, **plan), projected


def propose(desk: Path, key: bytes, raw: bytes, *, at: str):
    actor, folder, _ = _role(desk, key, "coordinator")
    plan, projected = _proposal(raw, at, actor)
    payload = encode(plan) + b"\n"
    path = folder / digest(payload) / "proposal.json"
    _publish_new_file(path, payload)
    return path, plan, projected


def decide(desk: Path, key: bytes, raw: bytes, *, proposal_sha256: str, at: str, decision: str, note: str):
    """Rebuild the named proposal, then check evidence again at simulated review time."""
    reviewer, folder, team = _role(desk, key, "reviewer")
    if not re.fullmatch("[0-9a-f]{64}", proposal_sha256):
        raise ValueError("invalid proposal SHA256")
    if decision not in ("approve", "reject") or not note.strip() or len(note) > 500:
        raise ValueError("supply approve or reject and a short rationale")
    root = folder / proposal_sha256
    payload = _read_bounded(root / "proposal.json")
    if digest(payload) != proposal_sha256:
        raise ValueError("proposal digest mismatch")
    saved = _read_object(payload, "proposal")
    author = saved.get("proposed_by")
    if not isinstance(author, str) or author == reviewer or team.get(author, {}).get("role") != "coordinator":
        raise ValueError("independent reviewer required")
    proposal, _ = _proposal(raw, saved["proposed_at"], author)
    if encode(proposal) + b"\n" != payload:
        raise ValueError("snapshot or proposal changed")
    if proposal["state"] != "proposed":
        raise ValueError("no reviewable adjustment")
    if _utc(at) < _utc(proposal["proposed_at"]):
        raise ValueError("review predates proposal")
    if decision == "approve":
        again, _ = simulate(raw, as_of=at)
        if (
            again["state"] != "proposed"
            or again["legs"] != proposal["legs"]
            or again["after"]["input_sha256"] != proposal["after"]["input_sha256"]
        ):
            raise ValueError("evidence expired or projection changed")
    record = dict(
        schema="journal.rebalance-review.v1",
        proposal_sha256=proposal_sha256,
        input_sha256=digest(raw),
        policy_sha256=proposal["before"]["policy_sha256"],
        reviewed_by=reviewer,
        reviewed_at=at,
        decision=decision,
        note=note.strip(),
        scope="simulation_only",
    )
    path = root / "decision.json"
    _publish_new_file(path, encode(record) + b"\n")
    return path, record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("propose", "approve", "reject"):
        sub = commands.add_parser(name)
        sub.add_argument("desk", type=Path)
        sub.add_argument("snapshot", type=Path)
        sub.add_argument("--key", type=Path, required=True)
        sub.add_argument("--at", required=True, help="UTC simulation time")
        if name != "propose":
            sub.add_argument("--proposal-sha256", required=True)
            sub.add_argument("--note", required=True)
    args = parser.parse_args(argv)
    try:
        inputs = (args.desk, _read_bounded(args.key), _read_bounded(args.snapshot))
        if args.action == "propose":
            path, plan, _ = propose(*inputs, at=args.at)
            print(plan["state"], path.parent.name, path)
            return 1 if plan["state"] == "blocked" else 0
        path, record = decide(
            *inputs, at=args.at, decision=args.action, proposal_sha256=args.proposal_sha256, note=args.note
        )
        print(record["decision"], path)
        return 0
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
