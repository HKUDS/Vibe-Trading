"""Local report accuracy, revocation, discovery and repeatable exports."""

import csv
import io
import json

import pytest
from fastapi.testclient import TestClient

import api_server
from src.api import portfolio_routes
from tests.test_portfolio_service import _pinned_service


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(api_server, "RUNS_DIR", tmp_path / "runs")
    return TestClient(api_server.app, client=("127.0.0.1", 50000))


def _run(name, data="total_return,sharpe\n0,0\n"):
    run = api_server.RUNS_DIR / name
    files = run / "artifacts"
    files.mkdir(parents=True)
    (files / "metrics.csv").write_text(data)
    (files / "equity.csv").write_text("timestamp,equity\n2025-01-02,100\n")
    return run


def test_missing_zero_and_state_unchanged_between_views(client):
    _run("absent", "trade_count\n2\n")
    _run("empty", "total_return,sharpe\n,1.25\n")
    _run("zero")
    _run("bad", "total_return,sharpe\nNaN,Infinity\n")
    rows = {r["run_id"]: r for r in client.get("/runs").json()}
    for name in ("absent", "bad"):
        assert rows[name]["total_return"] is rows[name]["sharpe"] is None
    assert rows["empty"]["total_return"] is None and rows["empty"]["sharpe"] == 1.25
    assert rows["zero"]["total_return"] == rows["zero"]["sharpe"] == 0
    assert rows["zero"]["status"] == client.get("/runs/zero").json()["status"] == "unknown"


def test_csv_pins_the_screen_snapshot_and_refuses_stale_sources(client, tmp_path, monkeypatch):
    service, _ = _pinned_service(tmp_path, "300")
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    sid = service.refresh()["snapshot_id"]
    service._get_quote = lambda *args, **kwargs: {"quote": {"last": 180}}
    service.refresh()
    path = "/api/portfolio/export.csv"

    def price(params):
        res = client.get(path, params=params)
        assert res.status_code == 200
        return float(next(csv.DictReader(io.StringIO(res.text)))["market_price"])

    assert price({}) == 180
    assert price({"snapshot_id": sid}) == 150
    assert client.get(path, params={"snapshot_id": "missing"}).status_code == 404
    assert client.get(path, params={"snapshot_id": ""}).status_code == 422
    service.settings_store.save({"sources": []})
    assert client.get(path, params={"snapshot_id": sid}).status_code == 404


def test_filter_before_page_and_pin_detail_download_variant(client):
    base = _run("base")
    for n in range(105):
        (api_server.RUNS_DIR / f"chat_{n}").mkdir()
    variant = _run("base/alt", "total_return,sharpe\n0.3,\n")
    (variant / "run_card.json").write_text('{"metrics":{"total_return":0.3}}')
    url = "/api/reports?source=backtest&limit=1"
    page = client.get(url).json()
    assert page["total"] == 2 and not page["errors"]
    rows = [page["items"][0], client.get(url + "&offset=1").json()["items"][0]]
    assert {r["variant"] for r in rows} == {"", "alt"}
    for row in rows:
        which = row["variant"]
        path = (variant if which else base) / "artifacts" / "metrics.csv"
        params = dict(variant=which, version=row["version"])
        detail = client.get("/runs/base", params=params)
        assert detail.status_code == 200 and detail.json()["status"] == row["status"]
        assert detail.json()["run_id"] == row["run_id"]
        assert detail.json().get("variant", "") == which
        endpoint = "/api/reports/backtest/base/export"
        res = client.get(endpoint, params={**params, "part": "metrics"})
        assert res.content == path.read_bytes()
        cache = path.parent / "sector_map.json"
        cache.write_text('{"symbols":{"wrong":{}}}')
        assert client.get("/runs/base/positions/sectors", params=params).json()["symbols"] == {}
        assert "wrong" in cache.read_text()
        assert client.get("/runs/base/factor", params=params).status_code == 200
        path.write_text("total_return,sharpe\n0.7,1\n")
        assert client.get(endpoint, params={**params, "part": "metrics"}).status_code == 409
        for endpoint in ("", "/factor", "/positions/sectors", "/attribution", "/code"):
            assert client.get("/runs/base" + endpoint, params=params).status_code == 409


def test_other_reports_recheck_scope_and_bytes(client, tmp_path, monkeypatch):
    from src.reports import catalog
    from src.run_store.models import SwarmRun
    from src.run_store.store import SwarmStore, swarm_runs_root
    from src.tools.report_artifacts import publish_pdf

    service, _ = _pinned_service(tmp_path, "300")
    sid = service.refresh()["snapshot_id"]
    monkeypatch.setattr(catalog, "_portfolio_service", lambda: service)
    pdf = tmp_path / "test.pdf"
    pdf.write_bytes(b"%PDF-1.4\nfixture")
    key = publish_pdf(pdf)["report_id"]
    desk = SwarmStore(swarm_runs_root())
    desk.create_run(
        SwarmRun(
            id="sample",
            kind="desk",
            status="completed",
            preset_name="Demo",
            created_at="2026-03-01T10:00:00Z",
            completed_at="2026-03-01T11:00:00Z",
            final_report="Markdown",
            report_is_partial=True,
        )
    )
    data = client.get("/api/reports").json()
    assert not data["errors"]
    items = {row["source"]: row for row in data["items"]}
    assert set(items) == {"agent", "desk", "portfolio"}
    assert items["desk"]["status"] == "partial"

    def get(name, part):
        row = items[name]
        return client.get(
            f"/api/reports/{name}/{row['run_id']}/export", params={"version": row["version"], "part": part}
        )

    assert get("desk", "markdown").text == "Markdown"
    assert get("agent", "pdf").content == pdf.read_bytes()
    assert get("portfolio", "analysis").json()["snapshot_id"] == sid
    assert get("portfolio", "positions").text == service.export_csv(sid)
    search = "/api/reports?source=portfolio&search=aapl"
    result = client.get(search).json()
    assert result["items"] == [items["portfolio"]]
    assert "_aliases" not in result["items"][0]
    assert client.get("/api/reports?source=portfolio&search=msft").json()["total"] == 0
    service.settings_store.save({"sources": []})
    assert client.get(search).json()["total"] == 0
    assert get("portfolio", "positions").status_code == 404
    assert get("portfolio", "analysis").status_code == 404
    catalog.report_path(key).write_bytes(b"%PDF-1.4\nchanged")
    assert get("agent", "pdf").status_code == 409
    assert get("agent", "../../test").status_code == 404


