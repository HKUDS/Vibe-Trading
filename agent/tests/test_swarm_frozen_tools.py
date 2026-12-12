"""Exercise the frozen registry through the actual classic node and run entries."""

from __future__ import annotations

import json
import threading
from dataclasses import replace

import pytest

from evals.desk_ab.live import _grounding, _replay_tools
from evals.desk_ab.snapshot import load_plan, market_evidence
from src.config.accessor import get_env_config
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.product.tool_policy import ToolPolicy
from src.providers.settings import resolve_config
from src.swarm import node, runtime
from src.swarm.models import RunStatus, SwarmAgentSpec, SwarmTask
from src.swarm.store import SwarmStore
from src.tools import report_artifacts
from src.tools.market_data_tool import MarketDataTool
from src.tools.sec_filings_tool import SecFilingsTool
from src.tools.stock_news_tool import StockNewsTool
from src.tools.write_file_tool import WriteFileTool


_SEC_RESULT = {"ok": True, "data": {"filings": [{"form": "10-K"}]}}
_NEWS_RESULT = {"ok": False, "status": "error", "error": "本实验不提供新闻（无可证明的历史窗口）"}


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    """Build an offline package and fail on any real research tool invocation."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    case = load_plan()[0][0]

    def rows(**args):
        symbol = args["codes"][0]
        return {
            "_provenance": {symbol: {"source": "sina", "adjustment": "raw", "quote_currency": "USD"}},
            symbol: [
                {"trade_date": case["previous"], "close": 101},
                {"trade_date": case["day"], "close": 102},
            ],
        }

    evidence = market_evidence(case, rows)
    evidence["tools"].extend([
        {"name": "get_sec_filings", "arguments": {"ticker": "AAPL.US"}, "result": _SEC_RESULT},
        {"name": "get_stock_news", "arguments": {"code": "AAPL.US"}, "result": _NEWS_RESULT},
    ])
    policy = ToolPolicy.from_config(get_env_config())
    envelope = {"case": case, "evidence": evidence}
    replay = _replay_tools(envelope, policy)

    def no_fetch(*args, **kwargs):
        pytest.fail("A native research tool reached execution")

    for tool in (MarketDataTool, SecFilingsTool, StockNewsTool):
        monkeypatch.setattr(tool, "execute", no_fetch)
    return case, node.FrozenTools(replay, _grounding(envelope), "Identical question"), policy


def test_frozen_start_run_skips_prefetch_and_threads_bindings_to_node(tmp_path, monkeypatch, frozen):
    case, bindings, policy = frozen
    store = SwarmStore(tmp_path / "runs")
    finished = threading.Event()
    captured = []
    macro_attempts = []
    config = resolve_config(environment={
        "LANGCHAIN_PROVIDER": "openai", "LANGCHAIN_MODEL_NAME": "pinned-classic-fixture",
        "LANGCHAIN_REASONING_EFFORT": "high", "LANGCHAIN_USE_RESPONSES_API": "true",
    })

    def run_node(**kw):
        captured.append((kw["frozen_tools"], kw["grounding_block"], kw["provider"]))
        if kw["task"].id == "task-macro":
            macro_attempts.append(kw["provider"])
            if len(macro_attempts) == 1:
                return node.WorkerResult(status="failed", summary="", error="Scripted transient failure")
        return node.WorkerResult(status="completed", summary="Frozen result")

    def no_prefetch(*args):
        pytest.fail("Frozen run attempted live prefetch")

    monkeypatch.setattr(runtime, "run_node", run_node)
    monkeypatch.setattr(runtime.SwarmRuntime, "_prefetch_grounding_data", no_prefetch)
    monkeypatch.setattr(runtime, "invalidate_mcp_specs_cache", no_prefetch)
    monkeypatch.setattr(runtime, "_worker_retry_delay_s", lambda _: 0)
    run = runtime.SwarmRuntime(store, policy=policy).start_run(
        case["preset"], case["variables"], frozen_tools=bindings, provider=config,
        live_callback=lambda event: finished.set() if event.type == "run_completed" else None,
    )
    assert finished.wait(10)
    saved = store.load_run(run.id)
    assert saved.status == RunStatus.completed
    assert saved.grounding_data == bindings.grounding
    assert len(macro_attempts) == 2 and all(snapshot is config for snapshot in macro_attempts)
    assert captured and all(got is bindings and case["day"] in block and snapshot is config
                            for got, block, snapshot in captured)
    assert (saved.provider, saved.model, saved.reasoning_effort, saved.use_responses_api) == (
        config.provider, config.model, "high", True,
    )


def _call(call_id, name, **arguments):
    return ToolCallRequest(id=call_id, name=name, arguments=arguments)


@pytest.mark.parametrize("declared", [False, True])
def test_frozen_node_replays_exact_calls_and_rejects_removed_tools(tmp_path, monkeypatch, frozen, declared):
    case, bindings, policy = frozen
    explicit = ("get_sec_filings", "get_stock_news")
    bindings = replace(bindings, replay_grants={"research" if declared else "other-task": explicit})
    observed = []
    events = []
    arguments = {"codes": ["AAPL.US"], "start_date": case["previous"], "end_date": case["day"]}
    responses = iter((
        LLMResponse(tool_calls=[_call("symbol", "search_symbol", query="AAPL.US")]),
        LLMResponse(tool_calls=[
            _call("valid", "get_market_data", **arguments),
            _call("outside", "get_market_data", **{**arguments, "start_date": "2025-01-01"}),
            _call("sec", "get_sec_filings", ticker="AAPL.US"),
            _call("news", "get_stock_news", code="AAPL.US"),
            _call("web", "read_url", url="https://invalid.invalid"),
            _call("bash", "bash", command="echo unwanted"),
            _call("factor", "factor_analysis"),
        ]),
        LLMResponse(content="Market close based on frozen evidence.", finish_reason="stop"),
    ))

    class ScriptedLLM:
        def stream_chat(self, messages, *, tools=None, **kwargs):
            observed.append((list(messages), tools))
            return next(responses)

        def close(self):
            pass

    monkeypatch.setattr(node, "ChatLLM", lambda **kwargs: ScriptedLLM())
    names = ["bash", "read_url", "get_market_data", "get_stock_news", "factor_analysis"]
    spec = SwarmAgentSpec(id="analysis", role="Analyst", system_prompt="Research.", tools=names)
    task = SwarmTask(id="research", agent_id=spec.id, prompt_template="Analyse {target}.")
    result = node.run_node(
        spec, task, {"earlier": "Preceding analysis"}, {"target": "AAPL.US"}, tmp_path / "node-run",
        event_callback=events.append, include_shell_tools=True, frozen_tools=bindings, policy=policy,
    )
    assert result.status == "completed"
    exposed = [t["function"]["name"] for t in observed[0][1]]
    assert set(exposed) == {"search_symbol", "get_market_data"} | (set(explicit) if declared else set())
    recorded, = [event for event in events if event.type == "worker_frozen_tools"]
    assert (recorded.agent_id, recorded.task_id, recorded.data["tools"]) == (spec.id, task.id, exposed)
    first = next(item["content"] for item in observed[0][0] if item["role"] == "user")
    assert first.startswith(bindings.prompt + "\n\n")
    tool_results = {
        item["tool_call_id"]: json.loads(item["content"])
        for item in observed[-1][0] if item["role"] == "tool"
    }
    assert tool_results["valid"]["AAPL.US"][-1]["close"] == "102"
    assert "No frozen receipt" in tool_results["outside"]["error"]
    for absent in ("web", "bash", "factor"):
        assert tool_results[absent]["error"]
    if declared:
        assert tool_results["sec"] == _SEC_RESULT
        assert tool_results["news"] == _NEWS_RESULT
    else:
        assert "not found" in tool_results["sec"]["error"]
        assert "not found" in tool_results["news"]["error"]


def test_frozen_worker_writes_markdown_and_pdf_without_global_download(tmp_path, monkeypatch, frozen):
    _, bindings, policy = frozen
    seeded_pdf = tmp_path / "existing.pdf"
    seeded_pdf.write_bytes(b"%PDF- existing download")
    existing = report_artifacts.publish_pdf(seeded_pdf)
    reports = report_artifacts.reports_root()
    before = {path.relative_to(reports): path.read_bytes() for path in reports.rglob("*") if path.is_file()}
    before_ids = {entry.name for entry in reports.iterdir()}
    content = "# Frozen report\n\nWorkspace evidence."
    responses = iter((
        LLMResponse(tool_calls=[_call("md", "write_file", path="report.md", content=content)]),
        LLMResponse(tool_calls=[_call("pdf", "write_file", path="report.pdf", content=content)]),
        LLMResponse(content="Completed the workspace report.", finish_reason="stop"),
    ))
    observed = []

    class ScriptedLLM:
        def stream_chat(self, messages, *, tools=None, **kwargs):
            observed.append((list(messages), tools))
            return next(responses)

        def close(self):
            pass

    monkeypatch.setattr(node, "ChatLLM", lambda **kwargs: ScriptedLLM())
    spec = SwarmAgentSpec(id="reporter", role="Reporter", system_prompt="Report.", tools=["write_file"])
    task = SwarmTask(id="report", agent_id=spec.id, prompt_template="Write the report.")
    run_dir = tmp_path / "node-run"
    result = node.run_node(spec, task, {}, {}, run_dir, frozen_tools=bindings, policy=policy)

    assert result.status == "completed"
    assert "Completed the workspace report." in result.summary
    schema, = observed[0][1]
    assert "download URL" not in schema["function"]["description"]
    assert schema["function"]["parameters"] == WriteFileTool.parameters
    payload = {item["tool_call_id"]: json.loads(item["content"]) for item in observed[-1][0] if item["role"] == "tool"}
    workspace = node.agent_artifact_dir(run_dir, spec.id, task.id)
    pdf = (workspace / "report.pdf").read_bytes()
    assert (workspace / "report.md").read_text() == content
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF")
    assert set(result.artifact_paths) == {str((workspace / f"report.{ext}").relative_to(run_dir)) for ext in ("md", "pdf")}
    assert payload["md"]["status"] == payload["pdf"]["status"] == "ok"
    assert payload["pdf"]["bytes_written"] == len(pdf)
    assert {"report_id", "download_url", "download_error"}.isdisjoint(payload["pdf"])
    assert {entry.name for entry in reports.iterdir()} == before_ids
    assert {path.relative_to(reports): path.read_bytes() for path in reports.rglob("*") if path.is_file()} == before
    assert report_artifacts.report_path(existing["report_id"]).read_bytes() == seeded_pdf.read_bytes()


def test_supplied_none_preserves_default_registry_and_user_input(tmp_path, monkeypatch, frozen):
    _, _, policy = frozen
    seen = []

    class ScriptedLLM:
        def stream_chat(self, messages, *, tools=None, **kwargs):
            seen.append((messages, tools))
            return LLMResponse(content="Report from the conventional worker.", finish_reason="stop")

        def close(self):
            pass

    monkeypatch.setattr(node, "ChatLLM", lambda **kwargs: ScriptedLLM())
    spec = SwarmAgentSpec(id="analyst", role="Analyst", system_prompt="Research.", tools=["read_url"])
    task = SwarmTask(id="research", agent_id=spec.id, prompt_template="Analyse {target}.")
    result = node.run_node(
        spec, task, {}, {"target": "AAPL.US"}, tmp_path / "plain", frozen_tools=None, policy=policy,
    )
    assert result.status == "completed"
    assert {t["function"]["name"] for t in seen[0][1]} == {"read_url"}
    assert next(item["content"] for item in seen[0][0] if item["role"] == "user") == "Analyse AAPL.US."
