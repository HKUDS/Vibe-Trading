"""Exercise the actual task, SQLite, HTTP, CLI and provider boundaries locally."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, UTC
import ipaddress
import json
import ssl
import socketserver
import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.api.notification_routes import register
from src.channels.bus.events import DeliveryReceipt
from src.channels.delivery import DeliveryFailure
from src.config.writer import update_channel_section
from src.notifications import briefings, service, store
from src.notifications.policy import Rule, deadline
from src.notifications.sources import Results
from src.scheduling import inbox, inbox_worker
from src.scheduled_research.executor import ScheduledResearchExecutor
from src.scheduled_research.models import ScheduledResearchJob
from src.scheduled_research.store import ScheduledResearchJobStore


def _notice_client():
    app = FastAPI()
    register(app, lambda: None)
    return TestClient(app)


def _notice(source, resource, kind="completed", version="1", **detail):
    from src.notifications.contracts import identity, record

    if source == "scheduled" and detail.get("session"):
        version = identity(str(detail["created"]), detail["session"])
    with inbox._db(True) as db:
        return record(db, source, resource, version, kind, **detail)


def _session_file(root, sid):
    from src.session.models import Session

    folder = root / "sessions" / sid
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "session.json"
    path.write_text(json.dumps(Session(session_id=sid, title="PRIVATE SESSION").to_dict()))
    return path


def test_result_lookup_is_authenticated_and_unknown_is_content_free():
    from fastapi import HTTPException

    app = FastAPI()

    def denied():
        raise HTTPException(401, "Sign in")

    register(app, denied)
    client = TestClient(app)
    assert client.get("/api/notifications").status_code == 401
    assert client.get("/api/notifications/events/unknown/result").status_code == 401
    reply = _notice_client().get("/api/notifications/events/unknown/result")
    assert reply.status_code == 404
    assert reply.headers["cache-control"] == "no-store"
    assert "PRIVATE" not in reply.text


def test_result_lookup_preserves_cli_and_agent_snapshot_and_rechecks_inbox():
    key = _ticket()
    client = _notice_client()
    item = client.get("/api/notifications").json()["items"][0]
    assert item["result_available"] is True
    assert item["result_type"] == "result"
    assert "detail" not in item and "href" not in item and "PRIVATE" not in str(item)
    assert "result_available" not in store.snapshot()["items"][0]
    path = f"/api/notifications/events/{item['id']}/result"
    reply = client.get(path)
    assert reply.json() == {"href": "/scheduled?task=" + key}
    assert reply.headers["cache-control"] == "no-store"
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET tries=tries+1 WHERE id=?", (key,))
    assert client.get(path).status_code == 404
    assert client.get("/api/notifications").json()["items"][0]["result_available"] is False


def test_result_lookup_hides_revoked_portfolio_scope():
    key = _ticket()
    with inbox._db(True) as db:
        # A ticket carrying consent without its original rule is inaccessible.
        db.execute("UPDATE tickets SET payload=? WHERE id=?", (json.dumps({"portfolio_consent": "lost"}), key))
    item = _notice_client().get("/api/notifications").json()["items"][0]
    assert item["result_available"] is False


@pytest.mark.parametrize("shadow", [False, True])
def test_result_lookup_paper_shadow_and_revocation(tmp_path, shadow):
    from src.paper.daily import _save
    from src.paper.ledger import Ledger

    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        aid = ledger.create("PRIVATE ACCOUNT", "USD", 1000, datetime.now(UTC), request_id="account")
        if shadow:
            with ledger.connection as db:
                db.execute("INSERT INTO shadow_links(account_id,source_id,version,anchor,opened,last_source) VALUES(?,?,?,?,?,?)",
                           (aid, "PRIVATE SOURCE", "1", "a", "a", "a"))
        _save(ledger.connection, aid, {"status": "settled", "day": "2026-12-14"})
    Results().collect()
    client = _notice_client()
    item = client.get("/api/notifications").json()["items"][0]
    assert item["source"] == ("shadow" if shadow else "paper")
    assert item["result_type"] == "account"
    endpoint = f"/api/notifications/events/{item['id']}/result"
    assert client.get(endpoint).json() == {"href": "/paper-trading?account=" + aid}
    with Ledger.open(path) as ledger, ledger.connection as db:
        if shadow:
            db.execute("UPDATE shadow_links SET ended='ended' WHERE account_id=?", (aid,))
        else:
            db.execute("UPDATE accounts SET hidden=1 WHERE id=?", (aid,))
    assert client.get(endpoint).status_code == 404


def test_result_lookup_batches_events_and_reuses_source_reads_without_cross_request_cache(tmp_path, monkeypatch):
    from contextlib import closing
    from src.notifications import links
    from src.paper.ledger import Ledger

    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        aid = ledger.create("PRIVATE ACCOUNT", "USD", 1000, datetime.now(UTC), request_id="account")
    events = [_notice("paper", aid, "settled", version=str(day)) for day in range(20)]
    feed = store.snapshot()
    original_db, original_connect = links._db, links.sqlite3.connect
    journals, paper_reads = [], []

    def journal(*args, **kwargs):
        journals.append(True)
        return original_db(*args, **kwargs)

    def connect(database, *args, **kwargs):
        if str(database) == path.as_uri() + "?mode=ro":
            paper_reads.append(True)
        return original_connect(database, *args, **kwargs)

    monkeypatch.setattr(links, "_db", journal)
    monkeypatch.setattr(links.sqlite3, "connect", connect)
    links.availability(feed)
    assert len(journals) == len(paper_reads) == 1
    assert all(item["result_available"] and item["result_type"] == "account" for item in feed["items"])
    with closing(original_connect(path)) as db, db:
        db.execute("UPDATE accounts SET hidden=1 WHERE id=?", (aid,))
    assert links.result(events[0]) is None
    assert len(journals) == len(paper_reads) == 2


def test_result_lookup_scheduled_uses_original_session_not_latest_and_binds_job_revision(tmp_path):
    from src.notifications import links

    jobs = ScheduledResearchJobStore()
    job = ScheduledResearchJob(id="daily", prompt="PRIVATE", schedule="60000", next_run_at=1000, created_at=1000)
    job.delivery.session_id = "latest"
    jobs.upsert(job)
    original = _session_file(tmp_path, "original")
    _session_file(tmp_path, "latest")
    event = _notice("scheduled", job.id, created=1000, session="original")
    assert links.result(event) == "/agent?session=original"
    with inbox._db(True) as db:
        db.execute("UPDATE notification_events SET detail=? WHERE id=?",
                   (json.dumps(dict(created=1000, session="latest")), event))
    assert links.result(event) is None
    with inbox._db(True) as db:
        db.execute("UPDATE notification_events SET detail=? WHERE id=?",
                   (json.dumps(dict(created=1000, session="original")), event))
    original.unlink()
    assert links.result(event) is None
    _session_file(tmp_path, "original")
    job.created_at = 2000
    jobs.upsert(job)
    assert links.result(event) is None


def test_result_lookup_unbound_scheduled_opens_exact_task_only(tmp_path):
    from src.notifications import links

    jobs = ScheduledResearchJobStore()
    job = ScheduledResearchJob(id="daily", prompt="research", schedule="60000", next_run_at=1000, created_at=1000)
    jobs.upsert(job)
    event = _notice("scheduled", "daily", kind="failed", created=1000, session=None)
    client = _notice_client()
    assert links.result(event) == "/scheduled?job=daily&created=1000"
    assert client.get("/api/notifications").json()["items"][0]["result_type"] == "task"
    job.status = type(job.status).CANCELLED
    jobs.upsert(job)
    assert links.result(event) is None


def test_result_lookup_system_jobs_without_a_visible_task_entry_are_unavailable():
    from src.notifications import links

    for job in ("system:paper-settle", "system:thesis-review", "system:memory-consolidation"):
        event = _notice("scheduled", job, kind="failed", created=1000, session=None)
        assert links.result(event) is None
    assert all(not item["result_available"] for item in _notice_client().get("/api/notifications").json()["items"])


def test_result_lookup_duplex_requires_matching_task_owner_and_attempt(tmp_path):
    from src.notifications import links
    from src.tools.background_store import BackgroundTaskStore, record_from_task

    _session_file(tmp_path, "original")
    _session_file(tmp_path, "other")
    files = BackgroundTaskStore(tmp_path)
    files.save(record_from_task("100000000001", dict(owner_id="session:original", command="backtest", attempt_id="a",
                                                     detached=True, status="completed", notification_pending=True)))
    with inbox._db(True) as db:
        key = inbox._insert(db, dict(kind="chat_backtest", work_id="100000000001", symbol="AAPL.US"),
                            session="original", attempt="a", state="completed")
    Results().collect()
    event = next(i["id"] for i in store.snapshot()["items"] if i["resource"] == key)
    assert links.result(event) == "/agent?session=original"
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET attempt='b' WHERE id=?", (key,))
    assert links.result(event) is None
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET attempt='a' WHERE id=?", (key,))
        db.execute("UPDATE notification_events SET detail=? WHERE id=?", (json.dumps({"session": "other"}), event))
    assert links.result(event) is None


def test_result_lookup_local_duplex_reads_original_task_and_missing_record_fails_closed(tmp_path):
    from src.notifications import links
    from src.tools.background_store import BackgroundTaskStore, record_from_task

    _session_file(tmp_path, "original")
    files = BackgroundTaskStore(tmp_path)
    path = files.save(record_from_task("100000000001", dict(owner_id="session:original", command="read_file",
                      attempt_id="a", detached=True, status="completed", notification_pending=True)))
    Results().collect()
    event = store.snapshot()["items"][0]["id"]
    assert links.result(event) == "/agent?session=original"
    path.unlink()
    assert links.result(event) is None
    bad = _notice("duplex", "not-a-background-task-id", session="original")
    assert links.result(bad) is None


def test_result_lookup_desk_validates_record_not_just_file_existence(tmp_path):
    from src.notifications import links
    from src.run_store.models import SwarmRun

    path = tmp_path / "swarm" / "runs" / "desk1" / "run.json"
    path.parent.mkdir(parents=True)
    run = SwarmRun(id="desk1", kind="desk", preset_name="desk", status="completed", created_at="2026-12-14T00:00:00Z",
                   completed_at="2026-12-14T01:00:00Z", final_report="PRIVATE REPORT")
    path.write_text(run.model_dump_json())
    event = _notice("desk", "desk1")
    assert links.result(event) == "/desk/runs/desk1"
    run.id = "different"
    path.write_text(run.model_dump_json())
    assert links.result(event) is None
    path.write_text("invalid json")
    assert links.result(event) is None


@pytest.mark.parametrize("source", ["desk", "scheduled", "duplex"])
def test_result_lookup_rejects_traversal_symlinks_and_unbound_sources(tmp_path, source):
    from src.notifications import links

    outside = tmp_path / "elsewhere"
    outside.mkdir()
    metadata = _session_file(outside, "original")
    (tmp_path / "sessions").symlink_to(outside / "sessions", target_is_directory=True)
    detail = {"created": 1000, "session": "original"}
    assert links.result(_notice(source, "../elsewhere", **detail)) is None
    assert links.result(_notice(source, "missing", **detail)) is None
    assert links._session("original") is None
    assert metadata.exists()
    assert links.result(_notice("test", "test")) is None
    assert links.result(_notice("unknown", "unbound")) is None


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    update_channel_section(
        "delivery_targets",
        {
            "primary": dict(channel="email", target="test@example.invalid", label="Personal", send_only=True),
            "backup": dict(channel="discord", target="123", label="Backup", send_only=True),
        },
    )


def _ticket(state="completed"):
    with inbox._db(True) as db:
        key = inbox._insert(db, {"kind": "research", "symbol": "PRIVATE.US"}, "running")
        row = db.execute("SELECT * FROM tickets WHERE id=?", (key,)).fetchone()
    inbox_worker._save_receipt(row, state, "test", {"sensitive": "PRIVATE"})
    return key


def _tick(reader=lambda sid: ("completed", "briefing")):
    sender = service.NotificationService(lambda _: None, reader)
    asyncio.run(sender.tick())
    assert not sender.results.errors


def _rows():
    return [d for item in store.snapshot()["items"] for d in item["deliveries"]]


def test_legacy_default_no_retroactive_send_and_opaque_history(monkeypatch):
    _ticket()
    store.configure(Rule(scope="research", targets=["primary", "backup"]))
    _ticket()
    messages = []

    async def send(msg, _):
        messages.append(msg)
        return DeliveryReceipt("sent", "10") if msg.channel == "discord" else DeliveryReceipt("accepted")

    monkeypatch.setattr(service, "send_direct", send)
    _tick()
    _tick()
    assert sorted(d["state"] for d in _rows()) == ["accepted", "sent"]
    assert len(messages) == 2
    assert all("PRIVATE" not in msg.content for msg in messages)
    from src.tools.scheduled_research_tool import ScheduledResearchTool

    text = ScheduledResearchTool().execute(action="notifications")
    assert "accepted" in text and "example.invalid" not in text and "primary" not in text
    assert "PRIVATE" not in str(store.snapshot())


def test_stale_lease_before_and_after_send():
    store.configure(Rule(scope="attention", targets=["primary"]))
    _ticket("failed")
    store.route()
    now = time.time()
    with ThreadPoolExecutor(2) as pool:
        batches = sum(pool.map(store.claim, [now, now]), [])
    assert len(batches) == 1
    second = store.claim(now + 121)[0]
    assert not store.begin(batches[0])
    assert store.begin(second)
    store.finish(batches[0][0], receipt=DeliveryReceipt("sent", "42"))
    assert _rows()[0]["state"] == "sending"
    assert store.claim(now + 300) == []
    delivery = _rows()[0]
    assert delivery["state"] == "unknown"
    with pytest.raises(ValueError):
        store.retry(delivery["id"])
    store.retry(delivery["id"], True)
    assert _rows()[0]["state"] == "pending"


def test_mixed_destinations_do_not_retry_peers(monkeypatch):
    store.configure(Rule(scope="research", targets=["primary", "backup"]))
    _ticket()
    calls = []

    async def send(msg, _):
        calls.append(msg.channel)
        if msg.channel == "discord":
            raise DeliveryFailure("rejected")
        return DeliveryReceipt("accepted")

    monkeypatch.setattr(service, "send_direct", send)
    _tick()
    (delivery,) = [d for d in _rows() if d["state"] == "failed"]
    store.retry(delivery["id"])
    _tick()
    assert sorted(calls) == ["discord", "discord", "email"]
    with inbox._db() as db:
        assert db.execute("SELECT count(*) FROM tickets").fetchone()[0] == 1


@pytest.mark.parametrize("change", ["rebind", "off", "override"])
def test_revoke_before_send(change):
    store.configure(Rule(scope="research", targets=["primary"]))
    key = _ticket()
    store.route()
    if change == "rebind":
        update_channel_section(
            "delivery_targets", {"primary": dict(channel="email", target="elsewhere@example.invalid", label="X")}
        )
    else:
        store.configure(Rule(scope="research" if change == "off" else "inbox:" + key, mode="off"))
    _tick()
    assert _rows()[0]["state"] == "revoked"


def test_digest_stable_across_retry():
    pref = Rule(scope="research", targets=["primary"], mode="daily", timezone="Asia/Singapore", hour=8)
    store.configure(pref)
    now = datetime(2026, 12, 14, 23, tzinfo=UTC).timestamp()
    assert deadline(now, pref.model_dump()) == now + 3600
    _ticket()
    _ticket()
    store.route()
    t = max(d["due"] for d in _rows())
    assert store.claim(t - 1) == []
    (rows,) = store.claim(t + 1)
    assert len(rows) == 2 and store.begin(rows)
    store.finish(rows[0], error=DeliveryFailure("rate_limited", delay=300))
    assert all(d["due"] >= time.time() + 298 for d in _rows())
    (retried,) = store.claim(t + 86400)
    assert [d["id"] for d in retried] == [d["id"] for d in rows]


def test_paper_and_shadow_transition_journals(home, tmp_path):
    from src.paper.ledger import Ledger
    from src.paper.daily import _save

    path = tmp_path / "paper/paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        for shadow in (False, True):
            aid = ledger.create("private", "USD", 1000, datetime.now(UTC), request_id=str(shadow))
            db = ledger.connection
            if shadow:
                with db:
                    db.execute(
                        "INSERT INTO shadow_links(account_id,source_id,version,anchor,opened,last_source) VALUES(?,?,?,?,?,?)",
                        (aid, "source", "1", "a", "a", "a"),
                    )
            for state in ["incident", "incident", "settled", "settled", "incident", "settled"]:
                _save(
                    db, aid, dict(status=state, reason="not_ready" if state == "incident" else None, day="2026-12-14")
                )
    Results().collect()
    Results().collect()
    for name in ("paper", "shadow"):
        kinds = [r["kind"] for r in store.snapshot()["items"] if r["source"] == name]
        assert kinds.count("incident") == kinds.count("recovered") == 2
        assert "settled" not in kinds


def test_scheduler_two_firings_preserve_first_even_with_channel_down(monkeypatch):
    jobs = ScheduledResearchJobStore()
    now = 1000
    job = ScheduledResearchJob(
        id="j",
        prompt="research",
        schedule="60000",
        next_run_at=now,
        delivery_channel="email",
        delivery_target="test@example.invalid",
        delivery_target_ref="primary",
    )
    jobs.upsert(job)
    sessions = {}

    async def dispatch(_):
        sid = str(len(sessions))
        sessions[sid] = ("completed", f"Briefing {sid}")
        return sid

    executor = ScheduledResearchExecutor(jobs, dispatch, briefing_reader=sessions.get, now_fn=lambda: now)
    asyncio.run(executor.tick(now))
    assert briefings.projection(jobs.get("j"))["status"] == "pending"
    now += 60001
    asyncio.run(executor.tick(now))
    assert len(sessions) == 2
    sessions["0"] = ("completed", "private follow-up")
    sent = []

    async def send(msg, _):
        sent.append(msg.content)
        return DeliveryReceipt("accepted")

    monkeypatch.setattr(service, "send_direct", send)
    _tick(sessions.get)
    _tick(sessions.get)
    assert sent == ["Briefing 1"]
    assert {d["state"] for d in _rows()} == {"failed", "accepted"}
    assert briefings.projection(jobs.get("j"))["status"] == "accepted"


class _SMTP(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 localhost\r\n")
        while line := self.rfile.readline():
            verb = line.split()[0].upper()
            response = b"250 OK\r\n"
            if verb == b"EHLO":
                response = b"250-localhost\r\n250 AUTH PLAIN\r\n"
            if verb == b"AUTH":
                if getattr(self.server, "drop_auth", False):
                    return
                response = b"235 authenticated\r\n"
            if verb == b"RCPT":
                response = getattr(self.server, "recipient_reply", response)
            if verb == b"DATA":
                self.wfile.write(b"354 send\r\n")
                lines = []
                while chunk := self.rfile.readline():
                    if chunk == b".\r\n":
                        break
                    lines.append(chunk)
                self.server.messages.append(b"".join(lines))
                response = getattr(self.server, "data_reply", response)
                if response is None:
                    return
            if verb == b"QUIT":
                self.wfile.write(getattr(self.server, "quit_reply", b"221 bye\r\n"))
                return
            self.wfile.write(response)


@contextmanager
def _smtp_server(tls=None):
    from src.channels.email import EmailConfig

    with socketserver.TCPServer(("127.0.0.1", 0), _SMTP) as smtp:
        smtp.messages = []
        if tls:
            smtp.socket = tls.wrap_socket(smtp.socket, server_side=True)
        config = EmailConfig(
            consent_granted=True,
            smtp_host="127.0.0.1",
            smtp_port=smtp.server_address[1],
            smtp_username="local@example.invalid",
            smtp_password="local-test",
            smtp_use_tls=False,
            smtp_use_ssl=tls is not None,
            verify_tls=True,
            enabled=False,
        )
        update_channel_section("email", config.model_dump())
        thread = threading.Thread(target=smtp.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield smtp, config
        finally:
            smtp.shutdown()
            thread.join(2)


@pytest.fixture
def local_smtp():
    with _smtp_server() as (smtp, _):
        yield smtp


def test_mail_aliases_cannot_duplicate_a_notice(monkeypatch, local_smtp):
    update_channel_section("delivery_targets", {
        "alias": dict(channel="email", target="test@EXAMPLE.invalid", label="Alias", send_only=True),
        "other": dict(channel="email", target="Test@example.invalid", label="Other", send_only=True),
    })
    rule = Rule(scope="research", targets=["primary", "alias"])
    with pytest.raises(ValueError, match="Duplicate"):
        store.configure(rule)
    store.configure(Rule(scope="research", targets=["primary", "other"]))
    # Queue both spellings as the old release would, then deliver after upgrade.
    with monkeypatch.context() as old:
        old.setattr(store, "recipient_key", store.bind)
        store.configure(rule)
        _ticket()
        store.route()
    _tick()
    _tick()
    assert len(local_smtp.messages) == 1
    assert sorted(row["state"] for row in _rows()) == ["accepted", "revoked"]


def test_http_to_local_smtp_without_inbound(monkeypatch, local_smtp):
    smtp = local_smtp
    monkeypatch.setattr("src.api.security._configured_api_key", lambda: "test-only")
    app = FastAPI()
    register(app, lambda: None)
    with TestClient(app) as client:
        assert client.post("/api/notifications/test/primary").status_code in (401, 403)
        client.headers["Authorization"] = "Bearer test-only"
        assert client.post("/api/notifications/test/primary").status_code == 202
        assert client.post("/api/notifications/rules", json={"scope": "research", "targets": ["primary"]}).is_success
        _ticket()
        _tick()
        _tick()
        data = client.get("/api/notifications").json()
        assert len(smtp.messages) == 2
        assert all(b"PRIVATE" not in m for m in smtp.messages)
        assert data["pending"] == 0 and len(data["items"]) == 2
        assert all(item["deliveries"][0]["state"] == "accepted" for item in data["items"])
        assert "example.invalid" not in str(data)


@pytest.mark.parametrize(
    ("reply", "state"),
    [
        (b"451 try later\r\n", "pending"),
        (b"550 refused\r\n", "failed"),
        (None, "unknown"),
        (b"250 queued\r\n", "accepted"),
    ],
)
def test_smtp_data_receipt_is_independent_of_quit(local_smtp, reply, state):
    smtp = local_smtp
    smtp.data_reply = reply
    if state == "accepted":
        smtp.quit_reply = b"500 bad quit\r\n"
    store.test_message("primary")
    _tick()
    _tick()
    assert len(smtp.messages) == 1
    assert _rows()[0]["state"] == state
    assert _rows()[0]["attempts"] == 1

    if state == "pending":
        assert _rows()[0]["error"] == "temporary"
        with inbox._db(True) as db:
            db.execute("UPDATE notification_deliveries SET due=0")
        smtp.data_reply = b"250 queued\r\n"
        _tick()
        _tick()
        assert len(smtp.messages) == 2
        assert _rows()[0]["state"] == "accepted"
        assert _rows()[0]["attempts"] == 2
    else:
        assert not store.claim(time.time() + 86400)


@pytest.mark.parametrize(("reply", "state"), [(b"450 busy\r\n", "pending"), (b"550 denied\r\n", "failed")])
def test_smtp_recipient_refusal(local_smtp, reply, state):
    local_smtp.recipient_reply = reply
    store.test_message("primary")
    _tick()
    assert not local_smtp.messages
    assert _rows()[0]["state"] == state


def test_smtp_disconnect_before_submission_is_safe_to_retry(local_smtp):
    local_smtp.drop_auth = True
    store.test_message("primary")
    _tick()
    assert not local_smtp.messages
    assert _rows()[0]["state"] == "pending"
    assert _rows()[0]["error"] == "unreachable"
    local_smtp.drop_auth = False
    with inbox._db(True) as db:
        db.execute("UPDATE notification_deliveries SET due=0")
    _tick()
    assert len(local_smtp.messages) == 1
    assert _rows()[0]["state"] == "accepted"


def test_smtp_implicit_tls_probe_and_delivery(tmp_path, monkeypatch):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from src.channels.email_probe import _probe_smtp

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "localhost.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private = tmp_path / "localhost.key"
    private.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem, private)
    with _smtp_server(ctx) as (smtp, config):
        assert _probe_smtp(config)[0] == "network"
        monkeypatch.setenv("SSL_CERT_FILE", str(pem))
        assert _probe_smtp(config) is None
        assert smtp.messages == []
        store.test_message("primary")
        _tick()
        _tick()
        assert len(smtp.messages) == 1
        assert _rows()[0]["state"] == "accepted"


def test_duplex_delegated_work_and_two_local_calls_remain_distinct(tmp_path):
    from src.tools.background_store import BackgroundTaskStore, record_from_task
    from src.tools.background_tools import BackgroundManager, BackgroundScope

    (tmp_path / "sessions" / "s").mkdir(parents=True)
    files = BackgroundTaskStore(tmp_path)
    store.configure(Rule(scope="research", targets=["backup"]))
    for key in ["100000000001", "100000000002", "100000000003"]:
        files.save(
            record_from_task(
                key,
                dict(
                    owner_id="session:s",
                    command="backtest",
                    attempt_id="a",
                    detached=True,
                    status="completed",
                    notification_pending=True,
                ),
            )
        )
    with inbox._db(True) as db:
        ticket = inbox._insert(
            db, dict(kind="chat_backtest", work_id=key, symbol="AAPL.US"), session="s", attempt="a", state="running"
        )
    bg = BackgroundManager(store=files)
    bg.recover_on_start()
    bg.for_scope(BackgroundScope("session:s")).drain_notifications()
    reader = Results()
    reader.collect()
    assert len(store.snapshot()["items"]) == 2
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET state='failed',updated=? WHERE id=?", (time.time(), ticket))
    reader.collect()
    Results().collect()
    store.route()
    assert sorted(r["kind"] for r in store.snapshot()["items"]) == ["completed", "completed", "failed"]
    assert len(_rows()) == 2
    assert len([r for r in inbox.snapshot()["items"] if r["kind"] == "session"]) == 2


def test_desk_final_state_and_cancel_after_staging(tmp_path):
    from src.run_store.models import SwarmRun, RunStatus
    from src.run_store.store import SwarmStore

    desk = SwarmStore(tmp_path / "swarm/runs")
    stamp = datetime.now(UTC).isoformat()
    for key in ("partial", "cancel"):
        run = SwarmRun(id=key, kind="desk", preset_name="test", status=RunStatus.running, created_at=stamp)
        desk.create_run(run)
        if key == "cancel":
            desk.request_cancel(key)
        run.completed_at = stamp
        run.status = RunStatus.completed
        run.report_is_partial = True
        desk.update_run(run)
    Results().collect()
    Results().collect()
    events = store.snapshot()["items"]
    assert [(r["resource"], r["kind"]) for r in events] == [("partial", "partial")]


def test_unknown_legacy_send_is_never_replayed_automatically(monkeypatch):
    from src.scheduled_research.models import DeliveryRecord, DeliveryStatus

    jobs = ScheduledResearchJobStore()
    jobs.upsert(
        ScheduledResearchJob(
            id="j",
            prompt="q",
            schedule="60000",
            next_run_at=100000,
            delivery_channel="email",
            delivery_target="test@example.invalid",
            delivery_target_ref="primary",
            delivery=DeliveryRecord(status=DeliveryStatus.SENDING, session_id="s", key="j:s:email", updated_at=0),
        )
    )
    executor = ScheduledResearchExecutor(jobs, None, briefing_reader=lambda _: ("completed", "result"))
    asyncio.run(executor.sweep_deliveries())
    _tick()
    assert briefings.projection(jobs.get("j"))["status"] == "unknown"
    assert not store.claim(time.time() + 999999)
    assert jobs.get("j").delivery.status == DeliveryStatus.NONE


def test_scheduled_failure_without_session_and_losing_cas(home):
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="j", prompt="q", schedule="60000", next_run_at=1))
    stale = jobs.get("j")

    async def refuse(job):
        raise ValueError("unavailable")

    executor = ScheduledResearchExecutor(jobs, refuse, max_consecutive_failures=1, now_fn=lambda: 1)
    asyncio.run(executor.tick(1))
    assert not jobs.update_current(stale, notification=("invalid", "completed", {}))
    Results().collect()
    assert [(row["resource"], row["kind"]) for row in store.snapshot()["items"]] == [("j", "failed")]


def test_inbox_review_superseded_before_delivery():
    store.configure(Rule(scope="attention", targets=["backup"]))
    with inbox._db(True) as db:
        key = inbox._insert(db, dict(kind="research", symbol="MSFT.US"), state="review")
        db.execute("UPDATE tickets SET state='cancelled' WHERE id=?", (key,))
    _tick()
    assert _rows()[0]["state"] == "revoked"


def test_revoked_member_does_not_cancel_other_digest_items(monkeypatch):
    store.configure(Rule(scope="research", targets=["primary"], mode="daily"))
    gone, other = _ticket(), _ticket()
    store.route()
    event = next(r for r in store.snapshot()["items"] if r["resource"] == other)
    with inbox._db(True) as db:
        db.execute("UPDATE notification_deliveries SET due=0")
        db.execute("UPDATE tickets SET state='cancelled' WHERE id=?", (gone,))
    sent = []

    async def send(msg, _):
        sent.append(msg.content)
        return DeliveryReceipt("accepted")

    monkeypatch.setattr(service, "send_direct", send)
    _tick()
    assert len(sent) == 1 and event["id"][:8] in sent[0]
    assert {d["state"] for d in _rows()} == {"revoked", "accepted"}


def test_duplex_durability_health(tmp_path, monkeypatch):
    from src.tools.background_store import BackgroundTaskStore, record_from_task

    files = BackgroundTaskStore(tmp_path)
    task = record_from_task("123456789abc", dict(owner_id="session:s", status="running"))
    results = Results()
    with monkeypatch.context() as m:

        def fail(*args):
            raise OSError("full")

        m.setattr(files, "_write_json_atomically", fail)
        with pytest.raises(OSError):
            files.save(task)
        results.collect()
        assert "duplex" in results.errors
    files.save(task)
    results.collect()
    assert not results.errors


def test_telegram_and_discord_http_loopback(monkeypatch):
    """Exercise PTB startup, JSON/form encoding and both receipts against loopback."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    from urllib.parse import parse_qs

    import httpx

    if not hasattr(pytest.importorskip("telegram"), "Bot"):
        pytest.skip("python-telegram-bot is not installed")
    calls = []

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            verb = self.path.rsplit("/", 1)[-1]
            if verb == "getMe":
                result = {"ok": True, "result": {"id": 11, "first_name": "Test", "is_bot": True}}
            elif verb == "sendMessage":
                params = parse_qs(body.decode())
                calls.append((verb, params["chat_id"][0], params["text"][0]))
                result = {
                    "ok": True,
                    "result": {
                        "message_id": 91,
                        "date": 12345,
                        "chat": {"type": "private", "id": 321},
                        "text": params["text"][0],
                    },
                }
            elif verb == "messages":
                calls.append((verb, self.path.split("/")[-2], json.loads(body)["content"]))
                result = {"id": "92", "channel_id": "123"}
            else:
                self.send_error(400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as listener:
        send = httpx.AsyncClient.send

        async def local_only(self, request, **kwargs):
            request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=listener.server_port)
            async with httpx.AsyncClient(trust_env=False) as client:
                return await send(client, request, **kwargs)

        monkeypatch.setattr(httpx.AsyncClient, "send", local_only)
        thread = threading.Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        try:
            update_channel_section(
                "delivery_targets", {"bot": dict(channel="telegram", target="321", label="Test", send_only=True)}
            )
            for channel in ("telegram", "discord"):
                update_channel_section(channel, dict(token="123:test-only", enabled=False))
            store.configure(Rule(scope="research", targets=["bot", "backup"], language="zh-CN"))
            _ticket()
            _tick()
            _tick()
            assert sorted((v, chat) for v, chat, _ in calls) == [("messages", "123"), ("sendMessage", "321")]
            assert calls[0][2] == calls[1][2] and "PRIVATE" not in calls[0][2]
            assert [d["state"] for d in _rows()] == ["sent", "sent"]
        finally:
            listener.shutdown()
            thread.join(2)


