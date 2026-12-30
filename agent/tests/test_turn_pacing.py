"""Prompt routing, cache stability, and answer delivery coverage."""

from __future__ import annotations

import json

import pytest

from src.product.context import ContextBuilder
from src.product.tool_policy import ToolPolicy
from src.agent.runtime import AgentRuntime
from src.product.resources.memory import WorkspaceMemory
from src.product.resources.skills import SkillsLoader
from src.product.tool_loading import loading_policy
from src.agent.tools import BaseTool, ToolRegistry
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.config.accessor import get_env_config

pytestmark = pytest.mark.unit


def test_request_triage_and_routing_are_short_and_explicit() -> None:
    prompt = ContextBuilder(ToolRegistry(policy=ToolPolicy.from_config(get_env_config())), WorkspaceMemory()).build_system_prompt()

    assert prompt.index("## Request Triage") < prompt.index("## Output Principles")
    assert "question" in prompt and "task" in prompt
    assert "comparisons and calculations as direct questions" in prompt
    assert "Cross-check only on request or" in prompt
    assert "one line naming possible next steps" not in prompt
    assert "one parallel batch of financial_rigor" not in prompt
    assert 'load_skill("financial-facts")' in prompt
    assert 'load_skill("trading-plan")' in prompt
    assert 'load_skill("shadow-account") before account actions' in prompt
    assert "Never use shell or inspect files or databases" in prompt
    assert "Never trade, create accounts or launch a Desk for a preview" in prompt
    assert "Post-backtest attribution" not in prompt


def test_lazy_initial_tools_include_market_and_indicator_tools() -> None:
    assert "get_market_data" in loading_policy()["initial_tools"]
    assert "technical_indicators" in loading_policy()["initial_tools"]


def test_quantlib_index_is_available_through_the_normal_skill_loader() -> None:
    loader = SkillsLoader()
    content = loader.get_content("quantlib-index")
    assert "# quantlib_call function index" in content
    assert "`risk`" in content
    assert "`historical_var" in content


def test_moved_workflow_rules_live_in_their_skills() -> None:
    loader = SkillsLoader()
    prompt = ContextBuilder(ToolRegistry(policy=ToolPolicy.from_config(get_env_config())), WorkspaceMemory(), skills_loader=loader).build_system_prompt()
    assert "Original issuer or regulatory HTTPS" not in prompt
    assert "shadow_pnl" not in prompt
    assert "financial-facts/v1" in loader.get_content("financial-facts")
    assert "shadow_pnl" in loader.get_content("shadow-account")
    assert "observed prices for every symbol" in loader.get_content("trading-plan")
    strategy = loader.get_content("strategy-generate")
    assert "Layer 1 — Trade Attribution" in strategy
    assert "BTC-USDT-PERP" in strategy and "CCXT_EXCHANGE=binance" in strategy
    assert "For intraday bars" in strategy and "tell the user the default start and end dates" in strategy
    assert "Disclose defaults" in prompt
    routing = prompt.split("## Task Routing", 1)[1].split("## Current Date", 1)[0]
    for detail, skill in (
        ("total_return, sharpe, max_drawdown, trade_count", strategy),
        ("paper_marks", loader.get_content("risk-analysis")),
        ('project_write(action="research")', loader.get_content("research-projects")),
    ):
        assert detail in skill and detail not in routing
    assert "habits or biases" in prompt.split('load_skill("trade-journal")')[0]
    journal = loader.get_content("trade-journal")
    assert "shadow-account" in journal and "Phase 4c" not in journal


class _MarketObservation(BaseTool):
    name = "get_market_data"
    description = "Return a test market observation."
    parameters = {"type": "object", "properties": {"symbol": {"type": "string"}}}
    is_readonly = True
    repeatable = True

    def __init__(self, result):
        self.result = result

    def execute(self, symbol: str = "AAPL.US", **kwargs: object) -> str:
        return self.result


class _ScriptedLLM:
    model_name = "offline"

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def stream_chat(self, messages, **kwargs):
        self.requests.append(messages)
        return self.responses.pop(0)


