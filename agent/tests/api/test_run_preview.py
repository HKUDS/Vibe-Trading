"""Tests for GET /runs/{run_id}/preview.

The chat history asks for a preview of every assistant turn, and every turn
owns a run directory, so the route must stay cheap for plain replies and must
never pull chart payloads for backtests.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api_server
from src import ui_services
from src.api import run_artifacts, runs_routes

BACKTEST_RUN = "run_backtest"
CHAT_RUN = "run_chat"
METRICS_CSV = (
    "final_value,total_return,annual_return,max_drawdown,sharpe,win_rate,trade_count\n"
    "112000,0.12,0.05,-0.08,1.3,0.55,42\n"
)


def _write_backtest_run(
    run_dir: Path, symbols: int, bars: int, equity_rows: int
) -> None:
    artifacts = run_dir / "artifacts"
    artifacts.mkdir(parents=True)
    (run_dir / "state.json").write_text('{"status": "success"}\n', encoding="utf-8")
    (artifacts / "metrics.csv").write_text(METRICS_CSV, encoding="utf-8")
    start = date(2020, 1, 1)
    days = [
        (start + timedelta(days=i)).isoformat() for i in range(max(bars, equity_rows))
    ]
    for n in range(symbols):
        rows = ["trade_date,open,high,low,close,volume"]
        rows += [f"{day},10,11,9,10.5,1000" for day in days[:bars]]
        (artifacts / f"ohlcv_S{n:03d}.csv").write_text(
            "\n".join(rows) + "\n", encoding="utf-8"
        )
    equity = ["timestamp,equity,drawdown"]
    equity += [f"{day},{100000 + i},0" for i, day in enumerate(days[:equity_rows])]
    (artifacts / "equity.csv").write_text("\n".join(equity) + "\n", encoding="utf-8")
    (artifacts / "trades.csv").write_text(
        "timestamp,code,side,price,qty\n2020-01-02,S000,BUY,10,100\n", encoding="utf-8"
    )


def _write_chat_run(run_dir: Path) -> None:
    artifacts = run_dir / "artifacts"
    artifacts.mkdir(parents=True)
    (run_dir / "state.json").write_text('{"status": "success"}\n', encoding="utf-8")
    (run_dir / "llm_usage.json").write_text('{"input_tokens": 10}\n', encoding="utf-8")
    (artifacts / "grounding_evidence.json").write_text(
        '{"items": []}\n', encoding="utf-8"
    )


@pytest.fixture(scope="module")
def runs_root(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("preview") / "runs"
    _write_backtest_run(root / BACKTEST_RUN, symbols=40, bars=500, equity_rows=1200)
    _write_chat_run(root / CHAT_RUN)
    return root


@pytest.fixture
def client(runs_root: Path, monkeypatch) -> TestClient:
    monkeypatch.setattr(api_server, "RUNS_DIR", runs_root)
    return TestClient(api_server.app, client=("127.0.0.1", 50000))


def test_backtest_preview_matches_full_response(
    client: TestClient, runs_root: Path
) -> None:
    full = api_server._build_response_from_run_dir(
        runs_root / BACKTEST_RUN, elapsed=0.0
    ).model_dump(mode="json")

    response = client.get(f"/runs/{BACKTEST_RUN}/preview")

    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"metrics", "equity_curve", "report_worthy"}
    assert payload["report_worthy"] is True
    assert payload["metrics"] == full["metrics"]
    assert payload["equity_curve"] == full["equity_curve"]
    assert len(payload["equity_curve"]) == run_artifacts.EQUITY_CURVE_MAX_POINTS
    assert payload["equity_curve"][0]["equity"] == "100000"
    assert payload["equity_curve"][-1]["equity"] == "101199"


def test_preview_preserves_recorded_benchmark_and_gaps(client: TestClient, runs_root: Path) -> None:
    run = runs_root / "run_benchmark"
    _write_backtest_run(run, symbols=1, bars=3, equity_rows=3)
    (run / "artifacts" / "equity.csv").write_text(
        "timestamp,equity,drawdown,benchmark_equity\n"
        "2020-01-01,100,0,99\n2020-01-02,101,0,\n2020-01-03,102,0,103\n",
        encoding="utf-8",
    )
    response = client.get("/runs/run_benchmark/preview")
    assert response.status_code == 200
    assert [row["benchmark_equity"] for row in response.json()["equity_curve"]] == ["99", "", "103"]
    assert "benchmark_equity" not in run_artifacts.equity_curve_from_rows([{"equity": "1"}])[0]


def test_backtest_preview_is_a_small_fraction_of_the_full_response(
    client: TestClient,
) -> None:
    full = client.get(f"/runs/{BACKTEST_RUN}")
    preview = client.get(f"/runs/{BACKTEST_RUN}/preview")

    assert full.status_code == preview.status_code == 200
    assert len(preview.content) < 64 * 1024
    assert len(preview.content) * 50 < len(full.content)


def test_preview_never_builds_chart_payloads(client: TestClient, monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise AssertionError("preview loaded chart payloads")

    monkeypatch.setattr(ui_services, "build_run_analysis", fail)
    monkeypatch.setattr(ui_services, "load_price_series", fail)
    monkeypatch.setattr(ui_services, "reconstruct_price_series", fail)

    response = client.get(f"/runs/{BACKTEST_RUN}/preview")

    assert response.status_code == 200
    assert response.json()["report_worthy"] is True


def test_chat_turn_preview_reads_no_csv(client: TestClient, monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise AssertionError("chat-turn preview opened a CSV")

    monkeypatch.setattr(run_artifacts, "load_csv_records", fail)

    response = client.get(f"/runs/{CHAT_RUN}/preview")

    assert response.status_code == 200
    assert response.json() == {
        "metrics": None,
        "equity_curve": [],
        "report_worthy": False,
    }


def test_preview_is_rendered_in_threadpool(client: TestClient, offloaded: list) -> None:
    response = client.get(f"/runs/{CHAT_RUN}/preview")

    assert response.status_code == 200
    assert runs_routes._render_run_preview in offloaded


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        (
            lambda d: (d / "run_card.json").write_text(
                json.dumps({"metrics": {"sharpe": 1}})
            ),
            True,
        ),
        (lambda d: (d / "run_card.json").write_text("{}"), False),
        (
            lambda d: (d / "artifacts" / "ohlcv_AAPL.csv").write_text(
                "trade_date,close\n"
            ),
            True,
        ),
        (
            lambda d: (d / "artifacts" / "price_series.csv").write_text(
                "timestamp,code\n"
            ),
            True,
        ),
        (lambda d: (d / "artifacts" / "strategy.pine").write_text("//"), True),
        (lambda d: (d / "artifacts" / "VALIDATION.JSON").write_text("{}"), True),
        (lambda d: (d / "artifacts" / "notes.txt").write_text("x"), False),
    ],
)
def test_report_worthy_rules(tmp_path: Path, setup, expected: bool) -> None:
    run_dir = tmp_path / "run"
    (run_dir / "artifacts").mkdir(parents=True)
    setup(run_dir)

    assert run_artifacts.build_run_preview(run_dir)["report_worthy"] is expected


def test_metrics_without_required_fields_stay_empty(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    (run_dir / "artifacts").mkdir(parents=True)
    (run_dir / "artifacts" / "metrics.csv").write_text(
        "final_value\n100\n", encoding="utf-8"
    )

    preview = run_artifacts.build_run_preview(run_dir)

    assert preview["metrics"] is None
    assert preview["report_worthy"] is True


def test_preview_missing_run_is_404(client: TestClient) -> None:
    response = client.get("/runs/run_missing/preview")

    assert response.status_code == 404


def test_preview_rejects_invalid_run_id(client: TestClient) -> None:
    response = client.get("/runs/foo.bar/preview")

    assert response.status_code == 400


@pytest.mark.parametrize(
    "path", ["/preview", "?chart_payload=summary", "?chart_symbol=S000", ""]
)
def test_infinite_annual_return_is_served_as_null(
    tmp_path: Path, monkeypatch, path: str
) -> None:
    # calc_metrics reports an explosive annualized return as inf, and the
    # backtest writes it to metrics.csv as is.
    runs = tmp_path / "runs"
    _write_backtest_run(runs / BACKTEST_RUN, symbols=1, bars=3, equity_rows=3)
    (runs / BACKTEST_RUN / "artifacts" / "metrics.csv").write_text(
        METRICS_CSV.replace("0.05", "inf"), encoding="utf-8"
    )
    monkeypatch.setattr(api_server, "RUNS_DIR", runs)
    client = TestClient(
        api_server.app, client=("127.0.0.1", 50000), raise_server_exceptions=False
    )

    response = client.get(f"/runs/{BACKTEST_RUN}{path}")

    assert response.status_code == 200
    metrics = response.json()["metrics"]
    assert metrics["annual_return"] is None
    assert metrics["total_return"] == 0.12


def test_personal_report_cannot_bypass_ledger_checks_without_a_pin(tmp_path, monkeypatch):
    from hashlib import sha256

    from src.paper.ledger import encode
    from src.personal.experiment import _publish_card

    monkeypatch.setattr(api_server, "RUNS_DIR", tmp_path)
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    run = "personal-" + "c" * 32
    root = tmp_path / run
    path = f"/runs/{run}"
    out = root / "artifacts"
    out.mkdir(parents=True)
    (root / "code").mkdir()
    (root / "code/signal_engine.py").write_text("# simulated strategy")
    # Code-only imports do not have a published report.
    assert client.get(path + "/code").status_code == 200
    config = encode(dict(initial_cash=100, codes=["SPY.US"], benchmark="SPY.US",
                         evaluation_start_date="2026-01-05", end_date="2026-01-06"))
    (root / "config.json").write_text(config)
    (out / "equity.csv").write_text("timestamp,equity,drawdown\n2026-01-05,99,-0.01\n2026-01-06,108,0\n")
    fill = dict(session_date="2026-01-05", symbol="SPY.US", side="buy", qty=1, price="90", fee="1")
    (out / "fills.jsonl").write_text(encode(fill) + "\n")
    (out / "skipped.json").write_text("[]")
    (out / "corporate_actions.json").write_text("{}")
    report = dict(run_id=run, execution="native_ledger", market="us", benchmark="SPY.US",
                  start="2026-01-05", end="2026-01-06", sessions=2, derived=False,
                  configuration=sha256(config.encode()).hexdigest(),
                  metrics=dict(total_return=0.08, max_drawdown=-0.01, fees=1, gross_turnover=0.9, total_trades=1))
    (out / "personal_validation.json").write_text(encode(report))
    pin = _publish_card(root, report)
    for suffix in ("", "/code", "/preview"):
        assert client.get(path + suffix).status_code == 200
    # A stray generic result must never replace the simulation's actual fills.
    (out / "trades.csv").write_text("code,qty\nOTHER,30\n")
    (out / "metrics.csv").write_text(METRICS_CSV)
    detail = client.get(path, params={"report_sha256": pin}).json()
    assert detail["artifacts_trades_csv"] == detail["trade_log"] == [
        dict(timestamp="2026-01-05", code="SPY.US", side="BUY", price="90", qty="1", fee="1")
    ]
    assert detail["run_context"]["codes"] == ["SPY.US"]
    assert detail["metrics"] is None
    assert client.get(path + "/preview").json()["metrics"] is None
    summary = client.get("/runs/cards/summary", params={"ids": run}).json()[run]
    assert summary == dict(metrics=None, equity_curve=[], report_worthy=True, curve_deferred=True, pine_exists=False)
    assert client.get("/runs").json()[0]["total_return"] == 0.08
    assert client.get("/runs").json()[0]["codes"] == ["SPY.US"]
    found = client.get("/api/reports", params={"source": "backtest", "search": "SPY.US"}).json()
    assert found["total"] == 1 and found["items"][0]["codes"] == detail["run_context"]["codes"]

    # Even a newly published card with matching hashes cannot contradict its equity.
    (out / "equity.csv").write_text("timestamp,equity,drawdown\n2026-01-05,99,-0.01\n2026-01-06,120,0\n")
    (root / "state.json").write_text('{"status":"success"}')
    changed = _reseal_card(root, report)
    for suffix in ("", "/code", "/preview"):
        assert client.get(path + suffix).status_code == 409
    assert client.get("/runs/cards/summary", params={"ids": run}).json() == {run: None}
    for digest in (pin, changed):
        assert client.get(path, params={"report_sha256": digest}).status_code == 409
    listed = client.get("/runs").json()[0]
    assert listed["status"] == "unknown" and listed["total_return"] is listed["report_sha256"] is None


def _reseal_card(root, report):
    """Simulate replacement files and digests outside the trusted publisher."""
    from hashlib import sha256
    from src.paper.ledger import encode
    from src.personal.experiment import _build_card

    data = encode(_build_card(root, report)).encode()
    (root / "run_card.json").write_bytes(data)
    return sha256(data).hexdigest()


@pytest.mark.parametrize("case", [
    "valid", "run", "market", "holiday", "missing_middle", "missing_first", "missing_end",
    "quarter_return", "quarter_count", "quarter_name", "skip_count", "skip_symbol", "skip_day",
    "skip_budget", "skip_duplicate", "skip_minimum", "skip_missing", "trade_count_type",
])
def test_resealed_personal_evidence_before_project_link(tmp_path, monkeypatch, case):
    """A first-time link must reconcile the evidence even with fresh digests."""
    from hashlib import sha256
    from src.paper.ledger import encode
    from src.personal.experiment import _publish_card
    from src.reports.backtest import personal_card
    from src.tools.project_tool import ProjectWriteTool

    monkeypatch.setattr(api_server, "RUNS_DIR", tmp_path)
    root = tmp_path / ("personal-" + "a" * 32)
    out = root / "artifacts"
    out.mkdir(parents=True)
    (root / "code").mkdir()
    (root / "code/signal_engine.py").write_text("# simulated strategy")
    # US Independence Day observed Fri 3 July. Both range boundaries
    # fall on weekends. The second quarter starts from the prior close.
    start = "2026-06-26" if case == "missing_first" else "2026-06-27"
    end = "2026-07-06" if case == "missing_end" else "2026-07-05"
    config = encode(dict(initial_cash=100, codes=["SPY.US"], benchmark="SPY.US",
                         evaluation_start_date=start, end_date=end))
    (root / "config.json").write_text(config)
    days = ["2026-06-29", "2026-06-30", "2026-07-01", "2026-07-02"]
    if case == "holiday":
        days[-1] = "2026-07-03"
    if case == "missing_middle":
        days.pop(2)
    rows = [f"{day},{110 if day < '2026-07-01' else 121},0" for day in days]
    (out / "equity.csv").write_text("timestamp,equity,drawdown\n" + "\n".join(rows) + "\n")
    (out / "fills.jsonl").write_text("")
    skip = dict(day=days[0], symbol="SPY.US", budget="10.00", minimum="12")
    if case == "skip_symbol":
        skip["symbol"] = "UNKNOWN.US"
    if case == "skip_day":
        skip["day"] = end
    if case == "skip_budget":
        skip["budget"] = "12"
    skips = [skip] * (2 if case == "skip_duplicate" else 1)
    (out / "skipped.json").write_text(encode(skips))
    (out / "corporate_actions.json").write_text("{}")
    periods = [{"quarter": "2026Q2", "bars": 2, "return": 0.1, "market_return": 0.03},
               {"quarter": "2026Q3", "bars": len(days)-2, "return": 0.1, "market_return": 0.04}]
    if case == "quarter_return":
        periods[1]["return"] = 0.21
    if case == "quarter_count":
        periods[1]["bars"] += 1
    if case == "quarter_name":
        periods[1]["quarter"] = "2026Q4"
    metrics = dict(total_return=0.21, max_drawdown=0, fees=0, gross_turnover=0,
                   total_trades=False if case == "trade_count_type" else 0)
    if case != "skip_missing":
        metrics.update(below_minimum=len(skips) + int(case == "skip_count"),
                       minimum_by_symbol={"SPY.US": 11 if case == "skip_minimum" else 12})
    report = dict(run_id="other" if case == "run" else root.name, execution="native_ledger",
                  market="hk" if case == "market" else "us", benchmark="SPY.US",
                  start=start, end=end, sessions=len(days), derived=False, periods=periods,
                  configuration=sha256(config.encode()).hexdigest(), metrics=metrics)
    (out / "personal_validation.json").write_text(encode(report))
    if case != "valid":
        with pytest.raises(ValueError):
            _publish_card(root, report)
        assert not (root / "run_card.json").exists()
    pin = _reseal_card(root, report)
    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    response = client.get(f"/runs/{root.name}/preview", params={"report_sha256": pin})
    if case == "valid":
        assert response.status_code == 200
        assert personal_card(root)[1] == pin
        assert ProjectWriteTool._run_attrs(root, {}, [])["report_sha256"] == pin
    else:
        assert response.status_code == 409
        assert personal_card(root) == ({}, "")
        with pytest.raises(ValueError, match="artifacts"):
            ProjectWriteTool._run_attrs(root, {}, [])


def test_summary_batch_defers_curves_and_pine(client, runs_root, monkeypatch):
    def fail(path, **kwargs):
        raise AssertionError("summary read the equity series")

    script = runs_root / BACKTEST_RUN / "artifacts/strategy.pine"
    script.write_text("example body")
    try:
        preview = client.get(f"/runs/{BACKTEST_RUN}/preview", params={"include_pine": True})
        assert preview.json()["pine_exists"] and "example body" not in preview.text
        monkeypatch.setattr(run_artifacts, "preview_rows", fail)
        ids = [BACKTEST_RUN, CHAT_RUN, "missing", "bad.id", CHAT_RUN]
        result = client.get("/runs/cards/summary", params={"ids": ids})
        assert result.status_code == 200
        data = result.json()
        assert data[BACKTEST_RUN]["pine_exists"] and data[BACKTEST_RUN]["curve_deferred"]
        assert data[BACKTEST_RUN]["equity_curve"] == [] and "example body" not in result.text
        assert not data[CHAT_RUN]["report_worthy"] and data["missing"] is None
        assert data["bad.id"] is None and len(data) == 4
        assert client.get("/runs/cards/summary", params={"ids": [CHAT_RUN] * 33}).status_code == 422
    finally:
        script.unlink()
