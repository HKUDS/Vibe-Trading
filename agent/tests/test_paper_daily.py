"""Background settlement has the same authority as local daily simulation."""

from contextlib import closing
from datetime import datetime, timedelta, UTC
import sqlite3

import pytest

from src.paper import daily
from src.paper.ledger import Ledger
from src.paper.service import read

START = datetime(2026, 12, 7, 1, tzinfo=UTC)
END = START + timedelta(hours=22)


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        return [ledger.create(c, c, 10000, START, request_id=c) for c in ("HKD", "USD")]


def test_due_by_exchange_repeat_and_restart(accounts, tmp_path):
    hk, us = accounts
    for hour, ready in [(7, []), (9, [hk]), (21, [hk]), (22, [hk, us])]:
        result = daily.run_daily(now=START.replace(hour=hour), diagnose=lambda _: pytest.fail("unexpected LLM"))
        assert result["calls"] == result["tokens"] == 0
        assert [aid for aid in accounts if read("show", aid)["daily"]["status"] == "settled"] == ready
    assert daily.run_daily(now=END)["checked"] == 0
    with closing(sqlite3.connect(tmp_path / "paper/daily.lock")) as db:
        db.execute("BEGIN IMMEDIATE")
        assert daily.run_daily(now=END + timedelta(days=1))["status"] == "busy"
    assert daily.run_daily(now=END + timedelta(days=1))["checked"] == 2


def test_stopped_shadow_skipped(accounts, tmp_path):
    with Ledger.open(tmp_path / "paper/paper.db") as ledger, ledger.transaction() as db:
        db.execute(
            """INSERT INTO shadow_links(account_id,source_id,version,anchor,opened,last_source,ended)
               VALUES(?, 'source','v','2026-12-07','2026-12-07','v','2026-12-07')""",
            (accounts[0],),
        )
    assert daily.run_daily(now=END)["accounts"] == 1


def test_incident_batch_recovers_without_duplicate_charge(accounts, monkeypatch, tmp_path):
    original = daily._advance
    monkeypatch.setattr(daily, "_advance", lambda *_: "not_ready")
    seen = []

    def review(reason):
        seen.append(reason)
        return "Check the close.", {"total_tokens": 14}

    for i in range(6):
        outcome = daily.run_daily(now=END + timedelta(minutes=16 * i), diagnose=review)
        assert outcome["tokens"] == (14 if i == 2 else 0)
    assert seen == ["not_ready"]
    with closing(sqlite3.connect(tmp_path / "paper/paper.db")) as db:
        assert db.execute("SELECT accounts,tokens FROM daily_diagnostics").fetchall() == [(2, 14)]
    monkeypatch.setattr(daily, "_advance", original)
    assert daily.run_daily(now=END + timedelta(hours=2), diagnose=review)["calls"] == 0
    state = read("show", accounts[0])["daily"]
    assert state["status"] == "settled" and state["last_incident"]["reason"] == "not_ready"


def test_agent_unavailable_and_account_isolation(accounts, monkeypatch):
    original = daily._advance

    def fault(ledger, account, *args):
        if account["id"] == accounts[0]:
            raise RuntimeError("do not disclose me")
        return original(ledger, account, *args)

    def offline(reason):
        assert reason == "settlement_error"
        raise OSError("provider unavailable")

    monkeypatch.setattr(daily, "_advance", fault)
    for minute in [0, 16, 32, 48]:
        result = daily.run_daily(now=END + timedelta(minutes=minute), diagnose=offline)
        assert result["calls"] == int(minute == 32)
        if minute == 32:
            assert result["tokens"] is None
    assert read("show", accounts[1])["daily"]["status"] == "settled"
    state = read("show", accounts[0])["daily"]
    assert state["agent_error"] and "disclose" not in str(state)
    assert daily.run_daily(now=END + timedelta(days=2), diagnose=offline)["calls"] == 1


def test_explicit_tracking_does_not_seed_a_second_global_sweep(accounts, monkeypatch, tmp_path):
    from src.config.accessor import reset_env_config
    from src.scheduling.system_jobs import ensure_system_jobs
    from src.scheduled_research.store import ScheduledResearchJobStore

    monkeypatch.setenv("VIBE_TRADING_PAPER_AUTO_SETTLE", "1")
    reset_env_config()
    try:
        store = ScheduledResearchJobStore(path=tmp_path / "jobs.json")
        ensure_system_jobs(store)
        assert daily.enabled()
        assert store.get("system:paper-settle") is None
    finally:
        reset_env_config()


def test_daily_checks_calendar_coverage(accounts, monkeypatch, caplog):
    from src.paper import calendar

    monkeypatch.setitem(calendar._CONFIG, "coverage_warning_days", 100_000)
    daily.run_daily(now=START, selected=[])
    assert "Paper calendar" in caplog.text
