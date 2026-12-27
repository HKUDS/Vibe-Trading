"""Independent expectations for read capabilities, information time and instrument joins."""

from hashlib import sha256
import json
from pathlib import Path
import re

import pytest

from maintenance.journal import venue_access as access
from maintenance.journal.examples.scope_samples import samples
from maintenance.journal.examples.scope_trial import ACCESS, CASES, CUTOFF, END, START, trial
from maintenance.journal.scope_receipt import render
from maintenance.journal.strategy_card import encode
from maintenance.journal.venue_scope import read, main

BASE = dict(venues=["north"], account="demo", month="2026-01", as_of=START)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(access, "_now", lambda: ACCESS)


def issue(root, files):
    access.provision(root, files, starts=START, expires=END)
    return (root / "reader.key").read_bytes()


def report(tmp_path, case="index", as_of=START, files=None):
    root = tmp_path / "reader"
    files = files or samples(case)
    key = issue(root, files)
    return read(root, key, **(BASE | dict(venues=list(files), as_of=as_of)))


@pytest.mark.parametrize(
    "override,reason",
    [
        (dict(action="trade"), "action_denied"),
        (dict(action="withdraw"), "action_denied"),
        (dict(action="transfer"), "action_denied"),
        (dict(action="read_keys"), "action_denied"),
        (dict(action="*"), "action_denied"),
        (dict(account="other"), "scope_denied"),
        (dict(month="2026-02"), "scope_denied"),
        (dict(venues=["north", "harbor"]), "venue_denied"),
        (dict(venues=["../orbit"]), "venue_denied"),
        (dict(venues=[]), "venue_denied"),
        (dict(venues=["north", "north"]), "venue_denied"),
        (dict(as_of="2026-02-03T12:00:01Z"), "future_cutoff"),
    ],
)
def test_entire_request_denied_before_read(tmp_path, monkeypatch, override, reason):
    root = tmp_path / "desk"
    key = issue(root, {"north": samples("index")["north"]})
    monkeypatch.setattr(access, "load", lambda *args: pytest.fail("opened restricted data"))
    with pytest.raises(PermissionError, match=reason):
        read(root, key, **(BASE | override))


def test_credentials_revocation_and_exclusive_expiry(tmp_path, monkeypatch):
    root = tmp_path / "desk"
    key = issue(root, samples("index"))
    monkeypatch.setattr(access, "_now", lambda: START)
    data = read(root, key, **BASE)
    assert len(data["venues"]) == 1 and data["complete"]
    assert key not in encode(data) and sha256(key).hexdigest().encode() not in render(data)
    monkeypatch.setattr(access, "load", lambda *args: pytest.fail("read after denial"))
    with pytest.raises(PermissionError, match="invalid_key"):
        read(root, b"other", **BASE)
    for at in ("2026-01-31T23:59:59Z", END):
        monkeypatch.setattr(access, "_now", lambda: at)
        with pytest.raises(PermissionError, match="inactive"):
            read(root, key, **(BASE | dict(as_of=CUTOFF)))
    monkeypatch.setattr(access, "_now", lambda: ACCESS)
    access.revoke(root)
    with pytest.raises(PermissionError, match="revoked"):
        read(root, key, **BASE)


@pytest.mark.parametrize("resource", access.RESOURCES)
def test_digest_binds_every_input(tmp_path, resource):
    root = tmp_path / "desk"
    key = issue(root, samples("index"))
    source = root / "north" / (resource + ".csv")
    source.write_bytes(source.read_bytes() + b"\n")
    with pytest.raises(PermissionError, match="changed_source"):
        read(root, key, **BASE)


def test_originals_and_clock_conversion(tmp_path):
    d = report(tmp_path)
    assert d["complete"] and d["counts"]["settled"] == d["counts"]["visible"] == 7
    assert len(d["groups"]) == 3
    for panel in d["venues"]:
        original = Path(__file__).resolve().parents[1] / "examples" / "venue_fees" / (panel["venue"] + ".csv")
        assert sha256(original.read_bytes()).hexdigest() == panel["files"]["trades"]
        for r in panel["rows"]:
            ref = r["refs"][0]
            assert ref["raw"] == original.read_text(encoding="utf-8").splitlines()[ref["line"] - 1]
            assert r["executed_at"] <= r["obtained_at"] <= START
            assert (
                r["executed_at"] <= r["settlement"]["settled_at"] <= r["settlement"]["obtained_at"] <= START
            )
    assert d["venues"][1]["rows"][0]["executed_at"] == "2026-01-05T16:30:00Z"


def test_no_future_data_or_early_settlement(tmp_path):
    d = report(tmp_path, as_of=CUTOFF)
    assert d["counts"] == dict(
        visible=5, withheld=2, settled=3, pending=2, invalid_settlement=0, unresolved=0
    )
    assert not d["complete"]
    harbor = d["venues"][1]
    assert len(harbor["rows"]) == 1 and harbor["rows"][0]["settlement"] == dict(state="pending", refs=[])
    for payload in (encode(d), render(d)):
        for hidden in (
            "2026/01/07 00:30:00",
            "2026-01-06T12:00:00Z",
            "2026-01-07T09:00:00Z",
            "demo,T3",
            "2026-01-07T16:05:00Z",
        ):
            assert hidden.encode() not in payload


