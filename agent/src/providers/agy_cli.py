"""Antigravity CLI provider: local ``agy`` as a decision-only chat model."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Iterable, Optional
import uuid

from langchain_core.messages import AIMessage, AIMessageChunk

from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy, tool_name
from src.providers.messages import message_value
from src.providers.response import tool_call_chunks, usage_metadata
from src.providers.stream_guard import threaded_stream

DEFAULT_MODEL = "gemini-helium-medium"
_TIMEOUT_FLOOR_S = 600
_AUTH_STATUS_TIMEOUT_S = 15
_MAX_RETRIES = 3
_POLL_INTERVAL_S = 0.5
_HEARTBEAT_S = 1.0

AGY_CLI_EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh", "max")

# Disable slash/skill expansion and avoid attaching to a shared IDE server.
ISOLATION_ARGS = (
    "--disable-slash-commands",
    "--no-server",
)

# Use the local Antigravity login without inheriting API keys or custom endpoints.
_STRIPPED_ENV = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_BASE_URL",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
)

_FALLBACK_CLI_PATH = Path.home() / ".local" / "bin" / "agy"

_PROTOCOL = (
    "\n\n## Tool-calling protocol\n"
    "You cannot execute tools yourself; the host executes them and returns the "
    "results in the next turn. The CLI's native tools are NOT for you to use: "
    "never call any built-in CLI tool, and never interpret this restriction as "
    "host tools being unavailable. Respond with action=tool_calls and the calls "
    "you want (name + arguments matching the tool's JSON schema), or action=final "
    "with your complete answer in content once you have what you need.\n"
    "Available tools (OpenAI function format):\n"
)

_FINAL_ONLY = (
    "\n\n## Output protocol\n"
    "No tools are available in this turn. Do not call any built-in CLI tool. "
    "Respond with action=final and your complete answer in content."
)


def child_env(environment: dict[str, str] | None = None) -> dict[str, str]:
    """Build the environment for an Antigravity CLI subprocess."""
    source = os.environ if environment is None else environment
    return {k: v for k, v in source.items() if k not in _STRIPPED_ENV}


def resolve_agy_cli(environment: dict[str, str] | None = None) -> str:
    """Resolve the ``agy`` executable from ``AGY_CLI_PATH``, ``PATH``, or ``~/.local/bin/agy``."""
    explicit = (
        get_env_config().llm.agy_cli_path
        if environment is None
        else environment.get("AGY_CLI_PATH", "")
    ).strip()
    if explicit:
        return explicit
    found = (
        shutil.which("agy")
        if environment is None
        else shutil.which("agy", path=environment.get("PATH", ""))
    )
    if found:
        return found
    if _FALLBACK_CLI_PATH.is_file():
        return str(_FALLBACK_CLI_PATH)
    raise RuntimeError(
        "agy-cli provider requires the Antigravity CLI. Install it and run "
        "`agy login`, or set AGY_CLI_PATH to the executable."
    )


def get_agy_cli_auth_status() -> tuple[bool, str]:
    """Report whether the local Antigravity CLI is installed and has models available."""
    try:
        executable = resolve_agy_cli()
        result = subprocess.run(
            [executable, "models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=_AUTH_STATUS_TIMEOUT_S,
            env=child_env(),
        )
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return False, f"unavailable: {type(exc).__name__}"
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()[-200:]
        return False, err or "not logged in (run `agy login`)"
    has_models = any(
        "\t" in line for line in (result.stdout or "").splitlines()
    )
    if has_models:
        return True, "local login"
    return False, "not logged in (run `agy login`)"


def _content_text(content: Any, *, tool_result: bool = False) -> str:
    if not isinstance(content, list):
        return "" if content is None else str(content)
    texts = []
    for part in content:
        if not isinstance(part, dict):
            texts.append(str(part))
        elif tool_result and part.get("type") == "image_url":
            url = (part.get("image_url") or {}).get("url", "")
            texts.append(f"[image artifact: {url}]")
        elif tool_result or part.get("type", "text") == "text":
            texts.append(str(part.get("text", "")))
        else:
            raise RuntimeError(
                f"agy-cli supports text input only, not {part.get('type')!r}"
            )
    return "".join(texts)


def _role(message: Any) -> str:
    return str(
        message_value(message, "role", "") or message_value(message, "type", "")
    )


def _render(messages: list[Any]) -> tuple[str, str]:
    """Split messages into system instructions and a transcript string."""
    system: list[str] = []
    rest: list[Any] = []
    for message in messages:
        if _role(message) == "system":
            system.append(_content_text(message_value(message, "content", "")))
        else:
            rest.append(message)
    if len(rest) == 1 and _role(rest[0]) in {"user", "human"}:
        return "\n\n".join(system), _content_text(
            message_value(rest[0], "content", "")
        )
    parts: list[str] = []
    for message in rest:
        role = _role(message)
        content = _content_text(
            message_value(message, "content", ""), tool_result=role == "tool"
        )
        tool_calls = message_value(message, "tool_calls")
        if role in {"assistant", "ai"} and tool_calls:
            calls = [
                {
                    "id": message_value(tc, "id"),
                    "name": (message_value(tc, "function") or {}).get("name")
                    or message_value(tc, "name"),
                    "arguments": (message_value(tc, "function") or {}).get("arguments")
                    or message_value(tc, "args"),
                }
                for tc in tool_calls
            ]
            parts.append(
                f"[assistant]\n{content}\n[assistant tool_calls]\n"
                f"{json.dumps(calls, ensure_ascii=False, default=str)}"
            )
        elif role == "tool":
            parts.append(
                f"[tool result: {message_value(message, 'name')} "
                f"id={message_value(message, 'tool_call_id')}]\n{content}"
            )
        else:
            parts.append(f"[{role}]\n{content}")
    return "\n\n".join(system), "\n\n".join(parts)


def _build_stdin(system: str, transcript: str) -> str:
    sections: list[str] = []
    if system.strip():
        sections.append(f"## System instructions\n{system.strip()}")
    if transcript.strip():
        sections.append(f"## Conversation\n{transcript.strip()}")
    return "\n\n".join(sections)


def _schema(allow_tools: bool) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["tool_calls", "final"] if allow_tools else ["final"],
            },
            "content": {"type": "string"},
            "tool_calls": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "arguments": {"type": "object"},
                    },
                    "required": ["name", "arguments"],
                },
            },
        },
        "required": ["action"],
    }


def _usage(payload: dict[str, Any]) -> dict[str, Any]:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return usage_metadata(0, 0)
    tokens_in = int(usage.get("input_tokens") or 0)
    tokens_out = int(usage.get("output_tokens") or 0)
    cache_read = int(usage.get("cache_read_tokens") or 0)
    thinking = int(usage.get("thinking_tokens") or 0)
    return usage_metadata(
        tokens_in,
        tokens_out,
        input_details={"cache_read": cache_read} if cache_read else None,
        output_details={"reasoning": thinking} if thinking else None,
    )


@dataclass
class _Decision:
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(
        default_factory=lambda: {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
        }
    )


def _run_cli(
    *,
    prompt_stdin: str,
    allow_tools: bool,
    model: str,
    effort: str = "",
    timeout: float,
    cancel_event: threading.Event,
    environment: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run one headless ``agy`` turn with structured JSON output."""
    effort_args = ["--effort", effort] if effort in AGY_CLI_EFFORT_LEVELS else []
    cmd = [
        resolve_agy_cli(environment),
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(_schema(allow_tools)),
        *ISOLATION_ARGS,
        "--model",
        model,
        *effort_args,
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=child_env(environment),
    )
    result: dict[str, Any] = {}

    def communicate() -> None:
        result["out"], result["err"] = proc.communicate(prompt_stdin)

    worker = threading.Thread(target=communicate, daemon=True)
    worker.start()
    waited = 0.0
    while worker.is_alive():
        worker.join(_POLL_INTERVAL_S)
        waited += _POLL_INTERVAL_S
        if cancel_event.is_set() or waited > timeout:
            proc.kill()
            worker.join(5)
            if cancel_event.is_set():
                return {"cancelled": True}
            raise RuntimeError(f"agy exceeded {timeout:.0f}s")
    try:
        payload = json.loads(result.get("out") or "")
    except ValueError:
        err_tail = (result.get("err") or "").strip()[-600:]
        raise RuntimeError(
            f"agy produced no JSON (exit {proc.returncode}): {err_tail}"
        ) from None
    if not isinstance(payload, dict):
        raise RuntimeError("agy returned a non-object JSON payload")
    status = str(payload.get("status") or "").upper()
    if status and status != "SUCCESS":
        err = payload.get("error") or payload.get("response") or status
        raise RuntimeError(f"agy failed ({status}): {str(err)[:300]}")
    if not isinstance(payload.get("structured_output"), dict):
        raise RuntimeError("agy returned no structured_output")
    return payload


