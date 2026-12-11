"""Exercise opt-in evidence capture through the shared worker turn."""

from __future__ import annotations

import json

import pytest

from src.agent.tools import BaseTool, ToolRegistry
from src.config.accessor import get_env_config
from src.kernel.contracts import LLMResponse, ToolCallRequest
from src.product.tool_policy import ToolPolicy
from src.swarm import node
from src.swarm.models import SwarmAgentSpec, SwarmTask


class _Observation(BaseTool):
    name = "observation"

    def execute(self, valid: bool, **kwargs) -> str:
        if valid:
            return '{"status":"ok","data":{"close":42}}'
        return '{"status":"error","error":"no observation"}'


@pytest.mark.parametrize("capture", [True, False])
def test_tool_evidence_is_opt_in_and_precedes_the_model_visible_result(tmp_path, monkeypatch, capture):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    policy = ToolPolicy.from_config(get_env_config())
    registry = ToolRegistry(policy=policy)
    registry.register(_Observation())
    monkeypatch.setattr(node, "build_swarm_registry", lambda *args, **kwargs: registry)
    recorded = []
    received = {}

    class ScriptedLLM:
        def stream_chat(self, messages, **kwargs):
            if not any(message["role"] == "tool" for message in messages):
                return LLMResponse(tool_calls=[
                    ToolCallRequest(id="observation", name="observation", arguments={"valid": True}),
                    ToolCallRequest(id="error", name="observation", arguments={"valid": False}),
                    ToolCallRequest(id="unoffered", name="unoffered", arguments={}),
                ])
            received.update(
                (message["tool_call_id"], json.loads(message["content"]))
                for message in messages if message["role"] == "tool"
            )
            return LLMResponse(content="Research is available.", finish_reason="stop")

        def close(self):
            pass

    def capture_result(name, args, content):
        recorded.append((name, args, json.loads(content)))
        return "E1"

    monkeypatch.setattr(node, "ChatLLM", lambda **kwargs: ScriptedLLM())
    result = node.run_node(
        SwarmAgentSpec(id="analyst", role="Research", system_prompt="Use observations.", tools=["observation"]),
        SwarmTask(id="research", agent_id="analyst", prompt_template="Summarize the observation."),
        {}, {}, tmp_path / "run", policy=policy, capture_evidence=capture_result if capture else None,
    )

    assert result.status == "completed", result
    observation = {"status": "ok", "data": {"close": 42}}
    assert received["error"]["status"] == received["unoffered"]["status"] == "error"
    if capture:
        assert recorded == [("observation", {"valid": True}, observation)]
        assert next(iter(received["observation"].items())) == ("_desk_evidence", "E1")
        assert received["observation"].pop("_desk_evidence") == "E1"
    else:
        assert recorded == []
    assert received["observation"] == observation
