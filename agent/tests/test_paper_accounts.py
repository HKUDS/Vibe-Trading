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
        from src.paper.service import _detail

        detail = _detail(ledger, aid)
        assert detail["fills"][0]["currency"] == "USD"
        assert detail["drawdowns"] == {}
        assert not db.execute("SELECT * FROM events WHERE code='legacy_reconciliation'").fetchall()
    assert path.read_bytes() == original


def test_display_drawdown_uses_the_report_peak_and_ignores_unsettled_marks():
    from decimal import Decimal

    from src.paper.service import _performance

    rows = [dict(date=str(i), nav_base=value, provisional=i == 3, hindsight=i == 5)
            for i, value in enumerate(("100", "120", "150", "10", "500", "1", "200", "160"))]
    drawdowns = {}
    report = _performance(rows, {"2": Decimal("80")}, drawdowns=drawdowns)
    assert all("drawdown" not in row for row in rows)
    assert [drawdowns.get(row["date"]) for row in rows] == [None, 0, -0.25, None, None, None, None, None]
    assert report["gap"] == {"date": "3", "reason": "pending"}
    assert report["total_return"] is None and report["max_drawdown"] is None

    settled = [rows[i] for i in (0, 1, 2, 6, 7)]
    drawdowns = {}
    report = _performance(settled, {"2": Decimal("80")}, drawdowns=drawdowns)
    assert [drawdowns.get(row["date"]) for row in settled] == [None, 0, -0.25, 0, -0.2]
    assert report == {"total_return": -0.04, "max_drawdown": -0.25, "return_periods": 4}


def test_history_pages_match_verified_detail_and_never_expose_pending_cash(tmp_path, monkeypatch, capsys):
    import argparse
    from cli.commands import paper_trade as cli
    from src.paper.ledger import Ledger
    from src.tools.paper_account_tool import PaperAccountTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    aid = write(PaperAction(action="create", label="History", base_currency="USD", cash=100,
                            request_id="history"))["id"]
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger, ledger.transaction() as db:
        for day in range(5, 10):
            db.execute("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                          VALUES(?,?,?,'100','0','{}',0,?)""",
                       (aid, f"2026-01-{day:02}", "999" if day == 6 else "100", int(day == 8)))
        db.execute("INSERT INTO nav_holdings VALUES(?,'2026-01-07','broken')", (aid,))
        for day in ("2026-01-09", "2026-01-12"):
            db.execute("INSERT INTO nav_pending VALUES(?,?,'2026-01-13','999','[]')", (aid, day))
        db.execute("INSERT INTO shadow_flows VALUES(?,'2026-01-13','10',1)", (aid,))
        db.execute("INSERT INTO shadow_flows VALUES(?,'2026-01-14','20',0)", (aid,))
    rows = read("history", aid)
    assert rows == read("show", aid)["nav"][::-1]
    assert [r["date"][-2:] for r in rows] == ["13", "12", "09", "08", "07", "06", "05"]
    assert [r.get("gap") for r in rows] == ["pending"] * 4 + ["invalid"] * 2 + [None]
    assert rows[-1]["nav_base"] == "100"
    for row in rows[:-1]:
        assert row["nav_base"] is row["cash_base"] is row["market_value_base"] is None
        assert not row.get("fx") and "closing_marks" not in row
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_auth] = lambda: None
    parser = argparse.ArgumentParser()
    cli.add_parser(parser.add_subparsers(dest="command"))
    with TestClient(app) as client:
        for offset in range(0, 10, 2):
            page = rows[offset:offset + 2]
            assert client.get(f"/api/paper-accounts/{aid}/history?offset={offset}&limit=2").json() == page
            assert cli.dispatch(parser.parse_args(["paper", "history", aid, "--offset", str(offset), "--limit", "2"])) == 0
            assert json.loads(capsys.readouterr().out) == page
            assert json.loads(PaperAccountTool().execute(action="history", account_id=aid, offset=offset, limit=2)) == page


