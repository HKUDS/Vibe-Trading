"""Venue-specific mapping, explicit fee proof, and closed-by-default export gates."""

from hashlib import sha256
import json
import re

import pytest

from maintenance.journal.examples.venue_trial import CASES, example, trial
from maintenance.journal.preflight_trades import preflight
from maintenance.journal.strategy_card import encode
from maintenance.journal.venue_fees import PROFILES, main, reconcile
from maintenance.journal.venue_receipt import render


def check(venue, source, ledger):
    return reconcile(venue, source, ledger, account="demo", month="2026-01")


@pytest.mark.parametrize("venue", PROFILES)
@pytest.mark.parametrize("case", CASES)
def test_all_twelve_cases(venue, case):
    source, ledger = example(venue, case)
    result, csv = check(venue, source, ledger)
    assert result["verified"] == (case == "index")
    assert bool(csv) == (case == "index" and venue != "orbit")
    assert result["rules_sha256"] == sha256(encode(result["rules"])).hexdigest()
    assert result["trades"]["sha256"] == sha256(source).hexdigest()
    assert result["ledger"]["sha256"] == (sha256(ledger).hexdigest() if ledger else None)
    assert [p["execution_id"] for p in result["pairs"]] == (["T1", "T2", "T3"] if venue == "orbit" else ["T1", "T2"])
    if case == "missing":
        assert result["trades"]["issues"][0]["code"] == "missing_field"
        assert result["unknown"] == (2 if venue == "north" else 1)
    elif case == "mismatch":
        assert result["mismatches"] == (2 if venue == "north" else 1)
        assert result["pairs"][0]["delta"] == {"north": "0.01", "harbor": "-0.01", "orbit": "0.00001"}[venue]
    elif case == "insufficient":
        assert result["unknown"] == (2 if venue == "harbor" else 1)
        assert (
            result["ledger"]["issues"][0]["code"]
            == dict(north="not_final", harbor="missing_file", orbit="incomplete_scope")[venue]
        )
    if csv:
        assert preflight(csv)[1] == csv
        assert result["equity_preflight"]["normalized_sha256"] == sha256(csv).hexdigest()
        assert len(result["lineage"]) == 2


def test_equity_scope_and_offsetting_differences():
    r, _ = check("north", *example("north", "mismatch"))
    assert r["compared_totals"]["USD"] == dict(export="0.2", statement="0.2", delta="0")
    assert [p["delta"] for p in r["pairs"]] == ["0.01", "-0.01"]
    assert [p["fee_lines"] for p in r["pairs"]] == [[3], [2]]
    assert not r["verified"]


def test_harbor_local_times_fee_composition_and_reordered_header():
    source, ledger = example("harbor", "index")
    source = b"\n".join(b",".join(reversed(line.split(b","))) for line in source.splitlines())
    r, csv = check("harbor", source, ledger)
    assert r["verified"] and r["compared_totals"]["USD"]["export"] == "0.15"
    assert csv.splitlines()[1] == b"T1,2026-01-05 16:30:00,BBB,buy,3,30,90,0.09,USD"
    assert r["trades"]["rows"][1]["fields"]["venue_fee"] == "0.04"
    assert r["lineage"][0] == dict(normalized_record=2, source_line=2, source_end_line=2, fee_line=2)


def test_spot_assets_rebates_and_explicit_zero():
    r, csv = check("orbit", *example("orbit", "index"))
    assert r["compared_totals"] == dict(
        XCO=dict(export="0.00025", statement="0.00025", delta="0"),
        USD=dict(export="-0.003", statement="-0.003", delta="0"),
    )
    assert r["pairs"][-1]["delta"] == "0" and csv is None
    r, _ = check("orbit", *example("orbit", "insufficient"))
    assert r["pairs"][-1]["delta"] is None and r["pairs"][-1]["reason"] == "missing_evidence"


@pytest.mark.parametrize(
    "old,new,code",
    [
        (b"north,", b"harbor,", "wrong_scope"),
        (b",demo,", b",demo2,", "wrong_scope"),
        (b"2026-01", b"2025-12", "wrong_scope"),
        (b"N-JAN", b"OTHER", "mixed_statements"),
        (b",final,2", b",final,3", "incomplete_scope"),
        (b",final,2", b",pending,2", "not_final"),
        (b"0.080", b"1e-3", "invalid_decimal"),
        (b"0.080", b"", "missing_field"),
        (b"total_fee", b"total", "missing_field"),
        (b"total_fee", b"account", "invalid_header"),
    ],
)
def test_bad_statement_cannot_pass(old, new, code):
    source, ledger = example("north", "index")
    r, csv = check("north", source, ledger.replace(old, new, 1))
    assert not r["verified"] and not csv
    assert code in {i["code"] for i in r["ledger"]["issues"]}


