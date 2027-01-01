"""End-to-end daily strategy snapshots and simulated fills."""

from datetime import date, datetime, UTC
from decimal import Decimal
import json

import pandas as pd
import pytest

from src.paper.binding import prepare
from src.paper.ledger import Ledger
from src.paper.prices import Instrument, Prices
from src.paper.settle import settle
from src.paper.strategy import load_run, read_binding


SOURCE = """
class SignalEngine:
    def __init__(self, fraction=1.0):
        self.fraction = fraction

    def generate(self, data_map):
        return {code: (frame["close"] > 10).astype(float) * self.fraction for code, frame in data_map.items()}
"""
START = datetime(2026, 12, 4, 22, tzinfo=UTC)
END = datetime(2026, 12, 8, 22, tzinfo=UTC)


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "runs" / "test"
    (path / "code").mkdir(parents=True)
    (path / "code/signal_engine.py").write_text(SOURCE)
    (path / "config.json").write_text(
        json.dumps(
            {
                "start_date": "2026-12-04",  # First session in the fixture.
                "end_date": "2026-12-04",
                "codes": ["AAPL"],
                "signal_parameters": {"fraction": 0.5},
            }
        )
    )
    return path


def _fetch(**kwargs):
    response = {"_provenance": {}}
    for code in kwargs["codes"]:
        df = pd.DataFrame(
            [
                dict(
                    date=day,
                    open=price,
                    high=max(price, close),
                    low=min(price, close),
                    close=close,
                    volume=10000,
                )
                for day, price, close in [
                    ("2026-12-04", 11, 12),
                    ("2026-12-07", 10, 8),
                    ("2026-12-08", 9, 12),
                    ("2026-12-09", 12, 13),
                ]
                if kwargs["start_date"] <= day <= kwargs["end_date"]
            ]
        )
        df.attrs["adjustment"] = "raw"
        response[code] = df
        response["_provenance"][code] = {"source": "yfinance"}
    return response


def _metadata(symbol, market, deadline):
    return Instrument(symbol, market, "USD", date(1990, 1, 1), False)


def test_frozen_parameters_next_open_and_restart(run, tmp_path):
    path = tmp_path / "paper.db"
    with Ledger.open(path) as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        assert opening.targets == {"AAPL.US": 0.5}
        with pytest.raises(ValueError, match="currency_mismatch"):
            ledger.create("Error", "HKD", 1000, START, request_id="bad", opening=opening)
        assert not ledger.connection.execute("SELECT * FROM accounts").fetchall()
        aid = ledger.create("Strategy", "USD", 1000, START, request_id="create", opening=opening)
        (run / "code/signal_engine.py").write_text("raise RuntimeError()")
        (run / "config.json").write_text("{}")
        first = settle(ledger, prices, aid, END)
        assert first.status == "settled"
        assert ledger.cash(aid, "USD") == Decimal("950.00")
    with Ledger.open(path) as ledger:
        settle(ledger, Prices(ledger, _fetch), aid, END)
        fills = ledger.connection.execute("SELECT session_date,qty,price FROM fills ORDER BY session_date")
        assert [tuple(row) for row in fills] == [("2026-12-07", 50, "10"), ("2026-12-08", 50, "9")]
        assert ledger.connection.execute("SELECT count(*) FROM nav").fetchone()[0] == 2
        with ledger.transaction() as db:
            assert db.execute(
                "UPDATE strategy_targets SET version_sha256='changed' WHERE session_date='2026-12-07'"
            ).rowcount == 1
        with pytest.raises(ValueError, match="strategy_digest_mismatch"):
            settle(ledger, Prices(ledger, _fetch), aid, END)


def test_outside_and_unsupported_run(run, tmp_path):
    with pytest.raises(ValueError, match="outside_run_roots"):
        load_run(tmp_path)
    config = json.loads((run / "config.json").read_text())
    for codes in [["AAPL", "AAPL.US"], ["AAPL", "600000.SH"]]:
        (run / "config.json").write_text(json.dumps({**config, "codes": codes}))
        with pytest.raises(ValueError, match="single_market"):
            load_run(run)
    (run / "config.json").write_text(json.dumps(config))
    (run / "code/signal_engine.py").write_text("import src.trading.service\n" + SOURCE)
    with pytest.raises(ValueError):
        load_run(run)


def test_intraday_binding_waits_for_completed_close(run, tmp_path):
    from src.portfolio.accounts import account_overview

    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir(exist_ok=True)
    with Ledger.open(path) as ledger:
        prices = Prices(ledger, _fetch)
        instant = datetime(2026, 12, 7, 16, tzinfo=UTC)
        op = prepare(prices, run, instant, metadata=_metadata)
        aid = ledger.create("No stale target", "USD", 1000, instant, request_id="one", opening=op)
        db = ledger.connection
        assert not db.execute("SELECT * FROM strategy_targets").fetchall()
        settle(ledger, prices, aid, datetime(2026, 12, 7, 22, tzinfo=UTC))
        target = db.execute("SELECT * FROM strategy_targets").fetchone()
        assert target["session_date"] == "2026-12-08"
        assert json.loads(target["targets"])["weights"] == {"AAPL.US": 0}
        settle(ledger, prices, aid, END)
        assert not db.execute("SELECT * FROM fills").fetchall()
        history = account_overview(None)["accounts"][0]["history"]
        # The close before the first eligible decision has no strategy
        # isolation stamp and remains a valid account valuation.
        assert [(p["at"], p["nav"]) for p in history] == [("2026-12-07", 1000), ("2026-12-08", 1000)]


def test_gross_normalization_and_cash_fit(run):
    cfg = json.loads((run / "config.json").read_text())
    cfg.update(codes=["AAPL", "MSFT"], signal_parameters={"fraction": 0.8})
    (run / "config.json").write_text(json.dumps(cfg))
    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        assert opening.targets == {"AAPL.US": 0.5, "MSFT.US": 0.5}
        assert opening.differences["whole_shares"]
        assert opening.differences["backtest_slippage"] == 0.0005
        aid = ledger.create(
            "Basket", "USD", 1000, START, request_id="basket", opening=opening, fee_schedule="legacy_v1"
        )
        settle(ledger, prices, aid, datetime(2026, 12, 7, 22, tzinfo=UTC))
        assert [r["qty"] for r in ledger.connection.execute("SELECT qty FROM positions")] == [49, 49]
        assert ledger.cash(aid, "USD") == Decimal("18.02")


def test_agent_and_mcp_share_the_simulation(tmp_path, monkeypatch):
    import asyncio
    from fastmcp import Client
    import mcp_server
    from src.tools.paper_account_tool import PaperAccountTool, PaperTradeTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    writer = PaperTradeTool()
    assert not writer.is_readonly
    aid = json.loads(
        writer.execute(
            run_dir=str(tmp_path / "runs" / "agent"),
            action="create",
            request_id="agent-test",
            label="Agent",
            base_currency="USD",
            cash=1500,
        )
    )["id"]

    assert json.loads(PaperAccountTool().execute(action="list", run_dir="irrelevant"))[0]["id"] == aid

    async def exercise():
        async with Client(mcp_server.mcp) as client:
            tools = {t.name: t for t in await client.list_tools()}
            assert tools["paper_trade"].annotations.readOnlyHint is False
            assert tools["paper_account"].annotations.readOnlyHint is True
            result = await client.call_tool("paper_account", {"action": "show", "account_id": aid})
            assert json.loads(result.content[0].text)["cash"] == {"USD": "1500.00"}
            await client.call_tool(
                "paper_trade", {"action": "hide", "params": {"account_id": aid, "hidden": True}}
            )

    asyncio.run(exercise())
    assert json.loads(PaperAccountTool().execute(action="list")) == []


def test_legacy_orders_use_previous_inventory_and_declared_spelling(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "strategies" / "old.py"
    path.parent.mkdir()
    path.write_text("""UNIVERSE = ["AAPL"]
class SignalEngine:
    def generate_signals(self,ctx,trade_date):
        symbol=ctx.symbols[0]
        if symbol!="AAPL" or ctx.trade_date!=trade_date or ctx.history(symbol).empty:
            return []
        if any(p.symbol==symbol for p in ctx.account_state.positions):
            return []
        return [{"symbol":symbol,"side":"buy","qty":3}]
""")
    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, "old.py", START, metadata=_metadata)
        aid = ledger.create("old", "USD", 1000, START, request_id="old", opening=opening)
        assert settle(ledger, prices, aid, END).status == "pending_settlement"
        assert settle(ledger, prices, aid, END).status == "settled"
        rows = ledger.connection.execute("SELECT symbol,qty FROM positions").fetchall()
        assert list(map(tuple, rows)) == [("AAPL.US", 3)]