def test_agent_pages_large_history_over_whole_closes(tmp_path, monkeypatch):
    from datetime import date, timedelta
    from src.config.limits import TOOL_RESULT_LIMIT, truncate_tool_result
    from src.paper.ledger import Ledger
    from src.tools.paper_account_tool import PaperAccountTool
    from src.tools.redaction import redact_tool_result

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    aid = write(PaperAction(action="create", label="Long history", base_currency="USD", cash=100,
                            request_id="long"))["id"]
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger, ledger.transaction() as db:
        db.executemany("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                          VALUES(?,?,'100','100','0','{}',0,0)""",
                       [(aid, (date(2025, 1, 1) + timedelta(days=i)).isoformat()) for i in range(140)])
    expected = read("history", aid, limit=500)
    received = []
    while len(received) < len(expected):
        raw = PaperAccountTool().execute(action="history", account_id=aid, offset=len(received), limit=500)
        assert len(redact_tool_result(raw)) <= TOOL_RESULT_LIMIT
        page = json.loads(truncate_tool_result(raw))
        if isinstance(page, list):
            received.extend(page)
            break
        assert page["rows"] and page["next_offset"] == len(received) + len(page["rows"])
        received.extend(page["rows"])
    assert received == expected


def test_directory_pages_break_identical_creation_times_by_account_id(tmp_path, monkeypatch):
    from src.paper.ledger import Ledger

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    (tmp_path / "paper").mkdir()
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        instant = datetime(2026, 12, 1, tzinfo=UTC)
        ids = [ledger.create(str(i), "USD", 100, instant, request_id=str(i)) for i in range(8)]
    assert [row["id"] for i in range(0, 8, 3) for row in read("list", offset=i, limit=3)] == sorted(ids)


def test_simulation_never_discards_execution_constraints(tmp_path, monkeypatch):
    from src.tools.paper_account_tool import PaperTradeTool
    from src.paper.matching.strategy_api import parse_orders, StrategyOrderError
    import pytest

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    cfg = dict(account_state={"cash": 100000, "positions": []}, market="us",
               from_date="2025-03-03", to_date="2025-03-03")
    order = dict(symbol="SPY.US", side="buy", qty=10)
    for field, value in [("date", "2025-04-01"), ("execution_price", "open"), ("time_in_force", "MOO"),
                         ("limit_price", 300), ("timestamp", "09:30")]:
        constrained = {**order, field: value}
        with pytest.raises(StrategyOrderError, match=field):
            parse_orders([constrained], cfg["from_date"])
        for request in (dict(cfg, orders=[constrained]), {**cfg, "orders": [order], field: value}):
            result = write(PaperAction(action="simulate", simulation=request))
            assert result["status"] == "error" and result["code"] == "INVALID_REQUEST"
            assert field in result["message"] and "next-open" in result["message"]
            assert not result.get("fills")
            assert result == json.loads(PaperTradeTool().execute(action="simulate", simulation=request))
    assert not (tmp_path / "paper" / "paper.db").exists()


def test_tool_requires_stable_request_only_for_keyed_actions(tmp_path, monkeypatch):
    from src.tools.paper_account_tool import PaperTradeTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    tool = PaperTradeTool()

    def call(**params):
        return json.loads(tool.execute(**params))

    params = dict(action="create", label="Demo", base_currency="USD", cash=100, automatic=False)
    assert call(**params)["status"] == "error"
    params["request_id"] = "one"
    aid = call(**params)["id"]
    assert call(**params)["id"] == aid
    assert call(**dict(params, cash=200))["status"] == "error"
    assert call(action="settle", account_id=aid, request_id="one")["status"] == "error"
    assert call(action="settle", account_id=aid)["status"] == "settled"
    assert read("show", aid)["fills"] == []
    assert call(action="cancel", account_id=aid, order_id="unknown")["ok"] is False
