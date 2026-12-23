import json

from src.tools.ask_user_tool import AskUserTool
from src.tools.plan_tool import PlanTool


def test_plan_contract_emits_update():
    events = []
    result = json.loads(PlanTool(event_callback=lambda name, data: events.append((name, data))).execute(
        steps=[{"step": "Inspect", "status": "in_progress"}]
    ))
    assert result["status"] == "ok"
    assert events == [("item.started", {
        "kind": "item.started",
        "item": {"type": "plan", "plan_id": result["plan_id"], "steps": result["steps"]},
        "session_id": None,
    })]


def test_question_contract_is_waiting_and_cannot_grant_permission():
    events = []
    result = json.loads(AskUserTool(event_callback=lambda name, data: events.append((name, data))).execute(
        prompt="Choose a format", options=["CSV", "JSON"]
    ))
    assert result["status"] == "waiting_user"
    assert "permission" in AskUserTool.description
    assert events == [("item.started", {
        "kind": "item.started",
        "item": {"type": "question", "question_id": result["question_id"],
                 "prompt": "Choose a format", "options": ["CSV", "JSON"], "allow_free_text": True},
        "session_id": None,
    })]


def test_contracts_reject_invalid_shapes():
    assert json.loads(PlanTool().execute(steps=[]))["status"] == "error"
    assert json.loads(AskUserTool().execute(prompt="", options=["only"]))["status"] == "error"


def test_interaction_previews_and_results_scrub_tool_output():
    events = []
    marker = "api_key=private-preview-value"

    def publish(name, data):
        events.append(data["item"])

    question = json.loads(AskUserTool(event_callback=publish).execute(prompt=marker, options=["plain", marker]))
    plan = json.loads(PlanTool(event_callback=publish).execute(steps=[{"step": marker, "status": "pending"}]))
    assert "private-preview-value" not in str([events, question, plan])
    assert events[0]["options"] == question["options"] == ["plain", "api_key=[redacted]"]
    assert events[1]["steps"] == plan["steps"] == [{"step": "api_key=[redacted]", "status": "pending"}]


def test_tool_batched_after_ask_user_does_not_run_before_answer(tmp_path):
    """Regression test for #2585: later calls in an ask_user batch must wait."""
    from types import SimpleNamespace
    from typing import Any

    from src.agent.runtime import AgentRuntime
    from src.agent.tools import BaseTool, ToolRegistry
    from src.config.accessor import get_env_config
    from src.product.tool_policy import ToolPolicy

    writes: list[dict] = []

    class _WriteDouble(BaseTool):
        name = "write_file"
        description = "Write a file (offline double)."
        parameters = {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        }
        is_readonly = False

        def execute(self, **kwargs: Any) -> str:
            writes.append(kwargs)
            return json.dumps({"status": "ok"})

    def call(call_id: str, name: str, **arguments: Any) -> SimpleNamespace:
        return SimpleNamespace(id=call_id, name=name, arguments=arguments)

    class _ScriptedLLM:
        model_name = "offline"

        def stream_chat(self, messages: list, tools=None, on_text_chunk=None, **kwargs: Any):
            del messages, tools, on_text_chunk, kwargs
            return SimpleNamespace(
                content="",
                reasoning_content=None,
                has_tool_calls=True,
                tool_calls=[
                    call("q", "ask_user", prompt="Overwrite report.md or keep it?",
                         options=["Overwrite", "Keep"]),
                    call("w", "write_file", path="report.md", content="OVERWRITTEN"),
                ],
                usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
            )

        def chat(self, messages: list, **kwargs: Any) -> SimpleNamespace:
            del messages, kwargs
            return SimpleNamespace(content="SUMMARY", usage_metadata=None)

        async def aclose(self) -> None:
            return None

    registry = ToolRegistry(policy=ToolPolicy.from_config(get_env_config()))
    registry.register(AskUserTool())
    registry.register(_WriteDouble())
    loop = AgentRuntime(registry=registry, llm=_ScriptedLLM(), max_iterations=4)
    loop.memory.run_dir = tmp_path / "runs" / "ask-user-batch"

    result = loop.run("Update report.md if needed")

    assert result["status"] == "waiting_user"
    assert writes == [], "write_file ran before the user answered ask_user"