def test_cli_and_agent_read_the_same_references(client, tmp_path, capsys):
    import argparse
    import os
    from cli.commands import reports
    from src.tools.scheduled_research_tool import ScheduledResearchTool

    path = _run("published")
    (path / "req.json").write_text('{"prompt":"private prompt"}')
    parser = argparse.ArgumentParser()
    reports.register(parser.add_subparsers(dest="command"))
    tool = ScheduledResearchTool()
    response = json.loads(tool.execute(action="reports", report_source="backtest"))
    assert "private prompt" not in str(response)
    row = response["items"][0]
    assert row["version"] == client.get("/api/reports?source=backtest").json()["items"][0]["version"]
    target = tmp_path / "saved.csv"
    args = parser.parse_args(
        [
            "reports",
            "--source",
            "backtest",
            "--id",
            row["run_id"],
            "--version",
            row["version"],
            "--part",
            "metrics",
            "--output",
            str(target),
        ]
    )
    assert reports.execute(args) == 0
    assert target.read_bytes() == (path / "artifacts/metrics.csv").read_bytes()
    if os.name == "posix":
        assert not target.stat().st_mode & 0o077
    assert reports.execute(args) != 0
    assert reports.execute(parser.parse_args(["setup-status"])) == 0
    cli = json.loads(capsys.readouterr().out)
    agent = json.loads(tool.execute(action="setup"))
    web = client.get("/api/setup/status").json()
    for payload in (cli, agent, web):
        assert {r["capability"] for r in payload["checks"]} == {"model", "data", "notifications", "broker"}
        assert all(set(r) == {"capability", "action", "state", "reason_code", "checked_at"} for r in payload["checks"])
        assert [r["state"] for r in payload["checks"]] == [r["state"] for r in cli["checks"]]


def test_failures_are_local_and_redacted(client, monkeypatch):
    from src import setup_status

    def fail():
        raise ValueError("PRIVATE secret")

    monkeypatch.setattr(setup_status, "_model", fail)
    monkeypatch.setattr(setup_status, "_data", lambda: ("optional", "optional_credentials_absent"))
    data = client.get("/api/setup/status").json()
    assert "PRIVATE" not in str(data)
    assert [r["state"] for r in data["checks"]][:2] == ["unavailable", "optional"]


def test_partial_snapshot_remains_a_report_after_successful_refresh(client, tmp_path, monkeypatch):
    from src.reports import catalog

    service, _ = _pinned_service(tmp_path, "300")
    monkeypatch.setattr(catalog, "_portfolio_service", lambda: service)
    account = service._get_account

    def degraded(profile_id, **kwargs):
        if "longbridge" in profile_id:
            raise ValueError("offline")
        return account(profile_id, **kwargs)

    service._get_account = degraded
    partial = service.refresh()
    assert not partial["complete"]
    service._get_account = account
    service.refresh()
    rows = client.get("/api/reports?source=portfolio").json()["items"]
    assert any(r["run_id"] == partial["snapshot_id"] and r["status"] == "partial" for r in rows)
    assert partial["snapshot_id"] not in {r["id"] for r in service.history()}


def test_references_never_replace_authentication(client, monkeypatch):
    _run("sample")
    row = client.get("/api/reports?source=backtest").json()["items"][0]
    monkeypatch.setattr("src.api.security._configured_api_key", lambda: "isolated-test")
    for path in (
        "/api/setup/status",
        "/api/reports",
        "/api/reports/backtest/sample/export?part=metrics&version=" + row["version"],
    ):
        assert client.get(path).status_code in (401, 403)
        assert client.get(path, headers={"Authorization": "Bearer isolated-test"}).status_code == 200


def test_invalid_source_order_and_unselected_account_are_actionable(client, monkeypatch):
    from types import SimpleNamespace
    from src.trading.connections import ConnectionStore

    monkeypatch.setenv("MARKET_DATA_ORDER_A_SHARE", "bogus")
    connection = SimpleNamespace(id="demo", credentials_pending=False, profile_id="robinhood-live-mcp-readonly", account_ref="")
    monkeypatch.setattr(ConnectionStore, "list", lambda self: [connection])
    checks = {r["capability"]: r for r in client.get("/api/setup/status").json()["checks"]}
    assert checks["data"]["reason_code"] == "invalid_market_order"
    assert checks["broker"]["reason_code"] == "select_account"
    assert checks["notifications"]["state"] == "optional"


def test_redirected_report_and_changed_manifest_cannot_supply_metrics(client, tmp_path):
    import hashlib

    path = _run("stale")
    original = path / "artifacts" / "metrics.csv"
    digest = hashlib.sha256(original.read_bytes()).hexdigest()
    (path / "run_card.json").write_text(
        json.dumps({"artifacts": [{"path": "artifacts/metrics.csv", "sha256": digest}]})
    )
    url = "/api/reports?source=backtest"
    row = client.get(url).json()["items"][0]
    assert row["parts"] == ["metrics"] and row["report_sha256"]
    original.write_text("total_return,sharpe\n0.80,3\n")
    page = client.get(url).json()
    assert page["items"] == [] and page["errors"] == ["backtest"]
    original.unlink()
    other = tmp_path / "other.csv"
    other.write_text("total_return,sharpe\n0,0\n")
    original.symlink_to(other)
    assert client.get(url).json()["items"] == []
    assert client.get(
        "/api/reports/backtest/stale/export", params={"part": "metrics", "version": row["version"]}
    ).status_code in (404, 409)


def test_manifest_controls_pages_metrics_and_chart_inputs(client, monkeypatch):
    import hashlib
    from src import ui_services

    runs = [
        _run(
            f"run_2025010{day}_100000_demo",
            "final_value,total_return,annual_return,max_drawdown,sharpe,win_rate,trade_count\n170,0.7,3,0.10,2,0.5,4\n",
        )
        for day in (1, 2, 3)
    ]
    legacy, middle, damaged = runs
    for run in (middle, damaged):
        digest = hashlib.sha256((run / "artifacts/equity.csv").read_bytes()).hexdigest()
        (run / "run_card.json").write_text(
            json.dumps({"artifacts": [{"path": "artifacts/equity.csv", "sha256": digest}]})
        )
    (damaged / "artifacts/equity.csv").write_text("changed")
    (damaged / "state.json").write_text('{"status":"failed"}')
    (middle / "artifacts/ic_series.csv").write_text("date,ic\n2025-01-01,0.9\n")
    url = "/api/reports?source=backtest&limit=1"
    page = client.get(url).json()
    assert page["total"] == 2 and page["errors"] == ["backtest"]
    assert "failed" not in page["statuses"]
    assert client.get(url + "&status=failed").json()["statuses"] == page["statuses"]
    (row,) = page["items"]
    assert row["run_id"] == middle.name and row["parts"] == ["equity"]
    assert row["total_return"] is row["sharpe"] is None
    assert client.get(url + "&offset=1").json()["items"][0]["total_return"] == 0.7
    summaries = {r["run_id"]: r for r in client.get("/runs").json()}
    assert damaged.name not in summaries
    assert summaries[middle.name]["total_return"] is None
    assert summaries[legacy.name]["total_return"] == 0.7
    for suffix in ("", "/preview", "/attribution"):
        assert client.get(f"/runs/{damaged.name}{suffix}").status_code == 409
    calls = []
    monkeypatch.setattr(ui_services, "reconstruct_price_series", lambda *a, **kw: calls.append(1) or [])
    endpoint = f"/runs/{middle.name}"
    assert client.get(endpoint + "/preview").json()["metrics"] is None
    params = dict(version=row["version"], chart_symbol="AAPL.US")
    detail = client.get(endpoint, params=params).json()
    assert not detail.get("metrics") and not detail.get("artifacts_metrics_csv")
    assert detail["artifacts_equity_csv"] and not calls
    assert not detail.get("has_factor_artifacts")
    assert not client.get(endpoint + "/factor", params=params).json()["factors"]
    assert client.get(f"/runs/{legacy.name}").status_code == 200
    assert calls == [1]


