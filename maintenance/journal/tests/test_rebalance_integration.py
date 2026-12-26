"""Check the integrated trial with only Python's standard library."""

import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from maintenance.journal.examples.combined_rebalance import trial, verify
from maintenance.journal.examples.portfolio_trial import CASES
from maintenance.journal.rebalance_receipt import review_status
from maintenance.journal.strategy_card import digest


def read(path):
    return json.loads(path.read_bytes())


class RebalanceIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name) / "reports"
        cls.sim = cls.root / "rebalance"
        cls.summary = trial(cls.root)

    def test_six_replays_and_separate_approval(self):
        result = verify(self.root)
        self.assertEqual(result, self.summary)
        self.assertEqual((result["before_checks"], result["after_checks"], len(result["files"])), (54, 27, 42))
        self.assertFalse(list(self.sim.rglob("*.key")))
        with self.assertRaises(FileExistsError):
            trial(self.root)
        for key in CASES:
            path = self.sim / f"{key}.proposal.json"
            plan = read(path)
            before = read(self.root / f"baseline/portfolio/{key}.json")
            self.assertEqual(plan["before"], before)
            receipt = self.sim / f"{key}.decision.json"
            self.assertEqual(receipt.exists(), key == "breach")
            if receipt.exists():
                decision = read(receipt)
                self.assertEqual(decision["proposal_sha256"], digest(path.read_bytes()))
                self.assertEqual(review_status(plan, decision), "已模拟批准")
                for field, value in (
                    ("reviewed_by", "lead"),
                    ("scope", "live"),
                    ("input_sha256", "x"),
                    ("policy_sha256", "y"),
                ):
                    with self.assertRaises(ValueError):
                        review_status(plan, dict(decision, **{field: value}))
            if key in ("missing", "stale", "mixed"):
                self.assertEqual((plan["state"], plan["legs"], plan["after"]), ("blocked", [], None))
                self.assertFalse(list((self.sim / "after").glob(f"{key}.*")))
                continue
            after = read(self.sim / f"after/{key}.json")
            self.assertEqual(plan["after"], after)
            self.assertTrue(after["passed"])
            self.assertEqual(after["nav_cents"], before["nav_cents"])
            if key == "index":
                self.assertEqual((plan["state"], plan["legs"], after), ("unchanged", [], before))
                continue
            (leg,) = plan["legs"]
            count = 5 if key == "shared" else 15
            self.assertEqual((leg["strategy"], leg["symbol"], leg["shares"]), ("Alpha@2", "AAA", count))
            self.assertEqual(after["cash_cents"] - before["cash_cents"], count * 10000)
            self.assertEqual(
                leg["reasons"],
                [dict(kind=r["kind"], subject=r["subject"]) for r in before["checks"] if r["state"] == "breach"],
            )
        print("Simulations: 54 before, 27 after, 42 files SHA256", result["rebalance_sha256"])

    def test_each_comparison_resolves_to_both_sets_of_evidence(self):
        index = (self.root / "index.html").read_text(encoding="utf-8")
        self.assertEqual(index.count(".html#check-"), 54)
        for key in CASES:
            plan = read(self.sim / f"{key}.proposal.json")
            html = (self.sim / f"{key}.html").read_text(encoding="utf-8")
            for anchor in ("proposal", "review"):
                self.assertIn(f'href="rebalance/{key}.html#{anchor}"', index)
                self.assertIn(f'id="{anchor}"', html)
            for i, row in enumerate(plan["before"]["checks"]):
                anchor = "check-" + row["kind"] + "-" + row["subject"].replace("@", "-")
                self.assertEqual(index.count(f'href="rebalance/{key}.html#{anchor}"'), 1)
                block = html.split(f'id="{anchor}"')[1].split("</article>")[0]
                self.assertIn('href="#review"', block)
                if row["state"] == "breach" and plan["legs"]:
                    self.assertIn(f'href="#{anchor}"', html.split('id="leg-1"')[1].split("</article>")[0])
                    self.assertIn('href="#leg-1"', block)
                for stage, folder in (("before", "../baseline/portfolio"), ("after", "after")):
                    if not plan[stage]:
                        self.assertNotIn("after/", block)
                        continue
                    item = plan[stage]["checks"][i]
                    rule = "rule-" + item["rule"].replace("/", "-").replace("@", "-")
                    target = (self.sim / folder / f"{key}.html").read_text(encoding="utf-8")
                    for ref in (anchor, rule, *item["refs"]):
                        self.assertIn(f'href="{folder}/{key}.html#{ref}"', block)
                        self.assertEqual(target.count(f'id="{ref}"'), 1)
            for href in re.findall(r'href="([^"]+)"', html):
                path, _, ref = href.partition("#")
                target = self.sim / (path or f"{key}.html")
                self.assertTrue(target.is_file())
                if ref:
                    self.assertEqual(target.read_text(encoding="utf-8").count(f'id="{ref}"'), 1)

    def test_reject_changed_and_extra_simulation_records(self):
        for name, old, new in (
            ("index.html", b"shared.html#review", b"breach.html#review"),
            ("rebalance/breach.decision.json", b'"check"', b'"lead"'),
            ("rebalance/shared.proposal.json", b'"shares":5', b'"shares":4'),
            ("rebalance/after/shared.input.json", b"350000", b"300000"),
            ("rebalance/mixed.html", b"#CCC", b"#BBB"),
        ):
            path = self.root / name
            original = path.read_bytes()
            try:
                self.assertIn(old, original)
                path.write_bytes(original.replace(old, new))
                with self.assertRaises(ValueError):
                    verify(self.root)
            finally:
                path.write_bytes(original)
        for name in ("shared.decision.json", "after/missing.json"):
            path = self.sim / name
            try:
                path.write_bytes((self.sim / "breach.decision.json").read_bytes())
                with self.assertRaisesRegex(ValueError, "extra"):
                    verify(self.root)
            finally:
                path.unlink()
