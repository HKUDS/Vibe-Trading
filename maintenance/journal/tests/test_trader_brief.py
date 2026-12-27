"""Profile isolation, exact policy boundaries and point-in-time evidence."""

from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

import pytest

from maintenance.journal import preference_store as memory
from maintenance.journal.brief_receipt import render
from maintenance.journal.examples.brief_trial import PAGES, trial
from maintenance.journal.examples.portfolio_trial import AS_OF, CASES, snapshot
from maintenance.journal.portfolio_limits import evaluate
from maintenance.journal.strategy_card import encode
from maintenance.journal.trader_brief import build, main

DIR = Path(__file__).resolve().parents[1] / "examples"
CSV = (DIR / "strategy_fills.csv").read_bytes()
ALLOCATION = (DIR / "strategy_allocations.json").read_bytes()
AT = "2026-01-30T14:58:00Z"
LATER = "2026-01-30T15:00:01Z"


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "memory"
    memory.initialize(root)
    return root


def add(root, n, kind="max_symbol_pct", pct=25, *, entry="a", action="add", trader="one", at=AT, source="S1"):
    return memory.change(
        root, trader, action, revision=n, entry=entry, kind=kind, pct=pct, at=at, source=source
    )


def brief(root, case="index", *, trader="one", obj=None, manifest=ALLOCATION, cutoff=AS_OF):
    return build(
        root, trader, encode(obj if obj else snapshot(case)), CSV, manifest, as_of=cutoff, opening_flat=True
    )


@pytest.mark.parametrize("case", CASES)
def test_profile_cannot_change_risk(root, case):
    before = brief(root, case)
    add(root, 0)
    add(root, 1, "min_cash_pct", 35, entry="cash")
    d = brief(root, case)
    assert d["risk"] == before["risk"] == evaluate(encode(snapshot(case)), as_of=AS_OF)
    assert d["history"] == before["history"]
    assert len(d["personal"]["comparisons"]) == 4
    if case in ("mixed", "missing", "stale"):
        assert all(r["state"] == "unknown" for r in d["personal"]["comparisons"])
        assert d["risk"]["breaches"] == int(case == "mixed")
    else:
        assert [r["subject"] for r in d["personal"]["comparisons"] if r["state"] == "outside"] == [
            "AAA",
            "core",
        ]


def test_two_clocks_one_cutoff_and_exact_version_evidence(root):
    d = brief(root)
    h = d["history"]
    alpha = h["versions"]["Alpha@2"]
    beta = h["versions"]["Beta@1"]
    assert h["recent_start"] == "2026-01-01"
    assert alpha["history"]["lines"] == [4, 6] and alpha["history"]["net_usd"] == "10.00"
    assert beta["recent_30_days"]["net_usd"] == "-10.00" and beta["recent_30_days"]["lines"] == [5, 6]
    assert beta["history"]["fees_usd"] == "0.10" and beta["history"]["payoff_ratio"] == "0.1900"
    assert beta["history"]["count"] == 2 and beta["history"]["win_rate_pct"] == "50.00"
    assert h["cycles"][-1] == dict(
        symbol="AAA",
        portions=[
            dict(strategy="Alpha@2", net_usd="10.00", lines=[4, 6]),
            dict(strategy="Beta@1", net_usd="-10.00", lines=[5, 6]),
        ],
        lines=[4, 5, 6],
        days=5,
        buys=2,
        sells=1,
        closed_at="2026-01-05 10:00:00",
        net_usd="0.00",
    )
    assert [r["index"] for r in h["fills"][-1]["links"]] == [7, 8]
    assert h["source_sha256"] == sha256(CSV).hexdigest()
    assert h["manifest_sha256"] == sha256(ALLOCATION).hexdigest()
    assert memory.read(root, "one") == dict(trader="one", entries=[], revision=0)