def test_legacy_channel_without_receipt_cannot_imply_acceptance():
    store.test_message("backup")
    (rows,) = store.claim(time.time())
    assert store.begin(rows)
    store.finish(rows[0], receipt=DeliveryReceipt("accepted"))
    assert _rows()[0]["state"] == "unknown"


def test_overdue_digest_waits_for_all_pages(monkeypatch):
    store.configure(Rule(scope="research", targets=["primary"], mode="daily"))
    monkeypatch.setattr(store, "deadline", lambda occurred, spec: 0)
    for _ in range(205):
        _ticket()
    sent = []

    async def send(msg, _):
        sent.append(msg.content)
        return DeliveryReceipt("accepted")

    monkeypatch.setattr(service, "send_direct", send)
    _tick()
    assert sent == []
    _tick()
    assert len(sent) == 1 and "× 205" in sent[0]


def test_saved_recipient_not_exposed_by_scheduled_http_response():
    from src.api.scheduled_routes import _job_to_response

    job = ScheduledResearchJob(
        id="j",
        prompt="q",
        schedule="60000",
        next_run_at=1,
        delivery_channel="email",
        delivery_target="test@example.invalid",
        delivery_target_ref="primary",
        delivery_target_label="Personal",
    )
    ScheduledResearchJobStore().create(job)
    response = _job_to_response(job)
    assert response.delivery_target_ref == "primary"
    assert "test@example.invalid" not in response.model_dump_json()
    assert job.delivery_target == "test@example.invalid"


