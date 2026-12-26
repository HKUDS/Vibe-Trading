"""Same six snapshots, exact conservation and separation of simulated decisions."""

from copy import deepcopy
from hashlib import sha256
import json
import re

import pytest

from maintenance.journal.case_store import initialize
from maintenance.journal.examples.portfolio_trial import AS_OF, CASES, snapshot
from maintenance.journal.examples.rebalance_trial import trial
from maintenance.journal.portfolio_limits import evaluate
from maintenance.journal.portfolio_rebalance import simulate
from maintenance.journal.rebalance_review import decide, main, propose


def raw(case):
    return (json.dumps(snapshot(case), indent=2, sort_keys=True) + "\n").encode()


def run(case):
    return simulate(raw(case), as_of=AS_OF)


def test_no_churn():
    plan, after = run("index")
    assert plan["state"] == "unchanged" and not plan["legs"]
    assert plan["before"] == plan["after"] and after == raw("index")


@pytest.mark.parametrize(
    "case,sold,breaches,cash,weights,budgets",
    [
        ("shared", 5, 1, 350000, [35, 30, 35, 20, 10, 65, 80], [350000, 300000]),
        ("breach", 15, 4, 250000, [45, 30, 35, 20, 20, 75, 80], [450000, 300000]),
    ],
)
def test_recheck_all_nine_against_independent_expected_values(case, sold, breaches, cash, weights, budgets):
    plan, projected = run(case)
    assert run(case) == (plan, projected)
    assert plan["state"] == "proposed" and "decision" not in plan
    old, new = plan["before"], plan["after"]
    assert old == evaluate(raw(case), as_of=AS_OF) and old["breaches"] == breaches
    assert new == evaluate(projected, as_of=AS_OF) and new["passed"] and len(new["checks"]) == 9
    assert new["policy_sha256"] == old["policy_sha256"]
    assert [int(r["observed"]) for r in new["checks"] if r["unit"] == "pct"] == weights
    assert [int(r["observed"]) for r in new["checks"] if r["unit"] == "cents"] == budgets
    assert new["cash_cents"] == cash and old["nav_cents"] == new["nav_cents"] == 1000000
    (leg,) = plan["legs"]
    assert (leg["strategy"], leg["symbol"], leg["shares"]) == ("Alpha@2", "AAA", sold)
    assert len(leg["reasons"]) == breaches
    assert leg["proceeds_cents"] == sold * 10000 == cash - old["cash_cents"]
    expected = snapshot(case)
    expected["sources"]["inventory"]["value"]["AAA"] -= sold
    expected["sources"]["allocation"]["value"]["Alpha@2"]["AAA"] -= sold
    expected["sources"]["cash"]["value"] = cash
    assert json.loads(projected) == expected


@pytest.mark.parametrize(
    "case,why,known", [("missing", "missing", 0), ("stale", "stale", 0), ("mixed", "missing", 1)]
)
def test_gaps_keep_known_breaches_but_no_plan(case, why, known):
    plan, projected = run(case)
    assert plan["state"] == "blocked" and not plan["legs"] and projected is plan["after"] is None
    old = plan["before"]
    assert old["breaches"] == known and old["unknown"] == 8
    assert old["sources"]["CCC"]["state"] == why
    if known:
        assert old["checks"][0]["headroom"] == "-150000"


@pytest.mark.parametrize("name", ["cash", "allocation", "inventory", "AAA", "BBB", "CCC"])
def test_late_evidence_is_not_used(name):
    obj = snapshot("breach")
    obj["sources"][name]["available_at"] = "2026-01-30T15:00:01Z"
    plan, after = simulate(json.dumps(obj).encode(), as_of=AS_OF)
    assert plan["state"] == "blocked" and after is None
    assert plan["before"]["sources"][name] == {"state": "not_available"}


def test_policy_overcommit_cannot_be_fixed_by_selling():
    obj = snapshot("shared")
    obj["sources"]["cash"]["value"] = 99999
    plan, after = simulate(json.dumps(obj).encode(), as_of=AS_OF)
    assert plan["reason"] == "budget_policy_required" and after is None and not plan["legs"]


def test_unbalanced_allocation_blocks_even_if_symbol_excess_known():
    obj = snapshot("shared")
    obj["sources"]["allocation"]["value"]["Beta@1"]["AAA"] -= 1
    plan, after = simulate(json.dumps(obj).encode(), as_of=AS_OF)
    assert plan["before"]["breaches"] == 1 and after is None


def test_round_up_whole_shares_even_when_display_is_at_cap():
    obj = snapshot("shared")
    obj["sources"]["cash"]["value"] -= 1
    plan, _ = simulate(json.dumps(obj).encode(), as_of=AS_OF)
    assert plan["legs"][0]["shares"] == 6 and plan["after"]["passed"]