def test_no_future_fills_or_declarations(root):
    add(root, 0, at=LATER)
    d = brief(root, cutoff="2026-01-02T11:00:00Z")
    assert len(d["history"]["fills"]) == 4
    assert len(d["history"]["cycles"]) == 1
    assert not d["profile"]["entries"]
    assert d["risk"]["unknown"] == 9
    assert b"F05" not in encode(d) and b"D05" not in render(d)
    assert b"S1" not in encode(brief(root))


def test_missing_attribution_does_not_promote_partial_results(root):
    doc = json.loads(ALLOCATION)
    doc["allocations"].pop()
    d = brief(root, manifest=encode(doc))
    h = d["history"]
    assert h["coverage"]["status"] == "partial"
    assert h["versions"]["Beta@1"]["recent_30_days"]["count"] == 0
    assert "归因不完整" in render(d).decode()
    assert "Alpha@2" not in h["versions"] or not h["versions"]["Alpha@2"]["history"]["count"]


@pytest.mark.parametrize(
    "field,val",
    [("account_id", "other"), ("portfolio_id", "other"), ("mode", "paper"), ("source_sha256", "0" * 64)],
)
def test_scope_mismatch_rejected(root, field, val):
    with pytest.raises(ValueError):
        brief(root, manifest=encode({**json.loads(ALLOCATION), field: val}))


@pytest.mark.parametrize(
    "kind,pct",
    [("max_symbol_pct", 36), ("min_cash_pct", 19), ("max_strategy_pct", 46), ("min_invested_pct", 81)],
)
def test_relaxing_hard_rules_is_not_accepted(root, kind, pct):
    add(root, 0, kind, pct)
    d = brief(root, "breach")
    assert d["risk"]["breaches"] == 4
    assert d["personal"] == dict(conflicts=[dict(reason="policy_boundary", entries=["a"])], comparisons=[])


@pytest.mark.parametrize(
    "kind,pct,why",
    [
        ("min_cash_pct", 35, "incompatible_targets"),
        ("max_strategy_pct", 30, "incompatible_targets"),
        ("max_symbol_pct", 20, "incompatible_targets"),
        ("max_strategy_pct", 35, "budget_capacity"),
    ],
)
def test_incompatible_targets(root, kind, pct, why):
    add(root, 0, "min_invested_pct", 70)
    add(root, 1, kind, pct, entry="b")
    obj = snapshot("index")
    if why == "budget_capacity":
        obj["sources"]["cash"]["value"] += 50000
    personal = brief(root, obj=obj)["personal"]
    assert personal["conflicts"] == [dict(reason=why, entries=["a", "b"])]
    assert not personal["comparisons"]


def test_duplicates_conflict_then_correct_and_preserve_other_entries(root):
    add(root, 0)
    add(root, 1, pct=30, source="conflicting", entry="b")
    add(root, 2, "min_cash_pct", 30, entry="c")
    personal = brief(root)["personal"]
    assert personal["conflicts"] == [dict(reason="different_sources", entries=["a", "b"])]
    assert [r["state"] for r in personal["comparisons"]] == ["within"]
    add(root, 3, pct=25, entry="b", source="fixed", action="correct", at=AS_OF)
    d = brief(root)
    assert not d["personal"]["conflicts"] and b"conflicting" not in encode(d)
    assert d["personal"]["comparisons"][0]["entries"] == ["a", "b"]
    assert b"conflicting" in encode(memory.read(root, "one", as_of=AT))
    assert b"fixed" in render(d)


def test_erasure_removes_revisions_and_does_not_cross_profiles(root):
    add(root, 0, source="original")
    add(root, 1, action="correct", source="changed", at=AS_OF)
    add(root, 2, "min_cash_pct", 40, entry="b", at=AS_OF)
    add(root, 0, trader="two")
    memory.change(root, "one", "clear", at=AS_OF, entry="a", revision=3)
    assert not memory.read(root, "one", as_of=AT)["entries"]
    assert len(brief(root)["personal"]["comparisons"]) == 1
    memory.change(root, "one", "clear-all", at=AS_OF, revision=4)
    assert not brief(root)["profile"]["entries"]
    assert memory.read(root, "one")["revision"] == 5
    assert len(brief(root, trader="two")["profile"]["entries"]) == 1
    with sqlite3.connect(root / "preferences.sqlite") as db:
        assert db.execute("SELECT count(*) FROM versions WHERE trader='one'").fetchone() == (0,)
    with pytest.raises(ValueError, match="stale"):
        add(root, 0)