def test_late_digest_item_cannot_join_a_frozen_retry(monkeypatch):
    store.configure(Rule(scope="research", targets=["primary"], mode="daily"))
    monkeypatch.setattr(store, "deadline", lambda occurred, spec: 0)
    first = _ticket()
    store.route()
    (batch,) = store.claim(time.time())
    assert store.begin(batch)
    store.finish(batch[0], error=DeliveryFailure("rejected"))
    store.retry(batch[0]["id"])
    second = _ticket()
    store.route()
    # Simulate a late import while the sender catches up after downtime.
    (retried,) = store.claim(time.time(), defer_digest=True)
    assert [r["resource"] for r in retried] == [first]
    assert store.begin(retried)
    store.finish(retried[0], receipt=DeliveryReceipt("accepted"))
    (new,) = store.claim(time.time())
    assert [r["resource"] for r in new] == [second]


def test_last_dispatch_failure_at_schedule_expiry_is_terminal():
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="last", prompt="q", schedule="60000", next_run_at=1000, end_at=2000))
    jobs.upsert(ScheduledResearchJob(id="retryable", prompt="q", schedule="60000", next_run_at=1000))

    async def refuse(job):
        raise ValueError("unavailable")

    executor = ScheduledResearchExecutor(jobs, refuse, max_consecutive_failures=3, now_fn=lambda: 1000)
    asyncio.run(executor.tick(1000))
    assert jobs.get("last").status.value == "expired"
    assert jobs.get("retryable").status.value == "pending"
    Results().collect()
    assert [(r["resource"], r["kind"]) for r in store.snapshot()["items"]] == [("last", "failed")]


