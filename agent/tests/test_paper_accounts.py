"""Paper API, CLI, concurrent requests and migration of pre-ledger accounts."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from threading import Barrier

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import paper_trade_routes as routes
from src.paper.service import PaperAction, read, write


def test_concurrent_create_commits_only_once(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    req = PaperAction(action="create", label="Research", base_currency="USD", cash=1000, request_id="create-once")
    gate = Barrier(2)

    def create():
        gate.wait(timeout=5)
        return write(req)["id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(create) for _ in range(2)]
        ids = {future.result(timeout=10) for future in futures}
    assert len(ids) == 1
    assert [row["id"] for row in read("list")] == list(ids)


def test_api_and_cli_share_saved_account(monkeypatch, capsys, tmp_path):
    from cli.commands import paper_trade as cli
    import argparse

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_auth] = lambda: None
    app.dependency_overrides[routes.require_settings_write_auth] = lambda: None
    client = TestClient(app)
    payload = {"action": "create", "label": "Web account", "base_currency": "USD",
               "cash": 500, "request_id": "first"}
    created = client.post("/api/paper-accounts", json=payload)
    assert created.status_code == 200
    account = created.json()
    parser = argparse.ArgumentParser()
    cli.add_parser(parser.add_subparsers(dest="command"))
    assert cli.dispatch(parser.parse_args(["paper", "show", account["id"]])) == 0
    assert json.loads(capsys.readouterr().out)["label"] == "Web account"
    assert client.post("/api/paper-accounts", json=payload).json()["id"] == account["id"]
    assert client.post("/api/paper-accounts", json={**payload, "cash": 999}).status_code == 409
    assert client.post("/api/paper-accounts", json={
        "action": "settle", "account_id": account["id"], "as_of": "2035-01-01",
    }).status_code == 422
    response = client.post("/api/paper-accounts", json={"action": "settle", "account_id": account["id"]})
    assert response.json()["status"] == "settled"
    assert client.get(f'/api/paper-accounts/{account["id"]}/history').json() == []
    assert cli.dispatch(parser.parse_args(["paper", "hide", account["id"]])) == 0
    assert client.get("/api/paper-accounts").json() == []
    assert len(client.get("/api/paper-accounts?include_hidden=true").json()) == 1


def test_api_write_auth_cannot_be_bypassed_by_read_auth(tmp_path, monkeypatch):
    from fastapi import HTTPException

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_auth] = lambda: None

    def refuse():
        raise HTTPException(403, "write denied")

    app.dependency_overrides[routes.require_settings_write_auth] = refuse
    client = TestClient(app)
    assert client.get("/api/paper-accounts").status_code == 200
    assert (
        client.post(
            "/api/paper-accounts",
            json={"label": "x", "market": "us", "account_state": {"cash": 1}},
        ).status_code
        == 403
    )
    assert client.post("/api/paper-trade/step", json={}).status_code == 404


def test_import_into_daily_ledger_is_read_only_and_idempotent(tmp_path):
    from src.paper.ledger import Ledger
    from src.paper.migration import migrate

    # Freeze the previous on-disk format independently of the current writer.
    path = tmp_path / "accounts.db"
    aid = "legacy-us"
    now = datetime(2026, 10, 20, 22, tzinfo=UTC)
    doc = {
        "id": aid, "label": "Research", "market": "us", "currency": "USD",
        "created_at": now.isoformat(), "last_date": "2026-10-20", "revision": 1,
        "initial_state": {"cash": 1000, "positions": []},
        "account_state": {"cash": 889.01, "positions": [{"symbol": "AAPL.US", "qty": 10, "avg_cost": 11}]},
        "fee_model": {},
    }
    step = {
        "fills": [{"symbol": "AAPL.US", "side": "buy", "qty": 10, "price": 11, "fee": 0.99,
                   "trade_date": "2026-10-20"}],
        "nav_series": [{"date": "2026-10-20", "cash": 889.01, "nav": 999.01, "position_value": 110}],
    }
    with closing(sqlite3.connect(path)) as old, old:
        old.execute("CREATE TABLE accounts(id TEXT PRIMARY KEY, document TEXT NOT NULL)")
        old.execute("CREATE TABLE steps(account_id TEXT, revision INTEGER, document TEXT NOT NULL, PRIMARY KEY(account_id, revision))")
        old.execute("INSERT INTO accounts VALUES(?,?)", (aid, json.dumps(doc)))
        old.execute("INSERT INTO steps VALUES(?,1,?)", (aid, json.dumps(step)))
    original = path.read_bytes()
    with Ledger.open(tmp_path / "paper.db") as ledger:
        migrate(ledger, path, now)
        migrate(ledger, path, now)
        assert ledger.account(aid)["fee_schedule"] == "legacy_v1"
        assert str(ledger.cash(aid, "USD")) == "889.01"
        db = ledger.connection
        assert [tuple(r) for r in db.execute("SELECT qty,fee,hindsight FROM fills")] == [(10, "0.99", 1)]
        assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 1
        assert db.execute("SELECT isolation_level FROM nav").fetchone()[0] == "legacy"
        assert not db.execute("SELECT * FROM events WHERE code='legacy_reconciliation'").fetchall()
    assert path.read_bytes() == original
