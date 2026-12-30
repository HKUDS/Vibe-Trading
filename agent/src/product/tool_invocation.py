"""Mandatory policy and hook ordering for a bound tool invocation."""
from __future__ import annotations

import hashlib
import json
import threading
from uuid import uuid4
from contextvars import ContextVar
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Dict

from src.agent.tools import durable_context
from src.agent.tuning import _heartbeat_interval_s, _tool_timeout_seconds
from src.kernel.progress import HeartbeatTimer, _set_emitter
from src.kernel.tool_runner import wait_for_tool
from src.product.tool_policy import paper_preview_refusal
from src.product.tool_results import _is_tool_success, parse_tool_payload
from src.product.resources.hooks import HookManager
from src.tools.redaction import redact_payload, redact_tool_result
from src.memory.store import turn_inputs
from src.tools.workspace_writes import workspace_call_id
from src.tools.research_shell import active_run


# A tool must explicitly support detachment. Never infer it from a remote schema.
desk_parent = ContextVar("desk_parent", default=None)
invocation_stop = ContextVar("invocation_stop", default=None)


@dataclass(frozen=True)
class ToolRefusal:
    """Carry the result of a call refused before tool execution.

    Args:
        reason: Diagnostic explaining why execution was refused.
        result: Serialized error to deliver as the tool result.
        elapsed_ms: Time spent before the refusal, in milliseconds.
    """
    reason: str
    result: str
    elapsed_ms: int = 0


@dataclass(frozen=True)
class PreparedToolCall:
    """Carry authorized arguments and an optional result hook.

    Args:
        arguments: Policy-adjusted arguments to pass to the tool.
        post_result: Optional callback accepting the serialized result and its status.
    """
    arguments: dict[str, Any]
    post_result: Callable[[str, str], None] | None = None


def prepare_tool_call(
    name: str,
    arguments: dict[str, Any],
    *,
    check_policy: Callable[[str, dict], tuple[bool, str, dict]],
    hooks: HookManager | None,
    call_id: str,
    session_id: str,
) -> PreparedToolCall | ToolRefusal:
    """Apply the mandatory policy before allowing a hook to add a refusal.

    Args:
        name: Requested tool.
        arguments: Proposed tool arguments before policy adjustment.
        check_policy: Callback returning an allow flag, reason, and adjusted arguments.
        hooks: Hook manager to consult before execution and notify afterward, if set.
        call_id: Provider call identifier included in hook context.
        session_id: Session identifier included in hook context.

    Returns:
        Prepared arguments and an optional result callback, or a structured refusal.
    """
    allowed, reason, arguments = check_policy(name, arguments)
    if not allowed:
        return ToolRefusal(reason, json.dumps(
            {"status": "error", "skipped": True, "error": reason}, ensure_ascii=False,
        ))
    if hooks is None:
        return PreparedToolCall(arguments)

    payload = {
        "tool_name": name,
        "call_id": call_id,
        "arguments": redact_payload(arguments),
        "session_id": session_id,
    }
    decision = hooks.run("PreToolUse", payload)
    if decision.denied:
        reason = decision.reason or "PreToolUse hook denied the call"
        return ToolRefusal(reason, json.dumps(
            {"status": "error", "skipped": True, "error_code": "hook_denied", "tool": name, "message": reason},
            ensure_ascii=False,
        ), decision.elapsed_ms)

    def post_result(result: str, status: str) -> None:
        # The runner reports "ok" for any returned payload; a returned error is
        # classified the way the transcript classifies it.
        if status == "ok" and not _is_tool_success(result):
            status = "error"
        hooks.run("PostToolUse", {
            **payload, "result": redact_tool_result(result), "status": status,
        })

    return PreparedToolCall(arguments, post_result)


#: Tools that bring no outside content, left out of a memory note's ``inputs``.
_NOT_MEMORY_INPUTS = frozenset({"remember", "load_tools", "load_skill"})