@pytest.mark.parametrize("action", ["remove", "delete_job", "lease_lost"])
def test_briefing_revalidates_after_slow_session_read(monkeypatch, action):
    jobs = ScheduledResearchJobStore()
    jobs.upsert(
        ScheduledResearchJob(
            id="slow",
            prompt="q",
            schedule="60000",
            next_run_at=1000,
            delivery_channel="email",
            delivery_target="test@example.invalid",
            delivery_target_ref="primary",
        )
    )

    async def dispatch(_):
        return "session"

    executor = ScheduledResearchExecutor(
        jobs, dispatch, briefing_reader=lambda _: ("completed", "original"), now_fn=lambda: 1000
    )
    asyncio.run(executor.tick(1000))
    calls = []
    observed = []

    def read(_):
        observed.append(_rows()[0]["state"])
        if action == "delete_job":
            jobs.delete("slow")
        elif action == "remove":
            update_channel_section("delivery_targets", {}, clears=["primary"])
        else:
            # A second sender reclaims the lease while the first is still preparing.
            store.claim(time.time() + 121)
        return "completed", "original"

    async def send(msg, _):
        calls.append(msg)
        return DeliveryReceipt("accepted")

    monkeypatch.setattr(service, "send_direct", send)
    _tick(read)
    assert not calls
    assert observed == ["claimed"]
    assert _rows()[0]["state"] == ("claimed" if action == "lease_lost" else "revoked")


