"""Verify scope boundaries, identities and each synthetic evidence link without dependencies."""

from html import escape
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from maintenance.journal.examples.combined_scope import trial, verify
from maintenance.journal.examples.scope_trial import CASES, CUTOFF


class ScopeIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name) / "reports"
        cls.summary = trial(cls.root)
        cls.pages = {k: (cls.root / f"{k}.html").read_text(encoding="utf-8") for k in CASES}
        cls.data = {k: json.loads((cls.root / f"{k}.json").read_bytes()) for k in CASES}

    def test_fixed_scope_over_current_imports(self):
        self.assertEqual(self.summary, verify(self.root))
        self.assertEqual(len(self.summary["files"]), 106)
        self.assertEqual(
            self.summary["venue_sha256"], "635a8436d9060741786866eed64f3b33d9a2eeda851ab9f122438001ae122314"
        )
        with self.assertRaises(FileExistsError):
            trial(self.root)
        imports = json.loads((self.root / "venue/venues/index.json").read_bytes())
        self.assertEqual(self.data["index"]["counts"]["settled"], 7)
        for panel, source in zip(self.data["index"]["venues"], imports, strict=True):
            venue = panel["venue"]
            self.assertEqual(panel["files"]["trades"], source["trades"]["sha256"])
            for row in panel["rows"]:
                ident = row["trade"]["execution_id"]
                (pair,) = [p for p in source["pairs"] if p["execution_id"] == ident]
                self.assertEqual(pair["fill_lines"], [row["refs"][0]["line"]])
                (fee,) = [r for r in source["ledger"]["rows"][1:] if r["fields"]["execution_id"] == ident]
                body = self.pages["index"].split(f'id="{venue}-{ident}"')[1].split("</div></div>")[0]
                for target in (f"pair-{ident}", f"ledger-{fee['line']}"):
                    self.assertIn(f'href="venue/venues/index.html#{venue}-{target}"', body)
        print("Scope: 5 cases, 106 files SHA256", self.summary["scope_sha256"])

    def test_read_only_and_point_in_time_boundaries(self):
        access = self.data["access"]
        self.assertEqual(access["scope"]["venues"], ["north"])
        self.assertEqual(access["counts"]["visible"], 2)
        self.assertEqual(
            [d["reason"] for d in access["denied_tests"]],
            [
                "action_denied",
                "action_denied",
                "venue_denied",
                "scope_denied",
                "scope_denied",
                "invalid_key",
                "inactive",
                "inactive",
                "revoked",
            ],
        )
        for n, refusal in enumerate(access["denied_tests"], 1):
            block = self.pages["access"].split(f'id="denied-{n}"')[1].split("</div>")[0]
            self.assertIn(refusal["reason"], block)
            self.assertIn(refusal["test"], block)
        snap = self.data["cutoff"]
        self.assertEqual(snap["scope"]["as_of"], CUTOFF)
        self.assertEqual(
            snap["counts"], dict(visible=5, settled=3, pending=2, withheld=2, unresolved=0, invalid_settlement=0)
        )
        for key, hidden in (
            ("access", ("harbor", "orbit")),
            ("cutoff", ("2026-01-07T09:00:00Z", "2026/01/07 00:30:00", "demo,T3")),
        ):
            for marker in hidden:
                self.assertNotIn(marker, self.pages[key] + json.dumps(self.data[key]))
        for panel in snap["venues"]:
            for row in panel["rows"]:
                self.assertLessEqual(row["executed_at"], row["obtained_at"])
                self.assertLessEqual(row["obtained_at"], CUTOFF)
                settlement = row["settlement"]
                if settlement["state"] == "pending":
                    self.assertEqual(settlement, dict(state="pending", refs=[]))
                else:
                    self.assertLessEqual(settlement["obtained_at"], CUTOFF)

    def test_identity_and_each_visible_source(self):
        groups = self.data["identity"]["groups"]
        self.assertEqual(len(groups), 6)
        self.assertEqual(sum(map(len, groups.values())), 11)
        self.assertEqual({x["symbol"] for x in groups["equity/EQ-101/USD"]}, {"AAA", "AAA.US"})
        self.assertEqual(self.data["gaps"]["counts"]["unresolved"], 5)
        self.assertEqual(self.data["gaps"]["counts"]["invalid_settlement"], 1)
        for case, page in self.pages.items():
            self.assertIn("default-src 'none'", page)
            self.assertNotIn("<script", page)
            ids = re.findall(r' id="([^"]+)"', page)
            self.assertEqual(len(set(ids)), len(ids))
            for href in re.findall(r'href="([^"]+)"', page):
                name, _, fragment = href.partition("#")
                if case != "index":
                    self.assertIn(name, ("", case + ".json"))
                file = self.root / name
                if name:
                    self.assertTrue(file.is_file(), href)
                if fragment:
                    target = file.read_text(encoding="utf-8") if name else page
                    self.assertEqual(target.count(f'id="{fragment}"'), 1, href)
            for panel in self.data[case]["venues"]:
                venue = panel["venue"]
                for row in panel["rows"] + panel["issues"]:
                    refs = list(row["refs"])
                    if "trade" in row:
                        anchor = f"{venue}-{row['trade']['execution_id']}"
                        refs += row["asset"]["refs"] + row["settlement"]["refs"]
                    else:
                        anchor = f"{venue}-issue-{row['trade_line']}"
                    block = page.split(f'id="{anchor}"')[1].split("</section>")[0].split('class="event"')[0]
                    for ref in refs:
                        tag = f"{venue}-{ref['resource']}-{ref['line']}"
                        self.assertIn(f'href="#{tag}"', block)
                        proof = page.split(f'id="{tag}"')[1].split("</article>")[0]
                        self.assertIn(escape(ref["raw"]), proof)
                        self.assertIn(f'href="#{anchor}"', proof)

    def test_reject_changed_or_extra_scope_evidence(self):
        for name, old, new in (
            ("index.html", b"north-pair-T1", b"harbor-pair-T1"),
            ("access.json", b"revoked", b"inactive"),
            ("cutoff.json", b"pending", b"settled"),
            ("identity.html", b"EQ-303", b"EQ-101"),
            ("gaps.html", b"north-events-4", b"north-events-2"),
            ("venue/venues/index/harbor.csv", b"T1", b"T9"),
        ):
            file = self.root / name
            raw = file.read_bytes()
            try:
                self.assertIn(old, raw)
                file.write_bytes(raw.replace(old, new))
                with self.assertRaises(ValueError):
                    verify(self.root)
            finally:
                file.write_bytes(raw)
        extra = self.root / "grant.json"
        try:
            extra.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "extra"):
                verify(self.root)
        finally:
            extra.unlink()