@pytest.mark.parametrize("prompt, answer", [
    ("只阅读 README.md，不要修改任何文件。", "没有修改文件。"),
    ("Explain this XML.", "```xml\n<parameter>30</parameter>\n```"),
    ("Explain a tag", "The `<tool_call>` tag is an example. Revenue 123.45."),
])
def test_no_invented_write_or_retry(tmp_path, prompt, answer):
    llm = _ScriptedLLM(LLMResponse(content=answer))
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    loop = AgentRuntime(registry=registry, llm=llm, max_iterations=2)
    loop.memory.run_dir = str(tmp_path)
    result = loop.run(prompt)
    assert result["status"] == "success" and not result.get("degraded")
    assert result["content"] == answer
    assert len(llm.requests) == 1
    assert "Write them NOW" not in str(llm.requests)


def test_price_comparison_is_only_reconciled_offline(tmp_path):
    from src.data_gateway.bar_summary import summarize_bars
    from evals.price_check import reconcile_comparison

    payload = {
        "AAA.US": [{"trade_date": f"2026-11-0{day}", "close": value}
                   for day, value in enumerate([200, 100, 120, 90, 105], 1)],
        "_request_window": {"analysis_start": "2026-11-02", "analysis_end": "2026-11-05"},
        "_provenance": {"AAA.US": {"source": "yahoo"}},
    }
    payload["_summary"] = summarize_bars(payload, "1D")
    draft = "| 标的 | 区间收益 | 回撤 |\n|---|---|---|\n| AAA.US | -1% | -9% |\n\n样本只有四个交易日，不能外推。数据来源待复核。"
    message = {"role": "tool", "name": "get_market_data", "content": json.dumps(payload)}
    assert "+5.0000% / 25.0000%" in reconcile_comparison(draft, [message])
    good = draft.replace("-1%", "5%").replace("-9%", "-25%")
    assert reconcile_comparison(good, [message]) == good
    assert reconcile_comparison(draft, []) == draft
    unrelated = dict(message, content=json.dumps({"_summary": {"OTHER.US": {"sampled": False}}}))
    assert reconcile_comparison(draft, [unrelated, message]) == reconcile_comparison(draft, [message])
    assert reconcile_comparison(draft, [dict(message, name="read_file")]) == draft
    assert reconcile_comparison(draft, [dict(message, content="bad")]) == draft
    fenced = "```\n" + draft + "\n```"
    assert reconcile_comparison(fenced, [message]) == fenced
    payload["_summary"]["AAA.US"]["sampled"] = True
    assert reconcile_comparison(draft, [dict(message, content=json.dumps(payload))]) == draft

    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_MarketObservation(message["content"]))
    llm = _ScriptedLLM(LLMResponse(tool_calls=[ToolCallRequest(
        id="c1", name="get_market_data", arguments={"symbol": "AAA.US"},
    )]), LLMResponse(content=draft))
    loop = AgentRuntime(registry=registry, llm=llm, max_iterations=4)
    loop.memory.run_dir = str(tmp_path)
    result = loop.run("AAA.US 2026-11-02 至 2026-11-05 的区间涨跌和最大收盘回撤")
    assert result["status"] == "success"
    assert result["content"] == draft
    assert len(llm.requests) == 2


@pytest.mark.parametrize("reply", ["", "  \n"])
def test_no_answer_is_still_a_failure_with_metrics(tmp_path, reply):
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "metrics.csv").write_text("return\n0.1")
    loop = AgentRuntime(registry=ToolRegistry(policy=ToolPolicy.from_config(get_env_config())),
                        llm=_ScriptedLLM(LLMResponse(reply), LLMResponse(reply)))
    loop.memory.run_dir = str(tmp_path)
    result = loop.run("Summarize the result.")
    assert result["status"] == "failed" and "empty_model_response" in result["reason"]


def test_provider_failed_text_is_retained_as_partial(tmp_path):
    from types import SimpleNamespace
    from src.providers.response import parse_response

    response = parse_response(SimpleNamespace(content="Revenue 123", tool_calls=[],
                                              response_metadata={"status": "failed"}))
    loop = AgentRuntime(registry=ToolRegistry(policy=ToolPolicy.from_config(get_env_config())),
                        llm=_ScriptedLLM(response))
    loop.memory.run_dir = str(tmp_path)
    result = loop.run("Compare filings")
    assert result["status"] == "failed" and result["content"] == "Revenue 123"