def test_expiry_during_server_downtime_closes_failed_retry():
    jobs = ScheduledResearchJobStore()
    jobs.upsert(ScheduledResearchJob(id="missed", prompt="q", schedule="60000", next_run_at=1000, end_at=120000))

    async def refuse(job):
        raise ValueError("unavailable")

    executor = ScheduledResearchExecutor(jobs, refuse, max_consecutive_failures=3, now_fn=lambda: 1000)
    asyncio.run(executor.tick(1000))
    assert jobs.get("missed").status.value == "pending"
    asyncio.run(executor.tick(130000))
    asyncio.run(executor.tick(140000))
    Results().collect()
    assert [(r["resource"], r["kind"]) for r in store.snapshot()["items"]] == [("missed", "failed")]


def test_offline_channel_does_not_hide_rule_revocation():
    update_channel_section(
        "delivery_targets", {"primary": dict(channel="email", target="test@example.invalid", label="Personal")}
    )
    update_channel_section("email", {"enabled": False})
    store.configure(Rule(scope="research", targets=["primary"]))
    _ticket()
    _tick()
    assert _rows()[0]["error"] == "not_ready" and _rows()[0]["attempts"] == 0
    store.configure(Rule(scope="research", mode="off"))
    with inbox._db(True) as db:
        db.execute("UPDATE notification_deliveries SET due=0")
    _tick()
    assert _rows()[0]["state"] == "revoked"
    assert store.snapshot()["pending"] == 0


@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("adding", [False, True])
def test_recipient_edit_preserves_unaffected_recipient(monkeypatch, routed, adding):
    both = ["primary", "backup"]
    store.configure(Rule(scope="research", targets=["primary"] if adding else both))
    _ticket()
    if routed:
        store.route()
    store.configure(Rule(scope="research", targets=both if adding else ["primary"]))
    calls = []

    async def send(msg, _):
        calls.append(msg.channel)
        return DeliveryReceipt("accepted") if msg.channel == "email" else DeliveryReceipt("sent", "31")

    monkeypatch.setattr(service, "send_direct", send)
    _tick()
    assert calls == ["email"]
    _ticket()
    _tick()
    assert sorted(calls[1:]) == (["discord", "email"] if adding else ["email"])


def test_recipient_reactivation_cannot_revive_history():
    store.configure(Rule(scope="research", targets=["primary", "backup"]))
    _ticket()
    store.route()
    _ticket()
    store.configure(Rule(scope="research", targets=["backup"]))
    store.configure(Rule(scope="research", targets=["primary", "backup"]))
    store.route()
    assert [d["state"] for d in _rows() if d["ref"] == "primary"] == ["revoked"]
    assert [d["state"] for d in _rows() if d["ref"] == "backup"] == ["pending", "pending"]


def test_remove_saved_target_stops_future_digest_and_keeps_peer(monkeypatch):
    monkeypatch.setattr("src.api.security._configured_api_key", lambda: "test-only")
    app = FastAPI()
    register(app, lambda: None)
    store.configure(Rule(scope="research", targets=["primary", "backup"], mode="daily"))
    store.configure(Rule(scope="attention", targets=["primary"]))
    _ticket()
    store.route()
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer test-only"
        assert client.delete("/api/notifications/targets/primary").status_code == 200
        data = client.get("/api/notifications").json()
    assert data["pending"] == 1
    assert {d["ref"]: d["state"] for d in _rows()} == {"primary": "revoked", "backup": "pending"}
    rules = {r["scope"]: Rule(**r) for r in data["rules"]}
    assert rules["research"].targets == ["backup"]
    assert rules["attention"].mode == "off"
    _ticket()
    store.route()
    assert sum(d["ref"] == "primary" for d in _rows()) == 1


def test_legacy_digest_remains_one_batch_across_target_edit(monkeypatch):
    import json

    store.configure(Rule(scope="research", targets=["primary"], mode="daily"))
    with inbox._db(True) as db:
        spec = json.loads(db.execute("SELECT spec FROM notification_rules").fetchone()[0])
        spec.pop("granted", None)
        db.execute("UPDATE notification_rules SET spec=?", (json.dumps(spec),))
    monkeypatch.setattr(store, "deadline", lambda occurred, spec: 0)
    _ticket()
    store.route()
    store.configure(Rule(scope="research", targets=["backup", "primary"], mode="daily"))
    _ticket()
    store.route()
    batches = store.claim(time.time())
    assert {batch[0]["ref"]: len(batch) for batch in batches} == {"primary": 2, "backup": 1}
    for batch in batches:
        assert store.begin(batch)


def test_delete_does_not_erase_inflight_result_or_enable_inheritance():
    key = _ticket()
    # Use a new result for the same resource after the override is installed.
    from src.notifications.contracts import record

    store.configure(Rule(scope="research", targets=["backup"]))
    store.configure(Rule(scope="inbox:" + key, targets=["primary"]))
    with inbox._db(True) as db:
        record(db, "inbox", key, "v2", "completed")
    store.route()
    (rows,) = store.claim(time.time())
    assert store.begin(rows)
    store.remove_target("primary")
    store.finish(rows[0], receipt=DeliveryReceipt("accepted"))
    with inbox._db(True) as db:
        record(db, "inbox", key, "v3", "completed")
    store.route()
    assert [(d["ref"], d["state"]) for d in _rows()] == [("primary", "accepted")]