@pytest.mark.parametrize(
    "instant,expected",
    [
        ("2026-01-05T15:00:00Z", (0, 0)),
        ("2026-01-05T15:00:01Z", (1, 0)),
        ("2026-01-06T14:00:00Z", (1, 0)),
        ("2026-01-06T14:05:00Z", (1, 1)),
        ("2026-01-06T15:00:00Z", (2, 1)),
    ],
)
def test_cutoff_second_inclusive(tmp_path, instant, expected):
    panel = report(tmp_path, as_of=instant)["venues"][0]
    assert (len(panel["rows"]), sum(r["settlement"]["state"] == "settled" for r in panel["rows"])) == expected


def test_aliases_reused_codes_and_different_quotes(tmp_path):
    d = report(tmp_path, "identity")
    assert d["complete"] and len(d["groups"]) == 6 and d["counts"]["visible"] == 11
    assert {r["symbol"] for r in d["groups"]["equity/EQ-101/USD"]} == {"AAA", "AAA.US"}
    assert d["groups"]["equity/EQ-303/USD"] == [dict(venue="harbor", execution_id="T4", symbol="AAA")]
    assert d["groups"]["spot/TOKEN-18/USD"][0]["symbol"] == "AAA/USD"
    assert len(d["groups"]["spot/TOKEN-91/USD"]) == 3
    assert len(d["groups"]["spot/TOKEN-91/EUR"]) == 1
    assert d["venues"][2]["rows"][3]["trade"]["currency"] == "EUR"


def test_gaps_do_not_guess_or_erase_other_evidence(tmp_path):
    d = report(tmp_path, "gaps")
    assert not d["complete"] and d["counts"]["unresolved"] == 5
    north, harbor, orbit = d["venues"]
    assert north["withheld"] == dict(invalid_receipt=1)
    assert north["issues"][0]["trade_line"] == 3
    assert north["issues"][0]["refs"][0]["line"] == 4
    assert harbor["rows"][1]["asset"]["refs"][0]["line"] == 2
    assert north["rows"][0]["settlement"]["state"] == "invalid_settlement"
    assert [r["asset"]["state"] for r in harbor["rows"]] == ["ambiguous", "unmapped"]
    assert len(harbor["rows"][0]["asset"]["refs"]) == 2
    assert all(r["asset"]["state"] == "identity_conflict" for r in orbit["rows"])
    assert list(d["groups"]) == ["equity/EQ-101/USD"]


def test_mapping_must_be_known_and_valid_at_execution(tmp_path):
    files = samples("index")
    row = files["north"]["assets"]
    files["north"]["assets"] = row.replace(b"2027-01-01T00:00:00Z", b"2026-01-06T15:00:00Z") + (
        b"north,AAA,equity,EQ-NEW,USD,2026-01-06T15:00:00Z,2027-01-01T00:00:00Z,2026-02-02T12:00:00Z\n"
    )
    d = report(tmp_path, files=files)
    assert d["venues"][0]["rows"][0]["asset"]["base_id"] == "EQ-101"
    assert d["venues"][0]["rows"][1]["asset"]["state"] == "unmapped"
    assert b"EQ-NEW" not in encode(d)
    later = read(
        tmp_path / "reader", (tmp_path / "reader/reader.key").read_bytes(), **(BASE | dict(as_of=ACCESS))
    )
    assert later["venues"][0]["rows"][1]["asset"]["base_id"] == "EQ-NEW"


@pytest.mark.parametrize(
    "name,old,new",
    [("events", b"demo,", b"other,"), ("trades", b"demo,", b"other,"), ("assets", b"north,", b"orbit,")],
)
def test_mixed_scopes_block_the_batch(tmp_path, name, old, new):
    files = samples("index")
    files["north"][name] = files["north"][name].replace(old, new, 1)
    with pytest.raises(PermissionError):
        report(tmp_path, files=files)


def test_mismatched_pair_quote_rejected(tmp_path):
    files = samples("identity")
    files["orbit"]["trades"] = files["orbit"]["trades"].replace(b"XCO/EUR", b"XCO/USD")
    with pytest.raises(ValueError, match="invalid_symbol"):
        report(tmp_path, files=files)


def test_cli_denied_has_no_output_and_read_does_not_mutate(tmp_path):
    root = tmp_path / "archive"
    assert main(["init", str(root), "--venues", "north", "--starts", START, "--expires", END]) == 0

    def state():
        return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

    original = state()
    out = tmp_path / "output"
    args = [
        "read",
        str(root),
        "--key",
        str(root / "reader.key"),
        "--venues",
        "north",
        "--account",
        "demo",
        "--month",
        "2026-01",
        "--as-of",
        START,
        "--output",
        str(out),
    ]
    assert main(args + ["--action", "order"]) == 3 and not out.exists()
    assert main(args[:-1] + [str(root / "write")]) == 2
    assert main(args) == 0 and main(args) == 2
    assert original == state() and json.loads((out / "result.json").read_bytes())["complete"]
    assert main(["revoke", str(root)]) == 0
    assert main(args) == 3


def test_demo_links_and_denial_count(tmp_path):
    root = tmp_path / "trial"
    trial(root)
    assert not list(root.rglob("*.key"))
    data = json.loads((root / "access.json").read_bytes())
    assert len(data["denied_tests"]) == 9 and data["scope"]["venues"] == ["north"]
    for key in CASES:
        html = (root / f"{key}.html").read_text(encoding="utf-8")
        assert "default-src 'none'" in html and "<script" not in html
        for href in re.findall(r'href="([^"]+)"', html):
            if href.startswith("#"):
                assert f'id="{href[1:]}"' in html
            else:
                assert (root / href).is_file()