@pytest.mark.parametrize("pinned", [False, True])
def test_project_tracks_only_explicit_unchanged_paper_binding(run, tmp_path, monkeypatch, pinned):
    from fastapi.testclient import TestClient
    import api_server
    from src.projects import shared

    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path / "runs"))
    shared.reset()
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    pid = client.post("/api/projects", json={"name": "test", "question": "test"}).json()["project"]["project_id"]
    card = run / "run_card.json"
    from hashlib import sha256

    equity = run / "artifacts/equity.csv"
    equity.parent.mkdir(exist_ok=True)
    equity.write_bytes(b"100")
    card.write_text(json.dumps({"metrics": {"sharpe": 1.2}, "artifacts": [
        {"path": name, "sha256": sha256((run / name).read_bytes()).hexdigest()}
        for name in ("config.json", "code/signal_engine.py", "artifacts/equity.csv")
    ]}))
    digest = sha256(card.read_bytes()).hexdigest()
    preview = "/api/paper-strategy"
    assert client.get(preview, params={"run_id": run.name, "report_sha256": digest}).is_success
    bad = {"run_id": run.name, "report_sha256": "0" * 64}
    assert client.get(preview, params=bad).status_code == 422
    (tmp_path / "paper").mkdir()
    invalid = dict(action="create", strategy_ref=run.name, report_sha256=bad["report_sha256"],
                   cash=1000, base_currency="USD", label="Mismatch", request_id="bad")
    assert client.post("/api/paper-accounts", json=invalid).status_code == 422
    assert client.get("/api/paper-accounts").json() == []
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run.name if pinned else run, START, metadata=_metadata,
                          report_sha256=digest if pinned else None)
        aid = ledger.create("Strategy", "USD", 1000, START, request_id="create", opening=opening, automatic=False)
        settle(ledger, prices, aid, END)

    def link(**spec):
        return client.post("/api/projects/links", json={"id": pid, "runs": [spec]})

    def paper():
        records = client.get(f"/api/projects/{pid}").json()["research"]
        return next(r for r in records if r["kind"] == "paper")

    try:
        assert link(paper_account_id=aid).is_error
        assert link(run_id=run.name).is_success
        original = card.read_bytes()
        monkeypatch.setattr(api_server, "RUNS_DIR", run.parent)
        params = {"report_sha256": sha256(original).hexdigest()}
        url = f"/runs/{run.name}"
        assert client.get(url + "/code", params=params).is_success
        card.write_text("{}")
        assert client.get(url, params=params).status_code == 409
        assert client.get(url + "/code", params=params).status_code == 409
        assert link(paper_account_id=aid).is_error
        card.write_bytes(original)
        observed = client.get(f"/api/paper-accounts/{aid}").json()
        pin = {"paper_account_id": aid, "binding_id": observed["binding_id"], "version": load_run(run).digest}
        assert [v["sha256"] for v in observed["versions"] if v["binding_id"] == pin["binding_id"]] == [pin["version"]]
        for invalid in ({"binding_id": "f" * 32}, {"version": "0" * 64}, {"version": None}, {"extra": True}):
            assert link(**{**pin, **invalid}).status_code == 422
        assert link(paper_account_id=aid, binding_id=pin["binding_id"]).status_code == 422
        from cli.commands.parser import build_parser
        from cli.commands.project import dispatch

        parser = build_parser()
        command = ["project", "link", pid, "--paper-account-id", aid, "--binding-id", pin["binding_id"]]
        assert dispatch(parser.parse_args(command)) != 0
        assert dispatch(parser.parse_args(command + ["--strategy-version", "0" * 64])) != 0
        assert not shared.get_store().edges(pid, kind="paper", include_stale=False)
        result = link(**pin)
        assert dispatch(parser.parse_args(command + ["--strategy-version", pin["version"]])) == 0
        assert result.is_success, result.text
        shared.reset()
        equity.write_bytes(b"999")
        for query in ({"run_id": run.name}, {"run_id": run.name, **params}):
            assert client.get(preview, params=query).status_code == 422
        assert client.get(url, params={**params, "chart_symbol": "AAPL"}).status_code == 409
        assert not paper()["available"] and "account_id" not in paper() and "binding_id" not in paper()
        equity.write_bytes(b"100")
        assert paper()["account_id"] == aid and paper()["version"] == load_run(run).digest
        assert paper()["binding_id"] == observed["binding_id"]
        assert paper()["report_sha256"] == sha256(original).hexdigest()
        assert paper()["confirmed_sessions"] == 2 and paper()["confirmed_through"] == "2026-12-08"
        from dataclasses import replace
        from src.projects.lifecycle import research_records

        edges = shared.get_store().edges(pid, include_stale=False)
        report_edge = next(e for e in edges if e.kind == "run")
        simulation = next(e for e in edges if e.kind == "paper")
        from src.projects.scheduled import save_briefing
        from src.scheduled_research.models import ScheduledResearchJob

        job = ScheduledResearchJob(id="review", prompt="review", schedule="60000", project_id=pid)
        note = save_briefing(job, "review-session", "Review", 1_765_000_000_000)
        shared.reset()
        filed = client.get(f"/api/projects/notes/{note}").json()["note"]
        assert filed["evidence_missing"]
        pin = next(link for link in filed["review_links"] if link["kind"] == "paper")
        assert pin["version"] == load_run(run).digest and pin["report_sha256"] == params["report_sha256"]
        assert "binding_id" not in pin and "account_id" not in pin
        assert pin["available_at_filing"] and pin["confirmed_sessions"] == 2
        assert pin["confirmed_through"] == "2026-12-08"
        detail = client.get(f"/api/paper-accounts/{aid}").json()
        first_close, last_close = (Decimal(r["nav_base"]) for r in detail["nav"])
        for record in (paper(), pin):
            assert record["performance_start"] == "2026-12-07"
            assert float(record["paper_return"]) == pytest.approx(float(last_close / first_close - 1))
            assert float(record["paper_drawdown"]) == detail["report"]["max_drawdown"]
            assert "performance_gap" not in record
        assert pin["history_schema"] == "paper-closes-v4" and pin["recorded_orders"] == 2
        assert pin["recorded_corporate_events"] == 0
        assert pin["attachment_sha256"] == simulation.attrs["attachment_sha256"]
        assert len(pin["attachment_sha256"]) == 64 and aid not in json.dumps(pin)
        assert pin["holding_sessions"] == pin["recorded_fills"] == 2
        assert len(pin["confirmed_sha256"]) == 64 and "compared_revision" not in pin
        assert next(link for link in filed["review_links"] if link["kind"] == "run")["checked_files"] == 3
        assert "account_id" not in pin and aid not in json.dumps(filed["review_links"])
        def current_checks():
            data = client.get(f"/api/projects/notes/{note}").json()
            assert aid not in json.dumps(data["review_checks"])
            assert "review_checks" not in data["note"]
            return data["review_checks"]

        assert current_checks() == {e.edge_id: {"status": "matches"} for e in (report_edge, simulation)}
        if pinned:
            import asyncio
            from src.scheduled_research.executor import ScheduledResearchExecutor
            from src.scheduled_research.store import ScheduledResearchJobStore

            now = 1_765_000_000_000
            jobs = ScheduledResearchJobStore()
            jobs.upsert(ScheduledResearchJob(id="delayed", prompt="review", schedule="60000",
                                             next_run_at=now, project_id=pid))

            async def dispatch_review(_job):
                return "delayed-session"

            def worker():
                return ScheduledResearchExecutor(
                    ScheduledResearchJobStore(), dispatch_review, enabled=False, now_fn=lambda: now,
                    briefing_reader=lambda _: ("completed", "First two closes"), retry_base_delay_ms=10,
                )

            def unavailable(**kwargs):
                raise OSError("project temporarily offline")

            with monkeypatch.context() as patch:
                patch.setattr(shared.get_store(), "save_note", unavailable)
                asyncio.run(worker().tick())
            pending = jobs.get("delayed")
            assert pending.run_history[0]["project_filing"] == "pending"
            assert aid not in json.dumps(pending._review_snapshot)
            assert pin["confirmed_sha256"] not in json.dumps(pending.to_dict())
            equity.write_bytes(b"altered after completion")
            now += 11
            shared.reset()
            asyncio.run(worker().sweep_deliveries())
            saved = jobs.get("delayed")
            assert saved.run_history[0]["project_filing"] == "filed"
            assert saved._review_snapshot is None
            delayed = client.get(f"/api/projects/notes/{saved.project_note_id}").json()
            assert delayed["note"]["review_links"] == filed["review_links"]
            assert delayed["review_checks"][simulation.edge_id]["status"] == "unavailable"
            equity.write_bytes(b"100")
            assert client.get(f"/api/projects/notes/{saved.project_note_id}").json()[
                "review_checks"][simulation.edge_id]["status"] == "matches"
            # Another filing can arrive between capturing a completed reply
            # and appending it. Only the actual frozen baseline may match.
            delayed_id = saved.project_note_id
            initial = shared.get_store().latest_revision(delayed_id)
            now += 60_001
            saved.next_run_at = now
            assert jobs.update_current(saved)
            async def later_dispatch(_job):
                return "delayed-again"

            with monkeypatch.context() as patch:
                patch.setattr(shared.get_store(), "save_note", unavailable)
                asyncio.run(ScheduledResearchExecutor(
                    jobs, later_dispatch, enabled=False, now_fn=lambda: now,
                    briefing_reader=lambda _: ("completed", "Another check"), retry_base_delay_ms=10,
                ).tick())
            pending = jobs.get("delayed")
            frozen = next(x for x in pending._review_snapshot["links"] if x["kind"] == "paper")
            assert frozen["compared_revision"] == 1 and frozen["compared_identity"] == initial.identity_hash
            assert save_briefing(pending, "intervening-session", "Intermediate review", now) == delayed_id
            now += 11
            shared.reset()
            asyncio.run(ScheduledResearchExecutor(
                ScheduledResearchJobStore(), later_dispatch, enabled=False, now_fn=lambda: now,
                briefing_reader=lambda _: ("completed", "Another check"), retry_base_delay_ms=10,
            ).sweep_deliveries())
            assert jobs.get("delayed").run_history[0]["project_filing"] == "filed"
            endpoint = f"/api/projects/notes/{delayed_id}/compare"
            for start, status in [(1, "matches"), (2, "no_baseline")]:
                response = client.get(endpoint, params={"from_revision": start, "to_revision": 3})
                assert response.json()["comparison"]["paper_comparison"][0]["status"] == status
            # A different filing in this series must not become this job's
            # previous observation. Preserve the job's own last receipt.
            current = jobs.get("delayed")
            previous = shared.get_store().latest_revision(delayed_id)
            assert previous.revision_number == 3
            assert save_briefing(current, "separate", "Other filing", now) == delayed_id
            assert save_briefing(current, "next", "Next comparison", now) == delayed_id
            latest = shared.get_store().latest_revision(delayed_id)
            comparison = next(link for link in latest.review_links if link["kind"] == "paper")
            assert comparison["compared_revision"] == 3
            assert comparison["compared_identity"] == previous.identity_hash
        with Ledger.open(tmp_path / "paper" / "paper.db") as altered:
            with altered.transaction() as db:
                db.execute("UPDATE strategy_targets SET binding_id='lost' WHERE account_id=? AND session_date='2026-12-07'", (aid,))
            assert paper()["performance_gap_date"] == "2026-12-07"
            assert current_checks()[simulation.edge_id] == {
                "status": "changed", "changed_sections": ["sessions"],
                "performance_gap": "missing", "performance_gap_date": "2026-12-07",
            }
            assert client.get(f"/api/projects/notes/{note}").json()["note"] == filed
            with altered.transaction() as db:
                db.execute("UPDATE strategy_targets SET binding_id=? WHERE account_id=? AND binding_id='lost'",
                           (simulation.dst, aid))
            for interface in ("orders", "personal", None):
                with altered.transaction() as db:
                    db.execute("UPDATE accounts SET strategy_interface=? WHERE id=?", (interface, aid))
                assert not paper()["available"]
                assert current_checks()[simulation.edge_id] == {"status": "unavailable"}
                assert current_checks()[report_edge.edge_id] == {"status": "matches"}
                assert link(paper_account_id=aid).is_error
            with altered.transaction() as db:
                db.execute("UPDATE accounts SET strategy_interface='generate' WHERE id=?", (aid,))
        assert current_checks()[simulation.edge_id] == {"status": "matches"}
        from src.projects.scheduled import review_checks
        edited = replace(shared.get_store().latest_revision(note), content="Changed after filing")
        assert review_checks(shared.get_store(), edited)[simulation.edge_id]["status"] == "invalid_revision"
        job.project_note_id = note
        equity.write_bytes(b"altered")
        assert all(x["status"] == "unavailable" for x in current_checks().values())
        assert client.get(f"/api/projects/notes/{note}").json()["note"] == filed
        assert save_briefing(job, "review-session", "Review", 1_765_000_000_000) == note
        assert save_briefing(job, "changed-source", "Review", 1_765_000_010_000) == note
        first, broken = shared.get_store().revisions(note)
        assert first.review_links == filed["review_links"]
        export_url = f"/api/projects/notes/{first.filed_reference}/export?format=json"
        archive = client.get(export_url).json()["export"]
        assert json.loads(archive["content"])["revisions"] == [filed]
        assert aid not in archive["content"] and "review_checks" not in archive["content"]
        assert all(not link["available_at_filing"] for link in broken.review_links)
        assert all("confirmed_sessions" not in link and "checked_files" not in link for link in broken.review_links)
        equity.write_bytes(b"100")
        assert all(x["status"] == "no_baseline" for x in current_checks().values())
        assert client.get(export_url).json()["export"] == archive
        assert pin["version"] in shared.get_store().export_note(note, "markdown").content
        legacy = replace(simulation, attrs={k: v for k, v in simulation.attrs.items() if k != "report_sha256"})
        assert research_records([report_edge, legacy])[1]["available"]
        from types import SimpleNamespace
        from src.projects.scheduled import _review_links

        def legacy_pins(*edges):
            source = SimpleNamespace(
                edges=lambda *args, **kwargs: [*edges, legacy],
                list_notes=shared.get_store().list_notes,
            )
            return [item for item in _review_links(source, pid) if item["kind"] == "paper"]

        legacy = replace(legacy, attrs={k: v for k, v in legacy.attrs.items() if k != "attachment_sha256"})
        assert legacy_pins(report_edge) == [pin]
        older = {k: v for k, v in pin.items() if k != "history_schema"}
        older["compared_revision"] = 1
        record = research_records([report_edge, simulation], review_baselines={simulation.edge_id: older})[1]
        assert record["confirmed_sha256"] == pin["confirmed_sha256"]
        assert "compared_revision" not in record and "confirmed_history_changed" not in record
        for field in ("version", "report_sha256", "attachment_sha256"):
            other = {**pin, field: "0" * 64, "compared_revision": 1}
            record = research_records([report_edge, simulation], review_baselines={simulation.edge_id: other})[1]
            assert record["confirmed_sha256"] == pin["confirmed_sha256"]
            assert "compared_revision" not in record and "new_confirmed_sessions" not in record
        assert not legacy_pins(replace(report_edge, created_at="2099-01-01"))
        assert not legacy_pins(report_edge, replace(report_edge, attrs={"report_sha256": "0" * 64}))
        assert not research_records([replace(report_edge, created_at="2099-01-01"), legacy])[1]["available"]
        card.write_text(json.dumps({**json.loads(original), "metrics": {"sharpe": 9}}))
        from src.projects.lifecycle import paper_evidence
        with pytest.raises(ValueError, match="source unavailable"):
            paper_evidence(aid)
        replacement = replace(report_edge, attrs={"report_sha256": sha256(card.read_bytes()).hexdigest()})
        stale = research_records([replacement, simulation])
        assert stale[0]["available"] and not stale[1]["available"] and "confirmed_sessions" not in stale[1]
        card.write_bytes(original)
        with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
            db = ledger.connection
            def file_progress(session):
                assert save_briefing(job, session, "Review", 1_765_000_015_000) == note
                latest = shared.get_store().latest_revision(note)
                assert shared.get_store().verify_revision(latest)
                return next(link for link in latest.review_links if link["kind"] == "paper")

            # A missing report at the preceding filing cannot become a zero baseline.
            assert file_progress("restored") == pin
            stable = file_progress("stable")
            assert stable["compared_revision"] == 3 and stable["new_confirmed_sessions"] == 0
            assert stable["confirmed_sha256"] == pin["confirmed_sha256"]
            assert stable["recorded_baskets"] == 2 and "basket_version_gap" not in stable
            key = simulation.dst + ":2026-12-08"
            with ledger.transaction():
                db.execute("UPDATE requests SET request_hash='other' WHERE account_id=? AND request_id=?", (aid, key))
            assert current_checks()[simulation.edge_id] == {
                "status": "changed", "changed_sections": ["baskets"], "basket_version_gap": "2026-12-08",
            }
            conflict = file_progress("basket-version")
            for record in (paper(), conflict):
                assert record["basket_version_gap"] == "2026-12-08"
                assert record["confirmed_sessions"] == 2
                assert not {"paper_return", "paper_drawdown", "performance_start"}.intersection(record)
            assert conflict["confirmed_sha256"] == stable["confirmed_sha256"]
            assert conflict["baskets_sha256"] != stable["baskets_sha256"]
            with ledger.transaction():
                db.execute("UPDATE requests SET request_hash=? WHERE account_id=? AND request_id=?",
                           (pin["version"], aid, key))
            assert file_progress("restore-basket")["changed_sections"] == "baskets"
            assert "basket_version_gap" not in paper()
            assert paper()["paper_return"] == stable["paper_return"]
            for change in ("UPDATE requests SET result_ref='2026-12-08T15:30:00.000000+00:00'", "DELETE FROM requests"):
                original = tuple(db.execute(
                    "SELECT * FROM requests WHERE account_id=? AND kind='basket' AND request_id=?", (aid, key)
                ).fetchone())
                with ledger.transaction():
                    db.execute(change + " WHERE account_id=? AND kind='basket' AND request_id=?", (aid, key))
                assert current_checks()[simulation.edge_id] == {
                    "status": "changed", "changed_sections": ["baskets"],
                    "performance_gap": "invalid", "performance_gap_date": "2026-12-08",
                }
                assert "paper_return" not in paper()
                with ledger.transaction():
                    db.execute("INSERT OR REPLACE INTO requests VALUES(?,?,?,?,?)", original)
                assert current_checks()[simulation.edge_id] == {"status": "matches"}
            # A second receipt cannot assign a single account close to two bindings.
            with ledger.transaction():
                db.execute("INSERT INTO requests VALUES(?,?,?,?,?)",
                           (aid, "basket", "other:2026-12-08", pin["version"], "2026-12-08T14:30:00+00:00"))
            assert paper()["confirmed_sessions"] == 1 and "paper_return" not in paper()
            assert current_checks()[simulation.edge_id] == {
                "status": "changed", "changed_sections": ["sessions"],
                "performance_gap": "excluded", "performance_gap_date": "2026-12-08",
            }
            with ledger.transaction():
                db.execute("DELETE FROM requests WHERE account_id=? AND request_id='other:2026-12-08'", (aid,))
            assert current_checks()[simulation.edge_id] == {"status": "matches"}
            # Flow changes alone affect performance even if the closes stay identical.
            with ledger.transaction():
                db.execute("INSERT INTO shadow_flows VALUES(?,'2026-12-08','100',1)", (aid,))
            expected = float(last_close / (first_close + 100) - 1)
            assert float(paper()["paper_return"]) == pytest.approx(expected)
            assert float(paper()["paper_drawdown"]) == pytest.approx(min(0, expected))
            assert current_checks()[simulation.edge_id] == {"status": "changed", "changed_sections": ["transfers"]}
            transferred = file_progress("transfer")
            assert transferred["changed_sections"] == "transfers"
            assert transferred["confirmed_sha256"] == stable["confirmed_sha256"]
            assert transferred["transfers_sha256"] != stable["transfers_sha256"]
            assert float(transferred["paper_return"]) == pytest.approx(expected)
            # The same total can represent cash, securities, or both.
            transfer_time = datetime(2026, 12, 8, 14, 30, tzinfo=UTC)
            moves = {"AAPL.US": {"qty": 1, "mark": "60"}}
            with ledger.transaction():
                db.execute("INSERT INTO shadow_assets VALUES(?,?,?,?)",
                           (aid, "2026-12-08", "40", json.dumps(moves)))
                ledger.event(aid, transfer_time, "shadow", "asset_transfer", moves)
                ledger.event(aid, transfer_time, "shadow", "external_flow", {"amount": "100"})
            changed_transfer = {"status": "changed", "changed_sections": ["transfers"]}
            assert current_checks()[simulation.edge_id] == changed_transfer
            bundled = file_progress("bundled")
            assert bundled["transfers_sha256"] == transferred["transfers_sha256"]
            assert bundled["transfer_details_sha256"] != transferred["transfer_details_sha256"]
            assert "AAPL.US" not in json.dumps(bundled)
            assert current_checks()[simulation.edge_id] == {"status": "matches"}
            with ledger.transaction():
                db.execute("UPDATE shadow_assets SET cash='39' WHERE account_id=?", (aid,))
            assert current_checks()[simulation.edge_id] == {
                **changed_transfer, "performance_gap": "invalid", "performance_gap_date": "2026-12-08",
            }
            with ledger.transaction():
                db.execute("UPDATE shadow_assets SET cash='40' WHERE account_id=?", (aid,))
            assert current_checks()[simulation.edge_id] == {"status": "matches"}
            with ledger.transaction():
                db.execute("DELETE FROM events WHERE account_id=? AND code='asset_transfer'", (aid,))
            assert current_checks()[simulation.edge_id] == changed_transfer
            with ledger.transaction():
                db.execute("DELETE FROM events WHERE account_id=? AND code='external_flow'", (aid,))
                db.execute("DELETE FROM shadow_assets WHERE account_id=?", (aid,))
                db.execute("DELETE FROM shadow_flows WHERE account_id=?", (aid,))
            assert file_progress("undo-transfer")["changed_sections"] == "transfers"
            # Posted credits can change while NAV, orders and fills remain identical.
            with ledger.transaction():
                ledger.event(aid, datetime(2026, 12, 7, 14, 30, tzinfo=UTC), "corporate", "ex_date",
                             {"symbol": "AAPL.US", "ratio": "1", "dividend": "123456.75"})
            assert current_checks()[simulation.edge_id] == {"status": "changed", "changed_sections": ["corporate"]}
            changed = file_progress("posted-dividend")
            assert changed["confirmed_history_changed"] and changed["recorded_corporate_events"] == 1
            assert "123456.75" not in json.dumps(changed) and "AAPL" not in json.dumps(changed)
            with ledger.transaction():
                db.execute("DELETE FROM events WHERE account_id=? AND kind='corporate'", (aid,))
            assert file_progress("undo-dividend")["confirmed_history_changed"]
            # A report must not verify after a linked order changes even if its
            # fill, targets, holdings and NAV are byte-for-byte unchanged.
            for field, replacement_value in (("qty", 9001), ("status", "cancelled"),
                                              ("type", "limit"), ("commitment_utc", "changed")):
                order, old = db.execute(
                    f"SELECT id,{field} FROM orders WHERE account_id=? ORDER BY session_date LIMIT 1", (aid,)
                ).fetchone()
                assert old != replacement_value
                db.execute(f"UPDATE orders SET {field}=? WHERE id=?", (replacement_value, order))
                db.commit()
                assert current_checks()[simulation.edge_id] == {"status": "changed", "changed_sections": ["orders"]}, field
                db.execute(f"UPDATE orders SET {field}=? WHERE id=?", (old, order))
                db.commit()
                assert current_checks()[simulation.edge_id] == {"status": "matches"}
            # Neither a pre-attachment close nor a weekend belongs to this binding.
            for day in ("2026-12-04", "2026-12-05"):
                with ledger.transaction():
                    db.execute("""INSERT INTO strategy_targets
                        SELECT account_id,binding_id,version_sha256,?,targets,computed_at_utc,fee_params
                        FROM strategy_targets WHERE account_id=? AND session_date='2026-12-07'""", (day, aid))
                    db.execute("""INSERT INTO nav
                        SELECT account_id,?,nav_base,cash_base,market_value_base,fx,benchmark_close,
                               hindsight,provisional,isolation_level
                        FROM nav WHERE account_id=? AND date='2026-12-07'""", (day, aid))
                current = paper()
                assert current["confirmed_sessions"] == 2
                assert current["performance_gap"] == "excluded" and "paper_return" not in current
                assert current_checks()[simulation.edge_id] == {
                    "status": "matches", "performance_gap": "excluded", "performance_gap_date": day,
                }
                with ledger.transaction():
                    db.execute("DELETE FROM strategy_targets WHERE account_id=? AND session_date=?", (aid, day))
                    db.execute("DELETE FROM nav WHERE account_id=? AND date=?", (aid, day))
            # A prepared decision and a balanced NAV do not prove the session closed.
            cursor = ledger.account(aid)["cursor_utc"]
            for instant in ("2026-12-08T20:59:59+00:00", "2026-12-08T16:00:00-05:00"):
                with ledger.transaction():
                    db.execute("UPDATE accounts SET cursor_utc=? WHERE id=?", (instant, aid))
                current = paper()
                if instant.endswith("-05:00"):
                    assert current["confirmed_sessions"] == 2 and "paper_return" in current
                    assert current_checks()[simulation.edge_id] == {"status": "matches"}
                else:
                    assert current["confirmed_sessions"] == 1 and current["confirmed_through"] == "2026-12-07"
                    assert "paper_return" not in current
                    assert current_checks()[simulation.edge_id] == {
                        "status": "changed", "changed_sections": ["sessions"],
                        "performance_gap": "invalid", "performance_gap_date": "2026-12-08",
                    }
            with ledger.transaction():
                db.execute("UPDATE accounts SET cursor_utc=? WHERE id=?", (cursor, aid))
            db.execute("INSERT INTO nav_pending VALUES(?,'2026-12-08','2026-12-09','100','[]')", (aid,))
            db.commit()
            assert paper()["confirmed_sessions"] == 1 and paper()["confirmed_through"] == "2026-12-07"
            assert current_checks()[simulation.edge_id] == {
                "status": "changed", "changed_sections": ["sessions"],
                "performance_gap": "pending", "performance_gap_date": "2026-12-08",
            }
            assert paper()["performance_gap"] == "pending"
            assert "paper_return" not in paper()
            db.execute("DELETE FROM nav_pending WHERE account_id=? AND date='2026-12-08'", (aid,))
            db.commit()
            assert current_checks()[simulation.edge_id] == {"status": "matches"}
            for column in ("provisional", "hindsight"):
                db.execute(f"UPDATE nav SET {column}=1 WHERE account_id=? AND date='2026-12-08'", (aid,))
                db.commit()
                assert paper()["confirmed_sessions"] == 1 and paper()["confirmed_through"] == "2026-12-07"
                assert current_checks()[simulation.edge_id] == {
                    "status": "changed", "changed_sections": ["sessions"],
                    "performance_gap": "excluded" if column == "hindsight" else "pending",
                    "performance_gap_date": "2026-12-08",
                }
                assert save_briefing(job, "partial-" + column, "Review", 1_765_000_020_000) == note
                revision = shared.get_store().latest_revision(note)
                current = next(link for link in revision.review_links if link["kind"] == "paper")
                assert current["recorded_fills"] == current["holding_sessions"] == 1
                assert current["performance_gap"] == ("excluded" if column == "hindsight" else "pending")
                assert current["performance_gap_date"] == "2026-12-08"
                assert "paper_return" not in current and "paper_drawdown" not in current
                assert current["confirmed_sessions"] == 1 and current["confirmed_through"] == "2026-12-07"
                assert shared.get_store().verify_revision(revision)
                assert current["confirmed_history_changed"] and "new_confirmed_sessions" not in current
                db.execute(f"UPDATE nav SET {column}=0 WHERE account_id=?", (aid,))
                db.commit()
                assert current_checks()[simulation.edge_id] == {"status": "extended", "new_confirmed_sessions": 1}
                extended = file_progress("extended-" + column)
                assert extended["new_confirmed_sessions"] == 1 and "confirmed_history_changed" not in extended
                assert extended["confirmed_sha256"] == pin["confirmed_sha256"]
                endpoint = f"/api/projects/notes/{note}/compare"
                comparison = client.get(endpoint).json()["comparison"]
                row, = comparison["paper_comparison"]
                assert row["status"] == "extended" and row["new_confirmed_sessions"] == 1
                assert row["from"]["confirmed_sessions"] == 1 and row["to"]["confirmed_sessions"] == 2
                assert row["from"]["version"] == row["to"]["version"] == pin["version"]
                assert aid not in json.dumps(row)
                from src.tools.project_tool import ProjectTool

                assert json.loads(ProjectTool().execute(action="compare", id=note))["comparison"] == comparison
                before = revision.revision_number
                for start, stop in ((before+1, before), (before-1, before+1)):
                    pair = client.get(endpoint, params={"from_revision": start, "to_revision": stop}).json()
                    unmatched, = pair["comparison"]["paper_comparison"]
                    assert unmatched["status"] == "no_baseline" and "new_confirmed_sessions" not in unmatched
                changed = client.get(endpoint, params={"from_revision": before-1, "to_revision": before}).json()
                altered_row, = changed["comparison"]["paper_comparison"]
                assert altered_row["status"] == "changed" and altered_row["changed_sections"] == ["sessions"]
                md = client.get(endpoint, params={"format": "markdown"}).json()["export"]["content"]
                assert "New confirmed closes · 1" in md and pin["version"] in md

            for table, field, day in (
                ("nav", "nav_base", "date"), ("strategy_targets", "targets", "session_date"),
                ("nav_holdings", "marks", "date"), ("fills", "fee", "session_date"),
                ("orders", "side", "session_date"),
            ):
                where = f"WHERE account_id=? AND {day}='2026-12-07'"
                saved = db.execute(f"SELECT {field} FROM {table} {where}", (aid,)).fetchone()[0]
                db.execute(f"UPDATE {table} SET {field}=? {where}", ({"orders": "sell", "fills": "123456.75", "nav": "123456.75"}.get(table, '{"X":0}'), aid))
                db.commit()
                sections = {"nav": ["nav"], "strategy_targets": ["targets"], "nav_holdings": ["holdings"],
                            "fills": ["fills"], "orders": ["orders", "fills"]}[table]
                assert current_checks()[simulation.edge_id] == {
                    "status": "changed", "changed_sections": sections,
                    **({"performance_gap": "invalid", "performance_gap_date": "2026-12-07"} if table in ("nav", "nav_holdings", "strategy_targets") else {}),
                }
                changed = file_progress("correction-" + field)
                if table in ("nav", "nav_holdings"):
                    detail = client.get(f"/api/paper-accounts/{aid}").json()
                    assert detail["nav"][0]["gap"] == "invalid" and detail["nav"][0]["nav_base"] is None
                    assert "closing_marks" not in detail["nav"][0]
                    from src.portfolio.accounts import _simulations

                    account = next(a for a in _simulations(10) if a["paper_id"] == aid)
                    assert account["history"][0] == {"at": "2026-12-07", "nav": None, "invalid": True}
                if table == "strategy_targets":
                    detail = client.get(f"/api/paper-accounts/{aid}").json()
                    assert detail["nav"][0]["nav_base"] is not None
                if table in ("nav", "nav_holdings", "strategy_targets"):
                    assert changed["performance_gap"] == "invalid"
                    assert changed["performance_gap_date"] == "2026-12-07"
                    assert "paper_return" not in changed and "paper_drawdown" not in changed
                    assert current_checks()[simulation.edge_id]["performance_gap"] == "invalid"
                assert changed["changed_sections"] == ",".join(sections)
                assert changed["confirmed_sessions"] == 2 and changed["confirmed_through"] == "2026-12-08"
                assert changed["confirmed_history_changed"] and "new_confirmed_sessions" not in changed
                assert changed["confirmed_sha256"] != pin["confirmed_sha256"]
                assert "123456.75" not in json.dumps(changed) and aid not in json.dumps(changed)
                db.execute(f"UPDATE {table} SET {field}=? {where}", (saved, aid))
                db.commit()
                assert file_progress("undo-" + field)["confirmed_history_changed"]
            db.execute("UPDATE fills SET hindsight=1 WHERE account_id=?", (aid,))
            db.commit()
            excluded = file_progress("exclude-hindsight")
            assert excluded["recorded_fills"] == 0 and excluded["confirmed_history_changed"]
            db.execute("UPDATE fills SET hindsight=0 WHERE account_id=?", (aid,))
            db.commit()
            assert file_progress("restore-fills")["confirmed_sha256"] == pin["confirmed_sha256"]
            assert client.get(f"/api/projects/notes/{note}").json()["note"]["review_links"] == (
                shared.get_store().latest_revision(note).review_links
            )
            attachment = db.execute(
                "SELECT id,instant,detail FROM events WHERE account_id=? AND kind='strategy' AND code='attach'", (aid,)
            ).fetchone()
            receipt = json.loads(attachment["detail"])
            for change in (
                {**receipt, "version": "0" * 64},
                {k: v for k, v in receipt.items() if k != "binding_id"},
                {**receipt, "differences": ["changed after filing"]},
                {k: v for k, v in receipt.items() if k != "report_sha256"},
            ):
                db.execute("UPDATE events SET detail=? WHERE id=?", (json.dumps(change), attachment["id"]))
                db.commit()
                assert not paper()["available"]
                assert current_checks()[simulation.edge_id] == {"status": "unavailable"}
                assert link(paper_account_id=aid).is_error
            db.execute("UPDATE events SET detail=? WHERE id=?", (json.dumps(receipt, indent=2), attachment["id"]))
            db.commit()
            assert paper()["available"]
            assert link(paper_account_id=aid).is_success
            db.execute("UPDATE events SET instant='changed' WHERE id=?", (attachment["id"],))
            db.commit()
            assert not paper()["available"]
            db.execute("UPDATE events SET instant=? WHERE id=?", (attachment["instant"], attachment["id"]))
            db.commit()
            assert paper()["available"]
            for table, field, key in (("accounts", "strategy_config", "id"),
                                      ("strategy_versions", "source", "account_id"),
                                      ("strategy_targets", "version_sha256", "account_id")):
                value = db.execute(f"SELECT {field} FROM {table} WHERE {key}=?", (aid,)).fetchone()[0]
                db.execute(f"UPDATE {table} SET {field}='changed' WHERE {key}=?", (aid,))
                db.commit()
                broken = paper()
                assert not broken["available"] and "account_id" not in broken and "confirmed_through" not in broken
                assert link(paper_account_id=aid).is_error
                db.execute(f"UPDATE {table} SET {field}=? WHERE {key}=?", (value, aid))
                db.commit()
                assert paper()["available"]
            # A confirmed empty session precedes new funding.
            with ledger.transaction():
                db.execute("INSERT INTO shadow_flows VALUES(?,'2026-12-08',?,1)", (aid, str(-first_close)))
                db.execute("UPDATE nav SET nav_base='0',cash_base='0',market_value_base='0',fx='{}' "
                           "WHERE account_id=? AND date='2026-12-08'", (aid,))
                db.execute("UPDATE nav_holdings SET marks='[]' WHERE account_id=? AND date='2026-12-08'", (aid,))
                db.execute("INSERT INTO shadow_flows VALUES(?,'2026-12-09','100',1)", (aid,))
                db.execute("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,
                              hindsight,provisional,isolation_level)
                              SELECT account_id,'2026-12-09','102','102','0','{}',0,0,isolation_level FROM nav
                              WHERE account_id=? AND date='2026-12-08'""", (aid,))
                db.execute("UPDATE accounts SET cursor_utc='2026-12-09T22:00:00+00:00' WHERE id=?", (aid,))
            periods = [
                dict(start="2026-12-08", end="2026-12-08", funded=False, sessions=1),
                dict(start="2026-12-09", end="2026-12-09", funded=True, sessions=1, twr=0.02, max_drawdown=0),
            ]
            current = paper()
            assert current.get("paper_periods") == periods, current.get("performance_gap")
            assert not {"performance_gap", "paper_return", "paper_drawdown"}.intersection(current)
            frozen = file_progress("refunded")
            assert frozen["paper_periods"] == periods
            snapshot = shared.get_store().latest_revision(note)
            amended = json.loads(json.dumps(snapshot.review_links))
            next(item for item in amended if item["kind"] == "paper")["paper_periods"][-1]["twr"] = 50
            assert not shared.get_store().verify_revision(replace(snapshot, review_links=amended))
            assert current_checks()[simulation.edge_id]["status"] == "matches"
            with ledger.transaction():
                db.execute("UPDATE shadow_flows SET amount='99' WHERE account_id=? AND day='2026-12-09'", (aid,))
            assert current_checks()[simulation.edge_id]["status"] == "changed"
            assert paper()["paper_periods"] != periods
            links = client.get(f"/api/projects/notes/{note}").json()["note"]["review_links"]
            assert next(link for link in links if link["kind"] == "paper")["paper_periods"] == periods
            from cli.commands import common
            from src.tools.project_tool import ProjectTool

            selected = snapshot.filed_reference
            assert selected
            response = json.loads(ProjectTool().execute(action="get", id=selected))
            assert response["note"]["review_links"] == links
            with common.console.capture() as output:
                assert dispatch(parser.parse_args(["project", "show", selected])) == 0
            assert json.loads(output.get())["note"]["review_links"] == links
            ledger.connection.execute("UPDATE accounts SET hidden=1 WHERE id=?", (aid,))
            ledger.connection.commit()
            assert not paper()["available"] and "account_id" not in paper() and "binding_id" not in paper()
            ledger.connection.execute("UPDATE accounts SET hidden=0 WHERE id=?", (aid,))
            ledger.connection.commit()
        assert paper()["available"]
        (run / "code/signal_engine.py").write_text(SOURCE + "\n# edited")
        assert not paper()["available"] and "account_id" not in paper() and "binding_id" not in paper()
        (run / "code/signal_engine.py").write_text(SOURCE)
        assert paper()["available"]
        # A second attachment of identical code must invalidate an open project picker.
        with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
            with ledger.transaction():
                opening.apply(ledger, aid, END)
        refreshed = client.get(f"/api/paper-accounts/{aid}").json()
        assert refreshed["binding_id"] != observed["binding_id"]
        assert paper_evidence(aid)["version"] == pin["version"]
        rejected = link(paper_account_id=aid, binding_id=observed["binding_id"], version=pin["version"])
        assert rejected.status_code == 422 and "Reopen" in rejected.text
        assert [e.dst for e in shared.get_store().edges(pid, kind="paper", include_stale=False)] == [simulation.dst]
        assert not paper()["available"]
        assert current_checks()[simulation.edge_id]["status"] == "unavailable"
        assert shared.get_store().revisions(note)[0].review_links == filed["review_links"]
    finally:
        shared.reset()


def test_confirmed_exposure_keeps_its_own_close(run, tmp_path):
    from src.portfolio.accounts import account_overview

    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir()
    with Ledger.open(path) as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Risk", "USD", 1000, START, request_id="risk", opening=opening, automatic=False)
        settle(ledger, prices, aid, datetime(2026, 12, 7, 22, tzinfo=UTC))
        row = account_overview(None)["accounts"][0]
        assert row["as_of"] == "2026-12-07"
        assert row["risk"]["largest"] == "AAPL.US"
        assert row["risk"]["currency_net"] == {"USD": pytest.approx(400 / 900)}
        settle(ledger, prices, aid, END)
        row = account_overview(None)["accounts"][0]
        assert row["risk"]["gross"] == 0 and row["risk"]["hhi"] is None
        assert ledger.connection.execute("SELECT COUNT(*) FROM nav_holdings").fetchone()[0] == 2
        with ledger.transaction() as db:
            db.execute("DROP TABLE nav_holdings")
            db.execute("UPDATE meta SET value='prior-schema' WHERE key='ddl_digest'")
    legacy = account_overview(None)["accounts"][0]
    assert legacy["nav"] == 950 and legacy["risk"] is None
    with Ledger.open(path) as ledger:
        assert ledger.connection.execute("SELECT COUNT(*) FROM nav_holdings").fetchone()[0] == 0

def test_review_hash_scopes_multiple_fills_and_legacy_closes(run, tmp_path):
    from src.projects.lifecycle import _close_fingerprint

    with Ledger.open(tmp_path / "checks.db") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Review", "USD", 1000, START, request_id="review", opening=opening)
        settle(ledger, prices, aid, END)
        db = ledger.connection
        binding = ledger.account(aid)["binding_id"]

        def evidence():
            return _close_fingerprint(db, aid, binding, "USD", {})

        initial = evidence()
        assert initial["recorded_orders"] == 2
        prior = dict(initial, confirmed_sessions=2, compared_revision=1)
        db.execute("SAVEPOINT transfer_receipts")
        # UTC December 9 still belongs to the December 8 US session date.
        ledger.event(aid, datetime(2026, 12, 9, 0, 30, tzinfo=UTC), "shadow", "external_flow", {"amount": "50"})
        details = _close_fingerprint(db, aid, binding, "USD", prior)
        assert details["changed_sections"] == "transfers"
        legacy = {k: v for k, v in prior.items() if k != "transfer_details_sha256"}
        legacy["verify_schema"] = initial["history_schema"]
        checked = _close_fingerprint(db, aid, binding, "USD", legacy)
        assert checked["new_confirmed_sessions"] == 0 and "transfer_details_sha256" not in checked
        db.execute("INSERT INTO shadow_flows VALUES(?,'2026-12-08','50',1)", (aid,))
        assert _close_fingerprint(db, aid, binding, "USD", legacy)["changed_sections"] == "transfers"
        assert _close_fingerprint(db, aid, binding, "USD", prior)["changed_sections"] == "transfers"
        db.execute("ROLLBACK TO transfer_receipts")
        db.execute("RELEASE transfer_receipts")
        db.execute("SAVEPOINT receipts")
        db.execute("DELETE FROM requests WHERE account_id=? AND kind='basket'", (aid,))
        missing = _close_fingerprint(db, aid, binding, "USD", prior)
        assert missing["recorded_baskets"] == 0 and missing["changed_sections"] == "baskets"
        assert "basket_version_gap" not in missing
        prior.pop("baskets_sha256")
        assert _close_fingerprint(db, aid, binding, "USD", prior)["new_confirmed_sessions"] == 0
        db.execute("ROLLBACK TO receipts")
        db.execute("RELEASE receipts")
        archived = _close_fingerprint(db, aid, binding, "USD", {"verify_schema": "paper-closes-v2"})
        assert "recorded_orders" not in archived
        baseline = {**archived, "confirmed_sessions": 2, "compared_revision": 1}
        assert _close_fingerprint(db, aid, binding, "USD", baseline) == initial
        db.execute(
            """INSERT INTO orders SELECT fee_params,'rejected',account_id,'rejected-client',request_hash,
               symbol,side,qty,type,limit_price,submitted_at,next_fill_instant,session_date,phase,commitment_utc,
               cancel_requested_at,'rejected','unfilled',note,source FROM orders WHERE account_id=? LIMIT 1""",
            (aid,),
        )
        amended = evidence()
        assert amended["recorded_orders"] == 3 and amended["recorded_fills"] == 2
        assert amended["confirmed_sha256"] != initial["confirmed_sha256"]
        previous = _close_fingerprint(db, aid, binding, "USD", {**baseline, "verify_schema": "paper-closes-v2"})
        assert previous["new_confirmed_sessions"] == 0
        db.execute("DELETE FROM orders WHERE id='rejected'")
        db.commit()
        other = ledger.create("Other", "USD", 1000, START, request_id="other", opening=opening)
        settle(ledger, prices, other, END)
        assert evidence() == initial
        old = {"verify_schema": "paper-closes-v3"}
        v3 = _close_fingerprint(db, aid, binding, "USD", old)
        assert v3["recorded_orders"] == 2 and "recorded_corporate_events" not in v3
        prior_v3 = {**v3, "confirmed_sessions": 2, "compared_revision": 1}
        assert _close_fingerprint(db, aid, binding, "USD", prior_v3) == initial
        instant = datetime(2026, 12, 7, 14, 30, tzinfo=UTC)
        terms = {"symbol": "AAPL.US", "amount": "2"}
        ledger.event(other, instant, "corporate", "delist", terms)
        ledger.event(aid, datetime(2026, 12, 9, 14, 30, tzinfo=UTC), "corporate", "delist", terms)
        assert evidence() == initial
        for code in ("fractional_cash", "ex_date", "delist"):
            ledger.event(aid, instant, "corporate", code, terms)
        updated = evidence()
        assert updated["confirmed_sha256"] != initial["confirmed_sha256"]
        assert updated["recorded_corporate_events"] == 3
        assert _close_fingerprint(db, aid, binding, "USD", old) == v3
        verified_v3 = _close_fingerprint(db, aid, binding, "USD", {**old, **prior_v3})
        assert verified_v3["new_confirmed_sessions"] == 0
        db.execute("UPDATE events SET detail=? WHERE account_id=? AND code='fractional_cash'",
                   (json.dumps({**terms, "amount": "1"}), aid))
        assert evidence()["confirmed_sha256"] != updated["confirmed_sha256"]
        db.execute("DELETE FROM events WHERE account_id=? AND kind='corporate'", (aid,))
        assert evidence() == initial
        db.execute(
            """INSERT INTO fills SELECT 'split-fill',order_id,account_id,session_date,fill_instant,
               price,1,fee,fee_breakdown,data_source,rules_version,hindsight
               FROM fills WHERE account_id=? AND session_date='2026-12-07'""", (aid,)
        )
        assert evidence()["recorded_fills"] == 3 and evidence()["recorded_orders"] == 2
        db.execute("UPDATE fills SET session_date='2026-12-09' WHERE id='split-fill'")
        assert evidence() == initial
        db.execute("DELETE FROM nav_holdings WHERE account_id=? AND date='2026-12-07'", (aid,))
        partial = evidence()
        assert partial["holding_sessions"] == 1 and partial["confirmed_sha256"] != initial["confirmed_sha256"]
        db.execute("DROP TABLE nav_holdings")
        legacy = evidence()
        assert legacy["holding_sessions"] == 0 and legacy["recorded_fills"] == 2
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='nav_holdings'").fetchone()


@pytest.mark.parametrize("corruption", ["interface", "duplicate", "missing", "target", "receipt", "time"])
def test_inconsistent_strategy_binding_cannot_advance(run, tmp_path, corruption, monkeypatch):
    with Ledger.open(tmp_path / "inconsistent.db") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Check", "USD", 1000, START, request_id="check", opening=opening, automatic=False)
        cursor = ledger.account(aid)["cursor_utc"]
        monkeypatch.setattr(Prices, "refresh_fx", lambda *args: pytest.fail("unexpected FX refresh"))
        with ledger.transaction() as db:
            if corruption == "interface":
                db.execute("UPDATE accounts SET strategy_interface='orders' WHERE id=?", (aid,))
            elif corruption == "receipt":
                db.execute("UPDATE events SET detail='{}' WHERE code='attach'")
            elif corruption == "time":
                db.execute("UPDATE strategy_versions SET stored_at_utc='2026-12-01T00:00:00+00:00'")
            elif corruption == "target":
                assert db.execute("UPDATE strategy_targets SET version_sha256='changed'").rowcount
            elif corruption == "duplicate":
                db.execute("""INSERT INTO strategy_versions SELECT account_id,binding_id,sha256,source,
                              '2026-12-05T00:00:00+00:00',stored_at_utc FROM strategy_versions""")
            else:
                db.execute("DELETE FROM strategy_versions")
        with pytest.raises(ValueError, match="strategy_digest_mismatch"):
            settle(ledger, prices, aid, END)
        assert ledger.account(aid)["cursor_utc"] == cursor
        assert not db.execute("SELECT 1 FROM orders UNION ALL SELECT 1 FROM fills").fetchone()


@pytest.mark.parametrize("leverage,quantity", [(1, 50), (0.5, 25)])
def test_paper_respects_backtest_exposure(run, leverage, quantity):
    path = run / "config.json"
    cfg = json.loads(path.read_text())
    path.write_text(json.dumps({**cfg, "leverage": leverage, "slippage_us": 0}))
    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Allocation", "USD", 1000, START, request_id="create", opening=opening)
        settle(ledger, prices, aid, datetime(2026, 12, 7, 22, tzinfo=UTC))
        assert ledger.connection.execute("SELECT qty FROM fills").fetchone()[0] == quantity


def test_review_uses_posted_actions_not_revised_feed(run, tmp_path):
    from src.projects.lifecycle import _close_fingerprint

    with Ledger.open(tmp_path / "actions.db") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Review", "USD", 1000, START, request_id="actions", opening=opening)
        binding = ledger.account(aid)["binding_id"]
        with ledger.transaction() as db:
            db.execute("INSERT INTO corporate_events VALUES('AAPL.US','2026-12-08','0.25','1','fixture','')")
        assert settle(ledger, prices, aid, END).status == "settled"
        actions = db.execute(
            "SELECT code,detail FROM events WHERE account_id=? AND kind='corporate' ORDER BY instant", (aid,)
        ).fetchall()
        assert [row[0] for row in actions] == ["ex_date", "fractional_cash"]
        assert Decimal(json.loads(actions[0][1])["dividend"]) == 50
        assert Decimal(json.loads(actions[1][1])["amount"]) == 6
        pin = _close_fingerprint(db, aid, binding, "USD", {})
        assert pin["recorded_corporate_events"] == 2
        db.execute("UPDATE nav SET provisional=1 WHERE date='2026-12-08'")
        previous = _close_fingerprint(db, aid, binding, "USD", {})
        assert previous["recorded_corporate_events"] == 0
        db.execute("UPDATE nav SET provisional=0 WHERE date='2026-12-08'")
        more = _close_fingerprint(db, aid, binding, "USD", {**previous, "confirmed_sessions": 1, "compared_revision": 1})
        assert more["new_confirmed_sessions"] == 1 and "changed_sections" not in more
        db.execute("UPDATE corporate_events SET cash_per_share='5'")
        assert _close_fingerprint(db, aid, binding, "USD", {}) == pin
        db.execute("DELETE FROM events WHERE account_id=? AND code='fractional_cash'", (aid,))
        update = _close_fingerprint(db, aid, binding, "USD", {**pin, "confirmed_sessions": 2, "compared_revision": 1})
        assert update["confirmed_history_changed"] and update["recorded_corporate_events"] == 1
        assert update["changed_sections"] == "corporate"


def test_historical_weights_are_exclusive_to_backtest_replay():
    from src.paper.ledger import checked_decision

    weights = {"A": 0.4, "B": 0.6}
    raw = json.dumps({"isolation": "historical", "weights": weights})
    assert checked_decision(raw, "generate", historical=True)["weights"] == weights
    for level in (None, "historical"):
        with pytest.raises(ValueError, match="invalid_paper_decision"):
            checked_decision(raw, "generate", isolation=level)
    for interface, data in (
        ("orders", {"isolation": "historical", "orders": []}),
        ("generate", {"isolation": "isolated", "weights": weights}),
        ("generate", {"isolation": "historical", "weights": {"A": 1.1}}),
    ):
        with pytest.raises(ValueError, match="invalid_(paper_decision|strategy_weights)"):
            checked_decision(json.dumps(data), interface, historical=True)


def test_saved_decisions_obey_strategy_contract():
    from src.paper.ledger import checked_decision

    symbols = {"A", "B"}
    order = dict(symbol="A", side="buy", qty=1, limit=None, reason=None)
    observation = dict(pool=["A", "B"], ranked=["A"], marks={"A": 10})
    for interface, field, valid, damaged in (
        ("generate", "weights", {"A": 0.1, "B": 0.9}, [
            {"A": True, "B": 0}, {"A": -0.1, "B": 1}, {"A": 0.6, "B": 0.5}, {"C": 0.3, "B": 0},
        ]),
        ("orders", "orders", [order], [
            [{k: v for k, v in order.items() if k != "reason"}],
            [dict(order, qty=0)], [dict(order, qty=1.5)], [dict(order, symbol="C")], [dict(order, limit=-1)],
        ]),
        ("personal", "observation", observation, [
            dict(observation, ranked=["A", "A"]), dict(observation, ranked=["B"]),
            dict(observation, marks={"A": 0}), dict(observation, pool=["B"]),
        ]),
    ):
        raw = json.dumps({"isolation": "builtin", field: valid})
        assert checked_decision(raw, interface, symbols=symbols)[field] == valid
        for payload in damaged:
            with pytest.raises(ValueError):
                checked_decision(json.dumps({"isolation": "builtin", field: payload}), interface, symbols=symbols)


def test_duplicate_decision_stops_paper_before_booking(run, monkeypatch):
    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Decision", "USD", 1000, START, request_id="duplicate", opening=opening)
        cursor = ledger.account(aid)["cursor_utc"]
        with ledger.transaction() as db:
            original = db.execute("SELECT targets FROM strategy_targets").fetchone()[0]
            db.execute("UPDATE strategy_targets SET targets=?", (
                '{"weights":{"AAPL.US":0,"AAPL.US":0.5},"isolation":"isolated"}',
            ))
        with pytest.raises(ValueError, match="Duplicate JSON field"):
            settle(ledger, prices, aid, END)
        assert ledger.account(aid)["cursor_utc"] == cursor
        assert not db.execute("SELECT 1 FROM orders UNION ALL SELECT 1 FROM fills").fetchone()
        with ledger.transaction():
            db.execute("UPDATE strategy_targets SET targets=? WHERE session_date='2026-12-07'", (original,))
        from src.paper.binding import decisions

        def corrected(*args, **kwargs):
            prepared = decisions(*args, **kwargs)
            with ledger.transaction():
                db.execute("""UPDATE strategy_targets SET targets=json_set(targets,'$.weights',json('{}'))
                              WHERE session_date='2026-12-07'""")
            return prepared

        with monkeypatch.context() as patch:
            patch.setattr("src.paper.settle.decisions", corrected)
            with pytest.raises(ValueError, match="paper_decision_changed"):
                settle(ledger, prices, aid, END)
        assert ledger.account(aid)["cursor_utc"] == cursor
        assert not db.execute("SELECT 1 FROM orders UNION ALL SELECT 1 FROM fills").fetchone()
        with ledger.transaction():
            db.execute("UPDATE strategy_targets SET targets=? WHERE session_date='2026-12-07'", (original,))
        settle(ledger, prices, aid, END)
        assert db.execute("SELECT 1 FROM fills").fetchone()


def test_binding_returns_ignore_other_dates_and_require_consecutive_closes(run, tmp_path):
    from src.paper.service import binding_performance

    with Ledger.open(tmp_path / "performance.db") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Scope", "USD", 1000, START, request_id="scope", opening=opening)
        settle(ledger, prices, aid, END)
        db = ledger.connection
        account = ledger.account(aid)
        binding = read_binding(db, account)

        def result():
            return binding_performance(db, account, binding)

        baseline = result()
        assert baseline["performance_start"] == "2026-12-07"
        with ledger.transaction():
            db.execute("""INSERT INTO nav(account_id,date,nav_base,cash_base,market_value_base,fx,hindsight,provisional)
                          VALUES(?,'2026-12-04','1','1','0','{}',0,0)""", (aid,))
            # Settlement has already prepared tomorrow's decision.
            assert db.execute(
                "SELECT 1 FROM strategy_targets WHERE account_id=? AND session_date='2026-12-09'", (aid,)
            ).fetchone()
            assert result() == baseline
            for statement in (
                """UPDATE strategy_targets SET targets='{"weights":{},'||substr(targets,2) WHERE session_date='2026-12-07'""",
                """UPDATE nav_holdings SET marks='[{"qty":900,'||substr(marks,3) WHERE date='2026-12-07'""",
                """UPDATE nav SET fx='{"cash":{},'||substr(fx,2) WHERE date='2026-12-07'""",
                """UPDATE nav SET isolation_level='builtin' WHERE date='2026-12-07'""",
            ):
                db.execute("SAVEPOINT ambiguous")
                db.execute(statement)
                assert result() == {"performance_gap": "invalid", "performance_gap_date": "2026-12-07"}, statement
                db.execute("ROLLBACK TO ambiguous")
                db.execute("RELEASE ambiguous")
                assert result() == baseline
            db.execute("SAVEPOINT cash_evidence")
            db.execute("""UPDATE nav SET fx=json_set(fx,'$.cash.USD','0.01') WHERE date='2026-12-07'""")
            assert result() == {"performance_gap": "invalid", "performance_gap_date": "2026-12-07"}
            db.execute("ROLLBACK TO cash_evidence")
            db.execute("RELEASE cash_evidence")
            assert result() == baseline
            db.execute("DELETE FROM nav WHERE date='2026-12-08'")
            assert result() == {"performance_gap": "missing", "performance_gap_date": "2026-12-08"}
            db.execute("DELETE FROM strategy_targets WHERE session_date='2026-12-08'")
            assert result() == {"performance_gap": "missing", "performance_gap_date": "2026-12-08"}
            account = dict(account, cursor_utc="2026-12-09T22:00:00+00:00")
            assert result() == {"performance_gap": "missing", "performance_gap_date": "2026-12-08"}


@pytest.mark.parametrize("attached,first", [
    (START, "2026-12-07"),
    (datetime(2026, 12, 7, 16, tzinfo=UTC), "2026-12-08"),
])
def test_binding_performance_requires_first_eligible_target(run, attached, first):
    from src.paper.service import binding_performance

    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, attached, metadata=_metadata)
        aid = ledger.create("Window", "USD", 1000, attached, request_id="window", opening=opening)
        db = ledger.connection

        def performance():
            account = ledger.account(aid)
            return binding_performance(db, account, read_binding(db, account))

        assert performance() == {}
        settle(ledger, prices, aid, datetime(2026, 12, 9, 22, tzinfo=UTC))
        assert performance()["performance_start"] == first
        db.execute("DELETE FROM strategy_targets WHERE account_id=? AND session_date=?", (aid, first))
        gap = {"performance_gap": "missing", "performance_gap_date": first}
        assert performance() == gap
        db.execute("DELETE FROM strategy_targets WHERE account_id=?", (aid,))
        assert performance() == gap


def test_missing_ordinary_history_is_rejected(run):
    """The same three bars cannot substantiate an earlier start date."""
    path = run / "config.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "start_date": "2026-12-03"}))
    with Ledger.open(":memory:") as ledger, pytest.raises(ValueError, match="Missing market session.*2026-12-03"):
        prepare(Prices(ledger, _fetch), run, START, metadata=_metadata)


def test_close_date_bound_uses_exchange_local_early_close():
    from src.paper.calendar import close_date_bound

    assert close_date_bound("us", datetime.fromisoformat("2025-11-29T01:59:59+08:00")) == date(2025, 11, 27)
    assert close_date_bound("us", datetime.fromisoformat("2025-11-29T02:00:00+08:00")) == date(2025, 11, 28)
    with pytest.raises(ValueError, match="timezone"):
        close_date_bound("us", datetime(2025, 11, 28, 18))


@pytest.mark.parametrize("action", ["attach", "detach"])
def test_account_retains_previous_strategy_gaps(run, tmp_path, monkeypatch, action):
    from src.paper import service
    from src.portfolio.accounts import account_overview

    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir(exist_ok=True)
    with Ledger.open(path) as ledger:
        prices = Prices(ledger, _fetch)
        monkeypatch.setattr(service, "Prices", lambda _: prices)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Switch", "USD", 1000, START, request_id="switch", opening=opening)
        req = service.PaperAction(action=action, account_id=aid, request_id="change",
                                  strategy_ref=str(run) if action == "attach" else None)
        switched = service._apply(ledger, req, END, None)
        assert [p["date"] for p in switched["nav"]] == ["2026-12-07", "2026-12-08"]
        assert switched["report"]["total_return"] is not None
        with ledger.transaction() as db:
            db.execute("DELETE FROM nav WHERE account_id=? AND date='2026-12-07'", (aid,))
            db.execute("DELETE FROM strategy_targets WHERE account_id=? AND session_date='2026-12-07'", (aid,))
        detail = service._detail(ledger, aid)
        assert detail["report"]["gap"] == {"date": "2026-12-07", "reason": "pending"}
        assert detail["report"]["total_return"] is None
        assert service.read("history", aid, offset=1, limit=1) == detail["nav"][:1]
        row, = account_overview(None)["accounts"]
        assert row["history"][0] == {"at": "2026-12-07", "nav": None}
        assert row["history"][1]["nav"] is not None
        if action == "detach":
            # A later manual close has no strategy isolation stamp. It must
            # neither erase the earlier gap nor be flagged as one itself.
            order = service.PaperAction(action="order", account_id=aid, request_id="manual",
                                        symbol="AAPL", side="buy", qty=1)
            service._apply(ledger, order, END, None)
            assert settle(ledger, prices, aid, datetime(2026, 12, 9, 22, tzinfo=UTC)).status == "settled"
            manual = service.read("history", aid)
            assert manual[0]["date"] == "2026-12-09" and manual[0]["nav_base"] is not None
            assert manual[0]["isolation_level"] is None and manual[-1]["gap"] == "pending"
            row, = account_overview(None)["accounts"]
            assert [p["nav"] is None for p in row["history"]] == [True, False, False]


@pytest.mark.parametrize("damage", ["middle", "last", "isolation", "entire_session", "premature"])
def test_portfolio_preserves_missing_strategy_closes(run, tmp_path, damage):
    from src.portfolio.accounts import account_overview
    from src.tools.portfolio_tool import PortfolioSummaryTool

    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir(exist_ok=True)
    with Ledger.open(path) as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Window", "USD", 1000, START, request_id="window", opening=opening)
        assert account_overview(None)["accounts"][0]["history"] == []
        settle(ledger, prices, aid, datetime(2026, 12, 9, 22, tzinfo=UTC))
        initial, = account_overview(None)["accounts"]
        assert [p["at"] for p in initial["history"]] == ["2026-12-07", "2026-12-08", "2026-12-09"]
        assert all(p["nav"] is not None for p in initial["history"])
        day = "2026-12-08" if damage == "middle" else "2026-12-09"
        with ledger.transaction() as db:
            if damage == "premature":
                db.execute("UPDATE accounts SET cursor_utc='2026-12-09T20:59:59Z' WHERE id=?", (aid,))
            elif damage == "isolation":
                db.execute("UPDATE nav SET isolation_level=NULL WHERE account_id=? AND date=?", (aid, day))
            else:
                db.execute("DELETE FROM nav WHERE account_id=? AND date=?", (aid, day))
            if damage == "entire_session":
                db.execute("DELETE FROM strategy_targets WHERE account_id=? AND session_date=?", (aid, day))
        row, = account_overview(None)["accounts"]
        assert row["as_of"] == "2026-12-09"
        assert row["history"] == [
            {"at": day, "nav": None, **({"invalid": True} if damage == "premature" else {})}
            if p["at"] == day else p for p in initial["history"]
        ]
        from src.paper.service import _detail, read
        details = _detail(ledger, aid)
        pages = [read("history", aid, offset=i, limit=1)[0] for i in range(3)]
        assert pages == details["nav"][::-1]
        assert details["report"]["total_return"] is None
        assert [(point["date"], point["nav_base"] is None) for point in reversed(pages)] == [
            (point["at"], point["nav"] is None) for point in row["history"]
        ]
        if damage == "premature":
            assert details["report"]["gap"] == {"date": day, "reason": "invalid"}
            assert details["report"]["total_return"] is None and details["nav"][-1]["nav_base"] is None
            with ledger.transaction() as db:
                db.execute("""INSERT INTO strategy_versions
                              SELECT account_id,binding_id,sha256,source,'2026-12-07T00:00:00Z',stored_at_utc
                              FROM strategy_versions WHERE account_id=?""", (aid,))
            assert read("history", aid, limit=1) == details["nav"][-1:]
            assert account_overview(None)["accounts"][0]["history"] == row["history"]
            with ledger.transaction() as db:
                db.execute("DELETE FROM strategy_versions WHERE account_id=?", (aid,))
            assert account_overview(None)["accounts"][0]["history"] == row["history"]
        if damage == "middle":
            assert row["status"] == "ok" and row["nav"] == initial["nav"]
        else:
            assert row["status"] == ("error" if damage == "premature" else "pending")
            assert row["nav"] is row["cash"] is row["risk"] is row["cash_breakdown"] is None
        tool, = json.loads(PortfolioSummaryTool().execute(account_overview=True))["accounts"]
        assert tool["history"] == row["history"] and "paper_id" not in tool


def test_strategy_launch_follows_only_the_same_idea_into_lab_and_paper(run, tmp_path, monkeypatch):
    from hashlib import sha256
    from fastapi.testclient import TestClient
    import api_server
    from src.projects import shared
    from src.projects.scheduled import save_briefing
    from src.research_lab import service
    from src.scheduled_research.models import ScheduledResearchJob
    from src.tools.backtest_tool import _bench_inputs, _bench_launch, _record_bench_if_declared
    from src.tools.project_tool import ProjectTool

    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(run.parent))
    shared.reset()
    try:
        store = shared.get_store()
        pid = store.create_project("Paper experiment").project_id
        idea, other = [store.create_idea(pid, kind="strategy", title=name, universe="US").idea_id for name in ("First", "Other")]
        config = dict(json.loads((run / "config.json").read_text()), idea_id=idea)
        (run / "config.json").write_text(json.dumps(config))
        launch = _bench_launch(config)
        inputs = _bench_inputs(run)
        (run / "artifacts").mkdir()
        (run / "artifacts/metrics.csv").write_text("sharpe,trade_count\n1.2,2\n")
        card = run / "run_card.json"
        card.write_text(json.dumps({"artifacts": [
            {"path": name, "sha256": sha256((run / name).read_bytes()).hexdigest()}
            for name in ("config.json", "code/signal_engine.py", "artifacts/metrics.csv")
        ]}))
        assert _record_bench_if_declared(config, run, success=True, launch=launch, inputs=inputs)["status"] == "recorded"
        study = service.run("replay", {"run_dir": run.name, "case_ids": ["research.no_trades.v1"]})
        assert study["status"] == "completed"
        (tmp_path / "paper").mkdir(exist_ok=True)
        with Ledger.open(tmp_path / "paper/paper.db") as ledger:
            prices = Prices(ledger, _fetch)
            opening = prepare(prices, run.name, START, metadata=_metadata, report_sha256=sha256(card.read_bytes()).hexdigest())
            aid = ledger.create("Test", "USD", 1000, START, request_id="test", opening=opening)
            settle(ledger, prices, aid, END)
        client = TestClient(api_server.app, client=("127.0.0.1", 50000))
        for entry in (idea, other):
            response = client.post("/api/projects/links", json={"id": entry, "runs": [
                {"paper_account_id": aid}, {"study_id": study["id"]},
            ]})
            assert response.is_success, response.text
        research = client.get(f"/api/projects/{pid}").json()["research"]
        own = [r for r in research if r["entry_id"] == idea]
        assert {r["kind"] for r in own} == {"paper", "study", "run"}
        assert all(r["available"] and r.get("launch_sha256") == launch[2] and r["launch_matches"] for r in own)
        assert all("launch_sha256" not in r for r in research if r["entry_id"] != idea)
        from dataclasses import replace
        from src.projects.lifecycle import research_records

        # Changing edge order must not change the comparison. Duplicate
        # conflicting launches and legacy studies must never acquire a pin.
        edges = [edge for edge in store.edges(pid) if edge.src == idea]
        source = next(e for e in edges if e.attrs.get("launch_sha256"))
        children = [e for e in edges if e != source]
        assert all(row.get("launch_sha256") == launch[2] for row in research_records([*children, source]))
        conflict = replace(source, edge_id="conflict", attrs=dict(source.attrs, launch_sha256="0" * 64))
        assert all("launch_sha256" not in row for row in research_records([*children, source, conflict])[:2])
        lab = next(e for e in children if e.attrs.get("study_id"))
        legacy = replace(lab, attrs={key: value for key, value in lab.attrs.items() if key != "input_hashes"})
        assert "launch_sha256" not in research_records([legacy, source])[0]
        job = ScheduledResearchJob(id="linked", project_id=pid, prompt="review", schedule="60000")
        note = save_briefing(job, "first", "Review", 1_765_000_000_000)
        filed = store.latest_revision(note)
        store.update_idea(idea, source="user", signal_definition="Revised signal")
        changes = json.loads(ProjectTool().execute(action="get", id=pid))["research"]
        assert all(r["available"] and r["launch_matches"] is False for r in changes if r["entry_id"] == idea)
        detail = json.loads(ProjectTool().execute(action="get", id=idea))
        assert len(detail["runs"]) == 2
        assert all(r["available"] and r["launch_matches"] is False for r in detail["runs"])
        checks = client.get(f"/api/projects/notes/{note}").json()["review_checks"]
        for link in filed.review_links:
            check = checks[link["edge_id"]]
            assert check["status"] == "matches"
            if link.get("idea_id") == idea:
                assert link["launch_sha256"] == launch[2] and check["launch_matches"] is False
            else:
                assert "launch_matches" not in check
        later = save_briefing(job, "second", "Updated review", 1_765_086_400_000)
        for revision, matched in ((filed, True), (store.latest_revision(later), False)):
            links = [link for link in revision.review_links if link.get("idea_id") == idea]
            assert {link["kind"] for link in links} == {"run", "study", "paper"}
            for link in links:
                assert link["launch_sha256"] == launch[2]
                assert (link["idea_definition_sha256"] == launch[2]) is matched
    finally:
        shared.reset()


def test_runtime_drift_invalidates_saved_python_binding(run):
    from backtest.strategy_replay import runtime_identity, verify_runtime

    identity = runtime_identity()
    card = run / "run_card.json"
    card.write_text(json.dumps({"reproducibility": {"strategy_runtime": identity}}))
    strategy = load_run(run)
    assert strategy.config["_strategy_runtime"] == identity
    identity["packages"]["numpy"] = "changed"
    card.write_text(json.dumps({"reproducibility": {"strategy_runtime": identity}}))
    with pytest.raises(ValueError, match="strategy_runtime_mismatch"):
        load_run(run)
    with pytest.raises(ValueError, match="strategy_runtime_mismatch"):
        verify_runtime({"_strategy_runtime": identity})


@pytest.mark.parametrize("duplicate_at", [None, 1, 2])
def test_paper_replay_starts_clean_and_rejects_ambiguous_results(run, monkeypatch, duplicate_at):
    from types import SimpleNamespace
    from src.paper import strategy

    snapshots = []

    def execute(path, *_, deadline):
        snapshots.append((path, (path / "signal_engine.py").read_bytes(), (path / "inputs.json").read_bytes()))
        (path / "signal_engine.py").write_text("changed")
        (path / "inputs.json").write_text("{}")
        result = b'{"AAPL":0.1,"AAPL":0.5}' if len(snapshots) == duplicate_at else b'{"AAPL":0.5}'
        return result, "isolated"

    monkeypatch.setattr(strategy, "run_strategy", execute)
    bar = SimpleNamespace(open=10, close=11, low=9, high=12, volume=100)
    binding = load_run(run)
    bars = {symbol: {START.date(): bar} for symbol in binding.symbols.values()}
    if duplicate_at:
        with pytest.raises(ValueError, match="Duplicate JSON field"):
            strategy.evaluate_strategy(binding, bars, date(2026, 12, 5), 30)
        assert len(snapshots) == duplicate_at
    else:
        strategy.evaluate_strategy(binding, bars, date(2026, 12, 5), 30)
        first, second = snapshots
        assert first[0] != second[0]
        assert first[1:] == second[1:]
    assert all(not path.exists() for path, *_ in snapshots)


@pytest.mark.parametrize("late", [False, True])
def test_paper_repeat_uses_original_deadline(run, monkeypatch, late):
    from subprocess import TimeoutExpired
    from types import SimpleNamespace
    from src.paper import strategy

    deadlines = []

    def execute(*args, deadline):
        deadlines.append(deadline)
        if len(deadlines) == 2 and not late:
            raise TimeoutExpired("private command line", 1)
        return b'{"AAPL":0.5}', "isolated"

    monkeypatch.setattr(strategy, "run_strategy", execute)
    monkeypatch.setattr(strategy, "monotonic", lambda: 98 + len(deadlines))
    bar = SimpleNamespace(open=10, close=11, low=9, high=12, volume=100)
    binding = load_run(run)
    bars = {symbol: {START.date(): bar} for symbol in binding.symbols.values()}
    with pytest.raises(ValueError, match="Paper strategy timed out") as error:
        strategy.evaluate_strategy(binding, bars, date(2026, 12, 5), 2, deadline=100)
    assert deadlines == [100, 100]
    assert "private" not in str(error.value)


def test_second_process_drift_blocks_paper_decision(run, monkeypatch):
    from types import SimpleNamespace
    from src.paper import strategy

    results = iter([b'{"AAPL":0.5}', b'{"AAPL":0.6}'])
    monkeypatch.setattr(strategy, "run_strategy", lambda *args, **kwargs: (next(results), "isolated"))
    bar = SimpleNamespace(open=10, close=11, low=9, high=12, volume=100)
    binding = load_run(run)
    bars = {symbol: {START.date(): bar} for symbol in binding.symbols.values()}
    with pytest.raises(ValueError, match="non_reproducible_strategy"):
        strategy.evaluate_strategy(binding, bars, date(2026, 12, 5), 30)


def _write_binding_report(run):
    from hashlib import sha256

    card = run / "run_card.json"
    card.write_text(json.dumps({"artifacts": [
        {"path": name, "sha256": sha256((run / name).read_bytes()).hexdigest()}
        for name in ("config.json", "code/signal_engine.py")
    ]}))
    return card


@pytest.mark.parametrize("damage", ["replace", "redirect", "remove"])
def test_attachment_origin_survives_restart(run, tmp_path, damage):
    from hashlib import sha256
    from shutil import copytree

    from src.projects.lifecycle import paper_evidence

    db = tmp_path / "paper/paper.db"
    db.parent.mkdir()
    card = _write_binding_report(run)
    original = card.read_bytes()
    with Ledger.open(db) as ledger:
        opening = prepare(Prices(ledger, _fetch), run, START, metadata=_metadata)
        aid = ledger.create("Study", "USD", 1000, START, request_id="first", opening=opening)
    assert paper_evidence(aid)["report_sha256"] == sha256(original).hexdigest()
    with Ledger.open(db) as ledger:
        event = ledger.connection.execute("SELECT detail FROM events WHERE code='attach'").fetchone()[0]
        assert str(run) not in event and json.loads(event)["report_sha256"] == opening.report_sha256
        # Real pre-upgrade events had neither field. Do not rewrite their evidence.
        legacy = json.loads(event)
        del legacy["run_ref_sha256"], legacy["report_sha256"]
        with ledger.transaction() as conn:
            conn.execute("UPDATE events SET detail=? WHERE code='attach'", (json.dumps(legacy),))
        assert paper_evidence(aid)["report_sha256"] == sha256(original).hexdigest()
        with ledger.transaction() as conn:
            conn.execute("UPDATE events SET detail=? WHERE code='attach'", (event,))
        if damage == "replace":
            card.write_text(json.dumps({**json.loads(original), "metrics": {"sharpe": 9}}))
        elif damage == "redirect":
            other = copytree(run, run.with_name("same-copy"))
            with ledger.transaction() as conn:
                conn.execute("UPDATE accounts SET strategy_path=? WHERE id=?", (str(other), aid))
        else:
            card.unlink()
        with pytest.raises(ValueError):
            paper_evidence(aid)
        if damage != "redirect":
            assert settle(ledger, Prices(ledger, _fetch), aid, END).status == "settled"
            card.write_bytes(original)
            assert paper_evidence(aid)["run_id"] == run.name


def test_late_report_cannot_become_original_evidence(run, tmp_path):
    from src.projects.lifecycle import paper_evidence

    db = tmp_path / "paper/paper.db"
    db.parent.mkdir()
    with Ledger.open(db) as ledger:
        opening = prepare(Prices(ledger, _fetch), run, START, metadata=_metadata)
        aid = ledger.create("Study", "USD", 1000, START, request_id="first", opening=opening)
        _write_binding_report(run)
        with pytest.raises(ValueError):
            paper_evidence(aid)
        assert settle(ledger, Prices(ledger, _fetch), aid, END).status == "settled"


def test_automatic_report_pin_rejects_changed_strategy_inputs(run):
    _write_binding_report(run)
    (run / "code/signal_engine.py").write_text(SOURCE + "\n# changed")
    with pytest.raises(ValueError, match="Missing or changed code/signal_engine.py"):
        load_run(run)


def test_basket_fits_each_rounded_cash_booking(run):
    """Three 10.006 fills settle to 30.03, even though their sum rounds to 30.02."""
    cfg = json.loads((run / "config.json").read_text())
    cfg.update(codes=["AAPL", "MSFT", "NVDA"], signal_parameters={"fraction": 1})
    (run / "config.json").write_text(json.dumps(cfg))

    def fetch(**kwargs):
        result = _fetch(**kwargs)
        for symbol in kwargs["codes"]:
            frame = result[symbol]
            frame[["open", "high"]] = frame[["open", "high"]].astype(float)
            frame.loc[frame.date == "2026-12-07", ["open", "high"]] = 10.006
        return result

    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Rounding", "USD", 30.02, START, request_id="rounding", opening=opening)
        settle(ledger, prices, aid, datetime(2026, 12, 7, 22, tzinfo=UTC))
        # All three are single-share targets. Proportional scaling drops all three.
        assert ledger.cash(aid, "USD") == Decimal("30.02")
        assert not ledger.connection.execute("SELECT * FROM orders").fetchall()


def _damage_output(run):
    from hashlib import sha256

    card = _write_binding_report(run)
    data = json.loads(card.read_bytes())
    (run / "artifacts").mkdir()
    data["artifacts"].append({"path": "artifacts/equity.csv", "sha256": sha256(b"100").hexdigest()})
    card.write_text(json.dumps(data))
    (run / "artifacts/equity.csv").write_bytes(b"200")


def test_unverified_output_prevents_automatic_paper_binding(run):
    _damage_output(run)
    with pytest.raises(ValueError, match="Backtest artifacts"):
        load_run(run)
    (run / "artifacts/equity.csv").write_bytes(b"100")
    assert load_run(run).symbols


def test_invalid_replacement_does_not_settle_existing_paper_account(run, tmp_path, monkeypatch):
    from src.paper import service

    with Ledger.open(tmp_path / "paper.db") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Existing", "USD", 1000, START, request_id="first", opening=opening)
        before = dict(ledger.account(aid))
        _damage_output(run)
        monkeypatch.setattr(service, "Prices", lambda _: prices)
        req = service.PaperAction(action="attach", account_id=aid, request_id="replace", strategy_ref=run.name)
        with pytest.raises(ValueError, match="Backtest artifacts"):
            service._apply(ledger, req, END, None)
        assert dict(ledger.account(aid)) == before
        assert not ledger.connection.execute("SELECT 1 FROM fills").fetchone()
        assert settle(ledger, prices, aid, END).status == "settled"
        assert ledger.connection.execute("SELECT count(*) FROM fills").fetchone()[0] == 2


def test_replacement_report_changes_during_settlement(run, tmp_path, monkeypatch):
    from src.paper import service

    card = _write_binding_report(run)
    with Ledger.open(tmp_path / "paper.db") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Current", "USD", 1000, START, request_id="initial", opening=opening)
        original = ledger.account(aid)["binding_id"]

        def settle_and_replace(*args, **kwargs):
            result = settle(*args, **kwargs)
            card.write_text(json.dumps({**json.loads(card.read_bytes()), "revision": 2}))
            return result

        monkeypatch.setattr(service, "settle", settle_and_replace)
        monkeypatch.setattr(service, "Prices", lambda _: prices)
        req = service.PaperAction(action="attach", account_id=aid, request_id="replace", strategy_ref=run.name)
        with pytest.raises(ValueError, match="changed during settlement"):
            service._apply(ledger, req, END, None)
        assert ledger.account(aid)["binding_id"] == original
        assert ledger.connection.execute("SELECT count(*) FROM fills").fetchone()[0] == 2
        assert not ledger.connection.execute("SELECT 1 FROM requests WHERE kind='attach'").fetchone()


@pytest.mark.parametrize("action", ["create", "attach"])
@pytest.mark.parametrize("damage", ["report", "output", "source", "late_report"])
def test_binding_rechecks_trial_evidence_before_committing(run, tmp_path, monkeypatch, action, damage):
    from hashlib import sha256
    from src.paper import service

    card = run / "run_card.json"
    equity = run / "artifacts/equity.csv"
    if damage != "late_report":
        _damage_output(run)
        equity.write_bytes(b"100")
    pin = sha256(card.read_bytes()).hexdigest() if damage == "output" else None
    with Ledger.open(tmp_path / "paper.db") as ledger:
        prices = Prices(ledger, _fetch)
        aid = None
        if action == "attach":
            aid = ledger.create("Manual", "USD", 1000, START, request_id="manual")
        before = [tuple(r) for r in ledger.connection.execute("SELECT * FROM accounts")]

        def trial(*args, **kwargs):
            opening = prepare(*args, **kwargs, metadata=_metadata)
            if damage == "report":
                card.write_text(json.dumps({**json.loads(card.read_bytes()), "revision": 2}))
            elif damage == "output":
                equity.write_bytes(b"999")
            elif damage == "source":
                (run / "code/signal_engine.py").write_text(SOURCE + "\n# changed")
            else:
                _write_binding_report(run)
            return opening

        monkeypatch.setattr(service, "prepare", trial)
        monkeypatch.setattr(service, "Prices", lambda _: prices)
        args = dict(account_id=aid) if aid else dict(label="New", cash=1000, base_currency="USD")
        req = service.PaperAction(action=action, request_id="trial", strategy_ref=run.name, report_sha256=pin, **args)
        with pytest.raises(ValueError, match="changed after trial"):
            service._apply(ledger, req, START, None)
        assert [tuple(r) for r in ledger.connection.execute("SELECT * FROM accounts")] == before
        assert not ledger.connection.execute("SELECT 1 FROM requests WHERE request_id='trial'").fetchone()
        assert not ledger.connection.execute("SELECT 1 FROM strategy_targets").fetchone()


def test_project_rechecks_same_report_when_loading_paper_version(run, tmp_path, monkeypatch):
    from src.projects import lifecycle

    db = tmp_path / "paper/paper.db"
    db.parent.mkdir()
    card = _write_binding_report(run)
    with Ledger.open(db) as ledger:
        opening = prepare(Prices(ledger, _fetch), run, START, metadata=_metadata)
        aid = ledger.create("Study", "USD", 1000, START, request_id="first", opening=opening)
    read = lifecycle._document

    def replace_after_read(root, name):
        value, digest = read(root, name)
        if name == "run_card.json":
            card.write_text(json.dumps({**value, "revision": 2}))
        return value, digest

    monkeypatch.setattr(lifecycle, "_document", replace_after_read)
    with pytest.raises(ValueError, match="Paper strategy source unavailable"):
        lifecycle.paper_evidence(aid)


@pytest.mark.parametrize("damage", ["wrong_version", "wrong_open", "missing"])
def test_settlement_refuses_inconsistent_basket_receipt(run, tmp_path, damage):
    with Ledger.open(tmp_path / "basket.db") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Basket", "USD", 1000, START, request_id="basket", opening=opening)
        assert settle(ledger, prices, aid, END).status == "settled"
        account = ledger.account(aid)
        key = account["binding_id"] + ":2026-12-08"
        with ledger.transaction() as db:
            statement = {
                "wrong_version": "UPDATE requests SET request_hash='changed'",
                "wrong_open": "UPDATE requests SET result_ref='2026-12-08T15:30:00.000000+00:00'",
                "missing": "DELETE FROM requests",
            }[damage]
            assert db.execute(statement + " WHERE account_id=? AND kind='basket' AND request_id=?", (aid, key)).rowcount == 1
        before = db.total_changes
        with pytest.raises(ValueError, match="strategy_digest_mismatch"):
            settle(ledger, prices, aid, END)
        assert db.total_changes == before
        from src.paper import daily

        summary = daily._run(ledger, datetime(2026, 12, 9, 22, tzinfo=UTC), None, prices)
        assert summary["incidents"] == 1 and summary["calls"] == 0
        report = db.execute("SELECT report FROM daily_reports WHERE account_id=?", (aid,)).fetchone()
        assert json.loads(report[0])["reason"] == "strategy_digest_mismatch"
        assert ledger.account(aid)["cursor_utc"] == account["cursor_utc"]
        assert db.execute("SELECT count(*) FROM fills WHERE account_id=?", (aid,)).fetchone()[0] == 2


def test_basket_checks_ignore_skipped_targets_and_unrelated_receipts(run):
    from src.paper.ledger import basket_conflict
    from src.paper.calendar import session
    from src.paper.rebalance import enqueue

    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("First", "USD", 1000, START, request_id="first", opening=opening)
        other = ledger.create("Other", "USD", 1000, START, request_id="other", opening=opening)
        assert settle(ledger, prices, aid, END).status == "settled"
        account = ledger.account(aid)
        key = account["binding_id"] + ":2026-12-07"
        with ledger.transaction() as db:
            db.execute("INSERT INTO requests VALUES(?,?,?,?,?)", (other, "basket", key, "wrong", "invalid"))
            db.execute("INSERT INTO requests VALUES(?,?,?,?,?)", (aid, "basket", "old:2026-12-04", "old", "invalid"))
            target = db.execute("SELECT * FROM strategy_targets WHERE account_id=? AND session_date='2026-12-07'",
                                (aid,)).fetchone()
            current = session("us", date(2026, 12, 7))
            # Weekly rebalancing skips Wednesday after a Tuesday session.
            future = db.execute("SELECT * FROM strategy_targets WHERE account_id=? AND session_date='2026-12-09'",
                                (aid,)).fetchone()
            config = json.loads(account["strategy_config"])
            config["cash_execution"] = {"rebalance": "weekly"}
            weekly = dict(account, strategy_config=json.dumps(config))
            symbols = json.loads(future["targets"])["weights"]
            data = {symbol: {date(2026, 12, 8): None} for symbol in symbols}
            before = db.total_changes
            assert enqueue(ledger, weekly, session("us", date(2026, 12, 9)), data, future) is None
            assert db.total_changes == before
            assert basket_conflict(db, account, "us") is None
            assert enqueue(ledger, account, current, {}, target) is None
            db.execute("UPDATE requests SET request_hash='wrong' WHERE account_id=? AND request_id=?", (aid, key))
            with pytest.raises(ValueError, match="strategy_digest_mismatch"):
                enqueue(ledger, account, current, {}, target)
            db.execute("DELETE FROM requests WHERE account_id=? AND request_id=?", (aid, key))
            db.execute("UPDATE orders SET session_date='2026-12-08' WHERE account_id=?", (aid,))
            assert basket_conflict(db, account, "us") == ("2026-12-07", "missing")


@pytest.mark.parametrize("prefix", ["local:", "LOCAL:"])
def test_local_backtest_lab_paper_and_filed_review_share_strategy(run, tmp_path, monkeypatch, prefix, capsys):
    import hashlib
    import dotenv
    from cli.commands.dispatch import main
    from backtest import runner
    from backtest.loaders import local_loader
    from src.projects import shared
    import asyncio
    from src.projects.scheduled import review_checks
    from src.scheduled_research.executor import ScheduledResearchExecutor
    from src.scheduled_research.store import ScheduledResearchJobStore
    from src.research_lab import service
    from src.scheduled_research.models import ScheduledResearchJob
    from src.tools.backtest_tool import _bench_inputs, _bench_launch, _record_bench_if_declared
    from fastapi.testclient import TestClient
    import api_server

    monkeypatch.delenv('API_AUTH_KEY', raising=False)

    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(run.parent))
    monkeypatch.setattr(api_server, "RUNS_DIR", run.parent)
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **kw: False)
    shared.reset()
    try:
        store = shared.get_store()
        pid = store.create_project("Costs", "Does the signal survive higher costs?").project_id
        client = TestClient(api_server.app, client=("127.0.0.1", 50000))
        hypothesis = client.post(f"/api/projects/{pid}/ideas", json={
            "kind": "hypothesis", "title": "Higher slippage reduces the final value",
        }).json()["idea"]["idea_id"]
        capsys.readouterr()
        assert main(["project", "idea", pid, "Price threshold", "--kind", "strategy", "--universe", "US",
                     "--signal-definition", "close > 10", "--data-source", "bars.csv", "--instrument", "AAPL.US"]) == 0
        idea = json.loads(capsys.readouterr().out)["idea"]["idea_id"]
        data = tmp_path / "bars.csv"
        data.write_text("date,open,high,low,close,volume\n2026-12-02,9,10,9,10,100000\n"
                        "2026-12-03,10,11,10,11,100000\n2026-12-04,11,12,11,12,100000\n")
        bridge = tmp_path / "bridge.json"
        bridge.write_text(json.dumps({"sources": [{"symbol": "AAPL.US", "type": "csv", "path": str(data)}]}))
        monkeypatch.setattr(local_loader, "_CONFIG_PATH", bridge)
        cfg = dict(codes=[prefix + "AAPL.US"], source="local", initial_cash=10000, idea_id=idea,
                   start_date="2026-12-02", end_date="2026-12-04")
        (run / "config.json").write_text(json.dumps(cfg))
        (run / "code/signal_engine.py").write_text(
            "class SignalEngine:\n    def generate(self, data_map):\n"
            "        return {'AAPL.US': (data_map['AAPL.US']['close'] > 10).astype(float) * 0.5}\n"
        )
        launch = _bench_launch(cfg)
        inputs = _bench_inputs(run)
        runner.main(run)
        digest = hashlib.sha256((run / "run_card.json").read_bytes()).hexdigest()
        assert _record_bench_if_declared(cfg, run, success=True, launch=launch, inputs=inputs)["status"] == "recorded"
        study = service.run("cost_sensitivity", {
            "run_dir": run.name, "source_card_sha256": digest,
            "scenarios": [{"name": "base"}, {"name": "higher", "extra_slippage_bps": 100}],
        })
        assert study["status"] == "completed", study.get("error")
        base, higher = study["result"]["rows"]
        assert base["final_value"] > higher["final_value"]
        assert study["result"]["request_sha256"] == study["input_hashes"]["request_sha256"]

        def fetch(**kwargs):
            response = _fetch(**kwargs)
            for code in kwargs["codes"]:
                frame = response[code]
                for day, price in (("2026-12-02", 10), ("2026-12-03", 11)):
                    if kwargs["start_date"] <= day <= kwargs["end_date"]:
                        frame.loc[len(frame)] = [day, price - 1, price, price - 1, price, 100000]
                frame.sort_values("date", inplace=True)
            return response

        (tmp_path / "paper").mkdir(exist_ok=True)
        with Ledger.open(tmp_path / "paper/paper.db") as ledger:
            prices = Prices(ledger, fetch)
            opening = prepare(prices, run.name, START, metadata=_metadata, report_sha256=digest)
            aid = ledger.create("Test", "USD", 1000, START, request_id="test", opening=opening)
            settle(ledger, prices, aid, END)
        tested = client.post("/api/projects/links", json={"id": hypothesis, "runs": [
            {"study_id": study["id"], "report_sha256": study["report_sha256"]},
        ]})
        assert tested.is_success, tested.text
        linked = client.post("/api/projects/links", json={"id": idea, "runs": [
            {"paper_account_id": aid}, {"study_id": study["id"]},
        ]})
        assert linked.is_success, linked.text
        now = int(END.timestamp() * 1000)
        jobs = ScheduledResearchJobStore()
        jobs.upsert(ScheduledResearchJob(id="review", project_id=pid, prompt="review", schedule="86400000",
                                         next_run_at=now))
        sessions = iter(["review-first", "review-second"])

        async def dispatch(_):
            return next(sessions)

        def file_once():
            # Drive one foreground tick with a completed local briefing. No
            # timer, model invocation, broker or outbound delivery is involved.
            executor = ScheduledResearchExecutor(
                ScheduledResearchJobStore(), dispatch, now_fn=lambda: now, enabled=False,
                briefing_reader=lambda _: ("completed", "Compare costs"),
            )
            asyncio.run(executor.tick())
            entry = jobs.get("review").run_history[0]
            assert entry["project_filing"] == "filed", entry
            return shared.get_store().filed_revision(entry["project_revision"])[0]

        note = file_once()
        tested_link, = [r for r in note.review_links if r.get("idea_id") == hypothesis]
        assert tested_link["kind"] == "study" and "launch_sha256" not in tested_link
        assert tested_link["report_sha256"] == study["report_sha256"]
        links = {r["kind"]: r for r in note.review_links if r.get("idea_id") == idea}
        assert links.keys() == {"run", "study", "paper"}
        assert all(r["launch_sha256"] == launch[2] for r in links.values())
        assert links["study"]["source_card_sha256"] == links["paper"]["report_sha256"] == digest
        assert links["study"]["request_sha256"] == study["result"]["request_sha256"]
        assert links["paper"]["confirmed_sessions"] == 2
        assert all(check["status"] == "matches" for check in review_checks(store, note).values())
        # A later detach contradicts the still-active account. Keep the
        # original filing and independently verifiable run and study.
        endpoint = f"/api/projects/notes/{note.note_id}"
        filed = client.get(endpoint).json()["note"]
        with Ledger.open(tmp_path / "paper/paper.db") as ledger:
            original_fees = ledger.account(aid)["fee_overrides"]
            with ledger.transaction() as db:
                db.execute("UPDATE accounts SET fee_overrides=? WHERE id=?",
                           (json.dumps({"us": {"commission_min": "20"}}), aid))
            changed = client.get(endpoint).json()
            assert changed["note"] == filed
            assert {kind: changed["review_checks"][link["edge_id"]]["status"] for kind, link in links.items()} == {
                "run": "matches", "study": "matches", "paper": "unavailable",
            }
            assert client.post("/api/projects/links", json={"id": idea, "runs": [
                {"paper_account_id": aid},
            ]}).is_error
            with ledger.transaction() as db:
                db.execute("UPDATE accounts SET fee_overrides=? WHERE id=?", (original_fees, aid))
            assert all(r["status"] == "matches" for r in client.get(endpoint).json()["review_checks"].values())
            with ledger.transaction():
                ledger.event(aid, END, "strategy", "detach", {})
            after = client.get(endpoint).json()
            assert after["note"] == filed
            assert {kind: after["review_checks"][link["edge_id"]]["status"] for kind, link in links.items()} == {
                "run": "matches", "study": "matches", "paper": "unavailable",
            }
            with ledger.transaction() as db:
                assert db.execute("DELETE FROM events WHERE account_id=? AND code='detach'", (aid,)).rowcount == 1
        restored = client.get(endpoint).json()
        assert restored["note"] == filed
        assert all(check["status"] == "matches" for check in restored["review_checks"].values())

        shared.reset()
        tomorrow = datetime(2026, 12, 9, 22, tzinfo=UTC)
        now = int(tomorrow.timestamp() * 1000)
        with Ledger.open(tmp_path / "paper/paper.db") as ledger:
            assert settle(ledger, Prices(ledger, fetch), aid, tomorrow).status == "settled"
        second = file_once()
        assert second.note_id == note.note_id and second.revision_number == 2
        assert second.session_id == "review-second" and second.content == note.content
        shared.reset()
        saved = shared.get_store()
        original, history = saved.filed_revision(note.filed_reference)
        assert original == note and history == [note, second]
        paper = next(r for r in second.review_links if r["kind"] == "paper")
        assert paper["compared_identity"] == note.identity_hash
        assert paper["confirmed_sessions"] == 3 and paper["new_confirmed_sessions"] == 1
        assert paper["report_sha256"] == digest and paper["version"] == links["paper"]["version"]
        assert review_checks(saved, original)[paper["edge_id"]]["status"] == "extended"
        assert all(c["status"] == "matches" for c in review_checks(saved, second).values())
        comparison = client.get(endpoint + "/compare").json()["comparison"]
        change, = comparison["paper_comparison"]
        assert change["status"] == "extended" and change["new_confirmed_sessions"] == 1
        exported = json.loads(saved.export_note(note.note_id).content)["revisions"]
        assert [r["review_links"] for r in exported] == [note.review_links, second.review_links]
        assert aid not in json.dumps(exported)

        # Resolve the actual study and both filings through Reports after
        # reopening the project. Equal briefing text must not collapse revisions.
        tested_edge, = saved.edges(pid, kind="run", src=hypothesis)
        assert tested_edge.edge_id == tested_link["edge_id"]
        studies = client.get("/api/reports?source=research").json()
        assert studies["errors"] == []
        entry, = [row for row in studies["items"] if row["run_id"] == study["id"]]
        assert entry["version"] == links["study"]["report_sha256"]
        analysis = client.get(f"/api/reports/research/{study['id']}/export",
                              params={"part": "analysis", "version": entry["version"]})
        assert analysis.is_success and hashlib.sha256(analysis.content).hexdigest() == entry["version"]
        reviews = client.get("/api/reports?source=review").json()
        assert reviews["errors"] == []
        versions = {row["project_revision"]: row for row in reviews["items"] if row["project_id"] == pid}
        assert set(versions) == {note.filed_reference, second.filed_reference}
        for revision in (note, second):
            row = versions[revision.filed_reference]
            assert row["version"] == revision.identity_hash
            url = f"/api/reports/review/{row['run_id']}/export"
            result = client.get(url, params={"part": "markdown", "version": revision.identity_hash})
            assert result.is_success and result.content == revision.content.encode()
        assert client.get(url, params={"part": "markdown", "version": note.identity_hash}).status_code == 409
    finally:
        shared.reset()


@pytest.mark.parametrize("damage", ["detach", "missing_ref", "missing_report", "redirect"])
def test_project_and_paper_reject_contradictory_active_receipt(run, tmp_path, damage):
    from src.projects.lifecycle import paper_evidence

    path = tmp_path / "paper/paper.db"
    path.parent.mkdir()
    _write_binding_report(run)
    with Ledger.open(path) as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Review", "USD", 1000, START, request_id="review", opening=opening)
        before = paper_evidence(aid)
        cursor = ledger.account(aid)["cursor_utc"]
        with ledger.transaction() as db:
            original, = db.execute("SELECT detail FROM events WHERE code='attach'").fetchone()
            if damage == "detach":
                # Same instant, later event. The account row missed the detach.
                ledger.event(aid, START, "strategy", "detach", {})
            elif damage == "redirect":
                db.execute("UPDATE accounts SET strategy_path=? WHERE id=?", (run.name, aid))
            else:
                receipt = json.loads(original)
                del receipt["run_ref_sha256" if damage == "missing_ref" else "report_sha256"]
                db.execute("UPDATE events SET detail=? WHERE code='attach'", (json.dumps(receipt),))
        with pytest.raises(ValueError, match="strategy_digest_mismatch"):
            settle(ledger, prices, aid, END)
        assert ledger.account(aid)["cursor_utc"] == cursor
        assert not db.execute("SELECT 1 FROM orders UNION ALL SELECT 1 FROM fills").fetchone()
        with pytest.raises(ValueError, match="Paper strategy changed"):
            paper_evidence(aid)
        with ledger.transaction() as db:
            db.execute("DELETE FROM events WHERE code='detach'")
            db.execute("UPDATE events SET detail=? WHERE code='attach'", (original,))
            db.execute("UPDATE accounts SET strategy_path=? WHERE id=?", (str(run), aid))
        assert paper_evidence(aid) == before
        assert settle(ledger, prices, aid, END).status == "settled"


@pytest.mark.parametrize("change", [
    "UPDATE accounts SET fee_schedule='legacy_v1'",
    """UPDATE accounts SET fee_overrides='{"us":{"commission_min":"12"}}'""",
    "UPDATE accounts SET base_currency='HKD'",
    "UPDATE accounts SET isolation_level='unverified'",
    "UPDATE accounts SET rules_version='other'",
    "UPDATE symbols SET is_etf=1",
    "UPDATE symbols SET listing_date='2020-01-01'",
    "DELETE FROM symbols",
    """UPDATE strategy_targets SET fee_params='{"schedule":"engine","overrides":{"commission_min":"12"}}'""",
])
def test_paper_execution_terms_must_match_attachment_before_review_or_settlement(run, tmp_path, change):
    from src.projects.lifecycle import paper_evidence

    path = tmp_path / "paper/paper.db"
    path.parent.mkdir()
    _write_binding_report(run)
    with Ledger.open(path) as ledger:
        opening = prepare(Prices(ledger, _fetch), run, START, metadata=_metadata)
        aid = ledger.create("Costs", "USD", 1000, START, request_id="terms", opening=opening)
        original = paper_evidence(aid)
        cursor = ledger.account(aid)["cursor_utc"]
        db = ledger.connection
        with ledger.transaction():
            assert db.execute(change).rowcount
        with pytest.raises(ValueError, match="Paper strategy changed"):
            paper_evidence(aid)
        with pytest.raises(ValueError, match="strategy_digest_mismatch"):
            settle(ledger, Prices(ledger, _fetch), aid, END)
        assert ledger.account(aid)["cursor_utc"] == cursor
        assert not db.execute("SELECT 1 FROM orders UNION ALL SELECT 1 FROM fills").fetchone()
        assert original["version"] == opening.strategy.digest


def test_binding_terms_scope_hk_board_lots_and_legacy_receipts(run):
    from src.paper.binding import Binding
    from src.paper.strategy import Strategy

    strategy = Strategy(SOURCE, json.dumps({"codes": ["00700.HK"]}))
    stock = Instrument("00700.HK", "hk", "HKD", None, False)
    opening = Binding(strategy, run.name, (stock,), "builtin", date(2026, 12, 7), {})
    with Ledger.open(":memory:") as ledger:
        aid = ledger.create("HK", "HKD", 1000, START, request_id="hk", opening=opening,
                            hk_lot_sizes={"00700.HK": 200})
        db = ledger.connection
        receipt = read_binding(db, ledger.account(aid)).receipt
        with ledger.transaction():
            db.execute("""UPDATE accounts SET hk_lot_sizes='{"00700.HK":200,"00005.HK":100}'""")
        assert read_binding(db, ledger.account(aid)).receipt == receipt
        with ledger.transaction():
            db.execute("""UPDATE accounts SET hk_lot_sizes='{"00700.HK":100}'""")
        with pytest.raises(ValueError, match="strategy_digest_mismatch"):
            read_binding(db, ledger.account(aid))
        with ledger.transaction():
            db.execute("UPDATE events SET detail=json_remove(detail,'$.execution_sha256') WHERE code='attach'")
        with pytest.raises(ValueError, match="strategy_digest_mismatch"):
            read_binding(db, ledger.account(aid))
        with ledger.transaction():
            db.execute("DELETE FROM meta WHERE key=?", ("execution:" + receipt["binding_id"],))
        assert "execution_sha256" not in read_binding(db, ledger.account(aid)).receipt


def test_execution_change_during_settlement_cannot_book_a_fill(run, monkeypatch):
    with Ledger.open(":memory:") as ledger:
        prices = Prices(ledger, _fetch)
        opening = prepare(prices, run, START, metadata=_metadata)
        aid = ledger.create("Costs", "USD", 1000, START, request_id="change", opening=opening)
        cursor = ledger.account(aid)["cursor_utc"]
        original = prices.read

        def changed(*args, **kwargs):
            data = original(*args, **kwargs)
            with ledger.transaction() as db:
                db.execute("UPDATE symbols SET is_etf=1 WHERE symbol='AAPL.US'")
            return data

        monkeypatch.setattr(prices, "read", changed)
        with pytest.raises(ValueError, match="strategy_digest_mismatch"):
            settle(ledger, prices, aid, END)
        assert ledger.account(aid)["cursor_utc"] == cursor
        assert not ledger.connection.execute("SELECT 1 FROM orders UNION ALL SELECT 1 FROM fills").fetchone()
        monkeypatch.setattr(prices, "read", original)
        with ledger.transaction() as db:
            db.execute("UPDATE symbols SET is_etf=0 WHERE symbol='AAPL.US'")
        assert settle(ledger, prices, aid, END).status == "settled"
        assert db.execute("SELECT count(*) FROM fills").fetchone()[0] > 0


@pytest.mark.parametrize("reader", ["paper", "project", "lab", "reports", "count"])
@pytest.mark.parametrize("field", ["artifacts", "path", "parameter"])
def test_duplicate_evidence_fields_cannot_select_another_strategy(run, field, reader):
    from hashlib import sha256

    from src.projects.lifecycle import verify_report
    from src.reports.backtest import verify_manifest
    from src.research_lab.provenance import check_source_card

    config = run / "config.json"
    if field == "parameter":
        config.write_text(config.read_text().replace('"fraction": 0.5', '"fraction": 0.1, "fraction": 0.5'))
    card = _write_binding_report(run)
    if field == "artifacts":
        card.write_text('{"artifacts": [],' + card.read_text()[1:])
    elif field == "path":
        card.write_text(card.read_text().replace('"path":', '"path": "other.py", "path":', 1))
    digest = sha256(card.read_bytes()).hexdigest()
    read = {
        "paper": lambda: load_run(run),
        "project": lambda: verify_report(run, digest),
        "lab": lambda: check_source_card(run, digest),
        "reports": lambda: verify_manifest(run),
        "count": lambda: verify_manifest(run, count_index=0),
    }[reader]
    with pytest.raises(ValueError):
        read()


@pytest.mark.parametrize("mismatch", ["code", "environment_missing", "environment_changed", "environment_empty"])
def test_paper_worker_checks_runtime_before_loading_strategy(tmp_path, monkeypatch, mismatch):
    from backtest.strategy_replay import CHILD_ENV, runtime_identity
    from src.paper._signal import _main

    monkeypatch.chdir(tmp_path)
    for k, v in CHILD_ENV.items():
        monkeypatch.setenv(k, v)
    identity = runtime_identity()
    assert len(identity["execution_sha256"]) == 64
    if mismatch == "code":
        identity["execution_sha256"] = "0" * 64
    elif mismatch == "environment_missing":
        monkeypatch.delenv("PYTHONHASHSEED")
    else:
        monkeypatch.setenv("PYTHONHASHSEED", "1" if mismatch == "environment_changed" else "")
    (tmp_path / "inputs.json").write_text(json.dumps({"strategy_runtime": identity}))
    (tmp_path / "signal_engine.py").write_text("raise AssertionError('must not run')")
    with pytest.raises(ValueError, match="strategy_runtime_mismatch"):
        _main(None)


def test_show_first_session_terms_and_refuse_unverified_rates(run, tmp_path, monkeypatch):
    from src.tools.paper_account_tool import PaperAccountTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "paper" / "paper.db"
    path.parent.mkdir(exist_ok=True)
    config = run / "config.json"
    config.write_text(json.dumps({**json.loads(config.read_text()), "commission_min": 2.5}))
    with Ledger.open(path) as ledger:
        opening = prepare(Prices(ledger, _fetch), run, START, metadata=_metadata)
        # The attached strategy's rates govern the decision, not the empty account's original rates.
        aid = ledger.create("Strategy", "USD", 1000, START, request_id="create", opening=opening,
                            fee_overrides={"us": {"commission_min": "4"}})
    tool = PaperAccountTool()
    account = json.loads(tool.execute(action="show", account_id=aid))
    assert not account["fills"] and "strategy_config" not in account
    terms = account["binding_terms"]
    assert terms["status"] == "verified" and terms["price_basis"] == "raw"
    assert terms["rates"]["commission_min"] == "2.5"
    assert terms["execution_sha256"] and terms["first_session"]
    with Ledger.open(path) as ledger:
        ledger.connection.execute("UPDATE strategy_targets SET fee_params='{}'")
        ledger.connection.commit()
    assert json.loads(tool.execute(action="show", account_id=aid))["binding_terms"] == {"status": "unverified"}
    missing = json.loads(tool.execute(action="show", account_id="[redacted]"))
    assert "paper_account list" in missing["error"]