def test_explicit_empty_manifest_publishes_no_stray_files(client):
    path = _run("empty-card")
    (path / "run_card.json").write_text('{"artifacts":[]}')
    (row,) = client.get("/api/reports?source=backtest").json()["items"]
    assert not row["parts"] and row["total_return"] is None and not row["report_sha256"]
    assert not client.get("/runs/empty-card/preview").json()["equity_curve"]
    result = client.get(
        "/api/reports/backtest/empty-card/export", params={"part": "metrics", "version": row["version"]}
    )
    assert result.status_code in (404, 409)


@pytest.mark.parametrize("pin", ["version", "report_sha256"])
def test_pinned_sectors_do_not_query_current_industry(client, monkeypatch, pin):
    from backtest.run_card import _list_artifacts
    from src.api import runs_routes

    path = _run("sectors")
    (path / "artifacts/positions.csv").write_text("timestamp,600519.SH\n2026-01-02,1\n")
    if pin == "report_sha256":
        (path / "run_card.json").write_text(json.dumps({"artifacts": _list_artifacts(path)}))
    row = client.get("/api/reports?source=backtest").json()["items"][0]
    assert row[pin]
    monkeypatch.setattr(runs_routes, "_resolve_industries_concurrent", lambda *_: pytest.fail("live lookup"))
    result = client.get("/runs/sectors/positions/sectors", params={pin: row[pin]})
    assert result.json()["symbols"]["600519.SH"]["industry"] is None
    assert not (path / "artifacts/sector_map.json").exists()


def test_off_page_count_invalidates_when_same_size_evidence_changes(client, monkeypatch):
    import hashlib
    import os
    from src.research_lab import provenance

    older = _run("run_20250101_100000_demo")
    _run("run_20250102_100000_demo")
    file = older / "artifacts/metrics.csv"
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    (older / "run_card.json").write_text(
        json.dumps({"artifacts": [{"path": "artifacts/metrics.csv", "sha256": digest}]})
    )
    checked = []
    original = provenance.check_artifacts

    def counted(root, card):
        checked.append(root)
        return original(root, card)

    monkeypatch.setattr(provenance, "check_artifacts", counted)
    url = "/api/reports?source=backtest&limit=1"
    for _ in range(2):
        assert client.get(url).json()["total"] == 2
    assert checked == [older]
    assert client.get(url + "&offset=1").json()["items"][0]["total_return"] == 0
    assert checked == [older, older]
    stamp = file.stat()
    file.write_bytes(file.read_bytes().replace(b"0,0", b"1,1"))
    os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    page = client.get(url).json()
    assert page["total"] == 1 and page["errors"] == ["backtest"]


def test_actual_backtest_scope_overrides_request_in_catalog_and_detail(client):
    path = _run("executed")
    requested = dict(codes=["AAPL.US"], start_date="2020-01-01", end_date="2020-12-31")
    executed = dict(codes=["MSFT.US"], start_date="2025-01-02", end_date="2025-01-31")
    (path / "req.json").write_text(json.dumps({"context": requested}))
    (path / "run_card.json").write_text(json.dumps({"backtest": executed}))
    (row,) = client.get("/api/reports?source=backtest").json()["items"]
    detail = client.get("/runs/executed", params={"version": row["version"], "chart_payload": "summary"}).json()
    for source in (row, client.get("/runs").json()[0], detail["run_context"]):
        assert {field: source[field] for field in executed} == executed
    assert detail["run_context"]["raw_context"] == requested
    assert detail["chart_symbols"] == ["MSFT.US"]


def test_invalid_off_page_legacy_artifact_never_changes_total_by_offset(client, tmp_path):
    older = _run("run_20250101_100000_demo")
    _run("run_20250102_100000_demo")
    redirected = older / "artifacts/trades.csv"
    redirected.symlink_to(tmp_path / "missing.csv")
    for offset in (0, 1):
        page = client.get(f"/api/reports?source=backtest&limit=1&offset={offset}").json()
        assert page["total"] == 1 and page["errors"] == ["backtest"]
        assert len(page["items"]) == 1 - offset


def test_duplicate_connection_ids_are_not_ready(client, tmp_path):
    entry = dict(id="demo", profile_id="alpaca-paper-sdk", label="Demo")
    (tmp_path / "connections.json").write_text(json.dumps({"connections": [entry, entry]}))
    from src.setup_status import _broker

    assert _broker()[0] == "incomplete"


@pytest.mark.parametrize("payload", ["summary", None])
def test_pinned_analysis_excludes_live_logs_and_undeclared_metrics(client, payload):
    path = _run("stage")
    (path / "run_card.json").write_text('{"artifacts":[]}')
    logs = path / "logs"
    logs.mkdir()
    (logs / "runner_stdout.txt").write_text("live output")
    (logs / "runner_stderr.txt").symlink_to(path / "run_card.json")
    (row,) = client.get("/api/reports?source=backtest").json()["items"]
    params = dict(version=row["version"])
    if payload:
        params["chart_payload"] = payload
    url = "/runs/stage"
    result = client.get(url, params=params).json()
    assert result["run_logs"] == [] and result["run_stage"] != "backtest"
    (logs / "runner_stdout.txt").write_text("updated")
    assert client.get(url, params=params).json() == result
    assert [r["message"] for r in client.get(url).json()["run_logs"]] == ["updated"]
    (path / "review_report.json").write_text("{}")
    assert client.get(url, params=params).status_code == 409


