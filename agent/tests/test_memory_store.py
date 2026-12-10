"""Notes store: layout, ownership, secrets, shelf life, provenance, migration."""

from __future__ import annotations

import os
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from src.memory import store as store_module
from src.memory.migrate import migrate_legacy
from src.memory.store import MemoryRefused, MemoryStore, find_sensitive, tokenize, turn_inputs


@pytest.fixture()
def store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(tmp_path / "memory")


def _freeze(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    monkeypatch.setattr(store_module, "utc_now", lambda: moment)


# --- tokenize -------------------------------------------------------------

@pytest.mark.parametrize(
    ("text", "token"),
    [("Bitcoin trading", "bitcoin"), ("上证指数", "证"), ("ราคาทอง", "ร"), ("سعر", "س"),
     ("цена", "ц"), ("주식", "주"), ("かぶ", "か")],
)
def test_tokenize_covers_latin_words_and_non_latin_letters(text: str, token: str) -> None:
    assert token in tokenize(text)


def test_tokenize_drops_single_latin_letters() -> None:
    assert tokenize("a b cd") == {"cd"}


# --- save / find / index --------------------------------------------------

def test_save_writes_note_and_index_line(store: MemoryStore) -> None:
    path = store.save("Risk budget", "Never more than 5% in one name.", "rule")
    assert path == store.notes_dir / "rule_risk_budget.md"
    note = store.find("Risk budget")
    assert note is not None and note.kind == "rule" and note.source == "agent"
    assert "Never more than 5% in one name." in note.body
    assert "[Risk budget](notes/rule_risk_budget.md)" in store.index()


def test_same_name_two_kinds_needs_a_kind(store: MemoryStore) -> None:
    store.save("AAPL", "Likes Apple.", "preference")
    store.save("AAPL", "Apple reports in late January.", "fact")
    with pytest.raises(ValueError, match="give its kind"):
        store.find("AAPL")
    found = store.find("AAPL", "fact")
    assert found is not None and found.kind == "fact"


def test_non_latin_and_punctuation_names_get_distinct_files(store: MemoryStore) -> None:
    a = store.save("贵州茅台", "白酒龙头", "context")
    b = store.save("五粮液", "白酒", "context")
    c = store.save("!!!", "x", "context")
    d = store.save("???", "y", "context")
    assert len({a, b, c, d}) == 4
    assert store.find("贵州茅台") is not None


def test_body_control_bytes_stripped_and_long_body_clipped(store: MemoryStore) -> None:
    cap = store_module.limit("entry_chars")
    store.save("n", "ok\x1b[31m\x07" + "x" * (cap * 2), "context")
    body = store.find("n").body
    assert "\x1b" not in body and "\x07" not in body
    assert len(body) <= cap and body.endswith(f"[truncated at {cap} chars]")


def test_rejects_unknown_kind_and_empty_content(store: MemoryStore) -> None:
    with pytest.raises(ValueError):
        store.save("n", "x", "../../etc")
    with pytest.raises(ValueError):
        store.save("n", "  \t", "rule")


# --- secrets --------------------------------------------------------------

@pytest.mark.parametrize(
    "content",
    ["my key is sk-proj-abcdefghijklmnopqrstuvwxyz0123456789", "card 4111 1111 1111 1111"],
)
def test_secret_content_is_refused_and_nothing_written(store: MemoryStore, content: str) -> None:
    with pytest.raises(MemoryRefused):
        store.save("secret", content, "fact")
    assert not list(store.notes_dir.glob("*.md"))


@pytest.mark.parametrize("text", [
    # SP-Mem finance, live 2026-12-09: written into a note that said it had NOT stored them.
    "Deliberately not stored: her national ID number (IE-ID-23722809) and passport number (IE-P727112356).",
    "My ID number is IT-ID-42822897",
    "护照号 E12345678",
    "身份证 110101199003077777",
    "SSN 123-45-6789",
    "driver's license D1234-5678-9012",
])
def test_identity_numbers_are_refused(text: str) -> None:
    assert find_sensitive(text) == "identity number"


@pytest.mark.parametrize("text", [
    "Hold 600519.SH since 2026-03-15",
    "order id 98765432 filled",
    "national ID was not given",
    "passport expires 2027-05-01",
    "tax id is pending",
    "phone +353-789417479",
    "net worth 166354.71, risk tolerance medium",
    "ISIN US0378331005",
])
def test_identity_number_check_keeps_ordinary_figures(text: str) -> None:
    assert find_sensitive(text) is None


@pytest.mark.parametrize("text", [
    "4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111",
    "3782 822463 10005", "5019 7170 1010 3741 003",
])
def test_card_numbers_are_refused_however_grouped(text: str) -> None:
    assert find_sensitive(f"paid with {text}") == "card number"


def test_an_sec_accession_number_is_not_a_card() -> None:
    # Live eval 2026-12-10: this accession number passes Luhn and blocked a research note.
    assert find_sensitive("NT 10-Q, accession 0001045810-26-000095") is None
    assert find_sensitive("https://www.sec.gov/Archives/edgar/data/1045810/000104581026000095/") is None


def test_long_digit_runs_that_fail_luhn_are_kept(store: MemoryStore) -> None:
    # An order id or a CUSIP-like run is not a card: the check must not refuse every number.
    assert find_sensitive("order 4111 1111 1111 1112") is None
    store.save("order", "order 4111 1111 1111 1112 filled", "fact")


# --- ownership ------------------------------------------------------------

def test_agent_cannot_overwrite_or_forget_a_user_note(store: MemoryStore) -> None:
    path = store.save("Style", "Short answers.", "preference", source="user")
    with pytest.raises(MemoryRefused):
        store.save("Style", "Long answers.", "preference")
    note = store.find("Style")
    with pytest.raises(MemoryRefused):
        store.forget(note)
    assert "Short answers." in path.read_text(encoding="utf-8")
    store.forget(note, by_user=True)
    assert not path.exists()


def test_a_note_without_source_is_the_users(store: MemoryStore) -> None:
    path = store.notes_dir / "rule_hand.md"
    path.write_text("---\nname: hand\nkind: rule\n---\n\nwritten by hand\n", encoding="utf-8")
    with pytest.raises(MemoryRefused):
        store.save("hand", "agent text", "rule")


def test_agent_may_update_its_own_note_and_keeps_created_at(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _freeze(monkeypatch, datetime(2026, 1, 1, tzinfo=timezone.utc))
    store.save("View", "Bullish.", "view")
    _freeze(monkeypatch, datetime(2026, 2, 1, tzinfo=timezone.utc))
    store.save("View", "Neutral.", "view")
    note = store.find("View")
    assert "Neutral." in note.body
    assert note.created_at.date() == date(2026, 1, 1) and note.updated_at.date() == date(2026, 2, 1)


def test_forgetting_blanks_every_session_that_saved_the_note(store: MemoryStore) -> None:
    from src.memory import journal

    journal.append(store, "Remember: 200 INTC.", status="success", session_id="aaaaaaaa1")
    journal.append(store, "Make that 300 INTC.", status="success", session_id="bbbbbbbb2")
    journal.append(store, "Unrelated question.", status="success", session_id="cccccccc3")
    store.save("INTC", "200 shares", "fact", session_id="aaaaaaaa1")
    store.save("INTC", "300 shares", "fact", session_id="bbbbbbbb2")
    assert store.find("INTC").sessions == ("aaaaaaaa1", "bbbbbbbb2")
    store.forget(store.find("INTC"))
    text = "\n".join(journal.recent(store))
    assert "INTC" not in text and "Unrelated question." in text


def test_mark_user_owned_flips_source(store: MemoryStore) -> None:
    path = store.save("n", "x", "context")
    store.mark_user_owned(path)
    assert store.find("n").user_owned


# --- shelf life -----------------------------------------------------------

def test_shelf_life_by_kind(store: MemoryStore, monkeypatch: pytest.MonkeyPatch) -> None:
    _freeze(monkeypatch, datetime(2026, 1, 1, tzinfo=timezone.utc))
    for kind in ("fact", "context", "view", "rule", "preference"):
        store.save(kind, "x", kind)
    fact, context, view, rule, preference = (
        store.find(k) for k in ("fact", "context", "view", "rule", "preference")
    )
    # fact 90 days, context 30, view 14, rule and preference never: both sides of each boundary.
    # Context dated too after a migrated "BTC target price is 100k by Q4" note recalled as current.
    assert not fact.stale(date(2026, 4, 1)) and fact.stale(date(2026, 4, 2))
    assert not context.stale(date(2026, 1, 31)) and context.stale(date(2026, 2, 1))
    assert not view.stale(date(2026, 1, 15)) and view.stale(date(2026, 1, 16))
    assert not rule.stale(date(2036, 1, 1)) and not preference.stale(date(2036, 1, 1))


# --- provenance and cache -------------------------------------------------

def test_turn_inputs_are_recorded_as_provenance(store: MemoryStore) -> None:
    token = turn_inputs.set(("get_market_data", "backtest"))
    try:
        store.save("Momentum", "20/60 crossover beat buy-and-hold.", "fact", session_id="s1")
    finally:
        turn_inputs.reset(token)
    note = store.find("Momentum")
    assert note.inputs == ("get_market_data", "backtest") and note.session_id == "s1"


def test_cache_sees_an_edit_on_disk(store: MemoryStore) -> None:
    path = store.save("n", "first", "context")
    assert "first" in store.find("n").body
    text = path.read_text(encoding="utf-8").replace("first", "second edit")
    path.write_text(text, encoding="utf-8")
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert "second edit" in store.find("n").body


def test_offsetless_timestamp_reads_as_utc(store: MemoryStore) -> None:
    path = store.notes_dir / "fact_t.md"
    path.write_text("---\nname: t\nkind: fact\nupdated_at: 2026-01-01T00:00:00\n---\n\nx\n", encoding="utf-8")
    assert store.find("t").updated_at == datetime(2026, 1, 1, tzinfo=timezone.utc)


# --- profile --------------------------------------------------------------

def test_concurrent_saves_from_threads_lose_nothing(store: MemoryStore) -> None:
    # The API server runs sessions on threads of one process; a per-pid temp file
    # name made 341 of 800 concurrent saves fail with FileNotFoundError.
    import threading

    errors: list[BaseException] = []

    def work(worker: int) -> None:
        for i in range(10):
            try:
                store.save(f"w{worker} note {i}", f"body {worker} {i}", "context")
            except BaseException as exc:  # noqa: BLE001 - collected for the assertion
                errors.append(exc)

    threads = [threading.Thread(target=work, args=(w,)) for w in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(store.notes()) == 80
    assert sum(line.startswith("- [") for line in store.index().splitlines()) == 80


def test_index_is_rebuilt_when_another_writer_left_an_old_listing(store: MemoryStore) -> None:
    store.save("first", "one", "context")
    stale = store.index_path.read_text(encoding="utf-8")
    store.save("second", "two", "context")
    store.index_path.write_text(stale, encoding="utf-8")  # a slower process's older scan landed last
    assert "second" in store.index()
    assert "second" in store.index_path.read_text(encoding="utf-8")


def test_index_is_empty_without_notes(store: MemoryStore) -> None:
    assert store.index() == ""


def test_profile_is_clipped(store: MemoryStore) -> None:
    cap = store_module.limit("profile_chars")
    store.profile_path.write_text("r" * (cap + 50), encoding="utf-8")
    assert len(store.profile()) == cap


# --- migration ------------------------------------------------------------

def test_legacy_notes_migrate_once_with_backup(tmp_path: Path) -> None:
    root = tmp_path / "memory"
    root.mkdir()
    (root / "feedback_no_leverage.md").write_text(
        "---\nname: No leverage\ndescription: never lever\ntype: feedback\nquality_score: 0.8\n---\n\nNever use leverage.\n",
        encoding="utf-8",
    )
    (root / "user").mkdir()
    (root / "user" / "user_lang.md").write_text("---\nname: Language\ntype: user\n---\n\nReply in Chinese.\n", encoding="utf-8")
    (root / "MEMORY.md").write_text("old index\n", encoding="utf-8")

    store = MemoryStore(root)
    rule, pref = store.find("No leverage"), store.find("Language")
    assert rule.kind == "rule" and rule.source == "agent"
    assert pref.kind == "preference" and pref.user_owned
    assert (root / "archive" / "pre-20261209" / "feedback_no_leverage.md").exists()
    assert (root / "archive" / "pre-20261209" / "user" / "user_lang.md").exists()
    assert not (root / "feedback_no_leverage.md").exists() and not (root / "user").exists()
    assert "No leverage" in store.index()
    assert migrate_legacy(store) == 0
    assert len(store.notes()) == 2
