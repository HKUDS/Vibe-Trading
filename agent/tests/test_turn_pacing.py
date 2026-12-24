"""Prompt routing, cache stability, and opt-in turn pacing coverage."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy


import json
from pathlib import Path

import pytest

from src.product.context import ContextBuilder
from src.agent.runtime import AgentRuntime
from src.product.resources.memory import WorkspaceMemory
from src.product.resources.skills import SkillsLoader
from src.product.tool_loading import loading_policy
from src.agent.tools import BaseTool, ToolRegistry
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.config.accessor import get_env_config, reset_env_config

pytestmark = pytest.mark.unit


def test_request_triage_and_routing_are_short_and_explicit() -> None:
    prompt = ContextBuilder(ToolRegistry(policy=ToolPolicy.from_config(get_env_config())), WorkspaceMemory()).build_system_prompt()

    assert prompt.index("## Request Triage") < prompt.index("## Output Principles")
    assert "question" in prompt and "task" in prompt
    assert "one line naming possible next steps" in prompt
    assert 'load_skill("financial-facts")' in prompt
    assert 'load_skill("trading-plan")' in prompt
    assert 'load_skill("shadow-account") as the FIRST tool call' in prompt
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
    assert "For intraday bars" in strategy and "disclose any default" in prompt
    assert "habits or biases" in prompt.split('load_skill("trade-journal")')[0]
    journal = loader.get_content("trade-journal")
    assert "shadow-account" in journal and "Phase 4c" not in journal


def test_pacing_knobs_are_disabled_by_default_and_env_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", raising=False)
    monkeypatch.delenv("VIBE_TRADING_WRAP_UP_NUDGE_REMAINING", raising=False)
    reset_env_config()
    assert get_env_config().agent_tuning.vibe_trading_mid_turn_nudge_rounds == 0
    assert get_env_config().agent_tuning.vibe_trading_wrap_up_nudge_remaining == 0

    monkeypatch.setenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", "2")
    monkeypatch.setenv("VIBE_TRADING_WRAP_UP_NUDGE_REMAINING", "4")
    reset_env_config()
    config = get_env_config().agent_tuning
    assert config.vibe_trading_mid_turn_nudge_rounds == 2
    assert config.vibe_trading_wrap_up_nudge_remaining == 4


class _MarketObservation(BaseTool):
    name = "get_market_data"
    description = "Return a test market observation."
    parameters = {"type": "object", "properties": {"symbol": {"type": "string"}}}
    is_readonly = True
    repeatable = True

    def execute(self, symbol: str = "AAPL.US", **kwargs: object) -> str:
        return json.dumps({"ok": True, "symbol": symbol, "close": 100.0})


class _ScriptedLLM:
    model_name = "offline"

    def __init__(self) -> None:
        self.responses = [
            LLMResponse(tool_calls=[ToolCallRequest(id="c1", name="get_market_data", arguments={"symbol": "AAPL.US"})]),
            LLMResponse(tool_calls=[ToolCallRequest(id="c2", name="get_market_data", arguments={"symbol": "MSFT.US"})]),
            LLMResponse(content="The answer is ready."),
        ]
        self.requests = []

    def stream_chat(self, messages, **kwargs):
        self.requests.append(messages)
        return self.responses.pop(0)


def test_enabled_mid_turn_nudge_is_injected_after_data_without_commentary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VIBE_TRADING_MID_TURN_NUDGE_ROUNDS", "2")
    monkeypatch.setenv("VIBE_TRADING_WRAP_UP_NUDGE_REMAINING", "0")
    reset_env_config()
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_MarketObservation())
    llm = _ScriptedLLM()
    loop = AgentRuntime(registry=registry, llm=llm, max_iterations=4)
    loop.memory.run_dir = str(tmp_path)

    result = loop.run("Compare the two observations.")

    assert result["status"] == "success"
    trace = (Path(result["run_dir"]) / "thread.jsonl").read_text(encoding="utf-8")
    assert '"name": "mid_turn_nudge"' in trace
    assert any(
        isinstance(message.get("content"), str)
        and "Evidence is already in hand" in message["content"]
        for request in llm.requests
        for message in request
    )


def test_price_check_keeps_original_and_reconciles_the_active_turn(tmp_path, monkeypatch):
    from src.data_gateway.bar_summary import summarize_bars
    from src.product.price_check import reconcile_comparison

    payload = {
        "AAA.US": [{"trade_date": f"2026-11-0{day}", "close": value}
                   for day, value in enumerate([200, 100, 120, 90, 105], 1)],
        "_request_window": {"analysis_start": "2026-11-02", "analysis_end": "2026-11-05"},
        "_provenance": {"AAA.US": {"source": "yahoo"}},
    }
    payload["_summary"] = summarize_bars(payload, "1D")
    draft = "| 标的 | 区间收益 | 回撤 |\n|---|---|---|\n| AAA.US | -1% | -9% |\n\n样本只有四个交易日，不能外推。数据来源待复核。"
    message = {"role": "tool", "name": "get_market_data", "content": json.dumps(payload)}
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

    monkeypatch.setattr(_MarketObservation, "execute", lambda *args, **kwargs: message["content"])
    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(_MarketObservation())
    llm = _ScriptedLLM()
    llm.responses = [LLMResponse(tool_calls=[ToolCallRequest(
        id="c1", name="get_market_data", arguments={"symbol": "AAA.US"},
    )]), LLMResponse(content=draft)]
    loop = AgentRuntime(registry=registry, llm=llm, max_iterations=4)
    loop.memory.run_dir = str(tmp_path)
    result = loop.run("AAA.US 2026-11-02 至 2026-11-05 的区间涨跌和最大收盘回撤")
    assert result["status"] == "success"
    assert result["content"].startswith(draft)
    assert "+5.0000% / 25.0000%" in result["content"]
    assert "交易日覆盖未核实" in result["content"]
    assert len(llm.requests) == 2