def test_dotted_variant_and_intact_archive_when_child_is_corrupt(client, monkeypatch):
    from src.product.tool_results import _archive_backtest_result
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from tests.test_backtest_runs_tool import _write_backtest

    root = api_server.RUNS_DIR.resolve()
    monkeypatch.setattr(api_server, "RUNS_DIR", root)
    parent = root / "turn"
    source = parent / "AAPL.US"
    _write_backtest(source)
    roots = FileRoots.from_config(get_env_config().api)
    assert _archive_backtest_result(json.dumps({"run_dir": str(source)}), str(parent), roots=roots)
    _write_backtest(parent / "MSFT.US")
    url = "/api/reports?source=backtest"
    page = client.get(url).json()
    assert {r["variant"] for r in page["items"]} == {"AAPL.US", "MSFT.US"}
    assert not page["errors"]
    for row in page["items"]:
        params = dict(variant=row["variant"], version=row["version"])
        assert client.get("/runs/turn", params=params).status_code == 200
        assert client.get("/api/reports/backtest/turn/export", params={**params, "part": "metrics"}).status_code == 200
        for invalid in ("..", ".", "./AAPL.US", "AAPL.US/../MSFT.US", ".hidden"):
            assert client.get("/runs/turn", params={**params, "variant": invalid}).status_code >= 400
    (source / "artifacts/metrics.csv").write_text("total_return\n999\n")
    page = client.get(url).json()
    assert page["errors"] == ["backtest"]
    assert {r["variant"] for r in page["items"]} == {"", "MSFT.US"}
    fallback, = client.get(url + "&search=AAPL.US").json()["items"]
    assert fallback["variant"] == "" and fallback["total_return"] == 0.1
    source.rename(root / "moved-away")
    assert client.get(url + "&search=AAPL.US").json()["items"][0]["variant"] == ""
    assert all(r["total_return"] == 0.1 for r in page["items"])


def test_off_page_scan_reuses_verified_prefix_but_detects_changes(client, monkeypatch):
    from src.reports import backtest
    from tests.test_backtest_runs_tool import _write_backtest

    monkeypatch.setattr(backtest, "_COUNT_CACHE_SIZE", 2)
    for index in range(4):
        _write_backtest(api_server.RUNS_DIR / f"run_2026120{index+1}_120000")
    url = "/api/reports?source=backtest&limit=1"
    assert client.get(url).json()["total"] == 4
    initial = backtest._verified_for_count.cache_info()
    assert client.get(url).json()["total"] == 4
    warm = backtest._verified_for_count.cache_info()
    assert warm.hits > initial.hits and warm.misses == initial.misses
    for day in (3, 1):
        path = api_server.RUNS_DIR / f"run_2026120{day}_120000" / "artifacts" / "metrics.csv"
        path.write_bytes(path.read_bytes().replace(b"0.1", b"9.9"))
    result = client.get(url).json()
    assert result["total"] == 2 and result["errors"] == ["backtest"]


def test_legacy_archive_with_same_card_but_different_exports_remains_visible(client):
    parent = _run("archived")
    child = _run("archived/variant")
    for path in (parent, child):
        (path / "run_card.json").write_text('{"backtest":{"codes":["AAPL.US"]}}')
    (parent / ".archived_backtest.json").write_text(json.dumps({"source_run_dir": str(child)}))
    url = "/api/reports?source=backtest"
    assert client.get(url).json()["total"] == 1
    (child / "artifacts/metrics.csv").write_text("total_return,sharpe\n1,0\n")
    page = client.get(url).json()
    assert {r["variant"]: r["total_return"] for r in page["items"]} == {"": 0, "variant": 1}


def test_uncommitted_broker_credentials_are_incomplete(client, tmp_path):
    entry = dict(id="demo", profile_id="alpaca-paper-sdk", binding_revision="pending-" + "a" * 32)
    (tmp_path / "connections.json").write_text(json.dumps({"connections": [entry]}))
    checks = client.get("/api/setup/status").json()["checks"]
    assert next(r for r in checks if r["capability"] == "broker")["state"] == "incomplete"


def test_sector_cache_never_mutates_a_report(client):
    import hashlib
    from backtest.run_card import _list_artifacts

    path = _run("sectors")
    files = path / "artifacts"
    (files / "positions.csv").write_text("timestamp,AAPL.US\n2026-01-02,1\n")
    cache = files / "sector_map.json"
    cache.write_text('{"symbols":{}}')
    (files / ".sector_map.123.456.tmp").write_text("working")
    manifest = _list_artifacts(path)
    assert not any("sector_map" in item["path"] for item in manifest)
    manifest.append({"path": "artifacts/sector_map.json", "sha256": hashlib.sha256(cache.read_bytes()).hexdigest()})
    (path / "run_card.json").write_text(json.dumps({"artifacts": manifest}))
    url = "/api/reports?source=backtest"
    before, = client.get(url).json()["items"]
    sectors = "/runs/sectors/positions/sectors"
    assert "AAPL.US" in client.get(sectors, params={"refresh": 1}).json()["symbols"]
    assert cache.read_text() == '{"symbols":{}}'
    assert "resolved_at" not in client.get(sectors, params={"version": before["version"]}).json()
    assert client.get(url).json()["items"] == [before]


def test_legacy_archive_keeps_prices_and_original_prompt_discoverable(client):
    from src.tools.backtest_runs_tool import _backtests_of

    parent = _run("archived")
    child = _run("archived/variant")
    for path in (parent, child):
        (path / "run_card.json").write_text('{"backtest":{"codes":["AAPL.US"]}}')
    (parent / ".archived_backtest.json").write_text(json.dumps({"source_run_dir": str(child)}))
    url = "/api/reports?source=backtest"
    assert client.get(url).json()["total"] == 1
    prices = parent / "artifacts/price_series.csv"
    prices.write_text("timestamp,code,open,high,low,close,volume\n2026-01-02,AAPL.US,100,103,99,102,12\n")
    assert client.get(url).json()["total"] == 2
    assert {row["name"] for row in _backtests_of(parent)} == {".", "variant"}
    (child / "artifacts/price_series.csv").write_bytes(prices.read_bytes())
    assert client.get(url).json()["total"] == 1
    (parent / "req.json").write_text('{"prompt":"Test a special strategy"}')
    found, = client.get(url + "&search=special").json()["items"]
    assert found["variant"] == ""


def test_verified_archive_prefers_turn_with_original_prompt_and_resolves_root_alias(client, tmp_path, monkeypatch):
    from src.config.accessor import get_env_config
    from src.product.tool_results import _archive_backtest_result
    from src.tools.path_utils import FileRoots
    from tests.test_backtest_runs_tool import _turn

    root = api_server.RUNS_DIR.resolve()
    parent = _turn(root, "turn", subs=("AAPL.US",))
    child = parent / "AAPL.US"
    roots = FileRoots.from_config(get_env_config().api)
    assert _archive_backtest_result(json.dumps({"run_dir": str(child)}), str(parent), roots=roots)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path.resolve(), target_is_directory=True)
    for base in (root, alias / "runs"):
        monkeypatch.setattr(api_server, "RUNS_DIR", base)
        page = client.get("/api/reports?source=backtest").json()
        assert [(row["variant"], row["prompt"]) for row in page["items"]] == [("", "compare")]
        assert client.get("/api/reports?source=backtest&search=compare").json()["total"] == 1
    from tests.test_backtest_runs_tool import _write_backtest

    _write_backtest(parent / "baseline")
    assert client.get("/api/reports?source=backtest&search=compare").json()["total"] == 2
    result = client.get("/api/reports?source=backtest&search=AAPL.US").json()
    assert result["total"] == 1 and "_aliases" not in result["items"][0]
    (parent / "artifacts/metrics.csv").write_text("changed")
    page = client.get("/api/reports?source=backtest").json()
    assert {row["variant"] for row in page["items"]} == {"AAPL.US", "baseline"}