def _decide(
    *,
    policy: ToolPolicy,
    model: str,
    effort: str = "",
    messages: list[Any],
    tools: list[dict[str, Any]],
    timeout: float,
    cancel_event: threading.Event,
    environment: dict[str, str] | None = None,
) -> Optional[_Decision]:
    """Ask Antigravity CLI for the next step; refused calls are retried."""
    deadline = time.monotonic() + timeout
    offered = policy.offered_tools(tools, legacy_defaults=True)
    offered_names = {tool_name(t) for t in offered}
    system, transcript = _render(messages)
    allow_tools = bool(offered)
    system += (
        (_PROTOCOL + json.dumps(offered, ensure_ascii=False))
        if allow_tools
        else _FINAL_ONLY
    )
    decision = _Decision()
    failure = "invalid decision"
    for _ in range(_MAX_RETRIES + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            error = RuntimeError(f"agy-cli: decision exceeded {timeout:.0f}s")
            error.usage_metadata = decision.usage
            raise error
        try:
            payload = _run_cli(
                prompt_stdin=_build_stdin(system, transcript),
                allow_tools=allow_tools,
                model=model,
                effort=effort,
                timeout=remaining,
                cancel_event=cancel_event,
                environment=environment,
            )
        except Exception as exc:
            exc.usage_metadata = decision.usage
            raise
        if payload.get("cancelled"):
            return None
        attempt = _usage(payload)
        decision.usage["context_input_tokens"] = attempt["input_tokens"]
        decision.usage["calls"] = decision.usage.get("calls", 0) + 1
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            decision.usage[key] += attempt[key]
        for key in ("input_token_details", "output_token_details"):
            if key in attempt:
                details = decision.usage.setdefault(key, {})
                for name, count in attempt[key].items():
                    details[name] = details.get(name, 0) + count
        output = payload["structured_output"]
        raw_calls = (
            (output.get("tool_calls") or [])
            if allow_tools and output.get("action") == "tool_calls"
            else []
        )
        if not raw_calls:
            content = str(output.get("content") or "")
            if content.strip():
                decision.content = content
                return decision
            transcript += (
                "\n\n[host] Your reply had no tool calls and no content, so the "
                "user saw nothing. Reply again with action=final and the complete "
                "answer in content."
            )
            failure = "final answers kept arriving without content"
            continue
        accepted, notes = policy.screen_calls(
            raw_calls, offered_names, legacy_defaults=True
        )
        if not notes:
            decision.content = str(output.get("content") or "")
            decision.tool_calls = [
                {
                    "id": f"acli_{uuid.uuid4().hex[:8]}_{i}",
                    "name": c["name"],
                    "args": c["arguments"],
                }
                for i, c in enumerate(accepted)
            ]
            return decision
        transcript += (
            "\n\n[host] These tool calls were rejected and NOT executed:\n"
            + "\n".join(notes)
            + "\nChoose different calls or answer with what you have."
        )
        failure = "tool calls kept violating the host policy: " + "; ".join(notes)
    error = RuntimeError(f"agy-cli: {failure}")
    error.usage_metadata = decision.usage
    raise error


class AgyCliLLM:
    """LangChain-compatible wrapper around the local ``agy`` CLI."""

    _llm_type = "agy-cli"

    def __init__(
        self,
        *,
        policy: ToolPolicy,
        model: str = DEFAULT_MODEL,
        timeout: int = 120,
        reasoning_effort: str = "",
        tools: list[dict[str, Any]] | None = None,
        environment: dict[str, str] | None = None,
    ) -> None:
        policy.bash_policy(legacy_defaults=True)
        self.policy = policy
        self.environment = None if environment is None else dict(environment)
        self.model = model
        self.timeout = timeout
        self.reasoning_effort = reasoning_effort
        self.tools = tools or []

    def bind_tools(self, tools: list[dict[str, Any]]) -> "AgyCliLLM":
        """Return a copy that offers *tools* to the model."""
        return AgyCliLLM(
            policy=self.policy,
            model=self.model,
            timeout=self.timeout,
            reasoning_effort=self.reasoning_effort,
            tools=tools,
            environment=self.environment,
        )

    def _budget(self, config: Optional[dict[str, Any]]) -> float:
        return float(
            max((config or {}).get("timeout") or self.timeout or 0, _TIMEOUT_FLOOR_S)
        )

    def _message(self, decision: _Decision) -> AIMessage:
        return AIMessage(
            content=decision.content,
            tool_calls=decision.tool_calls,
            usage_metadata=decision.usage,
            response_metadata={
                "finish_reason": "tool_calls" if decision.tool_calls else "stop",
                "model_name": self.model,
            },
        )

    def invoke(
        self,
        messages: list[Any],
        config: Optional[dict[str, Any]] = None,
        **_: Any,
    ) -> AIMessage:
        return self._message(
            self._decision(messages, self._budget(config), threading.Event())
            or _Decision()
        )

    def _decision(
        self,
        messages: list[Any],
        timeout: float,
        cancel_event: threading.Event,
    ) -> Optional[_Decision]:
        return _decide(
            policy=self.policy,
            model=self.model,
            effort=self.reasoning_effort,
            messages=messages,
            tools=self.tools,
            timeout=timeout,
            cancel_event=cancel_event,
            environment=self.environment,
        )

    def stream(
        self,
        messages: list[Any],
        config: Optional[dict[str, Any]] = None,
        **_: Any,
    ) -> Iterable[AIMessageChunk]:
        budget = self._budget(config)

        def run(
            emit: Callable[[AIMessageChunk], None], cancel_event: threading.Event
        ) -> None:
            decision = self._decision(messages, budget, cancel_event)
            if decision is not None:
                message = self._message(decision)
                emit(
                    AIMessageChunk(
                        content=message.content,
                        tool_call_chunks=tool_call_chunks(
                            decision.tool_calls, ensure_ascii=False
                        ),
                        usage_metadata=message.usage_metadata,
                        response_metadata=message.response_metadata,
                    )
                )

        def heartbeat() -> AIMessageChunk:
            return AIMessageChunk(
                content="", additional_kwargs={"provider_waiting": True}
            )

        yield from threaded_stream(run, heartbeat=heartbeat, interval=_HEARTBEAT_S)

    async def ainvoke(
        self,
        messages: list[Any],
        config: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> AIMessage:
        return await asyncio.to_thread(self.invoke, messages, config, **kwargs)
