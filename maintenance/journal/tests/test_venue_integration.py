"""Check the fixed integration and every evidence path using the standard library."""

from collections import Counter
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from maintenance.journal.examples.combined_venue import trial, verify
from maintenance.journal.examples.venue_trial import CASES


class VenueIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name) / "reports"
        cls.summary = trial(cls.root)
        cls.venues = cls.root / "venues"
        cls.matrix = (cls.root / "index.html").read_text(encoding="utf-8")
        cls.reports = {k: json.loads((cls.venues / f"{k}.json").read_bytes()) for k in CASES}

    def test_fixed_replay_and_isolated_platforms(self):
        result = verify(self.root)
        self.assertEqual(result, self.summary)
        self.assertEqual(len(result["files"]), 96)
        self.assertEqual(sum(name.startswith("brief/") for name in result["files"]), 60)
        with self.assertRaises(FileExistsError):
            trial(self.root)
        expected = dict(index=(7, 0, 0), missing=(3, 0, 4), mismatch=(3, 4, 0), insufficient=(3, 0, 4))
        for case, reports in self.reports.items():
            totals = Counter(p["state"] for report in reports for p in report["pairs"])
            self.assertEqual(tuple(totals[k] for k in ("matched", "mismatch", "unknown")), expected[case])
            self.assertEqual([r["scope"]["venue"] for r in reports], ["north", "harbor", "orbit"])
            for report in reports:
                venue = report["scope"]["venue"]
                self.assertEqual(report["scope"], dict(venue=venue, account="demo", month_utc="2026-01"))
                self.assertEqual(report["verified"], case == "index")
                for extension in ("normalized.csv", "cycles.json"):
                    path = self.venues / case / f"{venue}.{extension}"
                    self.assertEqual(path.exists(), case == "index" and venue != "orbit")
        north = self.reports["mismatch"][0]
        self.assertEqual(north["compared_totals"]["USD"]["delta"], "0")
        self.assertEqual([p["delta"] for p in north["pairs"]], ["0.01", "-0.01"])
        self.assertEqual(self.reports["index"][2]["pairs"][-1]["delta"], "0")
        self.assertIsNone(self.reports["insufficient"][2]["pairs"][-1]["delta"])
        print("Venue fees: 28 checks, 96 files SHA256", result["venue_sha256"])

    def test_broker_lineage_and_fifo_fees(self):
        for report, (symbol, fees, net, first, second) in zip(
            self.reports["index"][:2],
            (("AAA", "0.20", "19.80", "3/25", "2/25"), ("BBB", "0.15", "2.85", "9/100", "3/50")),
            strict=True,
        ):
            venue = report["scope"]["venue"]
            raw = (self.venues / f"index/{venue}.normalized.csv").read_bytes()
            cycles = json.loads((self.venues / f"index/{venue}.cycles.json").read_bytes())
            self.assertEqual(cycles["source_sha256"], sha256(raw).hexdigest())
            self.assertEqual(cycles["history"]["fees_usd"], fees)
            self.assertEqual(cycles["history"]["net_usd"], net)
            (trade,) = cycles["closed"]
            self.assertEqual(trade["symbol"], symbol)
            (match,) = trade["fifo"]
            self.assertEqual((match["buy_fee_exact"], match["sell_fee_exact"]), (first, second))
            for fill, ref in zip(trade["fills"], report["lineage"], strict=True):
                self.assertEqual(fill["line"], ref["normalized_record"])
                for side, key in (("trades", "source_line"), ("ledger", "fee_line")):
                    (row,) = [r for r in report[side]["rows"] if r["line"] == ref[key]]
                    self.assertEqual(row["fields"]["execution_id"], fill["id"])
                    self.assertEqual(row["normalized"]["fee"], fill["fee"])

    def test_each_execution_resolves_to_both_original_rows(self):
        self.assertEqual(self.matrix.count("-pair-"), 28)
        for case, reports in self.reports.items():
            page = (self.venues / f"{case}.html").read_text(encoding="utf-8")
            for content, folder in ((page, self.venues), (self.matrix, self.root)):
                self.assertIn("default-src 'none'", content)
                self.assertNotIn("<script", content)
                ids = re.findall(r' id="([^"]+)"', content)
                self.assertEqual(len(ids), len(set(ids)))
                for link in re.findall(r'href="([^"]+)"', content):
                    path, _, fragment = link.partition("#")
                    if path:
                        self.assertTrue((folder / path).is_file(), link)
                    if fragment:
                        body = (folder / path).read_text(encoding="utf-8") if path else content
                        self.assertEqual(body.count(f'id="{fragment}"'), 1, link)
            for report in reports:
                venue = report["scope"]["venue"]
                for pair in report["pairs"]:
                    anchor = f"{venue}-pair-{pair['execution_id']}"
                    self.assertEqual(self.matrix.count(f'href="venues/{case}.html#{anchor}"'), 1)
                    block = page.split(f'id="{anchor}"')[1].split("</div></div>")[0]
                    self.assertIn(f'href="#{venue}-map"', block)
                    for side, field in (("trades", "fill_lines"), ("ledger", "fee_lines")):
                        for n in pair[field]:
                            target = f"{venue}-{side}-{n}"
                            self.assertIn(f'href="#{target}"', block)
                            record = page.split(f'id="{target}"')[1].split("</article>")[0]
                            self.assertIn(f'href="#{anchor}"', record)
                            (row,) = [r for r in report[side]["rows"] if r["line"] == n]
                            self.assertIn(escape(row["raw"]), record)
                            self.assertEqual(row["fields"]["execution_id"], pair["execution_id"])

    def test_refuse_substitution_or_ungated_outputs(self):
        for path, old, new in (
            ("index.html", b"north-pair-T1", b"harbor-pair-T1"),
            ("venues/index/north.fees.csv", b"0.120", b"0.110"),
            ("venues/index/harbor.normalized.csv", b"0.09", b"0.05"),
            ("venues/index/north.cycles.json", b"19.80", b"20.00"),
            ("venues/mismatch.json", b"0.00001", b"0.00000"),
            ("venues/insufficient.html", b"orbit-trades-4", b"orbit-trades-3"),
        ):
            file = self.root / path
            raw = file.read_bytes()
            try:
                self.assertIn(old, raw)
                file.write_bytes(raw.replace(old, new))
                with self.assertRaises(ValueError):
                    verify(self.root)
            finally:
                file.write_bytes(raw)
        for path in ("index/orbit.normalized.csv", "mismatch/north.normalized.csv", "insufficient/harbor.fees.csv"):
            file = self.venues / path
            try:
                file.write_bytes((self.venues / "index/north.normalized.csv").read_bytes())
                with self.assertRaisesRegex(ValueError, "extra"):
                    verify(self.root)
            finally:
                file.unlink()