@pytest.mark.parametrize("parent_status", ["unknown", "failed", "success"])
def test_archive_keeps_child_verdict_and_card_time(client, parent_status):
    import os
    from datetime import datetime
    from src.config.accessor import get_env_config
    from src.product.tool_results import _archive_backtest_result
    from src.tools.path_utils import FileRoots
    from tests.test_backtest_runs_tool import _turn

    parent = _turn(api_server.RUNS_DIR.resolve(), "20210202_235900_3", subs=("AAPL.US",))
    child = parent / "AAPL.US"
    (child / "state.json").write_text('{"status":"success"}')
    (parent / "state.json").write_text(json.dumps({"status": parent_status}))
    card = child / "run_card.json"
    generated = "2021-02-03T10:11:12.765432Z"
    card.write_text(json.dumps({**json.loads(card.read_text()), "generated_at": generated}))
    roots = FileRoots.from_config(get_env_config().api)
    assert _archive_backtest_result(json.dumps({"run_dir": str(child)}), str(parent), roots=roots)
    os.utime(child, (10, 10))
    url = "/api/reports?source=backtest"
    row, = client.get(url).json()["items"]
    assert row["variant"] == ("" if parent_status == "success" else "AAPL.US")
    assert row["status"] == "success"
    stamp = datetime.fromisoformat(generated).timestamp()
    assert datetime.fromisoformat(row["created_at"]).timestamp() == stamp
    assert client.get(url, params=dict(search="compare", status="success", since=stamp, until=stamp+1)).json()["total"] == 1
    detail = client.get(f"/runs/{parent.name}", params=dict(variant=row["variant"], version=row["version"]))
    assert detail.json()["status"] == "success"


@pytest.mark.parametrize("variant", ["均线", "buy and hold", "personal-alpha"])
def test_named_variant_round_trip(client, variant):
    from urllib.parse import unquote
    from tests.test_backtest_runs_tool import _turn

    parent = _turn(api_server.RUNS_DIR.resolve(), "turn", subs=(variant,))
    row, = client.get("/api/reports?source=backtest").json()["items"]
    assert row["variant"] == variant
    filtered = client.get("/api/reports", params={"search": f"turn / {variant}"}).json()
    assert filtered["items"] == [row]
    params = dict(variant=variant, version=row["version"])
    assert client.get("/runs/turn", params=params).status_code == 200
    download = client.get("/api/reports/backtest/turn/export", params={**params, "part": "metrics"})
    assert download.content == (parent / variant / "artifacts/metrics.csv").read_bytes()
    assert variant in unquote(download.headers["Content-Disposition"])


def test_setup_distinguishes_missing_sdk_credentials_from_saved_connection(client, monkeypatch):
    from src.setup_status import _broker
    from src.trading.connections import ConnectionStore
    from src.trading.connectors.alpaca import sdk

    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: False)
    monkeypatch.setattr(sdk, "load_config", lambda: sdk.AlpacaConfig())
    ConnectionStore().create("paper", "alpaca-paper-sdk", "Paper")
    assert _broker()[0] == "incomplete"
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: True)
    assert _broker()[0] == "configured"
    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: False)
    monkeypatch.setattr(sdk, "load_config", lambda: sdk.AlpacaConfig(api_key="synthetic", secret_key="test"))
    assert _broker()[0] == "configured"


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_encoded_card_never_exposes_undeclared_artifacts(client, encoding):
    import hashlib

    path = _run("windows", "total_return,sharpe\n0.75,9\n")
    (path / "artifacts/trades.csv").write_text("symbol\nWRONG\n")
    equity = path / "artifacts/equity.csv"
    card = {"backtest": {"codes": ["AAPL.US"]}, "artifacts": [
        {"path": "artifacts/equity.csv", "sha256": hashlib.sha256(equity.read_bytes()).hexdigest()}
    ]}
    (path / "run_card.json").write_text(json.dumps(card), encoding=encoding)
    row, = client.get("/api/reports?source=backtest").json()["items"]
    assert row["parts"] == ["equity"] and row["total_return"] is None
    assert row["codes"] == ["AAPL.US"]
    response = client.get("/runs/windows", params=dict(version=row["version"], report_sha256=row["report_sha256"],
                                                       chart_payload="summary"))
    assert response.status_code == 200
    assert not response.json().get("artifacts_metrics_csv")
    assert not response.json().get("artifacts_trades_csv")


@pytest.mark.parametrize("endpoint", ["", "/code", "/factor", "/attribution", "/positions/sectors"])
def test_project_report_pin_covers_lazy_reads_and_replacement(client, monkeypatch, endpoint):
    from hashlib import sha256
    from pathlib import Path
    from backtest.run_card import _list_artifacts
    from src.api import runs_routes, attribution_routes

    root = _run("investigation")
    (root / "code").mkdir()
    source = root / "code/signal_engine.py"
    source.write_text("original = True")
    card = root / "run_card.json"
    manifest = _list_artifacts(root)
    card.write_text(json.dumps({"artifacts": manifest}))
    params = {"report_sha256": sha256(card.read_bytes()).hexdigest()}
    url = "/runs/investigation" + endpoint
    assert client.get(url, params=params).status_code == 200

    def replace():
        card.write_text(json.dumps({"artifacts": manifest, "revision": 2}))

    if endpoint == "/code":
        read = Path.read_text

        def switch(path, *args, **kwargs):
            if path == source:
                replace()
            return read(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", switch)
    else:
        module, name = {
            "": (runs_routes, "_render_run_result"),
            "/factor": (runs_routes, "_scan_factor_results"),
            "/attribution": (attribution_routes, "_build_attribution_payload"),
            "/positions/sectors": (runs_routes, "_build_positions_sector_map"),
        }[endpoint]
        original = getattr(module, name)

        def switch(*args, **kwargs):
            replace()
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, switch)
    assert client.get(url, params=params).status_code == 409
    assert client.get(url, params=params).status_code == 409


def test_report_code_ignores_unlisted_source(client):
    from hashlib import sha256

    root = _run("partial")
    (root / "code").mkdir()
    (root / "code/signal_engine.py").write_text("unrelated = True")
    card = root / "run_card.json"
    card.write_text('{"artifacts":[]}')
    pin = sha256(card.read_bytes()).hexdigest()
    assert client.get("/runs/partial/code", params={"report_sha256": pin}).json() == {}
    card.write_text("{}")
    assert client.get("/runs/partial/code").json() == {"signal_engine.py": "unrelated = True"}