@pytest.mark.parametrize("bad", [True, None, "20", -1, 101, 35.5])
def test_invalid_numbers(root, bad):
    with pytest.raises(ValueError):
        add(root, 0, pct=bad)


def test_edit_validation_is_atomic(root):
    add(root, 0)
    prior = memory.read(root, "one")
    for fields in [
        dict(action="correct", entry="other"),
        dict(action="correct", kind="min_cash_pct"),
        dict(entry="x", source="<script>"),
        dict(entry="y", at="2026-01-29T00:00:00Z"),
        dict(),
    ]:
        with pytest.raises(ValueError):
            add(root, 1, **fields)
        assert memory.read(root, "one") == prior
    with pytest.raises(ValueError, match="stale"):
        memory.change(root, "one", "clear-all", revision=0, at=AS_OF)


def test_before_after_comparisons_use_unrounded_values(root):
    add(root, 0, pct=30)
    obj = snapshot("index")
    assert brief(root, obj=obj)["personal"]["comparisons"][0]["state"] == "within"
    obj["sources"]["cash"]["value"] -= 1
    assert brief(root, obj=obj)["personal"]["comparisons"][0]["state"] == "outside"


def test_offline_pages_and_links(tmp_path):
    directory = tmp_path / "pages"
    trial(directory)
    for key in PAGES:
        html = (directory / f"{key}.html").read_text(encoding="utf-8")
        assert "default-src 'none'" in html and "<script" not in html
        for href in re.findall(r'href="([^"]+)"', html):
            if href.startswith("#"):
                assert f'id="{href[1:]}"' in html
            else:
                assert (directory / href).is_file()
    assert "declared-" not in (directory / "cleared.html").read_text(encoding="utf-8")
    corrected = json.loads((directory / "corrected.json").read_bytes())
    assert not corrected["personal"]["conflicts"]
    assert len(corrected["personal"]["comparisons"]) == 7
    assert all(r["state"] == "within" for r in corrected["personal"]["comparisons"])
    assert "declared-3" not in (directory / "corrected.json").read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        trial(directory)


def test_cli_export_and_non_overwrite(tmp_path, capsys):
    store = str(tmp_path / "db")
    assert main(["init", store]) == 0
    opts = [store, "one"]
    assert (
        main(
            [
                "add",
                *opts,
                "item",
                "--kind",
                "max_symbol_pct",
                "--pct",
                "27",
                "--revision",
                "0",
                "--source",
                "S1",
                "--at",
                AT,
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["show", *opts]) == 0
    assert json.loads(capsys.readouterr().out)["revision"] == 1
    snap = tmp_path / "input"
    snap.write_bytes(encode(snapshot("index")))
    out = tmp_path / "result"
    args = [
        "export",
        *opts,
        "--snapshot",
        str(snap),
        "--fills",
        str(DIR / "strategy_fills.csv"),
        "--allocations",
        str(DIR / "strategy_allocations.json"),
        "--as-of",
        AS_OF,
        "--opening-flat",
        "--output",
        str(out),
    ]
    assert main(args) == 0 and main(args) == 2
    assert main(["clear-all", *opts, "--at", AS_OF, "--revision", "1"]) == 0
    assert main([*args[:-1], str(tmp_path / "after")]) == 0
    assert (
        b"S1" in (out / "brief.json").read_bytes()
        and b"S1" not in (tmp_path / "after" / "brief.json").read_bytes()
    )
