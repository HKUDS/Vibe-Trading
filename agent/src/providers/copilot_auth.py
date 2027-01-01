"""GitHub Copilot SDK adapter."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import shutil
import subprocess
import threading
from time import monotonic
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Optional

from langchain_core.messages import AIMessage, AIMessageChunk

from src.providers.messages import message_value
from src.providers.response import tool_call_chunks
from src.providers.stream_guard import threaded_stream

COPILOT_TOKEN_ENV = "COPILOT_GITHUB_TOKEN"
TOKEN_ENV_NAMES = (COPILOT_TOKEN_ENV, "GH_TOKEN", "GITHUB_TOKEN")
_SUPPORTED_TOKEN_PREFIXES = ("gho_", "ghu_", "github_pat_")


def is_supported_token(token: str) -> bool:
    """Check whether a token has a supported Copilot SDK prefix.

    Args:
        token: Candidate token string.

    Returns:
        True for a nonempty token with a supported prefix.
    """
    return bool(token) and token.startswith(_SUPPORTED_TOKEN_PREFIXES)


def gh_cli_token(*, stored_only: bool = False) -> str:
    """Return a supported token from ``gh auth token``, if available.

    Args:
        stored_only: Whether to omit environment token overrides when calling gh.

    Returns:
        A supported token from a successful CLI command, or an empty string.
    """
    executable = shutil.which("gh")
    if not executable:
        return ""
    try:
        result = subprocess.run(
            [executable, "auth", "token"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            **({"env": {k: v for k, v in os.environ.items() if k not in {"GH_TOKEN", "GITHUB_TOKEN"}}} if stored_only else {}),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    token = result.stdout.strip()
    return token if result.returncode == 0 and is_supported_token(token) else ""


def resolve_copilot_token() -> tuple[str, str]:
    """Resolve Copilot credentials from the environment or GitHub CLI.

    Returns:
        A pair of the token and its source, preferring supported environment values, or two empty
        strings if unavailable.
    """
    for name in TOKEN_ENV_NAMES:
        token = os.getenv(name, "").strip()  # noqa: env-gate - provider credential
        if is_supported_token(token):
            return token, name
    token = gh_cli_token()
    return (token, "gh auth token") if token else ("", "")


_GH_CLI_TOKEN_TTL_SECONDS = 60.0
_gh_cli_token_cache: tuple[float, str] | None = None
_gh_cli_token_lock = threading.Lock()


def _gh_cli_token() -> str:
    """Return an explicit Copilot token; the SDK handles stored credentials."""
    global _gh_cli_token_cache

    with _gh_cli_token_lock:
        now = monotonic()
        if _gh_cli_token_cache is not None and now - _gh_cli_token_cache[0] < _GH_CLI_TOKEN_TTL_SECONDS:
            return _gh_cli_token_cache[1]

        token = resolve_copilot_token()[0]
        _gh_cli_token_cache = (monotonic(), token)
        return token


def _client_options(token: str | None = None) -> dict[str, Any]:
    """Return explicit SDK options without disabling stored CLI credentials."""
    if token is None:
        token, _source = resolve_copilot_token()
    elif not token:
        token = gh_cli_token(stored_only=True)
        if not token:
            # Keep stored CLI login available without inheriting a later token.
            excluded = {*TOKEN_ENV_NAMES, "COPILOT_SDK_AUTH_TOKEN"}
            return {"env": {k: v for k, v in os.environ.items() if k not in excluded}}
    return {"github_token": token} if token else {}


def get_copilot_auth_status() -> tuple[bool, str]:
    """Return the official SDK's authentication status.

    Returns:
        The authentication flag and status message, login name, or reason the SDK check failed.
    """
    result: queue.Queue[Any] = queue.Queue(maxsize=1)

    async def check() -> tuple[bool, str]:
        try:
            from copilot import CopilotClient
        except ImportError:
            return False, (
                "github-copilot-sdk is not installed - "
                'pip install "vibe-trading-ai[copilot]"'
            )

        async with CopilotClient(**_client_options()) as client:
            status = await client.get_auth_status()
            return bool(status.isAuthenticated), str(
                status.statusMessage or status.login or "not authenticated"
            )

    def run() -> None:
        try:
            result.put(asyncio.run(check()))
        except Exception as exc:
            result.put((False, f"{type(exc).__name__}: {exc}"))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join()
    return result.get()


@dataclass
class _CopilotResult:
    content: str = ""
    model: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    usage_seen: bool = False
    finish_reason: str | None = None


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(item.get("text", ""))
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        )
    return str(content or "")


def _convert_messages(messages: list[Any]) -> tuple[str, str]:
    """Convert chat history into one SDK turn while preserving role boundaries."""
    system: list[str] = []
    transcript: list[dict[str, Any]] = []
    for message in messages:
        role = str(message_value(message, "role", "") or "")
        if not role:
            message_type = str(message_value(message, "type", "") or "")
            role = {
                "human": "user",
                "ai": "assistant",
                "system": "system",
                "tool": "tool",
            }.get(message_type, message_type or "user")
        content = _content_text(message_value(message, "content", ""))
        if role == "system":
            if content:
                system.append(content)
            continue
        item: dict[str, Any] = {"role": role, "content": content}
        tool_call_id = message_value(message, "tool_call_id")
        if tool_call_id:
            item["tool_call_id"] = str(tool_call_id)
        tool_calls = message_value(message, "tool_calls")
        if tool_calls:
            item["tool_calls"] = tool_calls
        transcript.append(item)

    prompt = (
        "Continue the following conversation and produce only the next assistant "
        "response. Preserve tool-call behavior.\n\n"
        + json.dumps(transcript, ensure_ascii=False, default=str)
    )
    return "\n\n".join(system), prompt


def _convert_tools(tools: list[dict[str, Any]]) -> list[Any]:
    try:
        from copilot.tools import Tool
    except ImportError as exc:
        raise RuntimeError(
            "GitHub Copilot provider requires github-copilot-sdk. Install the optional "
            'extra: pip install "vibe-trading-ai[copilot]" (or pip install github-copilot-sdk).'
        ) from exc

    converted = []
    for entry in tools:
        function = entry.get("function", entry)
        name = str(function.get("name", "")).strip()
        if not name:
            continue
        parameters = function.get("parameters")
        converted.append(
            Tool(
                name=name,
                description=str(function.get("description", "") or ""),
                parameters=parameters if isinstance(parameters, dict) else {},
                overrides_built_in_tool=True,
                defer="never",
            )
        )
    return converted


async def _run_copilot(
    *,
    model: str,
    messages: list[Any],
    tools: list[dict[str, Any]],
    timeout: float,
    emit: Callable[[str, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    token: str | None = None,
    max_output_tokens: int | None = None,
) -> _CopilotResult:
    try:
        from copilot import CopilotClient, ToolSet
        from copilot.session_events import (
            AssistantMessageData,
            AssistantMessageDeltaData,
            AssistantReasoningDeltaData,
            ExternalToolRequestedData,
            SessionErrorData,
            SessionIdleData,
        )
        from copilot import session_events as _session_events

        AssistantUsageData = getattr(_session_events, "AssistantUsageData", ())
    except ImportError as exc:
        raise RuntimeError(
            "GitHub Copilot provider requires github-copilot-sdk. Install the optional "
            'extra: pip install "vibe-trading-ai[copilot]" (or pip install github-copilot-sdk).'
        ) from exc

    system_message, prompt = _convert_messages(messages)
    result = _CopilotResult(tool_calls=[])
    finished = asyncio.Event()
    tool_requested = asyncio.Event()
    error: list[Exception] = []

    def add_tool_call(tool_call_id: str, name: str, arguments: Any) -> None:
        assert result.tool_calls is not None
        if any(item["id"] == tool_call_id for item in result.tool_calls):
            return
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {}
        result.tool_calls.append(
            {
                "id": tool_call_id,
                "name": name,
                "args": arguments if isinstance(arguments, dict) else {},
                "type": "tool_call",
            }
        )

    def on_event(event: Any) -> None:
        data = event.data
        if isinstance(data, AssistantMessageDeltaData):
            if emit and data.delta_content:
                emit("text", data.delta_content)
        elif isinstance(data, AssistantReasoningDeltaData):
            if emit and data.delta_content:
                emit("reasoning", data.delta_content)
        elif isinstance(data, AssistantMessageData):
            result.content = data.content or result.content
            result.model = data.model or result.model
            for request in data.tool_requests or []:
                add_tool_call(request.tool_call_id, request.name, request.arguments)
            if data.tool_requests:
                tool_requested.set()
        elif isinstance(data, AssistantUsageData):
            result.usage_seen = True
            result.input_tokens += data.input_tokens or 0
            result.output_tokens += data.output_tokens or 0
            result.cache_read_tokens += data.cache_read_tokens or 0
            result.cache_write_tokens += data.cache_write_tokens or 0
            result.finish_reason = data.finish_reason or result.finish_reason
        elif isinstance(data, ExternalToolRequestedData):
            add_tool_call(data.tool_call_id, data.tool_name, data.arguments)
            tool_requested.set()
        elif isinstance(data, SessionErrorData):
            error.append(RuntimeError(f"GitHub Copilot SDK error: {data.message}"))
            finished.set()
        elif isinstance(data, SessionIdleData):
            finished.set()

    try:
        async with CopilotClient(**_client_options(token)) as client:
            sdk_tools = _convert_tools(tools)
            available_tools = ToolSet()
            for tool in sdk_tools:
                available_tools.add_custom(tool.name)
            session_options: dict[str, Any] = {
                "model": model,
                "tools": sdk_tools,
                "available_tools": available_tools,
                "streaming": emit is not None,
                "enable_config_discovery": False,
                "enable_session_store": False,
                "enable_skills": False,
                "skip_custom_instructions": True,
                "on_event": on_event,
            }
            if max_output_tokens:
                from copilot.session import ModelCapabilitiesOverride, ModelLimitsOverride

                session_options["model_capabilities"] = ModelCapabilitiesOverride(
                    limits=ModelLimitsOverride(max_output_tokens=max_output_tokens)
                )
            if system_message:
                session_options["system_message"] = {
                    "mode": "append",
                    "content": system_message,
                }
            async with await client.create_session(**session_options) as session:
                await session.send(prompt)
                finish_task = asyncio.create_task(finished.wait())
                tool_task = asyncio.create_task(tool_requested.wait())

                async def watch_cancel() -> None:
                    """Abort the SDK turn when the caller signals cancellation."""
                    if cancel_event is None:
                        return
                    while not cancel_event.is_set():
                        await asyncio.sleep(0.05)
                    await session.abort()
                    finished.set()

                cancel_task = asyncio.create_task(watch_cancel())
                try:
                    done, _pending = await asyncio.wait_for(
                        asyncio.wait(
                            {finish_task, tool_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        ),
                        timeout=timeout,
                    )
                    if tool_task in done:
                        # Debounce to collect parallel tool requests before returning.
                        await asyncio.sleep(0.1)
                finally:
                    for task in (finish_task, tool_task, cancel_task):
                        task.cancel()
                    await asyncio.gather(
                        finish_task,
                        tool_task,
                        cancel_task,
                        return_exceptions=True,
                    )
                if result.tool_calls and not (cancel_event and cancel_event.is_set()):
                    await session.abort()

    except Exception as exc:
        _attach_usage(exc, result)
        raise
    if error:
        _attach_usage(error[0], result)
        raise error[0]
    return result


def _attach_usage(exc: BaseException, result: _CopilotResult) -> None:
    usage = _usage_metadata(result)
    if usage is not None and getattr(exc, "usage_metadata", None) is None:
        try:
            exc.usage_metadata = usage
        except AttributeError:
            pass


def _usage_metadata(result: _CopilotResult) -> dict[str, Any] | None:
    if not result.usage_seen:
        return None
    usage: dict[str, Any] = {
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "total_tokens": result.input_tokens + result.output_tokens,
    }
    details = {
        key: count
        for key, count in (("cache_read", result.cache_read_tokens), ("cache_creation", result.cache_write_tokens))
        if count
    }
    if details:
        usage["input_token_details"] = details
    return usage


class CopilotSDKLLM:
    """Minimal LangChain-compatible wrapper around the official Copilot SDK.

    Args:
        model: Model ID to select for Copilot turns.
        timeout: Default request timeout in seconds.
        tools: Optional function tools offered to the Copilot session.
        token: Optional token override supplied to SDK client setup.
        max_tokens: Optional per-turn output ceiling passed to the SDK session. Desk admits
            requests against it before sending because the SDK exposes no HTTP request hook.
    """

    def __init__(
        self,
        *,
        model: str,
        timeout: int = 120,
        tools: list[dict[str, Any]] | None = None,
        token: str | None = None,
        max_tokens: int | None = None,
    ) -> None:
        self.model = model
        self.timeout = timeout
        self.tools = tools or []
        self._token = token
        self.max_tokens = max_tokens
        self.native_output_limit = True

    def bind_tools(self, tools: list[dict[str, Any]]) -> "CopilotSDKLLM":
        """Bind function tools to a copy of the Copilot model.

        Args:
            tools: Tool definitions to offer to the SDK session.

        Returns:
            A new adapter with the supplied tools and the same model, timeout, and token.
        """
        return CopilotSDKLLM(
            model=self.model, timeout=self.timeout, tools=tools, token=self._token, max_tokens=self.max_tokens,
        )

    def _request(
        self, messages: list[Any], timeout: float, **stream_options: Any
    ) -> _CopilotResult:
        return asyncio.run(_run_copilot(
            model=self.model,
            token=self._token,
            messages=messages,
            tools=self.tools,
            timeout=timeout,
            max_output_tokens=self.max_tokens,
            **stream_options,
        ))

    def invoke(
        self,
        messages: list[Any],
        config: Optional[dict[str, Any]] = None,
    ) -> AIMessage:
        """Run a Copilot turn synchronously.

        Args:
            messages: Conversation as SDK-compatible message objects or dictionaries.
            config: Optional run config containing a timeout override in seconds.

        Returns:
            A LangChain message carrying response text, tool calls, and finish and model metadata.
        """
        result = self._request(messages, float((config or {}).get("timeout") or self.timeout))
        usage = _usage_metadata(result)
        finish = "tool_calls" if result.tool_calls else ("length" if result.finish_reason == "length" else "stop")
        return AIMessage(
            content=result.content,
            tool_calls=result.tool_calls or [],
            usage_metadata=usage,
            response_metadata={
                "finish_reason": finish,
                "model_name": result.model or self.model,
            },
        )

    def stream(
        self,
        messages: list[Any],
        config: Optional[dict[str, Any]] = None,
    ) -> Iterable[AIMessageChunk]:
        """Stream a Copilot turn from a worker thread.

        Args:
            messages: Conversation as SDK-compatible message objects or dictionaries.
            config: Optional run config containing a timeout override in seconds.

        Yields:
            Text or reasoning chunks, followed by the tool-call or stop chunk.
        """
        timeout = float((config or {}).get("timeout") or self.timeout)

        def run(publish: Callable[[AIMessageChunk], None], cancel_event: threading.Event) -> None:
            emitted_text = False

            def emit(kind: str, value: str) -> None:
                nonlocal emitted_text
                emitted_text = emitted_text or kind == "text"
                publish(AIMessageChunk(
                    content=value if kind == "text" else "",
                    additional_kwargs={"reasoning_content": value} if kind == "reasoning" else {},
                ))

            result = self._request(messages, timeout, emit=emit, cancel_event=cancel_event)
            if result.content and not emitted_text:
                publish(AIMessageChunk(content=result.content))
            if result.tool_calls:
                publish(
                    AIMessageChunk(
                        content="",
                        tool_call_chunks=tool_call_chunks(result.tool_calls),
                        response_metadata={"finish_reason": "tool_calls"},
                    )
                )
            else:
                publish(
                    AIMessageChunk(
                        content="",
                        response_metadata={
                            "finish_reason": "stop",
                            "model_name": result.model or self.model,
                        },
                    )
                )

        yield from threaded_stream(run)

    async def ainvoke(
        self,
        messages: list[Any],
        config: Optional[dict[str, Any]] = None,
    ) -> AIMessage:
        """Run a synchronous Copilot turn in a worker thread.

        Args:
            messages: Conversation as SDK-compatible message objects or dictionaries.
            config: Optional run config passed through to invoke.

        Returns:
            The response message returned by invoke.
        """
        return await asyncio.to_thread(self.invoke, messages, config)