def test_desk_lead_report_search_by_visible_title_and_definition_id(client):
    from src.run_store.models import SwarmRun
    from src.run_store.store import SwarmStore, swarm_runs_root

    desk = SwarmStore(swarm_runs_root())
    desk.create_run(SwarmRun(
        id="energy", kind="desk", status="completed", preset_name="builtin/commodity_research_team",
        created_at="2026-03-01T10:00:00Z", completed_at="2026-03-01T11:00:00Z",
    ))
    directory = desk.run_dir("energy")
    (directory / "lead.json").write_text(json.dumps({"title": "Commodity research team"}))
    (directory / "lead-report.md").write_text("Published")
    for search in ("commodity research", "commodity_research_team"):
        row, = client.get("/api/reports", params={"source": "desk", "search": search}).json()["items"]
        assert row["prompt"] == "Commodity research team"
        response = client.get("/api/reports/desk/energy/export", params={"part": "markdown", "version": row["version"]})
        assert response.content == b"Published"


def test_completed_filter_includes_successful_runs_and_agent_reports(client, tmp_path):
    from src.tools.report_artifacts import publish_pdf

    run = _run("study-test")
    (run / "state.json").write_text('{"status":"success"}')
    pdf = tmp_path / "test.pdf"
    pdf.write_bytes(b"%PDF-1.4\nfixture")
    publish_pdf(pdf)
    page = client.get("/api/reports", params={"status": "completed"}).json()
    assert page["errors"] == []
    assert page["statuses"] == ["completed"]
    assert {row["source"]: row["status"] for row in page["items"]} == {"backtest": "success", "agent": "completed"}


def test_duplicate_manifest_keys_invalidate_index_and_download(client):
    import hashlib

    run = _run("ambiguous")
    card = run / "run_card.json"
    digest = hashlib.sha256((run / "artifacts/metrics.csv").read_bytes()).hexdigest()
    original = json.dumps({"artifacts": [{"path": "artifacts/metrics.csv", "sha256": digest}]})
    card.write_text(original)
    url = "/api/reports?source=backtest"
    row, = client.get(url).json()["items"]
    card.write_text('{"artifacts": [],' + original[1:])
    page = client.get(url).json()
    assert not page["items"] and "backtest" in page["errors"]
    assert client.get("/api/reports/backtest/ambiguous/export",
                      params={"part": "metrics", "version": row["version"]}).status_code in (404, 409)
    card.write_text(original)
    assert client.get(url).json()["items"][0]["version"] == row["version"]


def _without_bindings(snapshot):
    from copy import deepcopy

    result = deepcopy(snapshot)
    for account in result["accounts"]:
        account.pop("binding_key", None)
    return result


def test_same_connection_id_cannot_open_previous_account_reports(tmp_path):
    from dataclasses import replace

    service, _ = _pinned_service(tmp_path, "300")
    snapshot = service.refresh()
    sid = snapshot["snapshot_id"]
    assert service.export_csv(sid)
    assert any(row[0] == sid for row in service.report_history())
    registry = service.settings_store.connection_store
    registry.save(replace(registry.get("ibkr"), endpoint={"host": "localhost", "port": 4002}))
    assert service.latest() is None
    assert service.analysis_context(snapshot_id=sid) is None
    assert service.export_csv(sid) == ""
    assert not list(service.report_history())
    assert "bindings" not in snapshot

def test_changing_vault_credentials_retires_report_scope_without_exposing_values(tmp_path, monkeypatch):
    service, _ = _pinned_service(tmp_path, "300")
    registry = service.settings_store.connection_store
    sid = service.refresh()["snapshot_id"]

    def save(key, values):
        assert registry.get(key).credentials_pending
        assert service.snapshot_by_id(sid) is None

    monkeypatch.setattr(registry.credentials, "save", save)
    registry.save_credentials(registry.get("binance"), {"api_key": "synthetic-value", "api_secret": "synthetic-secret"})
    assert not registry.get("binance").credentials_pending
    assert "binding_revision" not in registry.get("binance").to_dict()
    assert "synthetic-value" not in registry.path.read_text()
    assert service.snapshot_by_id(sid) is None
    assert not list(service.report_history())