@pytest.mark.parametrize(
    "old,new,code",
    [
        (b"demo,", b"demo1,", "wrong_scope"),
        (b",B,", b",bid,", "invalid_side"),
        (b",200,", b",199.99,", "invalid_gross"),
        (b",100,", b",NaN,", "invalid_decimal"),
        (b",USD", b",EUR", "invalid_currency"),
        (b"15:00:00", b"15:00", "invalid_time"),
        (b"2026-01-", b"2026-02-", "wrong_scope"),
        (b",AAA,", b",AAA/USD,", "invalid_symbol"),
        (b"T1", b"=SUM(1)", "invalid_id"),
        (b"Account", b"Ticker", "invalid_header"),
        (b",B,", b",B,extra,", "wrong_width"),
        (b"T1", b'"T1', "invalid_csv"),
    ],
)
def test_bad_export_cannot_pass(old, new, code):
    source, ledger = example("north", "index")
    r, csv = check("north", source.replace(old, new, 1), ledger)
    assert not r["verified"] and not csv and code in {i["code"] for i in r["trades"]["issues"]}


def test_unrelated_statement_extra_record_duplicate_and_wrong_asset():
    source, ledger = example("north", "index")
    for src, fees in ((source.replace(b"T2", b"T1"), ledger), (source, ledger.replace(b"T2", b"T1"))):
        r, csv = check("north", src, fees)
        assert not csv and r["pairs"][0]["reason"] == "duplicate_id"
    r, csv = check("north", source, ledger.replace(b"T2", b"T3"))
    assert not csv and [p["reason"] for p in r["pairs"]] == ["equal", "missing_evidence", "statement_only"]
    r, csv = check("north", source, ledger.replace(b"USD", b"XCO", 1))
    assert not csv and r["pairs"][1]["reason"] == "currency_mismatch" and r["pairs"][1]["delta"] is None
    r, csv = check("north", source, source)
    assert not csv and any(i["code"] == "same_source" for i in r["ledger"]["issues"])


def test_exact_subcent_difference_and_unclosed_equity_gate():
    source, ledger = example("north", "index")
    r, csv = check("north", source, ledger.replace(b"0.080", b"0.080000000000000001"))
    assert not csv and r["pairs"][1]["delta"] == "-0.000000000000000001"
    r, csv = check("north", source.replace(b",S,", b",B,"), ledger)
    assert r["verified"] and not csv and r["equity_preflight"]["status"] == "blocked"


@pytest.mark.parametrize("raw", [None, b"", b"\xff", b"venue,account\n"])
def test_no_statement_never_defaults_to_zero(raw):
    source, _ = example("north", "index")
    r, csv = check("north", source, raw)
    assert not csv and not r["verified"] and r["compared_totals"] == {}


def test_multiline_raw_and_escaped_evidence():
    source, ledger = example("north", "index")
    source = b"\xef\xbb\xbf" + source.replace(b"CCY\n", b"CCY,Note\n").replace(b"USD\n", b'USD,"<script>\nhello"\n')
    r, csv = check("north", source, ledger)
    assert csv and r["trades"]["rows"][1]["end"] == 3
    assert r["lineage"][1] == dict(normalized_record=3, source_line=4, source_end_line=5, fee_line=2)
    html = render([r])
    assert b"&lt;script&gt;" in html and b"<script>" not in html and b"L4" in html


def test_demo_and_cli_files(tmp_path):
    root = tmp_path / "demo"
    trial(root)
    for case in CASES:
        html = (root / f"{case}.html").read_text(encoding="utf-8")
        assert "default-src 'none'" in html and "<script" not in html
        for href in re.findall(r'href="([^"]+)"', html):
            if href.startswith("#"):
                assert f'id="{href[1:]}"' in html
            else:
                assert (root / href).is_file()
    with pytest.raises(FileExistsError):
        trial(root)
    source = root / "index" / "north.csv"
    args = ["north", str(source), "--account", "demo", "--month", "2026-01", "--output"]
    original = source.read_bytes()
    assert main([*args, str(tmp_path / "missing")]) == 1
    assert not (tmp_path / "missing" / "normalized.csv").exists()
    target = tmp_path / "valid"
    command = [*args, str(target), "--statement", str(root / "index" / "north.fees.csv")]
    assert main(command) == 0 and main(command) == 2
    assert (target / "normalized.csv").is_file() and source.read_bytes() == original
    assert json.loads((target / "result.json").read_bytes())["verified"]


@pytest.mark.parametrize(
    "venue, symbol, fees, net",
    [("north", "AAA", "0.20", "19.80"), ("harbor", "BBB", "0.15", "2.85")],
)
def test_broker_export_imports_into_installed_journal(venue, symbol, fees, net):
    from maintenance.journal.review_trades import build_report, verify_report

    result, raw = check(venue, *example(venue, "index"))
    audit = verify_report(raw, encode(build_report(raw)), verify_fifo=True)
    assert audit["source_sha256"] == result["equity_preflight"]["normalized_sha256"]
    assert audit["source_rows"] == 2
    assert audit["cash_check"]["fees"] == fees
    assert audit["cash_check"]["net_trade_cash"] == audit["recomputed_fifo_pnl"] == net
    (match,) = audit["fifo_matches"]
    assert (match["symbol"], match["buy_execution_id"], match["sell_execution_id"]) == (symbol, "T1", "T2")
