"""Claude Code CLI provider: the local ``claude -p`` as a decision-only chat model."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from collections.abc import Callable
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from langchain_core.messages import AIMessage, AIMessageChunk

from src.providers.messages import message_value
from src.providers.response import tool_call_chunks, usage_metadata
from src.providers.stream_guard import threaded_stream

from src.config.accessor import get_env_config
from src.product.tool_policy import (
    ToolPolicy,
    tool_name,
)

DEFAULT_MODEL = "claude-opus-5-5"
_TIMEOUT_FLOOR_S = 600
_AUTH_STATUS_TIMEOUT_S = 15
_MAX_RETRIES = 3
# Claude Code caps each model reply with this variable and fails the turn with the marker below.
_MAX_OUTPUT_ENV = "CLAUDE_CODE_MAX_OUTPUT_TOKENS"
_OUTPUT_LIMIT_MARKER = "output token maximum"
_CONTINUATION_PREFIX = "Output token limit hit."
_POLL_INTERVAL_S = 0.5
_HEARTBEAT_S = 1.0

# The settings form narrows these effort levels to the selected model.
CLAUDE_CLI_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

# Isolate Claude subprocesses from user hooks, MCP servers and native tools.
ISOLATION_ARGS = (
    "--restricted",
    "--strict-mcp-config",
    "--tools",
    "",
    "--no-session-persistence",
)

# Use the local Claude login without inheriting another provider’s credentials.
_STRIPPED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")


def child_env(environment: dict[str, str] | None = None) -> dict[str, str]:
    """Build the environment for a Claude Code subprocess.

    Args:
        environment: Source environment, defaulting to the current process environment.

    Returns:
        A copy with the Anthropic API key, auth token, and base URL removed.
    """
    return {k: v for k, v in (os.environ if environment is None else environment).items() if k not in _STRIPPED_ENV}


_PROTOCOL = (
    "\n\n## Tool-calling protocol\n"
    "You cannot execute tools yourself; the host executes them and returns the "
    "results in the next turn. The CLI's native tools are disabled: never call "
    "them, and never interpret their refusal as host tools being unavailable. "
    "Respond with action=tool_calls and the calls you "
    "want (name + arguments that match the tool's JSON schema), or action=final "
    "with your complete answer in content once you have what you need.\n"
    "Available tools (OpenAI function format):\n"
)
_FINAL_ONLY = (
    "\n\n## Output protocol\n"
    "No tools are available in this turn. Respond with action=final and your "
    "complete answer in content."
)

# Where the native Claude Code installer puts the executable; checked last.
_FALLBACK_CLI_PATH = Path.home() / ".local" / "bin" / "claude"


def resolve_claude_cli(environment: dict[str, str] | None = None) -> str:
    """Resolve the Claude executable from the configured path, PATH, or local install.

    Args:
        environment: Optional environment supplying the configured path and PATH. None uses process
            settings.

    Returns:
        Path or command name of the executable to run.

    Raises:
        RuntimeError: If no executable was found.
    """
    explicit = (get_env_config().llm.claude_cli_path if environment is None else environment.get("CLAUDE_CLI_PATH", "")).strip()
    if explicit:
        return explicit
    found = shutil.which("claude") if environment is None else shutil.which("claude", path=environment.get("PATH", ""))
    if found:
        return found
    if _FALLBACK_CLI_PATH.is_file():
        return str(_FALLBACK_CLI_PATH)
    raise RuntimeError(
        "claude-cli provider requires the Claude Code CLI. Install it and run "
        "`claude auth login`, or set CLAUDE_CLI_PATH to the executable."
    )


def get_claude_cli_auth_status() -> tuple[bool, str]:
    """Report the local Claude Code login under the same environment as a turn.

    Returns:
        A pair of the login flag and authentication method or status message. CLI and JSON decoding
        failures report an unavailable status.
    """
    try:
        result = subprocess.run(
            [resolve_claude_cli(), "auth", "status"],
            capture_output=True,
            text=True,
            timeout=_AUTH_STATUS_TIMEOUT_S,
            env=child_env(),
        )
        payload = json.loads(result.stdout or "{}")
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        return False, f"unavailable: {type(exc).__name__}"
    logged_in = bool(payload.get("loggedIn"))
    return logged_in, str(
        payload.get("authMethod") or ("logged in" if logged_in else "not logged in")
    )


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
            # Refuse unsupported images before answering without them.
            raise RuntimeError(f"claude-cli supports text input only, not {part.get('type')!r}")
    return "".join(texts)


def _role(message: Any) -> str:
    return str(
        message_value(message, "role", "") or message_value(message, "type", "")
    )


def _render(messages: list[Any]) -> tuple[str, str]:
    """Split messages into the system prompt and the stdin transcript."""
    system: list[str] = []
    rest: list[Any] = []
    for message in messages:
        role = _role(message)
        if role == "system":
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
        content = _content_text(message_value(message, "content", ""), tool_result=role == "tool")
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
                f"[assistant]\n{content}\n[assistant tool_calls]\n{json.dumps(calls, ensure_ascii=False, default=str)}"
            )
        elif role == "tool":
            parts.append(
                f"[tool result: {message_value(message, 'name')} id={message_value(message, 'tool_call_id')}]\n{content}"
            )
        else:
            parts.append(f"[{role}]\n{content}")
    return "\n\n".join(system), "\n\n".join(parts)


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
    finish_reason: str | None = None


def _run_cli(
    *,
    system: str,
    user_input: str,
    allow_tools: bool,
    model: str,
    effort: str = "",
    timeout: float,
    cancel_event: threading.Event,
    environment: dict[str, str] | None = None,
    max_output_tokens: int | None = None,
) -> dict[str, Any]:
    """Run one ``claude -p`` turn and return its parsed JSON result."""
    fd, system_path = tempfile.mkstemp(prefix="vibe-claude-cli-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(system)
        effort_args = ["--effort", effort] if effort in CLAUDE_CLI_EFFORT_LEVELS else []
        cmd = [
            resolve_claude_cli(environment),
            "-p",
            *ISOLATION_ARGS,
            "--output-format",
            "stream-json",
            "--verbose",
            "--model",
            model,
            *effort_args,
            "--system-prompt-file",
            system_path,
            "--json-schema",
            json.dumps(_schema(allow_tools)),
        ]
        env = child_env(environment)
        if max_output_tokens:
            env[_MAX_OUTPUT_ENV] = str(max_output_tokens)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        result: dict[str, Any] = {}

        def communicate() -> None:
            """Send input to the child, read its events and stop it once it continues past the cap."""
            # Drain stderr alongside stdout: a child that fills the stderr pipe would block forever.
            errors = threading.Thread(target=lambda: result.__setitem__("err", proc.stderr.read()), daemon=True)
            errors.start()
            try:
                proc.stdin.write(user_input)
                proc.stdin.close()
            except OSError:
                pass
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get("type")
                if kind == "assistant":
                    result.setdefault("first_reply", event)
                elif kind == "result":
                    result["payload"] = event
                if max_output_tokens and _is_continuation(event):
                    # Claude Code resumes up to three more replies past the cap; one capped reply is the quote.
                    result["limited"] = True
                    proc.kill()
                    break
            proc.wait()
            errors.join()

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
                raise RuntimeError(f"claude -p exceeded {timeout:.0f}s")
    finally:
        try:
            os.unlink(system_path)
        except OSError:
            pass
    if result.get("limited"):
        return {"output_limited": True, "usage": _capped_usage(result.get("first_reply") or {}, max_output_tokens)}
    payload = result.get("payload")
    if payload is None:
        raise RuntimeError(
            f"claude -p returned no result message (exit {proc.returncode}): {(result.get('err') or '')[:300]}"
        )
    if payload.get("is_error") and max_output_tokens and _OUTPUT_LIMIT_MARKER in str(payload.get("result")):
        return {"output_limited": True, "usage": payload.get("usage") or {}}
    if payload.get("is_error"):
        raise RuntimeError(
            f"claude -p failed: {payload.get('subtype')} {str(payload.get('result'))[:300]}"
        )
    if not isinstance(payload.get("structured_output"), dict):
        raise RuntimeError("claude -p returned no structured_output")
    return payload


def _is_continuation(event: dict[str, Any]) -> bool:
    if event.get("type") != "user":
        return False
    content = (event.get("message") or {}).get("content")
    return isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") == "text"
        and str(part.get("text", "")).startswith(_CONTINUATION_PREFIX)
        for part in content
    )


def _capped_usage(first_reply: dict[str, Any], max_output_tokens: int) -> dict[str, Any]:
    usage = dict((first_reply.get("message") or {}).get("usage") or {})
    # Streamed replies report a partial output count; a reply stopped at the cap used the whole cap.
    usage["output_tokens"] = max_output_tokens
    return usage


def _usage(payload: dict[str, Any]) -> dict[str, Any]:
    usage = payload.get("usage") or {}
    creation = usage.get("cache_creation") or {}
    cache_creation = int(usage.get("cache_creation_input_tokens") or 0)
    if "cache_creation_input_tokens" not in usage:
        cache_creation = sum(
            int(creation.get(key, usage.get(key)) or 0)
            for key in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
        )
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    tokens_in = int(usage.get("input_tokens") or 0) + cache_creation + cache_read
    tokens_out = int(usage.get("output_tokens") or 0)
    return usage_metadata(
        tokens_in,
        tokens_out,
        input_details={"cache_read": cache_read, "cache_creation": cache_creation}
        if cache_read or cache_creation else None,
    )


def _native_attempt_reason(payload: dict[str, Any]) -> str:
    """Identify a native tool attempt without parsing the model's prose."""
    if payload.get("permission_denials"):
        return "permission_denials is non-empty"
    turns = payload.get("num_turns")
    if isinstance(turns, int) and turns > 2:
        # Only extra turns suggest a native tool attempt when denials are absent.
        return f"num_turns={turns}"
    return ""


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
    max_output_tokens: int | None = None,
    admission: Callable[[int, int], None] | None = None,
) -> Optional[_Decision]:
    """Ask the CLI for the next step; refused calls are fed back for a new choice.

    With ``admission``, the single request is approved before the CLI starts and is never retried.
    """
    deadline = time.monotonic() + timeout
    offered = policy.offered_tools(tools, legacy_defaults=True)
    offered_names = {tool_name(t) for t in offered}
    system, user_input = _render(messages)
    allow_tools = bool(offered)
    system += (
        (_PROTOCOL + json.dumps(offered, ensure_ascii=False))
        if allow_tools
        else _FINAL_ONLY
    )
    decision = _Decision()
    # The budget approves exactly one request; feeding a refusal back would be a second one.
    attempts = 1 if admission is not None else _MAX_RETRIES + 1
    for _ in range(attempts):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            error = RuntimeError(f"claude-cli: decision exceeded {timeout:.0f}s")
            error.usage_metadata = decision.usage
            raise error
        if admission is not None:
            admission(len(system.encode("utf-8")) + len(user_input.encode("utf-8")), max_output_tokens)
        try:
            payload = _run_cli(
                system=system,
                user_input=user_input,
                allow_tools=allow_tools,
                model=model,
                effort=effort,
                timeout=remaining,
                cancel_event=cancel_event,
                environment=environment,
                max_output_tokens=max_output_tokens,
            )
        except Exception as exc:
            exc.usage_metadata = decision.usage
            raise
        if payload.get("cancelled"):
            return None
        attempt = _usage(payload)
        limited = payload.get("output_limited", False)
        # Billing counts all attempts, while compaction sees the latest prompt only.
        decision.usage["context_input_tokens"] = attempt["input_tokens"]
        decision.usage["calls"] = decision.usage.get("calls", 0) + 1
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            decision.usage[key] += attempt[key]
        for key in ("input_token_details", "output_token_details"):
            if key in attempt:
                details = decision.usage.setdefault(key, {})
                for name, count in attempt[key].items():
                    details[name] = details.get(name, 0) + count
        if limited:
            decision.finish_reason = "length"
            return decision
        output = payload["structured_output"]
        calls = (
            (output.get("tool_calls") or [])
            if allow_tools and output.get("action") == "tool_calls"
            else []
        )
        if not calls:
            native_reason = _native_attempt_reason(payload) if allow_tools else ""
            if native_reason:
                user_input += (
                    "\n\n[host] Native tool calls were attempted and refused; none was executed "
                    f"({native_reason}). This does not mean the host tools are unavailable or broken. "
                    "Do not call the CLI's native tools. Reply again with action=tool_calls "
                    "using the host-provided schemas, or action=final with a complete answer "
                    "in content if no tool is needed."
                )
                failure = f"native tool calls kept bypassing the host protocol ({native_reason})"
                continue
            # Avoid displaying raw structured JSON as the assistant answer.
            content = str(output.get("content") or "")
            if content.strip():
                decision.content = content
                return decision
            user_input += (
                "\n\n[host] Your reply had no tool calls and no content, so the user saw nothing. "
                "Reply again with action=final and the complete answer in content."
            )
            failure = "final answers kept arriving without content"
            continue
        accepted, notes = policy.screen_calls(calls, offered_names, legacy_defaults=True)
        if not notes:
            decision.content = str(output.get("content") or "")
            decision.tool_calls = [
                {
                    "id": f"ccli_{uuid.uuid4().hex[:8]}_{i}",
                    "name": c["name"],
                    "args": c["arguments"],
                }
                for i, c in enumerate(accepted)
            ]
            return decision
        user_input += (
            "\n\n[host] These tool calls were rejected and NOT executed:\n"
            + "\n".join(notes)
            + "\nChoose different calls or answer with what you have."
        )
        failure = "tool calls kept violating the host policy: " + "; ".join(notes)
    error = RuntimeError(f"claude-cli: {failure}")
    error.usage_metadata = decision.usage
    raise error


