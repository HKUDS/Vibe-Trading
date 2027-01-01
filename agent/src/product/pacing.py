"""Final-answer policy for the composed agent turn loop."""

from __future__ import annotations

from typing import Any

from src.kernel import events as vocabulary
from src.kernel.contracts import Continue, LLMResponse, Stop
from src.product.tool_results import _looks_like_tool_call_syntax

MAX_CONSECUTIVE_EMPTY_RESPONSE_SKIPS = 1


class TurnPacing:
    """Own forced-text retries, empty responses, and goal continuation.

    Args:
        conversation: Recorder used to deliver drafts and final answers.
        provider: Provider identifier used in empty-response diagnostics.
        llm: Model adapter used to find the configured model for diagnostics.
        max_iterations: Regular iteration limit for final-answer retries.
        goals: Goal budget and continuation state for the current turn.
    """

    def __init__(self, conversation, provider, llm, max_iterations, goals) -> None:
        self.conversation = conversation
        self.provider = provider
        self.llm = llm
        self.max_iterations = max_iterations
        self.goals = goals
        self._syntax_retry_used = False

    def handle(self, state: Any, response: LLMResponse) -> Continue | Stop:
        """Handle a response with no executable tool batch.

        Args:
            state: Turn state holding the draft, retry counters, and message context.
            response: Provider response to check for empty output, tool syntax, or an answer.

        Returns:
            A continuation when another request is needed, or a stop after answer release.
        """
        state.final_content = response.content or ""
        if not state.final_content.strip() and not response.has_tool_calls:
            state.final_content = ""
            if self._empty_response(state):
                return Continue.FINAL_ANSWER if state.iteration == self.max_iterations else Continue.NEXT
        state.consecutive_empty_responses = 0
        recovery = self._handle_tool_call_syntax(state, response)
        if recovery is not None:
            return recovery
        if self.goals.continue_goal(state, self.conversation):
            return Continue.NEXT
        self._release(state)
        return Stop("final_answer" if state.final_content else "empty_response")

    def _empty_response(self, state: Any) -> bool:
        """Nudge once after an empty completion."""
        state.empty_model_response_iter = state.iteration
        state.trace.write({
            "type": "empty_model_response",
            "iter": state.current_iter,
            "provider": self.provider,
            "model": getattr(self.llm, "model_name", None),
        })
        if state.consecutive_empty_responses >= MAX_CONSECUTIVE_EMPTY_RESPONSE_SKIPS:
            return False
        state.consecutive_empty_responses += 1
        self.conversation.inject(
            state.view.messages,
            "<system>Your previous response was empty (no text, no tool calls). Respond again with either your next tool call or your final plain-text answer.</system>",
        )
        return True

    def _handle_tool_call_syntax(self, state: Any, response: LLMResponse) -> Continue | Stop | None:
        """Recover unparsed tool syntax for both conversation and node turns."""
        if (state.final_answer_retry and response.has_tool_calls) or _looks_like_tool_call_syntax(state.final_content):
            return self._syntax_retry(state)
        return None

    def _syntax_retry(self, state: Any) -> Continue | Stop:
        """Withhold tool syntax and allow one correction within the existing request modes."""
        if state.stream.streamed_chars:
            state.stream.emit(vocabulary.ITEM_DELTA, {"kind": vocabulary.TEXT_RESET, "iter": state.current_iter, "reason": "tool_call_syntax_in_answer"})
        state.trace.write({"type": "tool_call_syntax_in_answer", "iter": state.current_iter})
        self.conversation.append_assistant(
            state.view.messages, {"role": "assistant", "content": state.final_content}, phase="commentary"
        )
        state.final_content = ""
        if not self._syntax_retry_used:
            self._syntax_retry_used = True
            if state.view.tools and state.iteration + 1 < self.max_iterations:
                directive = (
                    "Reissue it through the tool-calling interface if needed, or provide the final answer as plain prose. "
                    "Do not write tool-call markup in your response."
                )
            else:
                directive = "Provide the final answer as plain prose only, with no XML/DSML tags."
            self.conversation.inject(
                state.view.messages,
                f"<system>Your previous tool call was not executed because it appeared as response text. {directive}</system>",
            )
            return Continue.FINAL_ANSWER if state.iteration == self.max_iterations else Continue.NEXT
        state.final_content = "My final response could not be delivered: it contained tool-call syntax instead of a plain-text answer. Please ask me to continue."
        state.released_fallback = True
        state.released_fallback_reason = "final answer withheld: it contained tool-call syntax after the corrective round"
        state.stream.emit(vocabulary.ITEM_DELTA, {"kind": vocabulary.TEXT_DELTA, "delta": state.final_content, "iter": state.current_iter, "phase": "final"})
        self._release(state, stream_finish=False)
        return Stop("syntax_retry_exhausted")

    def _release(self, state: Any, *, stream_finish: bool = True) -> None:
        """Record and release the final answer."""
        if stream_finish:
            state.stream.finish(state.final_content)
        self.conversation.record_final_answer(state.final_content)

    def after_tools(self, state, progress, cancel) -> bool:
        """Update pacing after a tool batch and publish a recovery answer if progress stalls.

        Args:
            state: Turn state holding evidence and the output stream.
            progress: Tracker used to detect stalled iterations and build the recovery answer.
            cancel: Cancellation event that suppresses the no-progress answer when set.

        Returns:
            True if a recovery answer was published and the loop should stop.
        """
        if not cancel.is_set() and progress.finish_iteration():
            state.final_content = progress.recovery_message()
            state.no_progress_reason = "no_progress: " + state.final_content
            state.trace.write({"type": "no_progress", "iter": state.current_iter, "iterations_without_progress": progress.stalled_iterations})
            state.stream.emit(vocabulary.ITEM_DELTA, {"kind": vocabulary.TEXT_DELTA, "delta": state.final_content, "iter": state.current_iter, "phase": "final"})
            self.conversation.record_final_answer(state.final_content)
            return True
        return False