def test_smtp_setup_check_and_receipt_are_distinct(monkeypatch, local_smtp):
    import api_server
    from src.setup_status import _notifications

    update_channel_section("delivery_targets", {
        "primary": dict(channel="email", target="test@example.invalid", label="Personal", send_only=True),
        "backup": dict(channel="discord", target="123", label="Backup", send_only=True, enabled=False),
    })
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    full = client.post("/channels/email/test", json={})
    assert full.json()["code"] == "invalid_credentials"
    result = client.post("/channels/email/test", json={"smtp_only": True})
    assert result.json()["ok"] is True
    assert not local_smtp.messages
    assert client.post("/channels/telegram/test", json={"smtp_only": True}).status_code == 422
    sender = service.NotificationService(lambda _: None, lambda _: None)
    monkeypatch.setattr(service, "_owner", sender)
    monkeypatch.setattr(service, "status", lambda: {"online": True, "errors": []})
    assert _notifications() == ("configured", "test_required")
    store.test_message("primary")
    asyncio.run(sender.tick())
    assert len(local_smtp.messages) == 1
    assert _notifications() == ("verified", "test_accepted")
    assert client.get("/api/notifications").json()["targets"][0]["test_accepted"] is True
    update_channel_section("email", {"smtp_password": "changed"})
    assert _notifications()[0] != "verified"
    assert client.get("/api/notifications").json()["targets"][0]["test_accepted"] is False


def test_listener_stop_invalidates_readiness_but_not_direct_mail(monkeypatch, local_smtp):
    from types import SimpleNamespace
    from src.setup_status import _notifications

    update_channel_section("delivery_targets", {
        "primary": dict(channel="email", target="test@example.invalid", label="Personal", send_only=False),
        "backup": dict(channel="discord", target="123", label="Backup", enabled=False),
    })
    update_channel_section("email", {"enabled": True})
    adapter = SimpleNamespace(is_running=True)
    sender = service.NotificationService(lambda _: adapter, lambda _: None)
    monkeypatch.setattr(service, "_owner", sender)
    monkeypatch.setattr(service, "status", lambda: {"online": True, "errors": []})
    app = FastAPI()
    register(app, lambda: None)
    client = TestClient(app)
    store.test_message("primary")
    asyncio.run(sender.tick())
    assert _notifications() == ("verified", "test_accepted")
    adapter.is_running = False
    assert _notifications() == ("incomplete", "target_not_ready")
    stopped = client.get("/api/notifications").json()["targets"][0]
    assert not stopped["route_ready"] and not stopped["test_accepted"]
    update_channel_section("delivery_targets", {
        "primary": dict(channel="email", target="test@example.invalid", label="Personal", send_only=True),
    })
    assert _notifications() == ("configured", "test_required")
    store.test_message("primary")
    asyncio.run(sender.tick())
    assert _notifications() == ("verified", "test_accepted")
    assert len(local_smtp.messages) == 2


def test_reclaimed_send_cannot_mark_setup_as_verified(monkeypatch, local_smtp):
    from src.setup_status import _notifications

    update_channel_section("delivery_targets", {"backup": dict(channel="discord", target="123", label="Backup", enabled=False)})
    sender = service.NotificationService(lambda _: None, None)
    monkeypatch.setattr(service, "_owner", sender)
    monkeypatch.setattr(service, "status", lambda: {"online": True, "errors": []})
    assert _notifications() == ("configured", "test_required")

    async def late(msg, section):
        store.claim(time.time() + 121)
        return DeliveryReceipt("accepted")

    monkeypatch.setattr(service, "send_direct", late)
    store.test_message("primary")
    asyncio.run(sender.tick())
    assert _rows()[0]["state"] == "unknown"
    assert _notifications() == ("configured", "test_required")


def test_changed_listener_credentials_cannot_certify_new_target(monkeypatch):
    from types import SimpleNamespace
    from src.channels import delivery
    from src.channels.discord import DiscordChannel
    from src.setup_status import _notifications

    update_channel_section("delivery_targets", {
        "primary": dict(channel="email", target="test@example.invalid", label="Personal", enabled=False),
        "backup": dict(channel="discord", target="123", label="Backup", send_only=False),
    })
    adapter = DiscordChannel(dict(enabled=True, token="old"), None)
    adapter._running = True
    adapter._client = SimpleNamespace(is_ready=lambda: True)
    sent = []

    async def capture(msg, config):
        sent.append(config.token)
        return DeliveryReceipt("sent", "12")

    monkeypatch.setattr(delivery, "send_text", capture)
    monkeypatch.setattr(service, "find_spec", lambda _: True)
    sender = service.NotificationService(lambda _: adapter, None)
    monkeypatch.setattr(service, "_owner", sender)
    monkeypatch.setattr(service, "status", lambda: {"online": True, "errors": []})
    update_channel_section("discord", dict(enabled=True, token="new"))
    store.test_message("backup")
    asyncio.run(sender.tick())
    assert not sent and _rows()[0]["state"] == "pending"
    assert _notifications() == ("incomplete", "target_not_ready")
    adapter.config.token = "new"
    adapter._client.is_ready = lambda: False
    assert _notifications() == ("incomplete", "target_not_ready")
    adapter._client.is_ready = lambda: True
    assert _notifications() == ("configured", "test_required")
    store.test_message("backup")
    asyncio.run(sender.tick())
    assert sent == ["new"]
    assert _notifications() == ("verified", "test_accepted")


def test_blank_file_credentials_do_not_mark_direct_routes_ready():
    from src.channels.bus.events import OutboundMessage
    from src.channels.delivery import send_direct

    target = service.resolve_delivery_target("backup")
    section = {"token": "   "}
    assert service.route_issue(target, section) == ("incomplete", "channel_token_required")
    with pytest.raises(DeliveryFailure, match="not_ready"):
        asyncio.run(send_direct(OutboundMessage("discord", target.target, "hello"), section))
    mail = dict(smtp_host="test.invalid", smtp_username="user", smtp_password="  ", consent_granted=True)
    assert service.route_issue(service.resolve_delivery_target("primary"), mail) == (
        "incomplete", "mail_credentials_or_consent_required"
    )


def test_unrouted_events_and_unconfigured_direct_targets_are_not_final(monkeypatch):
    monkeypatch.setattr(service, "_owner", service.NotificationService(lambda _: None, None))
    assert not service.route_ready(service.resolve_delivery_target("backup"), {})
    with store._db(True) as db:
        store.record(db, "desk", "example", "1", "completed")
    import json
    from src.tools.scheduled_research_tool import ScheduledResearchTool

    tool = ScheduledResearchTool()
    for processed in (False, True):
        assert store.snapshot()["items"][0]["processed"] is processed
        assert json.loads(tool.execute(action="notifications"))["items"][0]["processed"] is processed
        if not processed:
            store.route()


def test_timeout_retains_acknowledged_parts(monkeypatch):
    from types import SimpleNamespace
    from src.channels import delivery

    async def send(msg, section):
        msg.content = "a" * 4300
        return await delivery.send_text(msg, SimpleNamespace(token="local"), bot=object())

    accepted = []

    async def submit(*args):
        if accepted:
            await asyncio.Event().wait()
        accepted.append(1)
        return 1

    timeout = asyncio.timeout
    monkeypatch.setattr(service.asyncio, "timeout", lambda _: timeout(0.05))
    monkeypatch.setattr(service, "send_direct", send)
    monkeypatch.setattr(delivery, "_telegram", submit)
    update_channel_section("delivery_targets", {
        "bot": dict(channel="telegram", target="123", label="Bot", send_only=True),
    })
    store.test_message("bot")
    _tick()
    row, = _rows()
    assert row["state"] == "partial" and row["confirmed"] == 1


def test_missing_smtp_secret_stays_pending_without_contacting_mail_server(local_smtp):
    update_channel_section("email", {"smtp_password": ""})
    store.test_message("primary")
    _tick()
    row, = _rows()
    assert row["state"] == "pending" and row["error"] == "not_ready" and row["attempts"] == 0
    assert not local_smtp.messages


@pytest.mark.parametrize("invalid", [None, "{", "", "[]"])
def test_unreadable_channels_retry_without_revoking_authority(tmp_path, local_smtp, invalid):
    store.test_message("primary")
    path = tmp_path / "agent.json"
    valid = path.read_bytes()
    if invalid in ("", "[]"):
        path = path.rename(tmp_path / "agent.yaml")
    if invalid is None:
        path.unlink()
    else:
        path.write_text(invalid)
    _tick()
    row, = _rows()
    assert (row["state"], row["error"], row["attempts"]) == ("pending", "not_ready", 0)
    assert not local_smtp.messages
    path.write_bytes(valid)
    with store._db(True) as db:
        db.execute("UPDATE notification_deliveries SET due=0")
    _tick()
    assert _rows()[0]["state"] == "accepted" and len(local_smtp.messages) == 1