def test_setup_tracks_complete_vault_writes_without_reading_secrets(client, monkeypatch):
    from src.setup_status import _broker
    from src.trading.connections import ConnectionStore
    from src.trading.connectors.alpaca import sdk
    from src.trading.credentials import CredentialStore
    from tests.test_connection_routes import _MemoryCredentials

    monkeypatch.setattr(sdk.tap_forward, "tap_enabled", lambda: False)
    monkeypatch.setattr(sdk, "load_config", lambda: sdk.AlpacaConfig())
    vault = _MemoryCredentials()
    store = ConnectionStore(credential_store=CredentialStore(vault))
    original = store.create("paper", "alpaca-paper-sdk", "Paper")
    store.save_credentials(store.get("paper"), {"api_key": "example"})
    assert _broker()[0] == "incomplete"
    store.save_credentials(store.get("paper"), {"secret_key": "example"})
    with monkeypatch.context() as patch:
        patch.setattr(CredentialStore, "backend", property(lambda self: pytest.fail("setup opened the vault")))
        assert _broker() == ("configured", "readonly_connection_saved")
    with pytest.raises(ValueError, match="Connection changed"):
        store.save(original)
    with pytest.raises(ValueError, match="Connection changed"):
        store.save_credentials(original, {"api_key": "stale"})
    assert store.get("paper").vault_bound
    assert "binding_revision" not in store.get("paper").to_dict()
    assert "example" not in store.path.read_text()

    def interrupted(*args):
        raise RuntimeError("write interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(vault, "set_password", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            store.save_credentials(store.get("paper"), {"api_key": "replacement"})
    assert _broker()[0] == "incomplete"
    with pytest.raises(ValueError, match="required fields"):
        store.save_credentials(store.get("paper"), {"secret_key": "example"})
    store.save_credentials(store.get("paper"), {"api_key": "replacement", "secret_key": "example"})
    assert _broker()[0] == "configured"


def test_vault_outage_does_not_switch_accounts(client, monkeypatch):
    from src.trading.connections import ConnectionStore
    from src.trading.connectors.alpaca import sdk
    from src.trading.credentials import CredentialStore
    from src.trading.profiles import profile_by_id
    from src.trading.service import _sdk_config
    from tests.test_connection_routes import _MemoryCredentials

    store = ConnectionStore(credential_store=CredentialStore(_MemoryCredentials()))
    store.create("paper", "alpaca-paper-sdk", "Paper")
    profile = profile_by_id("alpaca-paper-sdk")
    monkeypatch.setattr(sdk, "build_config", lambda *args: "legacy")
    monkeypatch.setattr(CredentialStore, "load", lambda *args: {})
    assert _sdk_config(profile, sdk, {"connection_id": "paper"}) == "legacy"
    store.save_credentials(store.get("paper"), {"api_key": "example", "secret_key": "example"})
    with pytest.raises(ValueError, match="Unlock"):
        _sdk_config(profile, sdk, {"connection_id": "paper"})

    def unavailable(*args):
        raise RuntimeError("vault offline")

    monkeypatch.setattr(CredentialStore, "load", unavailable)
    with pytest.raises(ValueError, match="Unlock"):
        _sdk_config(profile, sdk, {"connection_id": "paper"})


def test_unbound_latest_snapshot_is_retired_on_vault_change(tmp_path, monkeypatch):
    service, _ = _pinned_service(tmp_path, "300")
    snapshot = service.refresh()
    legacy = dict(_without_bindings(snapshot), snapshot_id="old-snapshot", created_at="2099-01-01T00:00:00+00:00")
    service.store.save_snapshot(legacy)
    assert service.latest() is None
    assert not service.export_csv()
    assert service.recover_legacy("old-snapshot", lambda *_: True)
    assert service.latest()["snapshot_id"] == "old-snapshot"
    assert service.export_csv()
    registry = service.settings_store.connection_store
    monkeypatch.setattr(registry.credentials, "save", lambda *args: None)
    registry.save_credentials(registry.get("binance"), {"api_key": "example", "api_secret": "example"})
    assert service.latest() is None
    assert service.export_csv() == ""
    assert service.store.get("old-snapshot") == legacy


def test_legacy_recovery_preserves_exact_snapshot_and_all_read_paths(client, tmp_path, monkeypatch):
    from dataclasses import replace
    from src.reports import catalog

    service, _ = _pinned_service(tmp_path, "300")
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: service)
    monkeypatch.setattr(catalog, "_portfolio_service", lambda: service)
    original = service.refresh()
    legacy = dict(_without_bindings(original), snapshot_id="legacy", created_at="2099-01-01T00:00:00+00:00")
    service.store.save_snapshot(legacy)
    export = "/api/portfolio/export.csv"
    analysis = "/api/portfolio/analysis-context"
    exact = {"snapshot_id": "legacy"}
    report = "/api/reports/portfolio/legacy/export?part=positions&version=legacy"

    def assert_hidden():
        assert client.get("/api/portfolio").json()["snapshot"] is None
        for path in (export, analysis):
            assert client.get(path).status_code == 404
            assert client.get(path, params=exact).status_code == 404
        assert client.get(report).status_code == 404
        assert all(row["id"] != "legacy" for row in client.get("/api/portfolio/history").json()["history"])
        assert not any(row[0] == "legacy" for row in service.report_history())
        assert service.store.get("legacy") == legacy

    assert_hidden()
    # A later capture without the original login binding breaks the series.
    assert service.history(limit=1) == []
    assert service.recover_legacy("legacy", lambda *_: False) is False
    assert_hidden()
    assert service.recover_legacy("legacy", lambda *_: True)
    assert service.store.get("legacy") == legacy
    assert client.get("/api/portfolio").json()["snapshot"]["snapshot_id"] == "legacy"
    pinned = client.get(export, params=exact)
    assert pinned.status_code == 200 and "AAPL" in pinned.text
    assert pinned.content == client.get(export).content == client.get(report).content
    assert client.get(analysis, params=exact).json()["context"]["snapshot_id"] == "legacy"
    for url in ("/api/portfolio", "/api/portfolio/history", analysis, export):
        assert "no-store" in client.get(url).headers["Cache-Control"]
    assert service.history(limit=1)[0]["id"] == "legacy"
    registry = service.settings_store.connection_store
    old = registry.get("ibkr")
    changed = registry.save(replace(old, endpoint={"host": "localhost", "port": 4002}))
    assert_hidden()
    assert not service.history()
    registry.save(replace(changed, endpoint=old.endpoint))
    assert_hidden()
    assert not service.history()
    with pytest.raises(ValueError):
        service.recover_legacy("legacy", lambda *_: True)


def test_recovery_refuses_changed_sources_and_replaced_snapshot(tmp_path):
    from dataclasses import replace

    service, _ = _pinned_service(tmp_path, "300")
    original = service.refresh()
    legacy = dict(_without_bindings(original), snapshot_id="old")
    service.store.save_snapshot(legacy)
    registry = service.settings_store.connection_store

    def changed(*args):
        registry.save(replace(registry.get("ibkr"), endpoint={"host": "localhost", "port": 4002}))
        return True

    with pytest.raises(ValueError, match="changed"):
        service.recover_legacy("old", changed)
    with pytest.raises(ValueError):
        service.recover_legacy("old", lambda *_: True)
    assert service.store.report_scope("old") is None
    with pytest.raises(ValueError):
        service.store.bind_legacy(dict(legacy, complete=False), {})
    assert service.store.get("old") == legacy
    assert service.latest() is None and not service.export_csv()
    assert not service.history()


def test_recovery_is_local_interactive_and_one_snapshot_at_a_time(tmp_path, monkeypatch):
    from cli.commands import common, portfolio
    from types import SimpleNamespace

    service, _ = _pinned_service(tmp_path, "300")
    original = service.refresh()
    for key in ("first", "second"):
        service.store.save_snapshot(dict(_without_bindings(original), snapshot_id=key))
    monkeypatch.setattr(portfolio, "_portfolio_service", lambda: service)
    tty = SimpleNamespace(isatty=lambda: False)
    monkeypatch.setattr(common, "sys", SimpleNamespace(stdin=tty, stdout=tty))
    assert portfolio._recover_portfolio_snapshot() == common.EXIT_USAGE_ERROR
    tty.isatty = lambda: True
    monkeypatch.setattr(common.Prompt, "ask", lambda *args, **kw: "first")
    monkeypatch.setattr(common.Confirm, "ask", lambda *args, **kw: True)
    assert portfolio._recover_portfolio_snapshot() == common.EXIT_SUCCESS
    assert service.snapshot_by_id("first")
    assert service.snapshot_by_id("second") is None
    with pytest.raises(ValueError):
        service.store.bind_legacy(service.store.get("first"), {})


def test_chart_compares_the_same_sources_but_keeps_authorized_individual_reports(tmp_path):
    from dataclasses import replace

    service, _ = _pinned_service(tmp_path, "300")
    all_sources = service.settings_store.load()
    service.settings_store.save(replace(all_sources, sources=all_sources.sources[:1]))
    first = service.refresh()["snapshot_id"]
    assert [row["id"] for row in service.history()] == [first]
    service.settings_store.save(all_sources)
    assert service.history() == []
    assert service.export_csv(first)
    second = service.refresh()["snapshot_id"]
    assert [row["id"] for row in service.history()] == [second]
    assert {row[0] for row in service.report_history()} == {first, second}


