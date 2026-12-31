"""The existing Paper loader is reachable without any persistent account action."""

import argparse
import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.api import paper_trade_routes as routes
from src.tools.paper_account_tool import PaperAccountTool


@pytest.fixture()
def source_run(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    path = tmp_path / "runs" / "preview"
    (path / "code").mkdir(parents=True)
    (path / "code" / "signal_engine.py").write_text(
        'class SignalEngine:\n    def generate(self, data_map):\n'
        '        return {code: (frame["close"] > 10).astype(float) for code, frame in data_map.items()}\n')
    (path / "config.json").write_text(json.dumps(dict(codes=["AAPL.US"], start_date="2025-01-02",
                                                     end_date="2025-03-31")))
    return path


def test_agent_http_and_native_cli_preview_match_without_a_ledger(source_run, capsys):
    from cli.commands import paper_trade as cli

    output = json.loads(PaperAccountTool().execute(action="preview", strategy_ref=str(source_run), run_dir="host metadata"))
    assert output["preview_only"] is True and output["symbols"] == ["AAPL.US"]
    assert len(output["version"]) == 64
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_auth] = lambda: None
    response = TestClient(app).get("/api/paper-strategy", params=dict(run_id=str(source_run)))
    assert response.status_code == 200, response.text
    assert response.json() == {k: output[k] for k in ("version", "symbols", "differences")}
    parser = argparse.ArgumentParser()
    cli.add_parser(parser.add_subparsers(dest="command"))
    assert cli.dispatch(parser.parse_args(["paper", "preview", "--strategy-ref", str(source_run)])) == 0
    assert json.loads(capsys.readouterr().out) == output
    assert not (source_run.parents[1] / "paper").exists()


def test_preview_preserves_pin_path_and_parameter_guards(source_run):
    tool = PaperAccountTool()
    assert json.loads(tool.execute(action="preview"))["status"] == "error"
    for fields in (dict(account_id="account"), dict(limit=20), dict(include_hidden=False)):
        result = json.loads(tool.execute(action="preview", strategy_ref=str(source_run), **fields))
        assert result["status"] == "error" and "only strategy_ref" in result["error"]
    assert json.loads(tool.execute(action="preview", strategy_ref=str(source_run), report_sha256="a"*64))["status"] == "error"
    assert json.loads(tool.execute(action="preview", strategy_ref=str(source_run.parents[1])))["status"] == "error"
    assert json.loads(tool.execute(action="list", strategy_ref=str(source_run)))["status"] == "error"
    assert not (source_run.parents[1] / "paper").exists()


def test_mcp_readonly_preview_uses_the_same_loader(source_run):
    from fastmcp import Client
    import mcp_server

    async def check():
        async with Client(mcp_server.mcp) as client:
            catalog = {t.name:t for t in await client.list_tools()}
            assert catalog["paper_account"].annotations.readOnlyHint is True
            assert "strategy_ref" in catalog["paper_account"].inputSchema["properties"]
            result = await client.call_tool("paper_account", dict(action="preview", strategy_ref=str(source_run)))
            return json.loads(result.content[0].text)

    assert asyncio.run(check()) == json.loads(PaperAccountTool().execute(action="preview", strategy_ref=str(source_run)))
    assert not (source_run.parents[1] / "paper").exists()


def test_portfolio_preflight_keeps_paper_identity_and_execution_differences(source_run):
    from hashlib import sha256
    from src.tools.portfolio_tool import PortfolioSummaryTool

    config = json.loads((source_run / "config.json").read_text())
    config["slippage_us"] = .001
    (source_run / "config.json").write_text(json.dumps(config))
    (source_run / "artifacts").mkdir()
    (source_run / "artifacts/equity.csv").write_text("timestamp,equity\n2025-01-02,100\n")
    (source_run / "artifacts/metrics.csv").write_text("total_return\n0\n")

    def seal():
        entries = [dict(path=name, sha256=sha256((source_run / name).read_bytes()).hexdigest(),
                        size_bytes=(source_run / name).stat().st_size)
                   for name in ("config.json", "code/signal_engine.py", "artifacts/equity.csv", "artifacts/metrics.csv")]
        (source_run / "run_card.json").write_text(json.dumps(dict(artifacts=entries)))
        return sha256((source_run / "run_card.json").read_bytes()).hexdigest()

    pin = seal()
    tool = PortfolioSummaryTool()
    review = json.loads(tool.execute(review={"preflight": dict(run="preview", report=pin)}))["preflight"]
    direct = json.loads(PaperAccountTool().execute(action="preview", strategy_ref="preview", report_sha256=pin))
    assert review["status"] == "compatible" and review["preview_only"] is True
    assert review["report"] == pin and review["strategy_version"] == direct["version"]
    assert review["differences"] == direct["differences"]
    assert review["differences"]["paper_slippage"] == 0
    assert review["differences"]["backtest_slippage"] == .001
    assert json.loads(tool.execute(review={"preflight": dict(run="preview", report="a"*64)}))["status"] == "error"
    config["interval"] = "5m"
    (source_run / "config.json").write_text(json.dumps(config))
    replay = json.loads(tool.execute(review={"preflight": dict(run="preview", report=seal())}))["preflight"]
    assert replay["status"] == "replay_only" and replay["reason"] == "daily_strategy_required"
    assert "differences" not in replay
    assert not (source_run.parents[1] / "paper").exists()