class ClaudeCliLLM:
    """LangChain-compatible wrapper around the local ``claude -p`` CLI.

    Args:
        policy: Host tool policy used to validate the shell policy at initialization.
        model: Claude model name or alias.
        timeout: Default decision timeout in seconds, subject to the CLI timeout floor.
        reasoning_effort: Optional effort argument for CLI decisions.
        tools: Tool definitions offered to the model in the host tool protocol.
        environment: Provider environment snapshot. None uses the process environment.
    """

    _llm_type = "claude-cli"

    def __init__(
        self,
        *,
        policy: ToolPolicy,
        model: str = DEFAULT_MODEL,
        timeout: int = 120,
        reasoning_effort: str = "",
        tools: list[dict[str, Any]] | None = None,
        environment: dict[str, str] | None = None,
        max_output_tokens: int | None = None,
    ) -> None:
        """Configure one CLI-backed model."""
        policy.bash_policy(legacy_defaults=True)
        self.policy = policy
        self.environment = None if environment is None else dict(environment)
        self.model = model
        self.timeout = timeout
        self.reasoning_effort = reasoning_effort
        self.tools = tools or []
        self.max_output_tokens = max_output_tokens
        self._admission: Callable[[int, int], None] | None = None

    @contextmanager
    def admitted(self, admit: Callable[[int, int], None]) -> Iterator[None]:
        """Approve this scope's one CLI request through ``admit`` before the process starts.

        Raises:
            RuntimeError: On a second request in the scope, or when the scope ends without one.
        """
        count = 0

        def approve(request_bytes: int, output_tokens: int) -> None:
            nonlocal count
            if count:
                raise RuntimeError("Desk provider attempted an additional request")
            admit(request_bytes, output_tokens)
            count += 1

        self._admission = approve
        try:
            yield
        finally:
            self._admission = None
        if not count:
            raise RuntimeError("Desk output returned without pre-send admission")

    def bind_tools(self, tools: list[dict[str, Any]]) -> "ClaudeCliLLM":
        """Return a copy that offers *tools* to the model.

        Args:
            tools: Tool definitions in OpenAI function format.

        Returns:
            A new instance with the supplied tools and the same model and runtime configuration.
        """
        bound = ClaudeCliLLM(
            policy=self.policy,
            model=self.model,
            timeout=self.timeout,
            reasoning_effort=self.reasoning_effort,
            tools=tools,
            environment=self.environment,
            max_output_tokens=self.max_output_tokens,
        )
        bound._admission = self._admission
        return bound

    def _budget(self, config: Optional[dict[str, Any]]) -> float:
        # Allow for CLI startup and prompt-cache creation.
        return float(
            max((config or {}).get("timeout") or self.timeout or 0, _TIMEOUT_FLOOR_S)
        )

    def _message(self, decision: _Decision) -> AIMessage:
        return AIMessage(
            content=decision.content,
            tool_calls=decision.tool_calls,
            usage_metadata=decision.usage,
            response_metadata={
                "finish_reason": decision.finish_reason or ("tool_calls" if decision.tool_calls else "stop"),
                "model_name": self.model,
            },
        )

    def invoke(
        self, messages: list[Any], config: Optional[dict[str, Any]] = None, **_: Any
    ) -> AIMessage:
        """Run one decision and return it as a single message.

        Args:
            messages: Conversation so far, as LangChain messages or dictionaries.
            config: Optional run config whose timeout overrides the default, subject to the CLI
                timeout floor.
            **_: Additional adapter keywords accepted and ignored.

        Returns:
            The final answer or the tool calls to execute next.
        """
        return self._message(self._decision(messages, self._budget(config), threading.Event()) or _Decision())

    def _decision(
        self, messages: list[Any], timeout: float, cancel_event: threading.Event,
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
            max_output_tokens=self.max_output_tokens,
            admission=self._admission,
        )

    def stream(
        self, messages: list[Any], config: Optional[dict[str, Any]] = None, **_: Any
    ) -> Iterable[AIMessageChunk]:
        """Run one decision, yielding an empty chunk every second until it lands.

        Args:
            messages: Conversation so far, as LangChain messages or dictionaries.
            config: Optional run config whose timeout overrides the default, subject to the CLI
                timeout floor.
            **_: Additional adapter keywords accepted and ignored.

        Yields:
            Empty waiting chunks while the CLI runs, then the decision chunk when available. Closing
            the stream signals cancellation.
        """
        budget = self._budget(config)

        def run(emit: Callable[[AIMessageChunk], None], cancel_event: threading.Event) -> None:
            decision = self._decision(messages, budget, cancel_event)
            if decision is not None:
                message = self._message(decision)
                emit(AIMessageChunk(
                    content=message.content,
                    tool_call_chunks=tool_call_chunks(decision.tool_calls, ensure_ascii=False),
                    usage_metadata=message.usage_metadata,
                    response_metadata=message.response_metadata,
                ))

        # Keep a pending CLI decision alive through the caller's idle timeout.
        def heartbeat() -> AIMessageChunk:
            return AIMessageChunk(content="", additional_kwargs={"provider_waiting": True})

        yield from threaded_stream(run, heartbeat=heartbeat, interval=_HEARTBEAT_S)

    async def ainvoke(
        self,
        messages: list[Any],
        config: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> AIMessage:
        """Run :meth:`invoke` in a worker thread.

        Args:
            messages: Conversation so far, as LangChain messages or dictionaries.
            config: Optional run config passed through to invoke.
            **kwargs: Additional keywords passed through to invoke.

        Returns:
            The message returned by invoke.
        """
        return await asyncio.to_thread(self.invoke, messages, config, **kwargs)


_MODEL_LIST_TIMEOUT_S = 30
_MODEL_LIST_TTL_S = 300


@dataclass(frozen=True)
class ClaudeCliModel:
    """Model available to the local Claude login and its supported effort levels."""

    model_id: str
    effort_levels: tuple[str, ...]


_model_cache: dict[str, tuple[float, tuple[ClaudeCliModel, ...]]] = {}
# Serialize discovery to avoid redundant subprocesses.
_model_cache_lock = threading.Lock()


def list_claude_cli_models(*, refresh: bool = False) -> tuple[ClaudeCliModel, ...]:
    """Return the models the local Claude Code login can run.

    Args:
        refresh: Skip the cached list and ask the CLI again.

    Returns:
        One entry per distinct full model name, in the CLI's order.

    Raises:
        RuntimeError: If the CLI is unavailable or the query produces no models.
    """
    executable = resolve_claude_cli()
    with _model_cache_lock:
        cached = _model_cache.get(executable)
        if cached and not refresh and time.monotonic() - cached[0] < _MODEL_LIST_TTL_S:
            return cached[1]
        models = _query_claude_cli_models(executable)
        _model_cache[executable] = (time.monotonic(), models)
        return models


def _query_claude_cli_models(executable: str) -> tuple[ClaudeCliModel, ...]:
    request = {
        "type": "control_request",
        "request_id": f"models_{uuid.uuid4().hex[:8]}",
        "request": {"subtype": "initialize"},
    }
    try:
        result = subprocess.run(
            [
                executable,
                "-p",
                *ISOLATION_ARGS,
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--verbose",
            ],
            input=json.dumps(request) + "\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=_MODEL_LIST_TIMEOUT_S,
            env=child_env(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(
            f"claude model list unavailable: {type(exc).__name__}"
        ) from exc
    raw_models: list[Any] = []
    for line in (result.stdout or "").splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("type") == "control_response":
            outer = message.get("response")
            inner = outer.get("response") if isinstance(outer, dict) else None
            models_field = inner.get("models") if isinstance(inner, dict) else None
            raw_models = models_field if isinstance(models_field, list) else []
            break
    models: list[ClaudeCliModel] = []
    seen: set[str] = set()
    for entry in raw_models:
        if not isinstance(entry, dict):
            continue
        model_id = str(entry.get("resolvedModel") or "").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        levels = (
            (entry.get("supportedEffortLevels") or [])
            if entry.get("supportsEffort")
            else []
        )
        models.append(
            ClaudeCliModel(
                model_id=model_id,
                effort_levels=tuple(
                    level for level in levels if level in CLAUDE_CLI_EFFORT_LEVELS
                ),
            )
        )
    if not models:
        raise RuntimeError(
            f"claude model list unavailable (exit {result.returncode}): "
            f"{(result.stderr or '')[:300]}"
        )
    return tuple(models)
