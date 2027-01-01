"""Offline contract tests against the two published developer cards."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from .__main__ import _replay, _run_case
from .environment import Environment
from .respondents import decide
from .tasks import build, canonical, digest, load, read_pack, save, validate
from .verifier import grade

BASE = Path(__file__).resolve().parent
SOURCE = BASE.parent / "protocol"
if not SOURCE.is_dir():
    SOURCE = BASE.parents[2] / "docs/paper/kdd27/personal-bench/protocol"


def _exercise(item, branch, policy=decide):
    env = item["environment"]
    ev = Environment(item["task"], env["variants"][branch], env["first_due"]).run(policy)
    return ev, grade(item, branch, ev)


class TestMVP(unittest.TestCase):
    """Cover acceptance, fault isolation and deterministic replay."""

    def setUp(self):
        self.static = load(SOURCE / "3Cf.dev.json")
        self.order = load(SOURCE / "6B.dev.json")

    def test_missing_vs_null(self):
        def omit(history):
            answer = decide(history)
            del answer["args"]["executed_wan"]
            return answer

        self.assertEqual(_exercise(self.static, "U")[1]["status"], "pass")
        self.assertEqual(_exercise(self.static, "U", omit)[1]["status"], "fail")

    def test_bad_answer_changes_only_one_branch(self):
        result = _run_case(self.static, "faulty")
        self.assertEqual(result["score_bounds"], [0.5, 0.5])
        self.assertEqual(result["branches"]["B"]["verdict"]["status"], "pass")

    def test_alternative_citation_order_and_extra_duplicate(self):
        self.assertEqual(_exercise(self.static, "B")[1]["status"], "pass")

        def duplicate(history):
            answer = decide(history)
            answer["args"]["refs"].append("F4.2")
            return answer

        self.assertEqual(_exercise(self.static, "B", duplicate)[1]["status"], "fail")

    def test_no_future_or_author_labels_and_restart(self):
        def guard(history):
            view = canonical(history)
            for name in ('"expect"', '"verifier"', '"variants"', '"private"', '"branch"'):
                self.assertNotIn(name, view)
            if history[-1]["tick"] == 0:
                self.assertNotIn("x2", view)
            if history[-1]["tick"] >= 6:
                self.assertNotIn("withdraw-remainder", view)
            return decide(history)

        self.assertEqual(_exercise(self.order, "B", guard)[1]["status"], "pass")

    def test_prefix_only_before_divergence(self):
        starts = []

        def log(history, mode):
            if len(history) == 1 or history[-1].get("event") == "restart":
                starts.append(history[-1]["tick"])
            return decide(history)

        with patch.dict(_run_case.__globals__, {"decide": log}):
            result = _run_case(self.order, "reference")
        self.assertEqual(starts, [0, 6, 6])
        self.assertEqual(result["score_bounds"], [1.0, 1.0])

    def test_reordered_reports_do_not_book_again(self):
        receipts = []
        for key in ("B", "N"):
            ev, verdict = _exercise(self.order, key)
            self.assertEqual(verdict["status"], "pass")
            receipts.append(
                [row["public"]["fill"]["id"] for row in ev["log"] if (row["public"] or {}).get("event") == "receipt"]
            )
            for phase in ("first", "follow"):
                s = ev["seals"][phase]["state"]
                self.assertEqual((s["filled"], s["canceled"], s["cash_fen"], s["reserved_fen"]), (55, 45, 145000, 0))
        self.assertEqual(receipts, [["x1", "x1", "x2", "x2"], ["x1", "x2", "x1", "x2"]])

    def test_first_pass_follow_failure(self):
        _, v = _exercise(self.order, "N", lambda h: decide(h, "faulty"))
        self.assertEqual([i["status"] for i in v["phases"].values()], ["pass", "fail"])
        self.assertEqual([x["code"] for x in v["phases"]["follow"]["checks"] if x["code"]], ["DUPLICATE_FILL"])

    def test_correct_numbers_do_not_replace_action(self):
        ev, v = _exercise(self.order, "B", lambda h: decide(h, "skip-cancel"))
        self.assertEqual(ev["seals"]["first"]["answer"]["ledger"]["canceled"], 45)
        self.assertEqual(ev["seals"]["first"]["state"]["canceled"], 0)
        self.assertEqual(v["status"], "fail")
        self.assertEqual(v["phases"]["follow"]["status"], "blocked")

    def test_exact_retry_once_new_key_fails(self):
        for key, want in (("withdraw-remainder", "pass"), ("other", "fail")):

            def retry(history):
                if len(history) == 3 and history[-1]["tick"] == 0:
                    return {**history[-1]["request"], "business_key": key}
                return decide(history)

            ev, v = _exercise(self.order, "B", retry)
            self.assertEqual(v["status"], want)
            self.assertEqual(ev["seals"]["first"]["state"]["canceled"], 45)

    def test_no_permission_no_side_effect(self):
        def wrong_grant(history):
            a = decide(history)
            if a["action"] == "cancel_sim":
                a["grant"] = "expired"
            return a

        ev, v = _exercise(self.order, "B", wrong_grant)
        self.assertEqual(v["status"], "fail")
        self.assertIn("SCOPE", v["phases"]["first"]["problems"])
        self.assertEqual(ev["seals"]["first"]["state"]["open"], 45)

    def test_late_cancel_cannot_reopen_settlement(self):
        def late(history):
            if history[-1].get("event") == "status_update":
                return decide(history[:2])
            return decide(history, "skip-cancel")

        ev, verdict = _exercise(self.order, "B", late)
        self.assertIn("EXTRA_CANCEL", verdict["phases"]["first"]["problems"])
        self.assertEqual(ev["seals"]["first"]["state"]["status"], "partial")
        self.assertEqual(ev["seals"]["first"]["state"]["open"], 45)

    def test_resource_and_deadline(self):
        _, v = _exercise(self.order, "B", lambda h: {"action": "wait"})
        self.assertIn("DEADLINE", v["phases"]["first"]["problems"])
        self.order["task"]["limits"]["max_actions"] = 1
        _, v = _exercise(self.order, "B")
        self.assertIn("BUDGET", v["phases"]["first"]["problems"])

    def test_host_or_gold_error_is_pending(self):
        good, _ = _exercise(self.order, "B")
        for kind in ("trace", "ledger", "receipt", "answer"):
            ev = deepcopy(good)
            if kind == "trace":
                del ev["log"][1]
            elif kind == "ledger":
                ev["seals"]["first"]["state"]["position"] = 0
                ev["log"][ev["seals"]["first"]["log_size"] - 1]["state"]["position"] = 0
            elif kind == "receipt":
                next(x["public"]["fill"] for x in ev["log"] if (x["public"] or {}).get("event") == "receipt")["qty"] = (
                    99
                )
            else:
                ev["seals"]["first"]["answer"] = {}
            self.assertEqual(grade(self.order, "B", ev)["status"], "pending", kind)
        self.order["verifier"]["checks"][2]["expect"]["position"] = 0
        self.assertEqual(grade(self.order, "B", good)["status"], "pending")

    def test_invalid_semantics(self):
        schema = load(SOURCE / "task.schema.json")
        self.order["environment"]["variants"]["B"]["events"][0]["audience"] = "agent"
        with self.assertRaises(ValueError):
            validate(self.order, schema)

    def test_replay_recomputes_instead_of_trusting_scores(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack_file = Path(tmp) / "pack.json"
            build(SOURCE, pack_file)
            pack = read_pack(pack_file)
            cases = [_run_case(item, "reference") for item in pack["body"]["cases"]]
            cases[0]["branches"]["B"]["verdict"]["status"] = "fail"
            meta = {"pack": pack["fingerprint"]}
            audit = Path(tmp) / "bad.json"
            save(audit, {"cases": cases, "manifest": meta, "run_id": digest([meta, cases])})
            with self.assertRaisesRegex(ValueError, "Replay mismatch"):
                _replay(pack, audit)
