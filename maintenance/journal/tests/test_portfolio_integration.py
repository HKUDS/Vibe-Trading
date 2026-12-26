"""Exercise all six fixed snapshots without site packages or access to market data."""

from collections import Counter
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from maintenance.journal.examples.combined_portfolio import trial, verify
from maintenance.journal.examples.portfolio_trial import AS_OF, snapshot
from maintenance.journal.portfolio_limits import evaluate
from maintenance.journal.portfolio_receipt import render
from maintenance.journal.strategy_card import encode


class PortfolioIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name) / "reports"
        cls.summary = trial(cls.root)

    def test_frozen_cases_and_separate_paper_history(self):
        result = verify(self.root)
        self.assertEqual(result, self.summary)
        self.assertEqual(len(result["files"]), 19)
        self.assertEqual((result["checks"], result["breaches"], result["unknown"]), (54, 6, 24))
        print("Fixed portfolio: 6 scenarios, 54 checks, 19 files SHA256", result["portfolio_sha256"])
        overview = json.loads((self.root / "overview/summary.json").read_bytes())
        self.assertEqual(overview["comparison"]["deviation"], dict(matched=3, deviated=1, pending=0))
        with self.assertRaises(FileExistsError):
            trial(self.root)

    def test_each_matrix_cell_resolves_to_its_rule_and_sources(self):
        matrix = (self.root / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="overview/index.html"', matrix)
        self.assertEqual(matrix.count(".html#check-"), 54)
        expected = dict(index=(0, 0), shared=(1, 0), breach=(4, 0), missing=(0, 8), stale=(0, 8), mixed=(1, 8))
        for key, counts in expected.items():
            sheet = self.root / "portfolio" / key
            data = json.loads(sheet.with_suffix(".json").read_bytes())
            html = sheet.with_suffix(".html").read_text(encoding="utf-8")
            self.assertEqual((data["breaches"], data["unknown"]), counts)
            self.assertEqual(len(data["checks"]), 9)
            self.assertIn('href="../index.html"', html)
            self.assertNotIn("<script", html)
            ids = Counter(re.findall(r' id="([^"]+)"', html))
            for link in re.findall(r'href="#([^"]+)"', html):
                self.assertEqual(ids[link], 1, link)
            for i, row in enumerate(data["checks"]):
                anchor = "check-" + row["kind"] + "-" + row["subject"].replace("@", "-")
                link = f'class="{row["state"]}" href="portfolio/{key}.html#{anchor}"'
                self.assertEqual(matrix.count(link), 1)
                self.assertIn(f'class="line {row["state"]}" id="{anchor}"', html)
                # Locate the whole row up to the next check, including the formula.
                block = html.split(f'id="{anchor}"', 1)[1].split('<div class="line ', 1)[0].split("</section>", 1)[0]
                self.assertIn(f"/checks/{i}<", block)
                rule = row["rule"].replace("/", "-").replace("@", "-")
                self.assertIn(f'href="#rule-{rule}"', block)
                for source in row["refs"]:
                    self.assertIn(f'href="#{source}"', block)
                    evidence = html.split(f'<article id="{source}">')[1].split("</article>")[0]
                    self.assertIn(f'href="#{anchor}"', evidence)
                if row["gaps"]:
                    self.assertEqual(row["gaps"], ["CCC"])
                    self.assertIn("已过期" if key == "stale" else "缺失", block)

    def test_independent_concentration_survives_missing_or_inconsistent_allocation(self):
        doc = snapshot("shared")
        doc["sources"]["allocation"]["value"]["Alpha@2"]["AAA"] -= 1
        data = evaluate(encode(doc), as_of=AS_OF)
        html = render(data, "shared", {"shared": "AAA"}).decode()
        self.assertIn("超限且缺证", html)
        self.assertIn('class="line breach" id="check-concentration-AAA"', html)
        self.assertIn("AAA 40 股 × 100.00", html)
        self.assertNotIn("分配对照", html)
        self.assertNotIn("Alpha@2 19 股", html)

    def test_stale_price_excluded_and_future_value_hidden(self):
        html = (self.root / "portfolio/stale.html").read_text(encoding="utf-8")
        self.assertIn("已过 301 秒", html)
        self.assertNotIn("CCC 20 股 ×", html)
        doc = snapshot("index")
        doc["sources"]["CCC"].update(available_at="2026-01-30T15:00:01Z", value=123456789)
        html = render(evaluate(encode(doc), as_of=AS_OF), "index", {"index": "test"}).decode()
        self.assertIn("截止时不可见", html)
        self.assertNotIn("1,234,567.89", html)

    def test_reject_replaced_snapshot_result_anchor_and_overview(self):
        for name, old, new in (
            ("portfolio/mixed.input.json", b"100000", b"200000"),
            ("portfolio/shared.json", b'"breach"', b'"pass"'),
            ("portfolio/stale.html", b'#CCC"', b'#BBB"'),
            ("index.html", b"check-weight-Alpha-2", b"check-weight-Beta-1"),
            ("overview/index.html", b"A03", b"A04"),
        ):
            path = self.root / name
            raw = path.read_bytes()
            self.assertIn(old, raw)
            try:
                path.write_bytes(raw.replace(old, new, 1))
                with self.assertRaises(ValueError, msg=name):
                    verify(self.root)
            finally:
                path.write_bytes(raw)
