"""Business outcomes, resource limits and host-independent queue recovery."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json

import pytest

from src.config.accessor import reset_env_config
from src.paper.ledger import Ledger
from src.scheduling import automation as runtime
from src.scheduled_research.models import ScheduledResearchJob
from src.scheduled_research.store import LegacyImportError, ScheduledResearchJobStore
from src.scheduled_research.executor import ScheduledResearchExecutor
from src.scheduled_research import proposals


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.delenv("VIBE_TRADING_ENABLE_SCHEDULER", raising=False)
    monkeypatch.delenv("VIBE_TRADING_PAPER_AUTO_SETTLE", raising=False)
    reset_env_config()
    (tmp_path / "paper").mkdir()
    yield tmp_path
    reset_env_config()


def account(home, automatic=True, label="USD"):
    with Ledger.open(home / "paper/paper.db") as ledger:
        return "paper:" + ledger.create(
            label, label, 10000, datetime.now(UTC) - timedelta(days=6), request_id=label, automatic=automatic
        )


def test_two_hosts_one_claim_and_stale_recovery(home):
    key = account(home)
    manual = account(home, False, "HKD")
    runtime.snapshot()
    now = runtime._now()
    with ThreadPoolExecutor(2) as pool:
        batches = list(pool.map(lambda host: runtime._claim(host, "worker", "paper", now), ["a", "b"]))
    assert [r["id"] for batch in batches for r in batch] == [key]
    assert not runtime._claim("third", "worker", "paper", now + 1)
    assert runtime._claim("third", "worker", "paper", now + runtime.LEASE + 1)[0]["id"] == key
    assert not runtime.snapshot(manual)["tasks"][0]["enabled"]


def test_paper_worker_actual_catchup_pause_and_manual(home):
    key = account(home)
    w = runtime.Worker("worker")
    w._plan()
    runtime._work(w.owner, w.mode, "paper")
    task = runtime.snapshot(key)["tasks"][0]
    assert task["history"][0]["outcome"] == "settled"
    assert task["details"]["last_success"]
    assert task["history"][0]["calls"] == 0
    assert task["due"] > runtime._now()
    assert not runtime._claim("second", "api", "paper", runtime._now())
    draft = proposals.propose_control(key, "pause")
    assert runtime.snapshot(key)["tasks"][0]["enabled"]
    proposals.commit_proposal(draft["proposal_id"])
    assert not runtime.snapshot(key)["tasks"][0]["enabled"]
    runtime.control(key, "check")
    runtime.control(key, "check")
    runtime._work(w.owner, w.mode, "paper")
    task = runtime.snapshot(key)["tasks"][0]
    assert not task["enabled"] and len(task["history"]) == 2
    assert task["history"][0]["outcome"] == "no_change"
    asyncio.run(w.stop())
    assert runtime.snapshot(key)["tasks"][0]["host"] is None
    with pytest.raises(ValueError, match="offline"):
        runtime.control(key, "check")


def test_explicit_opt_out_and_old_accounts(home, monkeypatch):
    key = account(home)
    with Ledger.open(home / "paper/paper.db") as ledger, ledger.transaction() as db:
        db.execute("DELETE FROM tracking_defaults")
    assert not runtime.snapshot(key)["tasks"][0]["enabled"]
    monkeypatch.setenv("VIBE_TRADING_ENABLE_SCHEDULER", "0")
    monkeypatch.setenv("VIBE_TRADING_PAPER_AUTO_SETTLE", "0")
    reset_env_config()
    assert not runtime.enabled()
    assert not runtime.snapshot()["paper_allowed"]


def test_thesis_retry_and_duplicate_protection(home, monkeypatch):
    from src.memory import theses
    from src.memory.store import MemoryStore

    store = MemoryStore(home / "memory")
    opening = datetime.now(UTC) - timedelta(days=220)
    monkeypatch.setattr(theses, "utc_now", lambda: opening)
    thesis = theses.save_thesis(store, "AAPL", "Growth", "Decline", fetch=lambda *a: ([(opening.date(), 100)], "test"))
    key = "thesis:" + thesis.symbol
    w = runtime.Worker("worker")
    w._plan()
    monkeypatch.setattr(theses, "fetch_closes", lambda *a: ([], "missing"))
    runtime._work(w.owner, w.mode, "thesis")
    assert runtime.snapshot(key)["tasks"][0]["history"][0]["outcome"] == "pending"
    monkeypatch.setattr(
        theses, "fetch_closes", lambda *a: ([(theses.add_months(opening.date(), m), 101) for m in [1, 3, 6]], "fixture")
    )
    runtime.control(key, "check")
    runtime._work(w.owner, w.mode, "thesis")
    item = runtime.snapshot(key)["tasks"][0]
    assert len(item["details"]["reviews"]) == 3 and item["due"] is None
    assert not theses.review_theses(store, thesis.symbol, today=datetime.now(UTC).date())


def test_import_paused_and_skip_old_research(home):
    folder = home / "scheduled_research"
    legacy = ScheduledResearchJobStore(folder / "scheduled_research_jobs.json")
    legacy.upsert(ScheduledResearchJob(id="old", prompt="scan", schedule="60000", next_run_at=1))
    store = ScheduledResearchJobStore()
    assert store.get("old").paused
    store.upsert(ScheduledResearchJob(id="new", prompt="scan", schedule="60000", next_run_at=1))
    seen = []

    async def dispatch(job):
        seen.append(job.id)
        return "session"

    executor = ScheduledResearchExecutor(store, dispatch)
    asyncio.run(executor.tick(7200000))
    assert not seen and store.get("new").execution_result == "skipped"
    asyncio.run(executor.tick(7260000))
    assert seen == ["new"] and store.get("new").execution_result == "queued"
    assert json.loads(legacy.path.read_text())
    with pytest.raises(ValueError):
        runtime.change_research(store, "system:paper-settle", "resume")


def test_host_exclusivity(home):
    async def run():
        store = ScheduledResearchJobStore()
        a, b = (ScheduledResearchExecutor(store, lambda _: None) for _ in range(2))
        a.start()
        b.start()
        assert a.is_running and not b.is_running
        await a.stop()
        b.start()
        assert b.is_running
        await b.stop()

    asyncio.run(run())


def test_queued_research_waits_for_business_outcome(home):
    store = ScheduledResearchJobStore()
    store.upsert(ScheduledResearchJob(id="job", prompt="scan", schedule="60000", next_run_at=1))
    results = {}
    dispatched = []

    async def dispatch(job):
        dispatched.append(job.id)
        return "one"

    executor = ScheduledResearchExecutor(
        store,
        dispatch,
        briefing_reader=results.get,
        usage_reader=lambda sid: 42,
        now_fn=lambda: 61000,
    )
    asyncio.run(executor.tick(1))
    asyncio.run(executor.tick(61000))
    assert dispatched == ["job"]
    assert store.get("job").run_history[0]["result"] == "queued"
    results["one"] = ("failed", "")
    asyncio.run(executor.sweep_deliveries())
    job = store.get("job")
    assert job.execution_result == "failed"
    assert job.run_history == [{"at": 1, "result": "failed", "session_id": "one", "tokens": 42}]


def test_status_endpoint_cannot_bypass_write_auth(home):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from src.api.automation_routes import register_automation_routes, require_settings_write_auth

    key = account(home)
    app = FastAPI()
    register_automation_routes(app, lambda: None, ScheduledResearchJobStore, lambda x: x)

    def refuse():
        raise HTTPException(403)

    app.dependency_overrides[require_settings_write_auth] = refuse
    client = TestClient(app)
    assert client.get("/api/automations").json()["total"] == 1
    params = {"key": key, "action": "ai_on"}
    assert client.post("/api/automations", params=params).status_code == 403
    assert runtime.snapshot(key)["tasks"][0]["ai"] == 0
    app.dependency_overrides[require_settings_write_auth] = lambda: None
    assert client.post("/api/automations", params=params).status_code == 202
    assert runtime.snapshot(key)["tasks"][0]["ai"] == 1


def test_one_off_check_survives_host_loss_without_resuming(home):
    key = account(home, automatic=False)
    runtime.Worker("worker")._plan()
    runtime.control(key, "check")
    assert runtime._claim("lost", "worker", "paper", runtime._now() - runtime.LEASE - 1)
    runtime._work("replacement", "api", "paper")
    task = runtime.snapshot(key)["tasks"][0]
    assert task["history"][0]["outcome"] == "settled"
    assert not task["enabled"] and not task["queued"]
    assert not runtime._claim("next", "api", "paper", runtime._now() + 86400)


def test_agent_creation_respects_tracking_choice(home):
    from src.tools.paper_account_tool import PaperAccountTool, PaperTradeTool

    tool = PaperTradeTool()
    assert "automatic" in tool.parameters["properties"]
    assert "automatic" not in PaperAccountTool.parameters["properties"]
    for label, options in [("default", {}), ("manual", {"automatic": False})]:
        created = json.loads(tool.execute(
            action="create", label=label, base_currency="USD", cash=1000, request_id=label, **options
        ))
        task = runtime.snapshot("paper:" + created["id"])["tasks"][0]
        assert bool(task["enabled"]) == (label == "default")


def test_failed_import_keeps_source_until_repaired(home):
    legacy = ScheduledResearchJobStore(home / "scheduled_research/scheduled_research_jobs.json")
    legacy.upsert(ScheduledResearchJob(id="old", prompt="scan", schedule="60000", next_run_at=1))
    original = legacy.path.read_bytes()
    legacy.path.write_bytes(original[:-1])
    for _ in range(2):
        with pytest.raises(LegacyImportError, match="Repair or restore"):
            ScheduledResearchJobStore().load()
        assert legacy.path.read_bytes() == original[:-1]
    legacy.path.write_bytes(original)
    assert ScheduledResearchJobStore().get("old").paused


def test_import_retires_global_sweeps_before_crash_recovery(home):
    from src.scheduled_research.models import JobStatus
    from src.scheduling.registry import is_registered
    from src.scheduling.system_jobs import ensure_system_jobs

    legacy = ScheduledResearchJobStore(home / "scheduled_research/scheduled_research_jobs.json")
    retired = {"system:paper-settle": "paper.settle", "system:thesis-review": "memory.review_theses"}
    for key, name in retired.items():
        legacy.upsert(ScheduledResearchJob(
            id=key, prompt="", schedule="60000", next_run_at=1, status=JobStatus.RUNNING,
            source_type="system", executor_kind="internal", internal_callable=name, last_run_at=42,
        ), validate=False)
    original = legacy.path.read_bytes()
    for _ in range(2):
        store = ScheduledResearchJobStore()
        ensure_system_jobs(store, enabled_predicate=lambda _: False)
        assert ScheduledResearchExecutor(store, None).recover_stale_running() == 0
        for key, name in retired.items():
            assert not is_registered(name)
            job = store.get(key)
            assert job.status is JobStatus.CANCELLED and job.last_run_at == 42
        assert legacy.path.read_bytes() == original