def test_multiple_lots_recomputed_without_overselling():
    obj = snapshot("breach")
    src = obj["sources"]
    src["CCC"]["value"] = 50000
    plan, after = simulate(json.dumps(obj).encode(), as_of=AS_OF)
    assert len(plan["legs"]) >= 2 and plan["after"]["passed"]
    work = deepcopy(src["allocation"]["value"])
    for leg in plan["legs"]:
        work[leg["strategy"]][leg["symbol"]] -= leg["shares"]
    assert work == json.loads(after)["sources"]["allocation"]["value"]
    assert all(shares >= 0 for v in work.values() for shares in v.values())
    assert plan["before"]["nav_cents"] == plan["after"]["nav_cents"]


@pytest.fixture
def desk(tmp_path):
    path = tmp_path / "desk"
    initialize(path)
    return path


def token(desk, actor):
    return (desk / "keys" / f"{actor}.key").read_bytes()


def suggest(desk, case="breach"):
    return propose(desk, token(desk, "lead"), raw(case), at=AS_OF)[0]


def review(
    desk, path, *, case="breach", actor="check", decision="approve", at="2026-01-30T15:01:00Z", note="review"
):
    return decide(
        desk,
        token(desk, actor),
        raw(case),
        proposal_sha256=path.parent.name,
        at=at,
        decision=decision,
        note=note,
    )


@pytest.mark.parametrize("actor", ["ops", "data", "lead"])
def test_cannot_approve_as_non_reviewer(desk, actor):
    path = suggest(desk)
    with pytest.raises(ValueError, match="reviewer required"):
        review(desk, path, actor=actor)
    assert not (path.parent / "decision.json").exists()


def test_reviewer_cannot_propose_or_use_unknown_key(desk):
    for key in (token(desk, "check"), b"unknown"):
        with pytest.raises(ValueError):
            propose(desk, key, raw("shared"), at=AS_OF)


@pytest.mark.parametrize("case", ["index", "mixed", "missing", "stale"])
def test_no_approval_of_blocked_or_unchanged(desk, case):
    path = suggest(desk, case)
    with pytest.raises(ValueError, match="no reviewable"):
        review(desk, path, case=case)
    assert not (path.parent / "decision.json").exists()


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_separate_single_decision_and_age_boundary(desk, decision):
    path = suggest(desk)
    saved = path.read_bytes()
    assert not (path.parent / "decision.json").exists()
    receipt, record = review(desk, path, decision=decision, at="2026-01-30T15:04:00Z")
    assert json.loads(receipt.read_bytes()) == record
    assert record["proposal_sha256"] == sha256(saved).hexdigest()
    assert record["decision"] == decision and record["reviewed_by"] == "check"
    assert record["scope"] == "simulation_only" and json.loads(saved)["proposed_by"] == "lead"
    with pytest.raises(FileExistsError):
        review(desk, path, decision="reject" if decision == "approve" else "approve")
    assert saved == path.read_bytes() and json.loads(receipt.read_bytes()) == record


@pytest.mark.parametrize("at", ["2026-01-30T14:59:59Z", "2026-01-30T15:04:01Z"])
def test_before_proposal_or_expired_at_review(desk, at):
    path = suggest(desk)
    with pytest.raises(ValueError):
        review(desk, path, at=at)
    assert not (path.parent / "decision.json").exists()


def test_changed_evidence_or_proposal_cannot_pass(desk):
    path = suggest(desk)
    with pytest.raises(ValueError, match="changed"):
        review(desk, path, case="shared")
    with pytest.raises(ValueError):
        review(desk, path, note="   ")
    path.write_bytes(path.read_bytes().replace(b'"shares":15', b'"shares":14'))
    with pytest.raises(ValueError, match="digest mismatch"):
        review(desk, path)
    assert not (path.parent / "decision.json").exists()


def test_cli_and_trial_links(tmp_path, desk, capsys):
    root = tmp_path / "demo"
    trial(root)
    with pytest.raises(FileExistsError):
        trial(root)
    for key in CASES:
        report = (root / f"{key}.html").read_text(encoding="utf-8")
        assert "default-src 'none'" in report and "<script" not in report
        assert report.count("<summary>查看证据</summary>") == 9
        for href in re.findall(r'href="([^"]+)"', report):
            file, _, anchor = href.partition("#")
            target = root / (file or f"{key}.html")
            assert target.is_file()
            if anchor:
                assert f'id="{anchor}"' in target.read_text(encoding="utf-8")
        assert (root / f"{key}.decision.json").exists() == (key == "breach")
        assert (root / "after" / f"{key}.html").exists() == (key in ("index", "shared", "breach"))
    assert not list(root.rglob("*.key"))
    capsys.readouterr()
    common = [str(desk), str(root / "before" / "shared.input.json"), "--at", AS_OF, "--key"]
    assert main(["propose", *common, str(desk / "keys" / "lead.key")]) == 0
    head = capsys.readouterr().out.split()[1]
    assert (
        main(
            ["approve", *common, str(desk / "keys" / "check.key"), "--proposal-sha256", head, "--note", "OK"]
        )
        == 0
    )
    assert (
        main(
            [
                "propose",
                str(desk),
                str(root / "before" / "mixed.input.json"),
                "--at",
                AS_OF,
                "--key",
                str(desk / "keys" / "lead.key"),
            ]
        )
        == 1
    )
