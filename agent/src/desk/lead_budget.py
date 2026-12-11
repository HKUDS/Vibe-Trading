"""Track settled Desk provider usage outside the conversation session."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from math import ceil, inf
from threading import Condition
from time import monotonic

from src.kernel.contracts import LLMResponse, LLMRuntimeSnapshot
from src.product.tool_policy import ToolPolicy
from src.providers.chat import ChatLLM
from src.providers.response import ProviderStreamError
from src.providers.settings import ProviderConfig
from src.session.context_budget import estimate_tokens
from src.session.request import SummaryUnavailable
from src.swarm.node import NodeStop

from .contracts import Allocation, BudgetProfile, DEFAULT_BUDGET_PROFILE
from .evidence_capture import evidence_messages
from .lead_receipts import _chat_with_usage, _measured_usage

_BOUNDED_BACKENDS = frozenset({"openai_compatible", "anthropic", "deepseek"})
_UNBOUNDED_PROVIDERS = frozenset({"openai_codex", "copilot", "claude_cli"})


@dataclass(frozen=True, slots=True)
class RunBudget:
    """Definition budget and optional tighter actual provider-token ceiling.

    Args:
        profile: Effective whole-run and role budget definitions.
        actual_token_limit: Optional ceiling below the configured live/replay cap.

    Raises:
        ValueError: If a supplied token ceiling is invalid.
    """

    profile: BudgetProfile = DEFAULT_BUDGET_PROFILE
    actual_token_limit: int | None = None

    def __post_init__(self) -> None:
        if self.actual_token_limit is not None and (
            type(self.actual_token_limit) is not int or self.actual_token_limit <= 0
        ):
            raise ValueError("Desk actual_token_limit must be a positive integer")


class RunAccounting:
    """Track settled usage across the lead and its parallel children.

    Args:
        budget: Run budget supplied by the entry point.
        ceiling: Configured actual-token maximum for this research mode.
        report_tokens: Configured report reserve. Defaults to the profile's reserve.
        lead_tokens: Lead research allowance, protected from child spending.
    """

    def __init__(
        self, budget: RunBudget, ceiling: int, *,
        report_tokens: int | None = None, lead_tokens: int = 0,
    ) -> None:
        profile = budget.profile
        limits = (ceiling, budget.actual_token_limit, profile.run.tokens)
        self.ceiling = min(limit for limit in limits if limit is not None)
        self.report_tokens = min(report_tokens if report_tokens is not None else profile.report_reserve.tokens or 0,
                                 self.ceiling)
        self.research_tokens = self.ceiling - self.report_tokens
        self.lead_tokens = min(lead_tokens, self.research_tokens)
        seconds = profile.run.seconds if profile.run.seconds is not None else inf
        self.deadline = monotonic() + seconds
        self.research_deadline = self.deadline - (profile.report_reserve.seconds or 0)
        self._lock = Condition()
        self._pending = 0
        self._child_reserves: dict[str, int] = {}
        self._active_children: set[str] = set()
        self._closing_children: set[str] = set()
        self._report_only = False
        self._closed = False
        self._owners: dict[str, Counter[str]] = defaultdict(Counter)
        self._totals: Counter[str] = Counter()
        self._reason: str | None = None

    @property
    def reason(self) -> str | None:
        """Find the budget reason for stopping submissions.

        Returns:
            A stop reason when the run can no longer submit requests, or None.
        """
        with self._lock:
            return self._reason

    def spent(self, owner: str | None = None) -> tuple[int, int]:
        """Read the settled usage.

        Args:
            owner: Lead or child attempt, or None to read the whole run.

        Returns:
            Measured tokens and the count of settled requests.
        """
        with self._lock:
            totals = self._totals if owner is None else self._owners[owner]
            return totals["total_tokens"], totals["requests"]

    def phase(self) -> str:
        """Check which requests are currently eligible.

        Returns:
            Research, report, or stopped.
        """
        with self._lock:
            return self._phase()

    def _phase(self) -> str:
        spent = self._totals["total_tokens"]
        if self._closed or self._reason is not None or spent >= self.ceiling:
            return "stopped"
        return "report" if self._report_only or spent >= self.research_tokens else "research"

    def reserve_steps(
        self, owners: tuple[str, ...], *, remaining: int, factor: float, minimum: int,
        report_on_shortfall: bool = False,
    ) -> dict[str, int]:
        """Calculate and reserve equal shares before any worker in the batch starts.

        Args:
            owners: Unique attempt IDs in the batch.
            remaining: Number of steps entitled to a share of the research pool.
            factor: Maximum fraction of an equal share that can be assigned.
            minimum: Minimum pool share for dispatch.
            report_on_shortfall: Switch to the protected report if no required
                batch can be funded and no other batch is holding capacity.

        Returns:
            Per-attempt allowances, or an empty mapping if the batch cannot start.
        """
        with self._lock:
            if self._phase() != "research":
                return {}
            lead_remaining = max(0, self.lead_tokens - self._owners["lead"]["total_tokens"])
            available = self._available_research() - lead_remaining
            share = int(max(0, available) * factor / max(remaining, len(owners), 1))
            if share < max(1, minimum):
                if report_on_shortfall and not self._child_reserves:
                    self._report_only = True
                return {}
            amounts = dict.fromkeys(owners, share)
            self._child_reserves.update(amounts)
            return amounts

    def release_batch(self, owners: tuple[str, ...]) -> None:
        """Release unspent reservations for children that have returned.

        Args:
            owners: Attempt IDs from the admitted batch.
        """
        with self._lock:
            for owner in owners:
                if owner in self._active_children:
                    self._closing_children.add(owner)
                else:
                    self._child_reserves.pop(owner, None)

    def _available_research(self) -> int:
        return self.research_tokens - self._totals["total_tokens"] - sum(self._child_reserves.values())

    def begin_request(self, *, report: bool, owner: str = "lead") -> bool:
        """Start tracking a submission within its existing reservation.

        Args:
            report: Whether the request can use the lead's report reserve.
            owner: Lead or child attempt charged for this request.

        Returns:
            True when the submission has research or report capacity.
        """
        with self._lock:
            phase = self._phase()
            if phase == "stopped" or (phase == "report" and not report):
                return False
            if owner != "lead":
                if owner in self._active_children or self._child_reserves.get(owner, 0) <= 0:
                    return False
                self._active_children.add(owner)
            self._pending += 1
            return True

    def end_request(self) -> None:
        """Signal that a submission and its usage recording have finished."""
        with self._lock:
            self._pending -= 1
            if self._pending == 0:
                self._lock.notify_all()

    def close(self) -> None:
        """Close submissions and wait for any in-flight summary receipts before publishing."""
        with self._lock:
            self._closed = True
            self._lock.wait_for(lambda: self._pending == 0)

    def settle(self, owner: str, raw: dict | None, *, no_response: bool = False) -> dict:
        """Charge measured usage and stop new submissions if the total is untrustworthy or exhausted.

        Args:
            owner: Lead or child attempt charged for the request.
            raw: Provider receipt, when available.
            no_response: Transport confirmed the request was never sent.

        Returns:
            Usage and its source for the run's event journal.
        """
        measured = _measured_usage(raw)
        source = "provider" if measured is not None else "no_response" if no_response else "unavailable"
        tokens = measured["total_tokens"] if measured is not None else 0
        with self._lock:
            self._totals["requests"] += 1
            self._owners[owner].update(requests=1, total_tokens=tokens)
            if owner in self._child_reserves:
                self._active_children.discard(owner)
                if owner in self._closing_children:
                    self._child_reserves.pop(owner)
                    self._closing_children.remove(owner)
                else:
                    self._child_reserves[owner] = max(0, self._child_reserves[owner] - tokens)
            if measured is not None:
                self._totals.update({name: measured.get(name, 0) for name in (
                    "input_tokens", "output_tokens", "total_tokens", "cache_read_tokens", "cache_creation_tokens",
                )})
            elif not no_response:
                self._totals["unavailable_requests"] += 1
                self._reason = "Provider usage unavailable"
            if self._totals["total_tokens"] >= self.ceiling:
                self._reason = "Desk run reached the actual token limit"
        return {"token_source": source, "charged_tokens": tokens, **(measured or {})}

    def usage(self) -> dict[str, int | str | None]:
        """Return an atomic snapshot of usage and its verification status."""
        with self._lock:
            return {
                **{key: self._totals[key] for key in (
                    "requests", "input_tokens", "output_tokens", "total_tokens", "cache_read_tokens",
                    "cache_creation_tokens", "unavailable_requests",
                )},
                "actual_token_limit": self.ceiling,
                "stop_reason": self._reason,
            }


class DeskModel:
    """Adapt the common turn engine to one budgeted provider request at a time.

    Args:
        policy: Registry authorization used by the provider adapter.
        snapshot: Provider settings pinned for all agents of the run.
        account: Shared run accounting.
        owner: Unique lead or child attempt identifier.
        budget: Allocation for this agent.
        output_tokens: Configured maximum output tokens per request.
        stop: Local cancellation and wall-clock signal.
        usage_event: Observer of settled attempts.
        evidence_label: Resolve a capture marker after tool result offload.
        present: Record the exact evidence payloads submitted to the provider.
        final_instructions: Lead report instructions for a text-only request, or None for a child.
        step_tokens: Allocated child share, including the closing answer.
        provider: Bound provider factory, injectable in offline tests.
    """

    def __init__(
        self, policy: ToolPolicy, snapshot: ProviderConfig, account: RunAccounting, owner: str,
        budget: Allocation, output_tokens: int, stop: NodeStop, usage_event: Callable[[dict], None],
        *, evidence_label: Callable[[str], str | None],
        present: Callable[[list[dict]], None] | None = None,
        final_instructions: str | None = None, step_tokens: int | None = None,
        provider: Callable[..., ChatLLM] = ChatLLM,
    ) -> None:
        if snapshot.backend not in _BOUNDED_BACKENDS or snapshot.provider in _UNBOUNDED_PROVIDERS:
            raise ValueError("Desk requires a provider with a supported output-token ceiling")
        self._policy = policy
        self._snapshot = snapshot
        self._provider = provider
        self._account = account
        self._owner = owner
        self._budget = budget
        options = snapshot.options
        cap = options.anthropic_max_tokens if snapshot.backend == "anthropic" else options.langchain_max_tokens
        self._output = min(output_tokens, cap) if cap else output_tokens
        self._stop = stop
        self._usage = usage_event
        self._evidence_label = evidence_label
        self._present = present
        self._final_instructions = final_instructions
        self._step_tokens = step_tokens
        self._last_input: tuple[int, int] | None = None
        self._final_attempted = False
        self.used_report_reserve = False
        self.reason: str | None = None
        self.last_content = ""
        self.model_name = snapshot.model
        self.runtime_snapshot = LLMRuntimeSnapshot(
            snapshot.provider, snapshot.model, snapshot.options.langchain_reasoning_effort,
        )

    def _soft_state(self) -> tuple[bool, bool]:
        tokens, requests = self._account.spent(self._owner)
        limits = ((tokens, self._budget.tokens), (requests, self._budget.requests))
        exhausted = any(limit is not None and amount >= limit for amount, limit in limits)
        warning = any(limit is not None and amount * 5 >= limit * 4 for amount, limit in limits)
        return exhausted, warning

    def tools_blocked(self) -> bool:
        """Check the budget before starting a tool.

        Returns:
            True when the run or this agent is out of research budget.
        """
        return self._account.phase() != "research" or self._soft_state()[0] or (
            self._step_tokens is not None and self._account.spent(self._owner)[0] >= self._step_tokens
        )

    def chat(self, messages, tools=None, timeout=None) -> LLMResponse:
        """Account a context-summary request during the research phase."""
        return self._request(messages, tools, timeout, turn=False)

    def _request(self, messages, tools, timeout, *, turn: bool) -> LLMResponse:
        phase = self._account.phase()
        exhausted, warning = self._soft_state()
        report_only = phase == "report" and self._owner == "lead"
        remaining = self._stop.deadline - monotonic()
        stopped = self._stop.is_set() or remaining < 1
        if not turn and (stopped or phase != "research" or exhausted):
            raise SummaryUnavailable("Desk stopped context-summary requests")
        if stopped or phase == "stopped" or self._final_attempted or (phase == "report" and not report_only):
            self.reason = self._account.reason or self.reason or (
                "Desk agent cancelled or deadline reached" if stopped else
                "Desk research budget exhausted"
            )
            self._stop.set()
            return LLMResponse()
        messages = evidence_messages(messages, self._evidence_label)
        output = self._output
        close_step = False
        estimated_input = 0
        if self._step_tokens is not None:
            spent, requests = self._account.spent(self._owner)
            available = self._step_tokens - spent
            message_size = estimate_tokens(messages)
            # Project context growth from the previous actual prompt receipt.
            # The estimate guides pacing; measured receipts still determine cost.
            estimated_input = message_size
            if self._last_input is not None:
                prior_size, prior_input = self._last_input
                estimated_input = max(0, prior_input + message_size - prior_size)
            close_step = (spent > 0 and available <= 2 * (estimated_input + output)) or (
                self._budget.requests is not None and requests + 1 >= self._budget.requests
            )
            if close_step and not turn:
                raise SummaryUnavailable("Desk is preserving the step's closing answer")
        final = turn and (exhausted or report_only or close_step)
        if final:
            self._final_attempted = True
            self.used_report_reserve = report_only
            self.reason = "Desk agent soft budget exhausted" if exhausted and not report_only else None
            tools = None
            instructions = self._final_instructions or "Write your final answer using the evidence already available."
            directive = f"<system>Research is closing. {instructions} Use plain prose with no tool calls.</system>"
            messages = [*messages, {"role": "user", "content": directive}]
        elif turn and (
            warning or (self._owner == "lead" and self._account.spent()[0] * 5 >= self._account.research_tokens * 4)
        ):
            messages = [*messages, {
                "role": "user",
                "content": "<system>Research budget is running low. Wrap up outstanding work and prepare your answer now.</system>",
            }]

        configured = self._snapshot.options.timeout_seconds
        seconds = ceil(min(configured, remaining, timeout or configured))
        if self._step_tokens is not None:
            output = min(output, max(1, available - estimated_input))
        options = self._snapshot.options.model_copy(update={
            "max_retries": 0, "timeout_seconds": seconds,
            "langchain_max_tokens": output, "anthropic_max_tokens": output,
        })
        client = self._provider(policy=self._policy, snapshot=replace(self._snapshot, options=options))
        try:
            raw = None
            no_response = False
            if self._stop.is_set() or not self._account.begin_request(
                report=self._owner == "lead" and final, owner=self._owner,
            ):
                # A parallel receipt may close research while a client is being constructed.
                if not turn:
                    raise SummaryUnavailable("Desk stopped before context compaction")
                self.reason = self._account.reason or "Desk research request reservation unavailable"
                self._stop.set()
                return LLMResponse()
            try:
                if self._present is not None:
                    self._present(messages)
                response = _chat_with_usage(client, messages, tools=tools, timeout=seconds)
                raw = response.usage_metadata
            except Exception as exc:
                raw = getattr(exc, "usage_metadata", None)
                no_response = getattr(exc, "desk_no_response", False)
                raise
            finally:
                try:
                    receipt = self._account.settle(self._owner, raw, no_response=no_response)
                    if self._step_tokens is not None and turn and receipt.get("input_tokens") is not None:
                        self._last_input = message_size, receipt["input_tokens"]
                    self._usage(receipt)
                finally:
                    self._account.end_request()
            if response.content and response.content.strip():
                self.last_content = response.content
            if self._step_tokens is not None and self._account.spent(self._owner)[0] > self._step_tokens:
                self.reason = "Desk step exceeded its allocated tokens"
            if final and response.has_tool_calls:
                return replace(response, tool_calls=[], provider_items=[])
            return response
        finally:
            client.close()

    def stream_chat(
        self, messages, *, tools=None, on_text_chunk=None, on_reasoning_chunk=None,
        timeout=None, idle_timeout_s=None, should_cancel=None, on_waiting_chunk=None,
    ) -> LLMResponse:
        """Supply complete text to the turn adapter after one accounted submission.

        ChatLLM streaming can issue an unaccounted empty-stream fallback. Desk
        submits a single bounded request through its synchronous provider method.
        """
        try:
            response = self._request(messages, tools, timeout, turn=True)
        except ProviderStreamError:
            raise
        except Exception as exc:
            raise ProviderStreamError(
                provider=self.runtime_snapshot.provider, model=self.model_name, original=exc,
                secrets=(self._snapshot.api_key or "", self._snapshot.auth_token or ""),
                usage_metadata=getattr(exc, "usage_metadata", None),
            ) from None
        if on_text_chunk and response.content:
            on_text_chunk(response.content)
        return response