class ToolInvocation:
    """Bind mandatory preflight, hook audit and non-detachable order handling.

    Args:
        env: Registry and session context for tool calls.
        replay: Helper for checking tool mutability and computing call identities.
        hooks: Optional hook manager. Falls back to the registry's manager when absent.
        cancelled: Callback checking the run's cancellation state.
        progress: Sink for tool progress and waiting events.
    """

    def __init__(self, env, replay, hooks, cancelled, progress):
        self.env = env
        self.replay = replay
        self.hooks = hooks
        self.cancelled = cancelled
        self.progress = progress
        self.stop_on_unknown = None
        self.successful_reads: dict[tuple[str, str], str] | None = None
        self._order_attempts = set()
        self._order_attempt_lock = threading.Lock()
        self._turn_tools: list[str] = []

    heartbeat_interval = staticmethod(_heartbeat_interval_s)

    def reset(self) -> None:
        """Clear the recorded order attempts and tool inputs for the next turn."""
        self._order_attempts.clear()
        self._turn_tools = []

    def _invoke_tool(
        self,
        tool_name: str,
        args: Dict[str, Any],
        *,
        call_id: str,
    ) -> tuple[str, int]:
        """Screen effective arguments, run hooks and invoke with the bound wait policy."""
        if self.stop_on_unknown is not None and self.cancelled():
            return json.dumps({"status": "error", "error_code": "tool_cancelled", "skipped": True}), 0
        readonly = self.replay._is_tool_readonly(tool_name)
        order_tool = self._is_order_tool(tool_name)
        prepared = prepare_tool_call(
            tool_name, args,
            check_policy=self.env.registry.check_policy,
            hooks=self.hooks or getattr(self.env.registry, "hooks", None),
            call_id=call_id, session_id=self.env.session_id,
        )
        if isinstance(prepared, ToolRefusal):
            return prepared.result, prepared.elapsed_ms
        effective_args = prepared.arguments
        context = getattr(getattr(self.env, "identity", None), "resolution_context", None)
        conflict = paper_preview_refusal(tool_name, effective_args, getattr(context, "raw_user_message", ""))
        if conflict:
            refusal = json.dumps({"status": "error", "error_code": "read_only_request", "skipped": True,
                                  "message": conflict})
            if prepared.post_result:
                prepared.post_result(refusal, "error")
            return refusal, 0
        # What a memory write in this call had read before it, for its provenance.
        inputs_before = tuple(dict.fromkeys(self._turn_tools))
        if tool_name not in _NOT_MEMORY_INPUTS:
            self._turn_tools.append(tool_name)
        if order_tool:
            # Latch before dispatch because an accepted order can lose its response.
            key = self.replay._identical_call_key(tool_name, effective_args)
            if key is None:
                return json.dumps({
                    "status": "error", "skipped": True,
                    "error_code": "order_identity_invalid", "retryable": False,
                    "message": "Cannot safely identify this order request.",
                }), 0
            with self._order_attempt_lock:
                repeated = key in self._order_attempts
                self._order_attempts.add(key)
            if repeated:
                message = (
                    "This order action was already attempted in this turn. "
                    "Check broker state before requesting another action."
                )
                if self._is_undeclared_remote(tool_name):
                    message = (
                        "This external MCP tool is not declared read-only, so an identical call is not "
                        "repeated in one turn: the first call may have changed state. Tell the user the "
                        "call failed; if the tool only reads, the operator can list it under readonly_tools "
                        "of its MCP server in agent.json."
                    )
                return json.dumps({
                    "status": "error", "skipped": True,
                    "error_code": "order_retry_blocked", "retryable": False,
                    "message": message,
                }), 0

        cache = self.successful_reads
        tool = self.env.registry.get(tool_name) if cache is not None else None
        key = None
        # The node cache outlives the ledger and cannot grant identity in a retry.
        # A repeatable read (a background poll) is answered fresh every time
        # unless it opted into restoring a prior result, as read_url does.
        if (
            readonly and cache is not None and tool_name != "search_symbol"
            and (not getattr(tool, "repeatable", False) or getattr(tool, "replay_after_compaction", False))
        ):
            bind_workspace = getattr(tool, "workspace_arguments", None)
            normalized, refusal = bind_workspace(effective_args) if bind_workspace else (effective_args, None)
            if refusal is None:
                key = self.replay._identical_call_key(tool_name, normalized)
        if key is not None and key in cache:
            cached = cache[key]
            payload = parse_tool_payload(cached)
            if payload is not None:
                return json.dumps({**payload, "_vibe_repeat": True}, ensure_ascii=False), 0
            return f"{cached}\n\n[Repeat: prior successful read]", 0

        def heartbeat(emit):
            return HeartbeatTimer(tool_name=tool_name, interval=self.heartbeat_interval(), emit=emit)

        limit = _tool_timeout_seconds()
        handoff = None
        work_id = uuid4().hex[:12]
        stop = threading.Event()
        bg = getattr(self.env.registry, "background", None)
        if not order_tool and getattr(bg, "duplex", None) is True and self.stop_on_unknown is None:
            candidate = self.env.registry.get(tool_name)
            if getattr(type(candidate), "background_safe", False) is True and (
                readonly or tool_name in {"backtest", "spawn_agent"}
            ):
                from src.config.accessor import get_env_config
                tuning = get_env_config().agent_tuning
                delay = tuning.vibe_trading_background_after_seconds
                identity = self.replay._identical_call_key(tool_name, effective_args)
                fingerprint = hashlib.sha256(json.dumps(identity).encode()).hexdigest() if identity else None
                if fingerprint and delay > 0:
                    existing = bg.running_receipt(fingerprint)
                    if existing:
                        return existing, 0

                def transfer(results, deadline, elapsed):
                    if elapsed < delay * 1000 and not bg.steering.is_set():
                        return None

                    def finish(output, status):
                        if tool_name == "backtest" and status == "ok":
                            from src.product.tool_results import _archive_backtest_result
                            _archive_backtest_result(output, self.env.memory.run_dir, source_call_id=call_id,
                                                     roots=self.env.registry.policy.file_roots)
                        if prepared.post_result:
                            prepared.post_result(output, status)

                    from src.product.result_artifacts import deliver_tool_result

                    def deliver(value):
                        return deliver_tool_result(
                            value, self.env.memory.run_dir, self.env.registry,
                            tool_name=tool_name, arguments=effective_args,
                        )

                    return bg.adopt(tool_name, results, deadline, elapsed, finish,
                                    tuning.vibe_trading_background_limit, stop, fingerprint, deliver, work_id=work_id)

                if delay > 0:
                    handoff = transfer

        def invoke():
            if self.stop_on_unknown is not None and self.cancelled():
                return json.dumps({"status": "error", "error_code": "tool_cancelled", "skipped": True})
            if getattr(bg, "duplex", None) is True and bg.steering.is_set():
                return json.dumps({"status": "error", "error_code": "instructions_changed", "skipped": True})
            parent = desk_parent.set(bg if tool_name == "run_desk" and
                                     getattr(bg, "duplex", None) is True else None)
            durable_token = durable_context.set(
                (tool_name, bg.scope, stop, limit, work_id)
                if not order_tool and self.stop_on_unknown is None and getattr(bg, "duplex", None) is True
                and (readonly or tool_name == "backtest" or tool_name.startswith("mcp_")) else None
            )
            signal_token = invocation_stop.set(stop)
            token = workspace_call_id.set(call_id)
            shell_token = active_run.set(getattr(getattr(self.env, "memory", None), "run_dir", None)
                                         if tool_name in {"bash", "background_run"} else None)
            inputs_token = turn_inputs.set(inputs_before)
            try:
                return self.env.registry.execute(tool_name, effective_args)
            finally:
                durable_context.reset(durable_token)
                desk_parent.reset(parent)
                invocation_stop.reset(signal_token)
                turn_inputs.reset(inputs_token)
                active_run.reset(shell_token)
                workspace_call_id.reset(token)

        result, elapsed_ms = wait_for_tool(
            tool_name, call_id, invoke,
            readonly=readonly, detachable=not order_tool,
            timeout=limit if not order_tool and limit > 0 else None,
            cancelled=self.cancelled, progress=self.progress,
            handoff=handoff, heartbeat=heartbeat, set_emitter=_set_emitter, post_result=prepared.post_result,
        )

        if self.stop_on_unknown is not None or key is not None:
            payload = parse_tool_payload(result) or {}
            if payload.get("outcome") == "unknown":
                if self.stop_on_unknown is not None:
                    self.stop_on_unknown()
            elif key is not None and not payload.get("background") and _is_tool_success(result):
                cache[key] = redact_tool_result(result)
        # Same rule as the run's replay cache: a successful mutation may have
        # changed what any cached read would now return.
        if (
            cache and not readonly and getattr(tool, "invalidates_readonly_cache", True)
            and _is_tool_success(result)
        ):
            cache.clear()
        return result, elapsed_ms

    def _is_undeclared_remote(self, tool_name: str) -> bool:
        """Return whether a tool is an external MCP tool latched only for lacking a read-only declaration."""
        from src.tools.spawn_agent_tool import is_undeclared_remote_tool, is_order_action_name

        get_tool = getattr(self.env.registry, "get", None)
        tool = get_tool(tool_name) if callable(get_tool) else None
        return bool(tool) and not is_order_action_name(str(tool_name or "")) and is_undeclared_remote_tool(tool)

    def _is_order_tool(self, tool_name: str) -> bool:
        """Return whether a tool name can submit or cancel an order."""
        from src.tools.spawn_agent_tool import is_order_action_name, is_trading_state_tool

        if is_order_action_name(str(tool_name or "")):
            return True

        get_tool = getattr(self.env.registry, "get", None)
        tool = get_tool(tool_name) if callable(get_tool) else None
        return bool(tool and getattr(tool, "name", None) and is_trading_state_tool(tool))