@pytest.mark.parametrize("route", ["ibkr", "binance", "longbridge"])
def test_fallback_account_change_revokes_all_portfolio_reads(tmp_path, monkeypatch, route):
    from src.trading.connectors.ibkr import local
    from src.trading.connectors.binance import sdk
    from src.trading.connectors.longbridge import credentials

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))

    def configure(label):
        if route == "ibkr":
            local.save_config(local.IBKRLocalConfig(profile="live-readonly", host=label + ".example",
                                                   account=label, port=7496 if label == "old" else 4002))
        elif route == "binance":
            monkeypatch.setattr(sdk, "config_path", lambda: tmp_path / "binance.json")
            sdk.config_path().write_text(json.dumps({"api_key": label}))
        else:
            monkeypatch.setattr(credentials, "_environment_values", lambda: {"access_token": label})

    monkeypatch.setattr(local, "config_path", lambda: tmp_path / "ibkr-local.json")
    configure("old")
    service, _ = _pinned_service(tmp_path, "300")
    original = service.refresh()
    sid = original["snapshot_id"]
    assert service.latest() and "AAPL" in service.export_csv() and service.history()
    assert "old" not in json.dumps(service.store.report_scope(sid))
    configure("replacement")
    assert service.latest() is None
    assert not service.export_csv() and not service.export_csv(sid)
    assert service.analysis_context(snapshot_id=sid) is None
    assert not service.history() and not list(service.report_history())
    assert service.store.get(sid) == original
    if route != "longbridge":
        service.store.save_snapshot(dict(_without_bindings(original), snapshot_id="unbound-before-edit",
                                         created_at="2000-01-01T00:00:00+00:00"))
        with pytest.raises(ValueError, match="cannot be verified"):
            service.recover_legacy("unbound-before-edit", lambda *_: True)
        configure("old")
        assert service.snapshot_by_id(sid) is None


def test_upgrade_registry_only_digest_requires_exact_match_and_owner_confirmation(tmp_path):
    import hashlib
    from dataclasses import replace

    service, _ = _pinned_service(tmp_path, "300")
    original = service.refresh()
    registry = service.settings_store.connection_store
    old = {}
    for source in service.settings_store.load().sources:
        c = registry.get(source.id)
        identity = [c.profile_id, c.created_at, c.account_ref, c.endpoint, c.credential_ref, c.binding_revision]
        old[c.id] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    legacy = dict(_without_bindings(original), snapshot_id="pre-route")
    service.store.save_snapshot(legacy)
    service.store.bind_legacy(legacy, old)
    assert list(service.recovery_candidates()) == [("pre-route", original["created_at"])]
    assert not service.snapshot_by_id("pre-route")
    assert not service.recover_legacy("pre-route", lambda *_: False)
    assert service.store.report_scope("pre-route") == old
    assert service.recover_legacy("pre-route", lambda *_: True)
    assert service.snapshot_by_id("pre-route") == legacy
    assert not list(service.recovery_candidates())
    with pytest.raises(ValueError):
        service.recover_legacy("pre-route", lambda *_: True)
    with pytest.raises(ValueError):
        service.store.bind_legacy(legacy, old, previous=old)

    retired = dict(_without_bindings(original), snapshot_id="retired")
    service.store.save_snapshot(retired)
    service.store.bind_legacy(retired, old)
    registry.save(replace(registry.get("ibkr"), endpoint={"host": "changed.example", "port": 4002}))
    assert not list(service.recovery_candidates())
    with pytest.raises(ValueError, match="changed"):
        service.recover_legacy("retired", lambda *_: True)
    assert service.store.report_scope("retired") == old


def test_catalog_keeps_evaluation_separate_from_observed_bars(client):
    path = _run("periods")
    (path / "config.json").write_text(json.dumps({
        "start_date": "2024-11-01", "evaluation_start_date": "2025-01-01", "end_date": "2025-01-05",
    }))
    (path / "artifacts" / "equity.csv").write_text(
        "timestamp,equity\n2025-01-02,95\n2025-01-03,101\n"
    )
    row, = client.get("/api/reports?source=backtest").json()["items"]
    assert row["evaluation_start_date"] == "2025-01-01"
    assert row["observed_period"] == ["2025-01-02", "2025-01-03"]


def test_detached_comparison_preserves_original_run_and_each_report(client):
    from src.product.tool_results import _archive_backtest_result
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from tests.test_backtest_runs_tool import _write_backtest
    import hashlib

    roots = FileRoots.from_config(get_env_config().api)
    root = api_server.RUNS_DIR
    runs = {"original": 0.0596949, "original_baostock": 0.0606986}
    for name, value in runs.items():
        run = root / name
        _write_backtest(run)
        (run / "state.json").write_text('{"status":"success"}')
        metrics = run / "artifacts/metrics.csv"
        metrics.write_text("final_value,total_return,annual_return,max_drawdown,sharpe,win_rate,trade_count\n"
                           f"{100 * (1+value)},{value},{value},-0.1,1.25,0.5,2\n")
        card = json.loads((run / "run_card.json").read_text())
        card["artifacts"][0]["sha256"] = hashlib.sha256(metrics.read_bytes()).hexdigest()
        card["metrics"]["total_return"] = value
        (run / "run_card.json").write_text(json.dumps(card))
    result = json.dumps({"run_dir": str(root / "original_baostock")})
    assert not _archive_backtest_result(result, str(root / "original"), roots=roots)
    assert not (root / "original" / ".archived_backtest.json").exists()
    for name, value in runs.items():
        data = client.get(f"/runs/{name}").json()
        assert data["metrics"]["total_return"] == pytest.approx(value)
        assert json.loads((root / name / "run_card.json").read_text())["metrics"]["total_return"] == value


@pytest.mark.parametrize("changed", ["artifacts/metrics.csv", "run_card.json", ".archived_backtest.json"])
def test_detached_archive_stops_after_native_rerun_or_invalid_manifest(client, changed):
    from src.config.accessor import get_env_config
    from src.product.tool_results import _archive_backtest_result
    from src.tools.path_utils import FileRoots
    from tests.test_backtest_runs_tool import _write_backtest

    roots = FileRoots.from_config(get_env_config().api)
    target = api_server.RUNS_DIR / "mirror"
    child = api_server.RUNS_DIR / "comparison"
    _write_backtest(child)
    result = json.dumps({"run_dir": str(child)})
    assert _archive_backtest_result(result, str(target), roots=roots)
    (target / changed).write_text("changed")
    assert not _archive_backtest_result(result, str(target), roots=roots)
    assert (target / changed).read_text() == "changed"