def test_expired_unreclaimed_lease_rejects_late_receipt():
    store.test_message("primary")
    batch, = store.claim(time.time())
    assert store.begin(batch)
    with store._db(True) as db:
        db.execute("UPDATE notification_deliveries SET expires=0")
    assert not store.finish(batch[0], receipt=DeliveryReceipt("accepted"))
    assert _rows()[0]["state"] == "unknown"


@pytest.mark.parametrize("failure", ["missing", "error", "cancel"])
def test_feishu_retains_first_card_acknowledgement(monkeypatch, failure):
    from src.channels.bus.events import OutboundMessage
    from src.channels.feishu import FeishuChannel

    adapter = FeishuChannel({}, bus=None)
    adapter._client = object()
    calls = []

    def send(*args):
        calls.append(args[2])
        if len(calls) == 1:
            return "id-one"
        if failure == "error":
            raise RuntimeError("unavailable")
        if failure == "cancel":
            raise asyncio.CancelledError()
        return None

    monkeypatch.setattr(adapter, "_send_message_sync", send)
    table = "| A | B |\n| --- | --- |\n| 1 | 2 |\n"
    msg = OutboundMessage("feishu", "oc_test", table + "\n" + table)
    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(adapter.send_with_receipt(msg))
        assert msg.metadata["_confirmed_parts"] == 1
    else:
        with pytest.raises(DeliveryFailure) as caught:
            asyncio.run(adapter.send_with_receipt(msg))
        assert (caught.value.code, caught.value.confirmed) == ("partial", 1)
    assert calls == ["interactive", "interactive"]


def _scheduled_mail(monkeypatch):
    import api_server
    from src.scheduled_research.store import default_store

    jobs = default_store()
    monkeypatch.setattr("src.api.security._configured_api_key", lambda: "")
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    jobs.upsert(ScheduledResearchJob(
        id="daily", prompt="research", schedule="60000", next_run_at=1000,
        delivery_channel="email", delivery_target="test@example.invalid",
        delivery_target_ref="primary", delivery_format="pdf",
    ))
    return jobs, TestClient(api_server.app, client=("127.0.0.1", 50000))


def _fire_mail(jobs):
    async def dispatch(_):
        return "session-1"

    def reader(_):
        return "completed", "briefing"

    executor = ScheduledResearchExecutor(jobs, dispatch, briefing_reader=reader, now_fn=lambda: 1000)
    asyncio.run(executor.tick(1000))


@pytest.mark.parametrize("paused", [False, True])
def test_rendering_edits_do_not_detach_saved_recipient(monkeypatch, local_smtp, paused):
    jobs, client = _scheduled_mail(monkeypatch)
    path = "/scheduled-runs/daily"
    for edit in ({"protect_pdf": False}, {"delivery_channel": "email"}):
        result = client.patch(path, json=edit)
        assert result.status_code == 200
        assert result.json()["delivery_target_ref"] == "primary"
        assert result.json()["delivery_target"] is None
    assert client.patch(path, json={"delivery_target_ref": None}).status_code == 422
    _fire_mail(jobs)
    if paused:
        job = jobs.get("daily")
        job.paused = True
        assert jobs.update_current(job)
    assert client.delete("/api/notifications/targets/primary").status_code == 200
    _tick()
    assert _rows()[0]["state"] == "revoked"
    assert not local_smtp.messages


@pytest.mark.parametrize("paused", [False, True])
def test_restoring_delivery_does_not_resurrect_queued_briefing(monkeypatch, local_smtp, paused):
    jobs, client = _scheduled_mail(monkeypatch)
    _fire_mail(jobs)
    if paused:
        job = jobs.get("daily")
        job.paused = True
        assert jobs.update_current(job)
    for edit in ({"delivery_channel": None}, {"delivery_target_ref": "primary", "delivery_format": "pdf"}):
        assert client.patch("/scheduled-runs/daily", json=edit).status_code == 200
    assert jobs.get("daily").delivery_revision == 2
    _tick()
    assert _rows()[0]["state"] == "revoked"
    assert not local_smtp.messages


@pytest.mark.parametrize("locked", [False, True])
def test_unreadable_briefing_does_not_starve_next_same_channel_message(monkeypatch, local_smtp, locked):
    jobs, _ = _scheduled_mail(monkeypatch)
    _fire_mail(jobs)

    def unreadable(_):
        raise PermissionError("private session")

    if locked:
        import sqlite3

        def busy(*_):
            raise sqlite3.OperationalError("locked source")

        monkeypatch.setattr(ScheduledResearchJobStore, "get", busy)
    _tick(unreadable)
    row, = _rows()
    assert (row["state"], row["attempts"], row["error"]) == ("pending", 1, "source_unavailable")
    store.test_message("primary")
    _tick(unreadable)
    assert len(local_smtp.messages) == 1 and _rows()[0]["state"] == "accepted"


def test_reused_job_id_cannot_inherit_deleted_task_subscription(monkeypatch):
    jobs, _ = _scheduled_mail(monkeypatch)
    rule = Rule(scope="scheduled:daily", targets=["primary"])
    store.configure(rule)
    assert store.snapshot()["rules"][0]["scope"] == rule.scope
    created = jobs.get("daily").created_at
    assert jobs.delete("daily")
    jobs.upsert(ScheduledResearchJob(id="daily", prompt="other", schedule="60000",
                                     created_at=created + 1000, next_run_at=1000))
    _fire_mail(jobs)
    _tick()
    assert store.snapshot()["rules"] == []
    assert not _rows()


@pytest.mark.parametrize("flag", ["false", "off", "0", None])
def test_disabled_listener_cannot_send_even_if_running(monkeypatch, local_smtp, flag):
    from types import SimpleNamespace

    update_channel_section("delivery_targets", {
        "primary": dict(channel="email", target="test@example.invalid", label="Personal", send_only=False),
    })
    update_channel_section("email", {"enabled": flag})
    sender = service.NotificationService(lambda _: SimpleNamespace(is_running=True), lambda _: None)
    monkeypatch.setattr(service, "_owner", sender)
    store.test_message("primary")
    asyncio.run(sender.tick())
    assert not local_smtp.messages
    assert _rows()[0]["state"] == "pending"
    target = service.resolve_delivery_target("primary")
    assert not service.route_ready(target, {"enabled": flag})
    assert not service.route_ready(target, None)


@pytest.mark.parametrize("paused", [False, True])
def test_expired_paused_job_retires_its_briefing(monkeypatch, local_smtp, paused):
    from src.scheduled_research.models import JobStatus

    jobs, _ = _scheduled_mail(monkeypatch)
    _fire_mail(jobs)
    job = jobs.get("daily")
    job.paused = paused
    job.status = JobStatus.EXPIRED
    assert jobs.update_current(job)
    _tick()
    assert _rows()[0]["state"] == ("revoked" if paused else "accepted")
    assert len(local_smtp.messages) == int(not paused)


def test_dispatch_failure_does_not_display_previous_receipt(monkeypatch, local_smtp):
    jobs, _ = _scheduled_mail(monkeypatch)
    _fire_mail(jobs)
    _tick()
    job = jobs.get("daily")
    assert briefings.projection(job)["status"] == "accepted"

    async def fail(_):
        raise RuntimeError("dispatch failed")

    now = job.next_run_at
    executor = ScheduledResearchExecutor(jobs, fail, now_fn=lambda: now)
    asyncio.run(executor.tick(now))
    current = jobs.get("daily")
    assert current.execution_result == "failed"
    assert briefings.projection(current)["status"] == "none"
    assert _rows()[0]["state"] == "accepted"


def test_pausing_after_firing_keeps_briefing_until_resume(monkeypatch, local_smtp):
    from src.scheduling.automation import change_research

    jobs, _ = _scheduled_mail(monkeypatch)
    _fire_mail(jobs)
    change_research(jobs, "daily", "pause")
    _tick()
    assert _rows()[0]["state"] == "pending"
    assert not local_smtp.messages
    change_research(jobs, "daily", "resume")
    with inbox._db(True) as db:
        db.execute("UPDATE notification_deliveries SET due=0")
    _tick()
    assert _rows()[0]["state"] == "accepted"
    assert len(local_smtp.messages) == 1


