"""Run the combined synthetic briefs and follow their evidence without site packages."""

import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from maintenance.journal.examples.brief_trial import PAGES
from maintenance.journal.examples.combined_brief import trial, verify
from maintenance.journal.examples.portfolio_trial import CASES


class BriefIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name) / "reports"
        cls.summary = trial(cls.root)
        cls.data = {k: json.loads((cls.root / f"{k}.json").read_bytes()) for k in PAGES}
        cls.pages = {k: (cls.root / f"{k}.html").read_text(encoding="utf-8") for k in PAGES}

    def test_replay_against_original_portfolio_and_decisions(self):
        result = verify(self.root)
        self.assertEqual(result, self.summary)
        self.assertEqual((result["pages"], len(result["files"])), (9, 60))
        # The independent AAA overview retains its own strategy and review stores.
        self.assertFalse(list(self.root.rglob("preferences.sqlite*")))
        with self.assertRaises(FileExistsError):
            trial(self.root)
        for key, report in self.data.items():
            case = key if key in CASES else "index"
            stem = f"simulation/rebalance/{case}"
            plan = json.loads((self.root / f"{stem}.proposal.json").read_bytes())
            self.assertEqual(report["risk"], plan["before"])
            self.assertEqual(report["history"], self.data["index"]["history"])
            page = self.pages[key]
            self.assertIn(f'href="{stem}.html#proposal"', page)
            self.assertIn(f'href="{stem}.html#review"', page)
            self.assertEqual("已模拟批准" in page, key == "breach")
            self.assertEqual("待独立复核" in page, key == "shared")
            self.assertEqual("不可批准" in page, key in ("missing", "stale", "mixed"))
            for i, check in enumerate(report["risk"]["checks"]):
                anchor = "check-" + check["kind"] + "-" + check["subject"].replace("@", "-")
                row = page.split(f'id="{anchor}"')[1].split('<div class="line ')[0].split("</section>")[0]
                self.assertIn(f"/risk/checks/{i}<", row)
                self.assertIn(f'href="{stem}.html#{anchor}"', row)
                rule = check["rule"].replace("/", "-").replace("@", "-")
                self.assertIn(f'href="#rule-{rule}"', row)
                for ref in check["refs"]:
                    self.assertIn(f'href="#{ref}"', row)
        print("Trader briefs: 9 pages, 60 files SHA256", result["brief_sha256"])

    def test_preference_trace_conflict_correction_and_erasure(self):
        normal = self.data["index"]
        self.assertTrue(normal["risk"]["passed"])
        outside = [r["subject"] for r in normal["personal"]["comparisons"] if r["state"] == "outside"]
        self.assertEqual(outside, ["AAA", "core"])
        for key in ("missing", "stale", "mixed"):
            self.assertEqual([r["state"] for r in self.data[key]["personal"]["comparisons"]], ["unknown"] * 4)
        self.assertEqual(self.data["mixed"]["risk"]["checks"][0]["headroom"], "-150000")
        conflict = self.data["conflict"]["personal"]
        self.assertEqual(len(conflict["conflicts"]), 3)
        self.assertFalse(conflict["comparisons"])
        revised = self.data["corrected"]
        self.assertEqual([r["state"] for r in revised["personal"]["comparisons"]], ["within"] * 7)
        self.assertNotIn("declared-3", self.pages["corrected"])
        self.assertIn("declared-9", self.pages["corrected"])
        self.assertEqual(self.data["cleared"]["profile"]["entries"], [])
        self.assertEqual(self.data["cleared"]["personal"], dict(comparisons=[], conflicts=[]))
        self.assertNotIn("declared-", self.pages["cleared"])
        for key, report in self.data.items():
            page = self.pages[key]
            for row in report["personal"]["comparisons"]:
                subject = row["subject"].replace("@", "-")
                block = page.split(f'id="pref-{row["kind"]}-{subject}"')[1].split("</div></div>")[0]
                self.assertIn(f'href="#check-{row["check"]}-{subject}"', block)
                for ref in row["refs"]:
                    self.assertIn(f'href="#{ref}"', block)
                for entry in row["entries"]:
                    self.assertIn(f'href="#p-{entry}"', block)
            for i, problem in enumerate(report["personal"]["conflicts"], 1):
                block = page.split(f'id="conflict-{i}"')[1].split("</p>")[0]
                for entry in problem["entries"]:
                    self.assertIn(f'href="#p-{entry}"', block)
            for entry in report["profile"]["entries"]:
                source = page.split(f'id="p-{entry["entry"]}"')[1].split("</article>")[0]
                self.assertIn(f"{entry['source']} · 版本 {entry['revision']}", source)

    def test_links_and_version_specific_allocations(self):
        for key, page in self.pages.items():
            self.assertNotIn("<script", page)
            self.assertIn("default-src 'none'", page)
            ids = re.findall(r' id="([^"]+)"', page)
            self.assertEqual(len(ids), len(set(ids)))
            for link in re.findall(r'href="([^"]+)"', page):
                path, _, fragment = link.partition("#")
                target = self.root / path
                if path:
                    self.assertTrue(target.is_file(), link)
                if fragment:
                    body = target.read_text(encoding="utf-8") if path else page
                    self.assertEqual(body.count(f'id="{fragment}"'), 1, link)
            books = page.split('id="books"')[1].split('id="behavior"')[0]
            for block, expected in zip(
                books.split('<div class="period">')[1:], ([5, 7], [5, 7], [6, 8], [2, 4, 6, 8]), strict=True
            ):
                self.assertEqual([int(v) for v in re.findall(r'href="#allocation-(\d+)"', block)], expected)
            for fill in self.data[key]["history"]["fills"]:
                block = page.split(f'id="f{fill["line"]}"')[1].split("</article>")[0]
                self.assertIn(fill["raw"], block)
                for link in fill["links"]:
                    part = block.split(f'id="allocation-{link["index"]}"')[1].split("</small>")[0]
                    for field in ("run_id", "order_id", "decision_id"):
                        self.assertIn(link[field], part)
            for cycle in self.data[key]["history"]["cycles"]:
                block = page.split(f'id="cycle-{cycle["lines"][0]}"')[1].split("</article>")[0]
                for line in cycle["lines"]:
                    self.assertIn(f'href="#f{line}"', block)

    def test_reject_changed_declarations_links_and_simulation(self):
        for name, old, new in (
            ("corrected.json", b"declared-9", b"declared-1"),
            ("cleared.html", b"paper-01", b"declared-1"),
            ("index.html", b"#allocation-7", b"#allocation-8"),
            ("shared.html", b"shared.html#review", b"breach.html#review"),
            ("simulation/rebalance/breach.decision.json", b"approve", b"reject"),
        ):
            path = self.root / name
            raw = path.read_bytes()
            try:
                self.assertIn(old, raw)
                path.write_bytes(raw.replace(old, new))
                with self.assertRaises(ValueError):
                    verify(self.root)
            finally:
                path.write_bytes(raw)
