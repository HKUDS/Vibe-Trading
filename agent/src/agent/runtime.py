"""Compose the synchronous research runtime and manage a turn’s resources."""

from __future__ import annotations

import logging
import threading
import time as _time
import traceback
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from src.agent.loop_conversation import ConversationState
from src.agent.loop_driver import IterationSteps
from src.agent.loop_state import TurnState
from src.agent.loop_watchdog import StallWatchdog
from src.agent.tools import ToolRegistry
from src.agent.tuning import (
    _llm_timeout_seconds,
    _mid_turn_nudge_rounds,
    _override,
    _stall_timeout_seconds,
    _stream_retry_backoff_s,
    _stream_retry_max_delay_s,
)
from src.config.accessor import get_env_config
from src.config.paths import get_runs_dir, get_sessions_dir
from src.core.state import RunStateStore
from src.goal.context import get_current_goal_context
from src.kernel.contracts import LLMRuntimeSnapshot, LoopContext, ModelMessage, RunLimits
from src.kernel.events import EventSink
from src.kernel.loop import run_loop
from src.kernel.state import RunActivity
from src.product.artifacts import ToolDelivery, write_run_manifest
from src.product.context import ContextBuilder
from src.product.data_window import UserDataWindow
from src.product.goals import GoalBudget
from src.product.identity.ledger import IdentityLedger
from src.product.outcome import finish_outcome
from src.product.pacing import TurnPacing
from src.product.resources.hooks import HookDecision
from src.product.resources.memory import WorkspaceMemory
from src.product.tool_execution import ToolEnvironment, ToolExecution
from src.product.tool_invocation import ToolInvocation
from src.product.tool_loading import DeferredToolRegistry, prepare_registry, request_definitions
from src.product.tool_replay import ToolReplay
from src.product.usage import UsageLedger
from src.product.verification import _verification_ledger
from src.product.write_directives import WriteTargetState
from src.providers.chat import ChatLLM
from src.providers.response import ProviderStreamError, reported_model_source
from src.providers.session_context import bind_llm_session_id, reset_llm_session_id
from src.projects.session import DEFAULT_ATTACH_POLICY, SessionProject, attach_policy
from src.projects.session import bind as bind_session_project
from src.projects.session import unbind as unbind_session_project
from src.session.compaction import ContextCompactor
from src.session.request import SessionRequest
from src.tools.background_tools import get_background_manager
from src.tools.redaction import redact_text

RUNS_DIR = get_runs_dir()
SESSIONS_DIR = get_sessions_dir()

logger = logging.getLogger(__name__)


def _compacted_since(trace: Any, turn_id: str | None) -> bool:
    """Whether a compaction item follows the start of ``turn_id`` in the thread.

    Args:
        trace: The turn's recorder.
        turn_id: Turn whose user message last carried the project summary.

    Returns:
        True when the history that held the summary was compacted, or the turn
        is no longer in the thread (a fork); False when there is no summary turn.
    """
    if not turn_id:
        return False
    runtime = getattr(trace, "_runtime", None)
    thread = getattr(runtime, "thread", None)
    if thread is None:
        return False
    seen = False
    for item in thread.read():
        if item.type == "turn_start" and item.turn_id == turn_id:
            seen = True
        elif seen and item.type == "compaction":
            return True
    return not seen