def test_inherit_noop_preserves_queue_and_real_transition_cutoff(monkeypatch):
    from src.notifications.contracts import record

    sent = []

    async def send(msg, _):
        sent.append(msg)
        return DeliveryReceipt("accepted")

    monkeypatch.setattr(service, "send_direct", send)
    store.configure(Rule(scope="research", targets=["primary"]))
    key = _ticket()
    scope = "inbox:" + key
    store.route()
    store.configure(Rule(scope=scope, mode="inherit"))
    _tick()
    assert len(sent) == 1
    store.configure(Rule(scope=scope, mode="off"))
    with inbox._db(True) as db:
        record(db, "inbox", key, "v2", "completed")
    store.configure(Rule(scope=scope, mode="inherit"))
    with inbox._db(True) as db:
        record(db, "inbox", key, "v3", "completed")
    store.route()
    store.configure(Rule(scope=scope, mode="inherit", timezone="Asia/Singapore", language="zh-CN"))
    _tick()
    assert len(sent) == 2
    assert [row["state"] for row in _rows()] == ["accepted", "accepted"]


def test_editing_recipients_requires_removing_rebound_address_first():
    store.configure(Rule(scope="research", targets=["primary"]))
    update_channel_section("delivery_targets", {
        "primary": dict(channel="email", target="other@example.invalid", label="Personal", send_only=True),
    })
    both = Rule(scope="research", targets=["primary", "backup"])
    with pytest.raises(ValueError, match="Remove"):
        store.configure(both)
    _ticket()
    _tick()
    assert [d["state"] for d in _rows()] == ["revoked"]
    store.configure(Rule(scope="research", targets=["backup"]))
    store.configure(both)
    _ticket()
    store.route()
    assert sorted(d["ref"] for d in _rows() if d["state"] == "pending") == ["backup", "primary"]


def test_notification_history_page_boundary():
    for _ in range(31):
        _ticket()
    first = store.snapshot()
    second = store.snapshot(offset=30)
    assert first["has_more"] and not second["has_more"]
    assert len({r["id"] for r in first["items"] + second["items"]}) == 31
    assert not store.snapshot(offset=1)["has_more"]


@pytest.mark.parametrize("current", [True, False])
def test_pdf_password_matches_smtp_even_with_stale_inbound_adapter(monkeypatch, current):
    import sys
    from types import SimpleNamespace
    from src.scheduled_research.service import email_pdf_password_configured

    stale = SimpleNamespace(config=SimpleNamespace(pdf_password="" if current else "synthetic"))
    manager = SimpleNamespace(get_channel=lambda _: stale)
    monkeypatch.setitem(sys.modules, "api_server", SimpleNamespace(_channel_manager=manager))
    update_channel_section("email", {"pdf_password": "synthetic" if current else ""})
    assert email_pdf_password_configured() is current


def test_task_override_revokes_category_even_when_channel_not_ready():
    update_channel_section("delivery_targets", {
        "primary": dict(channel="email", target="test@example.invalid", label="Personal", send_only=False),
    })
    store.configure(Rule(scope="research", targets=["primary"]))
    key = _ticket()
    _ticket()
    _tick()
    assert store.snapshot()["pending"] == 2
    store.configure(Rule(scope="inbox:" + key, mode="off"))
    history = store.snapshot()
    assert history["pending"] == 1
    for row in history["items"]:
        assert row["deliveries"][0]["state"] == ("revoked" if row["resource"] == key else "pending")


def test_interrupted_scheduled_firing_never_claims_previous_delivery(monkeypatch):
    from src.scheduled_research.service import public_job

    jobs, _ = _scheduled_mail(monkeypatch)

    async def accept(msg, section):
        return DeliveryReceipt("accepted")

    monkeypatch.setattr(service, "send_direct", accept)
    _fire_mail(jobs)
    _tick()
    previous = jobs.get("daily")
    assert public_job(previous)["delivery"]["status"] == "accepted"

    async def cancel(_):
        raise asyncio.CancelledError

    executor = ScheduledResearchExecutor(jobs, cancel, briefing_reader=lambda _: ("completed", "briefing"))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(executor.tick(61000))
    running = jobs.get("daily")
    assert public_job(running)["delivery"]["status"] == "none"
    # Older executors wrote RUNNING before resetting the previous delivery.
    running.delivery = previous.delivery
    assert jobs.update_current(running)
    restarted = ScheduledResearchExecutor(jobs, cancel, briefing_reader=lambda _: ("completed", "briefing"))
    assert restarted.recover_stale_running() == 1
    result = public_job(jobs.get("daily"))
    assert result["execution_result"] == "interrupted"
    assert result["delivery"]["status"] == "none" and result["delivery"]["attempts"] == 0
    assert [item["state"] for item in _rows()] == ["accepted"]


def test_mail_network_outage_only_retries_before_submission(monkeypatch, local_smtp):
    import errno
    import smtplib

    for code in (errno.ENETUNREACH, errno.EHOSTUNREACH):
        def offline(*args, **kwargs):
            raise OSError(code, "offline")

        with monkeypatch.context() as patch:
            patch.setattr(smtplib, "SMTP", offline)
            store.test_message("primary")
            _tick()
        assert _rows()[0]["state"] == "pending"
        assert _rows()[0]["error"] == "unreachable"
    with inbox._db(True) as db:
        db.execute("UPDATE notification_deliveries SET due=0")
    # The outbox claims at most one batch per channel during each pass.
    _tick()
    _tick()
    assert len(local_smtp.messages) == 2
    monkeypatch.setattr(smtplib.SMTP, "send_message", offline)
    store.test_message("primary")
    _tick()
    assert _rows()[0]["state"] == "unknown"

def test_upgrade_existing_inbox_preserves_tickets_and_creates_notifications(tmp_path):
    from src.scheduling._queue_db import open_queue

    path = tmp_path / "scheduled_research" / "inbox.db"
    path.parent.mkdir(exist_ok=True)
    with open_queue(path, inbox._SCHEMA.removeprefix(inbox.NOTICE_SCHEMA), 2) as db:
        previous = inbox._insert(db, {"kind": "research", "symbol": "OLD.US"}, "completed")
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='notification_events'").fetchone()

    assert not store.snapshot()["items"]
    key = _ticket()
    with inbox._db() as db:
        assert db.execute("SELECT state FROM tickets WHERE id=?", (previous,)).fetchone()[0] == "completed"
        assert db.execute("SELECT resource FROM notification_events").fetchone()[0] == key
        assert db.execute("PRAGMA user_version").fetchone()[0] >= 3
    assert len(store.snapshot()["items"]) == 1


@pytest.mark.parametrize("topic", ["close_return_pct", "return_pct", "drawdown_pct"])
def test_paused_price_history_is_readable_only_locally(topic):
    from src.notifications.sources import current

    spec = inbox.Rule(source="local", topic=topic, symbol="MSFT.US", kind="research", threshold=1)
    rule = inbox.subscribe(spec)
    event = inbox.Event(source="local", topic=topic, symbol=spec.symbol, value=-3, observed=time.time(), key="close")
    key, = inbox.ingest(event, internal=True)
    client = _notice_client()
    review = client.get("/api/notifications").json()["items"][0]
    inbox.change(key, "approve")
    with inbox._db(True) as db:
        row = db.execute("SELECT * FROM tickets WHERE id=?", (key,)).fetchone()
    inbox_worker._save_receipt(row, "completed", "test", {"return_pct": 2})
    item = next(x for x in client.get("/api/notifications").json()["items"] if x["kind"] == "completed")
    path = f"/api/notifications/events/{item['id']}/result"
    notice = dict(item, detail="{}")
    assert current(notice)
    inbox.change(rule, "pause")
    assert not current(notice)
    assert client.get(path).json() == {"href": "/scheduled?task=" + key}
    assert client.get(f"/api/notifications/events/{review['id']}/result").status_code == 404
    with inbox._db(True) as db:
        db.execute("UPDATE signals SET body=json_set(body,'$.key','wrong') WHERE id=(SELECT event FROM tickets WHERE id=?)", (key,))
    assert client.get(path).status_code == 404
    with inbox._db(True) as db:
        db.execute("UPDATE signals SET body=? WHERE id=(SELECT event FROM tickets WHERE id=?)", (event.model_dump_json(), key))
    assert client.get(path).status_code == 200
    with inbox._db(True) as db:
        db.execute("UPDATE tickets SET result='{}' WHERE id=?", (key,))
    assert client.get(path).status_code == 404