class AgentRuntime:
    """Compose and run a research turn with its host resources.

    Args:
        registry: Registry of tools permitted for the host.
        llm: Model adapter used for turn requests.
        memory: Workspace state to reuse, or None to start with empty state.
        event_callback: Optional sink for streamed run events.
        max_iterations: Maximum research iterations, plus one possible text-only answer retry.
        persistent_memory: Optional source for the prompt snapshot and memory recall.
        cancel_event: Optional shared event for requesting cancellation.
        background_manager: Background handle, defaulting to the registry's handle or the shared manager.
        thread_recorder: Optional recorder supplied by a host that owns turn finalization.
        queued_inputs: Optional queue of user messages to deliver between requests.
        system_prompt: Optional host-supplied prompt used in place of the generated prompt.
        local_thread_path: Optional path for a runtime-owned thread with durable items required.
        pacing_type: Turn pacing class to instantiate for each run.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        llm: ChatLLM,
        memory: Optional[WorkspaceMemory] = None,
        event_callback: Optional[EventSink] = None,
        max_iterations: int = 50,
        persistent_memory: Optional[Any] = None,
        cancel_event: Optional[threading.Event] = None,
        background_manager: Optional[Any] = None,
        thread_recorder: Optional[Any] = None,
        queued_inputs: Optional[Any] = None,
        system_prompt: str | None = None,
        local_thread_path: Path | None = None,
        pacing_type: type[TurnPacing] = TurnPacing,
    ) -> None:
        """Compose a turn runtime."""
        self._owns_recorder = thread_recorder is None
        self._system_prompt = system_prompt
        self._local_thread_path = local_thread_path
        self._pacing_type = pacing_type
        self._conversation = ConversationState(thread_recorder, queued_inputs)
        self.registry = registry if system_prompt is not None else prepare_registry(registry)
        self._hooks = getattr(self.registry, "hooks", None)
        if self._hooks is not None and thread_recorder is not None:
            self._hooks.set_audit_sink(thread_recorder)
        self.llm = llm
        runtime_snapshot = getattr(llm, "runtime_snapshot", None)
        if not isinstance(runtime_snapshot, LLMRuntimeSnapshot):
            runtime_cfg = get_env_config().llm
            model = getattr(llm, "model_name", None) or runtime_cfg.langchain_model_name
            runtime_snapshot = LLMRuntimeSnapshot(
                provider=runtime_cfg.langchain_provider.strip().lower() or "openai",
                configured_model=model.strip(),
                reasoning_effort=runtime_cfg.langchain_reasoning_effort.strip().lower(),
            )
        self._llm_runtime = runtime_snapshot
        self.memory = memory or WorkspaceMemory()
        self._event_callback = event_callback
        self.max_iterations = max_iterations
        self.activity = RunActivity(cancel_event if cancel_event is not None else threading.Event())
        # Resolving a private background handle again would lose prior results.
        self._background_manager = (
            background_manager
            or getattr(registry, "background", None)
            or get_background_manager()
        )
        self._persistent_memory = persistent_memory
        self.instruction_launch_dir: Path | None = None
        self._has_run = False
        self._watchdog = StallWatchdog(self.activity, self._emit)
        self.goals = GoalBudget(self._emit)
        self.usage = UsageLedger(self.llm, self._emit, self.activity, self.goals, self.memory)
        self._write_targets = WriteTargetState(
            self.memory, runtime_snapshot, reported_model_source(runtime_snapshot, None),
            registry=self.registry,
        )
        self.tool_env = ToolEnvironment(self.registry, self.memory)
        self.replay = ToolReplay(self.tool_env)
        self._context_compactor = ContextCompactor(
            llm=self.llm, provider=runtime_snapshot.provider, conversation=self._conversation,
            replay=self.replay, state_summary=lambda: self.memory.to_summary(), should_stop=self._should_stop,
            threshold_override=lambda: _override("TOKEN_THRESHOLD"),
            record_usage=self.usage.record, verification_ledger=_verification_ledger,
            timeout_seconds=_llm_timeout_seconds, hook=self._run_hook, emit=self._emit,
        )
        self.delivery = ToolDelivery(self.tool_env, self.replay, self._conversation, self._emit,
                                     self.activity.touch, self._write_targets.record)
        self.invocation = ToolInvocation(self.tool_env, self.replay, self._hooks,
                                         self.activity.cancel.is_set, self.delivery._emit_tool_progress)
        self.tools = ToolExecution(self.tool_env, self.replay, self.delivery, self.invocation,
                                   self.activity.cancel, self._context_compactor._context_budget,
                                   self._context_compactor._prompt_tokens)
        for name, method, callback in (
            ("run_swarm", "bind_turn_cancel", self.activity.cancel),
            ("run_swarm", "bind_turn_usage", self.usage.capture_swarm_usage),
            ("spawn_agent", "set_usage_callback", self.usage.record_subagent),
        ):
            bind = getattr(self.registry.get(name), method, None)
            if callable(bind):
                bind(callback)

    def request_backoff(self, streak: int) -> float:
        """Calculate the retry delay for this host.

        Args:
            streak: One-based number of consecutive request failures.

        Returns:
            The capped exponential retry delay in seconds.
        """
        return _stream_retry_backoff_s(streak)

    def request_max_delay(self) -> float:
        """Read this host's retry delay cap.

        Returns:
            The configured maximum retry delay in seconds.
        """
        return _stream_retry_max_delay_s()

    def run_limits(self) -> RunLimits:
        """Build the kernel limits for this host.

        Returns:
            The host's iteration limit with the kernel's default partial finish reasons.
        """
        return RunLimits(self.max_iterations)

    def _should_stop(self) -> bool:
        return self.activity.cancel.is_set() or self.goals.stop_reason is not None

    def cancel(self) -> None:
        """Request cooperative cancellation and stop owned background work."""
        self.activity.cancel.set()
        self._run_hook("Stop", {"session_id": self.tool_env.session_id})
        # Stop also reaches commands started by earlier turns.
        if self._background_manager is not None:
            self._background_manager.cancel_all()

    def run(self, user_message: str, history: Optional[list[ModelMessage]] = None, session_id: str = "") -> Dict[str, Any]:
        """Run a turn with its provider session ID bound through cleanup.

        Args:
            user_message: User message for this turn.
            history: Prior conversation messages, if any.
            session_id: Session ID bound to provider calls and used for turn records.

        Returns:
            Execution result dict containing status and the turn's output or failure details.
        """
        token = bind_llm_session_id(session_id)
        result = None
        self._session_project_token = None
        try:
            result = self._run_bound(user_message, history, session_id)
            return result
        finally:
            if self._session_project_token is not None:
                # A save that timed out and finishes late must not change a later turn.
                self._session_project.seal()
                unbind_session_project(self._session_project_token)
                self._session_project_token = None
            hooks = getattr(self, "_hooks", None)
            if hooks is not None:
                thread = self._conversation.thread
                if thread is not None:
                    hooks.set_audit_sink(
                        lambda decision: thread._runtime.thread.append(
                            "hook_decision", thread.turn_id, **decision
                        )
                    )
                self._run_hook(
                    "SessionEnd",
                    {"session_id": self.tool_env.session_id},
                )
            if self._owns_recorder and self._conversation.thread is not None:
                outcome = result or {}
                self._conversation.thread._runtime.finish_turn(
                    self._conversation.thread.turn_id, prompt=user_message,
                    status={"success": "completed", "waiting_user": "waiting_user", "cancelled": "cancelled"}.get(outcome.get("status"), "failed"),
                    usage=self._conversation.thread.usage, run_dir=outcome.get("run_dir"),
                    summary=outcome.get("content"), error=outcome.get("reason"),
                )
            reset_llm_session_id(token)
            # A notification-only turn owns no tools. A failed summary must
            # leave independent tasks intact. Explicit cancel still stops them.
            wake = getattr(self._conversation.thread, "background_wake", False) is True
            if not wake and (result is None or result.get("status") not in {"success", "waiting_user"}):
                self._background_manager.cancel_all()

    def _run_bound(self, user_message: str, history: Optional[list[ModelMessage]] = None, session_id: str = "") -> Dict[str, Any]:
        """Run a turn with the LLM session already bound."""
        # Keep cancellation accepted while the first turn was queued.
        self.tool_env.session_id = session_id
        if self._has_run:
            self.activity.cancel.clear()
        else:
            self._has_run = True
        for component in (self.replay, self.invocation, self.delivery, self._context_compactor, self._write_targets):
            component.reset()
        self.goals.stop_reason = None
        self.activity.start()
        self._conversation.turn_messages = None
        self._conversation.delta = []
        state = self._prepare_turn(user_message, history, session_id)
        if isinstance(state, dict):
            return state
        turn = None
        try:
            pacing = self._pacing_type(self._conversation, self._llm_runtime.provider, self.llm, self.max_iterations, self.goals)
            steps = IterationSteps(
                requests=SessionRequest(
                    llm=self.llm, cancel=self.activity.cancel, should_stop=self._should_stop,
                    record_usage=self.usage.record, recover_overflow=self._context_compactor.recover_context_overflow,
                    timeout_seconds=_llm_timeout_seconds, backoff=self.request_backoff,
                    max_delay=self.request_max_delay,
                ),
                state=state,
                activity=self.activity, goals=self.goals, tools=self.tools, compactor=self._context_compactor,
                conversation=self._conversation, writes=self._write_targets, usage=self.usage,
                background=self._background_manager,
                pacing=pacing,
            )
            turn = run_loop(
                state.view,
                steps.ports(), self.run_limits(), self.activity.cancel, self._emit,
            )
        except Exception as exc:
            reason = redact_text(exc)
            logger.error("AgentRuntime error: %s", redact_text(traceback.format_exc()))
            code = "provider_stream_error" if isinstance(exc, ProviderStreamError) else "agent_loop_error"
            state.trace.write({"type": "end", "iter": self.activity.iteration, "status": "error",
                               "reason": reason, "iterations": state.iteration})
            state.state_store.mark_failure(state.run_dir, reason)
            usage = self.usage.summary["totals"]
            result = {"status": "failed", "error_code": code, "reason": reason,
                      "run_dir": str(state.run_dir), "run_id": state.run_dir.name,
                      "content": "", "iterations": state.iteration, "max_iterations": self.max_iterations}
        else:
            result = finish_outcome(
                state, iterations=turn.iterations, activity=self.activity, runtime=self._llm_runtime,
                max_iterations=self.max_iterations, budget_reason=self.goals.stop_reason,
                waiting_user=self.delivery.waiting_user is not None, pending_write=self._write_targets.pending,
            )
            usage = turn.usage
        self._conversation.end_turn(self.tool_env, usage)
        if turn is not None:
            if state.trace._runtime.require_durable_items:
                result["stop_reason"] = turn.reason
                result["content_filter_count"] = state.content_filter_count
            recorder = self._conversation.thread
            items = recorder._runtime.thread.turn_items(recorder.turn_id)
            result["tool_count"] = sum(item.type == "tool_result" for item in items)
        self.activity.done.set()
        return result

    def _prepare_turn(self, user_message: str, history: Optional[list[ModelMessage]], session_id: str) -> TurnState | dict[str, Any]:
        """Build run resources and per-turn state before iteration."""
        if isinstance(self.registry, DeferredToolRegistry):
            self.registry.reset_exposure()
        elif self._system_prompt is None:
            self.tool_env.registry = self.registry = prepare_registry(self.registry)
        if self.memory.session_workspace:
            setattr(self.registry, "session_workspace", self.memory.session_workspace)
        if self._conversation.thread is not None and self._conversation.thread.loaded_tools is not None:
            restore_exposure = getattr(self.registry, "restore_exposure", None)
            if callable(restore_exposure):
                restore_exposure(self._conversation.thread.loaded_tools)
        schemas = request_definitions(self.registry)
        self._context_compactor.update_tool_schemas(schemas)
        run_started_wall = _time.time()
        state_store = RunStateStore()
        RUNS_DIR.mkdir(parents=True, exist_ok=True)

        if self.memory.run_dir and Path(self.memory.run_dir).exists():
            run_dir = Path(self.memory.run_dir)
        else:
            run_dir = state_store.create_run_dir(RUNS_DIR)
            self.memory.run_dir = str(run_dir)

        if self._owns_recorder:
            import uuid

            from src.session.runtime import SessionRuntime
            from src.session.thread import ThreadLog

            record_dir = SESSIONS_DIR / session_id if session_id else run_dir
            runtime = SessionRuntime(
                ThreadLog(self._local_thread_path or record_dir / "thread.jsonl"), session_id,
                require_durable_items=self._local_thread_path is not None,
            )
            self._conversation.thread = runtime.begin_turn(uuid.uuid4().hex[:12])
            if self._local_thread_path is None:
                self.memory.session_workspace = str(runtime.workspace_path)
                setattr(self.registry, "session_workspace", self.memory.session_workspace)
            if self._hooks is not None:
                self._hooks.set_audit_sink(self._conversation.thread)

        trace = self._conversation.thread
        state_store.save_request(
            run_dir,
            user_message,
            {
                "session_id": session_id,
                "session_workspace": self.memory.session_workspace,
                "turn_id": trace.turn_id,
            },
        )
        trace.prepare_workspace(run_dir)

        session_bound = self._local_thread_path is None and bool(session_id)
        self.tool_env.data_window = UserDataWindow.parse(user_message)
        # History only narrows constraints and cannot carry authorization.
        self.tool_env.identity = IdentityLedger(
            run_dir=run_dir,
            user_message=user_message,
            history=(trace.user_history if self._local_thread_path is None else None),
            contextual_identity_constraints=(
                get_env_config().agent_tuning.vibe_contextual_identity_constraints
            ),
            seed_prompt_symbols=trace.queued_input_id is None and trace.answer_to_question_id is None,
            restored_state=(trace.identity_state if self._local_thread_path is None else None),
        )
        self._session_project = SessionProject(
            session_id if session_bound else None, trace.turn_id,
            policy=attach_policy(session_id, SESSIONS_DIR) if session_bound else DEFAULT_ATTACH_POLICY,
            state=getattr(trace, "project_state", None) if session_bound else None,
            export_identity=self.tool_env.identity.export_state,
        )
        self._session_project_token = bind_session_project(self._session_project)

        context = ContextBuilder(self.registry, self.memory,
                                  persistent_memory=self._persistent_memory,
                                  instruction_launch_dir=self.instruction_launch_dir,
                                  session_project=self._session_project if session_bound else None,
                                  summary_compacted=_compacted_since(trace, self._session_project.summary_turn))
        goal_context, active_goal_id = get_current_goal_context(session_id) if session_id else ("", None)
        llm_user_message = user_message
        if goal_context:
            llm_user_message = (
                f"{goal_context}\n\n"
                f"<user-message>\n{user_message}\n</user-message>"
            )
        if getattr(trace, "background_wake", False) is True:
            # A wake reports evidence only. Never replay tool definitions, past
            # tool results or assistant reasoning into this single model call.
            messages = context.build_background_messages(user_message, trace.user_history, trace.lookup_results)
            recorded_user = messages[-1]
        elif self._system_prompt is None:
            messages = context.build_messages(llm_user_message, history)
            recorded_user = messages[-1]
        else:
            recorded_user = {"role": "user", "content": llm_user_message}
            messages = [{"role": "system", "content": self._system_prompt}, *(history or [recorded_user])]
        self._conversation.turn_messages = messages
        trace.start(
            prompt=user_message,
            message=recorded_user,
            model=self._llm_runtime.configured_model or None,
            provider=self._llm_runtime.provider or None,
        )
        self._conversation.sync_state(self.tool_env)
        self._run_hook(
            "SessionStart",
            {"session_id": session_id, "attempt_id": trace.turn_id},
        )
        write_run_manifest(run_dir, messages, self.registry, self.activity.iteration)
        prompt_hook = self._run_hook(
            "UserPromptSubmit",
            {"session_id": session_id, "prompt": user_message, "attempt_id": trace.turn_id},
        )
        if prompt_hook is not None and prompt_hook.denied:
            reason = prompt_hook.reason or "UserPromptSubmit hook denied the prompt"
            trace.write({"type": "end", "iter": self.activity.iteration, "status": "failed", "reason": reason})
            state_store.mark_failure(run_dir, reason)
            self._conversation.end_turn(self.tool_env, self.usage.summary["totals"])
            return {
                "status": "failed", "error_code": "hook_denied", "reason": reason,
                "run_dir": str(run_dir), "run_id": run_dir.name, "content": "",
                "iterations": 0, "max_iterations": self.max_iterations,
            }

        self.goals = GoalBudget(self._emit)
        self.goals.start(session_id, active_goal_id)
        self.usage.begin_turn(self.llm, self.goals)
        mid_turn_nudge_rounds = _mid_turn_nudge_rounds()

        # Only completed requests and tool results advance the watchdog.
        stall_timeout = _stall_timeout_seconds()
        self._watchdog.start(trace, run_dir, state_store, stall_timeout)

        return TurnState(
            view=LoopContext(messages, self._llm_runtime, schemas), run_dir=run_dir, trace=trace, context=context,
            user_message=user_message,
            run_started_wall=run_started_wall, session_id=session_id,
            mid_turn_nudge_rounds=mid_turn_nudge_rounds, state_store=state_store,
        )

    def _emit(self, event_type: str, data: Dict[str, Any]) -> None:
        """Fire an event via the callback."""
        if self._event_callback:
            try:
                self._event_callback(event_type, data)
            except Exception:
                pass

    def _run_hook(self, event: str, payload: Mapping[str, Any]) -> HookDecision | None:
        """Run one configured lifecycle hook without weakening core guards."""
        hooks = getattr(self, "_hooks", None)
        if hooks is None:
            return None
        try:
            return hooks.run(event, payload)
        except Exception as exc:  # pragma: no cover - defensive hook boundary
            logger.warning("Hook %s failed: %s", event, exc)
            return HookDecision(event=event, decision="deny" if event == "PreToolUse" else "error", reason=str(exc))
