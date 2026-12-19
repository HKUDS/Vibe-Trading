"""Track settled Desk provider usage outside the conversation session."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from copy import deepcopy
import logging
from dataclasses import dataclass, replace
from math import ceil, inf
from threading import Condition
from time import monotonic
from uuid import uuid4

from src.kernel.contracts import LLMResponse, LLMRuntimeSnapshot
from src.product.tool_policy import ToolPolicy
from src.providers.adapters.reasoning import _sends_top_level_reasoning_effort
from src.providers.chat import ChatLLM
from src.providers.registry import ProviderCapabilities, get_provider_capabilities
from src.providers.response import ProviderStreamError
from src.providers.settings import ProviderConfig
from src.session.context_budget import estimate_tokens
from src.session.request import SummaryUnavailable
from src.run_store.node import NodeStop

from .contracts import Allocation, BudgetProfile, DEFAULT_BUDGET_PROFILE
from .evidence_capture import evidence_messages
from .lead_receipts import _measured_usage
from .model_client import _InputCalibration, _submit_bounded_chat

_LOG = logging.getLogger(__name__)


def desk_capabilities(snapshot: ProviderConfig) -> ProviderCapabilities:
    """The provider's declared Desk facts: whether output can be capped and whether usage is exact."""
    return get_provider_capabilities(snapshot.provider, snapshot.model)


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


@dataclass(frozen=True, slots=True)
class _Reservation:
    request_id: str
    owner: str
    input_tokens: int
    output_tokens: int
    phase: str
    request_bytes: int
    input_upper_bound: int
    calibration_id: str | None
    # Set for providers without exact usage metering: an overrun is logged instead of stopping the run.
    advisory: bool = False

    @property
    def soft_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def hard_tokens(self) -> int:
        return self.input_upper_bound + self.output_tokens


class _AdmissionRefused(Exception):
    """The serialized request cannot be sent within the run budget."""

    def __init__(self, capacity: int = 0) -> None:
        super().__init__("Desk request exceeds the available budget")
        self.capacity = capacity


class RunAccounting:
    """Track settled usage across the lead and its parallel children.

    Args:
        budget: Run budget supplied by the entry point.
        ceiling: Configured actual-token maximum for this research mode.
        report_tokens: Configured report reserve. Defaults to the profile's reserve.
        lead_tokens: Lead research allowance, protected from child spending.
        coordination_tokens: Additional research reserve for required dispatches.
    """

    def __init__(
        self, budget: RunBudget, ceiling: int, *,
        report_tokens: int | None = None, lead_tokens: int = 0, coordination_tokens: int = 0,
    ) -> None:
        profile = budget.profile
        limits = (ceiling, budget.actual_token_limit, profile.run.tokens)
        self.ceiling = min(limit for limit in limits if limit is not None)
        self.report_tokens = min(report_tokens if report_tokens is not None else profile.report_reserve.tokens or 0,
                                 self.ceiling)
        self.research_tokens = self.ceiling - self.report_tokens
        self.lead_tokens = min(lead_tokens, self.research_tokens)
        self.coordination_tokens = min(coordination_tokens, self.research_tokens - self.lead_tokens)
        self.request_limit = profile.run.requests
        self.report_requests = profile.report_reserve.requests or 0
        seconds = profile.run.seconds if profile.run.seconds is not None else inf
        self.deadline = monotonic() + seconds
        self.research_deadline = self.deadline - (profile.report_reserve.seconds or 0)
        self._lock = Condition()
        self._pending: dict[str, _Reservation] = {}
        self._receipts: dict[str, dict] = {}
        self._persist: Callable[[dict], None] | None = None
        self._coordination_spent = 0
        self._report_count = 0
        self._child_reserves: dict[str, int] = {}
        self._active_children: set[str] = set()
        self._closing_children: set[str] = set()
        self._report_only = False
        self._closed = False
        self._nodes: dict[str, set[str]] = defaultdict(set)
        self._limits: dict[str, tuple[Allocation, float]] = {}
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
            Charged tokens and the count of settled requests.
        """
        with self._lock:
            totals = self._totals if owner is None else self._owners[owner]
            tokens = self._charged_tokens() if owner is None else totals["total_tokens"]
            return tokens, totals["requests"]

    def _charged_tokens(self) -> int:
        return self._totals["total_tokens"] + self._totals["unknown_tokens"]

    def phase(self) -> str:
        """Check which requests are currently eligible.

        Returns:
            Research, report, or stopped.
        """
        with self._lock:
            return self._phase()

    def _phase(self) -> str:
        spent = self._charged_tokens()
        if self._closed or self._reason is not None or spent >= self.ceiling:
            return "stopped"
        used_slots = self._totals["requests"] + len(self._pending)
        if self.request_limit is not None and used_slots >= self.request_limit:
            return "stopped"
        needs_report = self.request_limit is not None and used_slots - self._report_count >= max(
            0, self.request_limit - self.report_requests,
        )
        return "report" if self._report_only or spent >= self.research_tokens or needs_report else "research"

    def reserve_steps(
        self, owners: tuple[str, ...], *, remaining: int, factor: float, minimum: int,
        report_on_shortfall: bool = False,
        collectors: tuple[str, ...] = (), acquisition_fraction: float = 0,
    ) -> dict[str, int]:
        """Calculate and reserve worker shares before any worker in the batch starts.

        Args:
            owners: Unique attempt IDs in the batch.
            remaining: Number of steps entitled to a share of the research pool.
            factor: Target fraction of the available pool reserved for workers.
            minimum: Minimum pool share for dispatch.
            collectors: Evidence owners supplying downstream roles in this batch.
            acquisition_fraction: Portion of reader surplus assigned to collectors.
            report_on_shortfall: Switch to the protected report if no required
                batch can be funded and no other batch is holding capacity.

        Returns:
            Per-attempt allowances, or an empty mapping if the batch cannot start.
        """
        with self._lock:
            if self._phase() != "research":
                return {}
            lead_remaining = max(0, self.lead_tokens - self._owners["lead"]["total_tokens"])
            available = self._available_research() - lead_remaining - self._coordination_remaining()
            seats = max(remaining, len(owners), 1)
            share = int(max(0, available) * factor / seats)
            # For required work only, use scheduling slack before abandoning
            # research. Every remaining seat must fit at its full minimum,
            # outside the lead, coordination and final report reserves.
            if report_on_shortfall and available >= minimum * seats:
                share = max(share, minimum)
            if share < max(1, minimum):
                if report_on_shortfall and not self._child_reserves:
                    self._report_only = True
                return {}
            amounts = dict.fromkeys(owners, share)
            if collectors and acquisition_fraction:
                # Redistribute within this batch only. Leave unrequested seats,
                # the lead, coordination and report reserves untouched.
                if not 0 < acquisition_fraction <= 1 or not set(collectors) <= amounts.keys():
                    raise ValueError("Invalid Desk collection allocation")
                readers = amounts.keys() - set(collectors)
                transfer = int((share - max(1, minimum)) * acquisition_fraction)
                for owner in readers:
                    amounts[owner] -= transfer
                for owner in collectors:
                    amounts[owner] += transfer * len(readers) // len(collectors)
            self._child_reserves.update(amounts)
            return amounts

    def lend(self, parent: str, child: str, fraction: float, minimum: int) -> int:
        """Split an idle worker's unused reservation without spending report funds.

        Args:
            parent: Calling attempt ID.
            child: New attempt ID.
            fraction: Share of the unspent allocation.
            minimum: Minimum tokens retained for either side.

        Returns:
            Child allocation or zero when the split cannot be funded.
        """
        with self._lock:
            if (self._phase() != "research" or parent in self._active_children
                    or parent in self._closing_children or child in self._child_reserves):
                return 0
            left = self._child_reserves.get(parent, 0)
            amount = int(left * fraction)
            if min(amount, left - amount) < max(1, minimum):
                return 0
            self._child_reserves[parent] -= amount
            self._child_reserves[child] = amount
            return amount

    def reclaim(self, parent: str, child: str) -> None:
        """Return only unspent child tokens after a synchronous consultation.

        Args:
            parent: Caller that supplied the reservation.
            child: Attempt that used the reservation.
        """
        with self._lock:
            if child in self._active_children:
                self._closing_children.add(child)
            else:
                unused = self._child_reserves.pop(child, 0)
                if parent in self._child_reserves:
                    self._child_reserves[parent] += unused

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

    def _coordination_remaining(self) -> int:
        return max(0, self.coordination_tokens - self._coordination_spent)

    def _available_research(self) -> int:
        pending = sum(request.soft_tokens for request in self._pending.values() if request.owner == "lead")
        return self.research_tokens - self._charged_tokens() - sum(self._child_reserves.values()) - pending

    def persist_to(self, write: Callable[[dict], None]) -> None:
        """Install the synchronous request journal writer before starting agents.

        Args:
            write: Atomically persist each snapshot under the accounting lock.
        """
        with self._lock:
            self._persist = write
            self._save()

    def _save(self) -> None:
        if self._persist is not None:
            self._persist(self.usage())

    def bind_node(self, owner: str, node: str, limit: Allocation) -> float:
        """Share explicit limits across attempts and debate seats of one node.

        Args:
            owner: Attempt charged for each request.
            node: Original node ID in the definition.
            limit: Explicit caps independent of the scheduler's soft allocation.

        Returns:
            Absolute monotonic deadline measured from the first attempt.
        """
        with self._lock:
            self._nodes[owner].add(node)
            seconds = limit.seconds if limit.seconds is not None else inf
            return self._limits.setdefault(node, (limit, monotonic() + seconds))[1]

    def _node_remaining(self, owner: str) -> int:
        # Charge pending calls at their serialized upper bound until usage arrives.
        with self._lock:
            return min((self._remaining_for(node) for node in self._nodes.get(owner, ())), default=self.ceiling)

    def _remaining_for(self, node: str) -> int:
        limit, deadline = self._limits[node]
        if monotonic() >= deadline:
            return 0
        members = {key for key, value in self._nodes.items() if node in value}
        pending = [req for req in self._pending.values() if req.owner in members]
        requests = sum(self._owners[key]["requests"] for key in members) + len(pending)
        if limit.requests is not None and requests >= limit.requests:
            return 0
        if limit.tokens is None:
            return self.ceiling
        spent = sum(self._owners[key]["total_tokens"] for key in members)
        return max(0, limit.tokens - spent - sum(req.hard_tokens for req in pending))

    def _soft_offer(
        self, *, report: bool, input_tokens: int, output_tokens: int, owner: str = "lead",
        coordinate: bool = False,
    ) -> tuple[str, int]:
        phase = self._phase()
        if phase == "stopped" or (phase == "report" and not report) or (
            report and (owner != "lead" or self._report_count >= max(1, self.report_requests))
        ):
            return phase, 0
        pending = sum(request.soft_tokens for request in self._pending.values())
        available = self.ceiling - self._charged_tokens() - pending
        if report:
            available = min(available, self.report_tokens)
            phase = "report"
        elif owner != "lead":
            if owner in self._active_children or owner not in self._child_reserves:
                return phase, 0
            available = min(available, self._child_reserves[owner])
        elif coordinate:
            available = min(available, self._available_research(), self._coordination_remaining())
            phase = "coordination"
        else:
            available = min(available, self._available_research() - self._coordination_remaining())
        available = min(available, self._node_remaining(owner))
        return phase, max(0, min(output_tokens, available - input_tokens))

    def _quote_output(self, **offer) -> int:
        with self._lock:
            return self._soft_offer(**offer)[1]

    def _output_capacity(self, input_upper_bound: int, owner: str = "lead") -> int:
        with self._lock:
            pending = sum(request.hard_tokens for request in self._pending.values())
            available = self.ceiling - self._charged_tokens() - pending
            return min(available, self._node_remaining(owner)) - input_upper_bound

    def begin_request(
        self, *, report: bool, input_tokens: int, output_tokens: int, request_bytes: int,
        calibration: _InputCalibration, owner: str = "lead", coordinate: bool = False,
        advisory: bool = False,
    ) -> _Reservation | None:
        """Reserve the serialized request and a slot before transport.

        Args:
            report: Whether the lead can draw on the protected report reserve.
            input_tokens: Soft estimate of the outgoing messages and tools.
            output_tokens: Maximum output already encoded in the request.
            request_bytes: Size of the serialized request body in UTF-8 bytes.
            calibration: Overhead and identity for the deployment's input bound.
            owner: Lead or child attempt charged for this request.
            coordinate: Whether this turn spends the lead's required dispatch reserve.
            advisory: Record an overrun of this reservation as a warning instead of stopping the run.

        Returns:
            Durable reservation, or None when the serialized request cannot fit.
        """
        if any(type(n) is not int or n < 0 for n in (input_tokens, output_tokens, request_bytes)):
            raise ValueError("Invalid Desk request byte or token count")
        with self._lock:
            phase, maximum = self._soft_offer(
                report=report, input_tokens=input_tokens, output_tokens=output_tokens,
                owner=owner, coordinate=coordinate,
            )
            if maximum < 1 or maximum != output_tokens:
                return None
            input_upper_bound = request_bytes + calibration.overhead
            if output_tokens > self._output_capacity(input_upper_bound, owner):
                return None
            request = _Reservation(
                uuid4().hex, owner, input_tokens, output_tokens, phase,
                request_bytes, input_upper_bound, calibration.calibration_id, advisory,
            )
            self._pending[request.request_id] = request
            if owner != "lead":
                self._active_children.add(owner)
            if report:
                self._report_count += 1
            try:
                self._save()
            except Exception:
                del self._pending[request.request_id]
                self._active_children.discard(owner)
                self._report_count -= int(report)
                raise
            return request

    def close_admission(self) -> None:
        """Refuse new requests while in-flight requests drain."""
        with self._lock:
            self._closed = True

    def close(self, timeout: float = 0) -> None:
        """Close admission and persist in-flight requests as unknown after a bounded wait.

        Args:
            timeout: Maximum seconds allowed for outstanding receipts to arrive.
        """
        with self._lock:
            self._closed = True
            self._lock.wait_for(lambda: not self._pending, timeout=timeout)
            for request in list(self._pending.values()):
                self.settle(request, None)

    def settle(self, request: _Reservation, raw: dict | None, *, no_response: bool = False) -> dict:
        """Apply a receipt once and release its reservation in the same transaction.

        Args:
            request: Reservation returned by admission.
            raw: Provider receipt, when available.
            no_response: Transport confirmed the request was never sent.

        Returns:
            Recorded charge for a new settlement, or an empty mapping on repeated delivery.
        """
        measured = _measured_usage(raw)
        source = "provider" if measured is not None else "no_response" if no_response else "unavailable"
        tokens = measured["total_tokens"] if measured is not None else (
            0 if no_response else request.hard_tokens
        )
        with self._lock:
            if self._pending.get(request.request_id) != request:
                previous = self._receipts.get(request.request_id)
                if measured is None or previous is None or previous["status"] != "unknown" or previous != (
                    self._journal_entry(request, "unknown", token_source="unavailable", charged_tokens=request.hard_tokens)
                ):
                    return {}
                return self._settle_late(request, previous, measured)
            del self._pending[request.request_id]
            owner = request.owner
            self._totals["requests"] += 1
            self._owners[owner].update(requests=1, total_tokens=tokens)
            if request.phase == "coordination":
                self._coordination_spent += tokens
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
                self._check_reservation(request, measured)
            elif not no_response:
                self._totals["unavailable_requests"] += 1
                self._totals["unknown_tokens"] += tokens
            if self._charged_tokens() >= self.ceiling:
                self._reason = "Desk run reached the actual token limit"
            receipt = {"token_source": source, "charged_tokens": tokens, **(measured or {})}
            self._receipts[request.request_id] = self._journal_entry(
                request, "unknown" if source == "unavailable" else "settled", **receipt,
            )
            self._save()
            self._lock.notify_all()
            return receipt

    def _settle_late(self, request: _Reservation, previous: dict, measured: dict) -> dict:
        reserved = previous["charged_tokens"]
        actual = measured["total_tokens"]
        delta = actual - reserved
        updates = {name: measured.get(name, 0) for name in (
            "input_tokens", "output_tokens", "total_tokens", "cache_read_tokens", "cache_creation_tokens",
        )}
        updates.update(unknown_tokens=-reserved, unavailable_requests=-1)
        old_reason = self._reason
        old_child_reserve = self._child_reserves.get(request.owner)
        self._totals.update(updates)
        self._owners[request.owner]["total_tokens"] += delta
        if request.phase == "coordination":
            self._coordination_spent += delta
        if old_child_reserve is not None:
            self._child_reserves[request.owner] = max(0, old_child_reserve - delta)
        self._check_reservation(request, measured)
        if self._charged_tokens() >= self.ceiling:
            self._reason = "Desk run reached the actual token limit"
        receipt = {"token_source": "provider", "charged_tokens": actual, **measured}
        self._receipts[request.request_id] = self._journal_entry(
            request, "settled", **receipt, version=previous["version"] + 1, previous=previous,
        )
        try:
            self._save()
        except Exception:
            self._receipts[request.request_id] = previous
            self._totals.subtract(updates)
            self._owners[request.owner]["total_tokens"] -= delta
            if request.phase == "coordination":
                self._coordination_spent -= delta
            if old_child_reserve is not None:
                self._child_reserves[request.owner] = old_child_reserve
            self._reason = old_reason
            raise
        return receipt

    def _check_reservation(self, request: _Reservation, measured: dict) -> None:
        if not self._exceeds_reservation(request, measured):
            return
        if request.advisory:
            _LOG.warning(
                "Desk request %s for %s exceeded its reservation: input %s > %s or output %s > %s",
                request.request_id, request.owner, measured["input_tokens"], request.input_upper_bound,
                measured["output_tokens"], request.output_tokens,
            )
            return
        self._reason = "Provider usage exceeded the Desk request reservation"

    @staticmethod
    def _exceeds_reservation(request: _Reservation, measured: dict) -> bool:
        return (measured["input_tokens"] > request.input_upper_bound
                or measured["output_tokens"] > request.output_tokens)

    @staticmethod
    def _journal_entry(request: _Reservation, state: str, **receipt) -> dict:
        return {
            "owner": request.owner, "status": state, "phase": request.phase,
            "version": 1 if state == "pending" else 2,
            "estimated_input": request.input_tokens, "max_tokens": request.output_tokens,
            "request_bytes": request.request_bytes, "input_upper_bound": request.input_upper_bound,
            "calibration_id": request.calibration_id, **receipt,
        }

    def usage(self) -> dict:
        """Return an atomic snapshot of usage and its verification status."""
        with self._lock:
            return {
                **{key: self._totals[key] for key in (
                    "requests", "input_tokens", "output_tokens", "total_tokens", "cache_read_tokens",
                    "cache_creation_tokens", "unavailable_requests", "unknown_tokens",
                )},
                "charged_tokens": self._charged_tokens(),
                "request_ledger": deepcopy(self._receipts) | {
                    key: self._journal_entry(request, "pending") for key, request in self._pending.items()
                },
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
        present: Freeze evidence in a single request.
        accept_presentation: Commit that evidence for a successful turn response.
        objective: Original user request to retain if compaction replaces it.
        final_instructions: Lead report instructions for a text-only request, or None for a child.
        report_protocol: Caller requirements for the closing system message.
        step_tokens: Allocated child share, including the closing answer.
        comparison_note: Current dated operands for a bounded comparison.
        decision_focus: Original question to revisit once debate reviews are current.
        ready_to_write: Whether current specialist contributions cover required work.
        follow_up_batch: Pending assignments after a successful independent opening.
        opening_group: Mandatory blind opening to dispatch before lead research.
        mandatory_batch: Suggest the next dependency batch of an all-required user graph.
        priority_synthesis: Mandatory decision to batch with optional inputs under a small lead allowance.
        required_steps: Ready, incomplete steps that can use the lead's coordination reserve.
        input_reservation_margin: Fractional input buffer for provider token-count variance.
        input_calibration: Deployment overhead used to bound serialized requests.
        provider: Bound provider factory, injectable in offline tests.
    """

    def __init__(
        self, policy: ToolPolicy, snapshot: ProviderConfig, account: RunAccounting, owner: str,
        budget: Allocation, output_tokens: int, stop: NodeStop, usage_event: Callable[[dict], None],
        *, evidence_label: Callable[[str], str | None], input_calibration: _InputCalibration,
        present: Callable[[list[dict]], dict] | None = None,
        accept_presentation: Callable[[dict], None] | None = None,
        objective: str | None = None, final_instructions: str | None = None,
        report_protocol: str = "", step_tokens: int | None = None,
        required_steps: Callable[[], tuple[str, ...]] | None = None,
        opening_group: tuple[str, ...] = (),
        priority_synthesis: str = "",
        mandatory_batch: Callable[[], tuple[tuple[str, ...], bool]] | None = None,
        follow_up_batch: Callable[[], tuple[str, ...]] | None = None,
        ready_to_write: Callable[[], bool] | None = None,
        decision_focus: str = "",
        comparison_note: Callable[[], str] | None = None,
        input_reservation_margin: float = 0,
        provider: Callable[..., ChatLLM] = ChatLLM,
        max_retries: int = 0,
        reasoning_effort: str | None = None,
    ) -> None:
        if reasoning_effort is not None and not (isinstance(reasoning_effort, str) and reasoning_effort.isalpha()):
            raise ValueError("Desk reasoning_effort must be null or an effort name such as low")
        self._reasoning_effort = reasoning_effort
        if not desk_capabilities(snapshot).desk_output_cap:
            raise ValueError("Desk requires a provider with a supported output-token ceiling")
        if type(max_retries) is not int or max_retries < 0:
            raise ValueError("Desk max_retries must be a nonnegative integer")
        self._max_retries = max_retries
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
        self._accept_presentation = accept_presentation
        self._objective = objective
        self._final_instructions = final_instructions
        self._report_protocol = report_protocol
        self._step_tokens = step_tokens
        self._required_steps = required_steps
        self._opening_group = opening_group
        self._mandatory_batch = mandatory_batch
        self._offered_batches: set[tuple[str, ...]] = set()
        self._priority_synthesis = priority_synthesis
        self._reminded_synthesis = False
        self._follow_up_batch = follow_up_batch
        self._ready_to_write = ready_to_write
        self._decision_focus = decision_focus
        self._comparison_note = comparison_note
        self._input_reservation_margin = input_reservation_margin
        self._input_calibration = input_calibration
        self._coordination_attempts: set[tuple[str, ...]] = set()
        self._last_input: tuple[int, int] | None = None
        self._final_attempted = False
        self.used_report_reserve = False
        self.reason: str | None = None
        self.last_content = ""
        self.finish_reason: str | None = None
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
        if not self._account._node_remaining(self._owner):
            return True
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
        # The objective belongs to the user turn. Restore it only when a
        # conversation summary replaced that turn, before sizing the request.
        if turn and self._objective and not any(
            m["role"] == "user" and isinstance(m.get("content"), str) and self._objective in m["content"]
            for m in messages
        ):
            index = 1 if messages and messages[0]["role"] == "system" else 0
            messages.insert(index, {"role": "user", "content": self._objective})
        output = self._output
        close_step = False
        if self._step_tokens is not None:
            spent, requests = self._account.spent(self._owner)
            available = self._step_tokens - spent
            estimated_input = self._estimate(messages, tools)[1]
            close_step = (spent > 0 and available <= 2 * (estimated_input + output)) or (
                self._budget.requests is not None and requests + 1 >= self._budget.requests
            )
            if close_step and not turn:
                raise SummaryUnavailable("Desk is preserving the step's closing answer")
        original_messages = messages
        coordinate = False
        batch, sealed = (), False
        if turn and self._mandatory_batch and not exhausted and not report_only:
            batch, sealed = self._mandatory_batch()
        if batch and batch not in self._offered_batches:
            selected = [schema for schema in tools or [] if schema["function"]["name"] == "delegate"]
            if selected:
                self._offered_batches.add(batch)
                tools = selected
                guidance = (
                    "Set blind=true, shared_evidence=[]. Omit share_daily_closes. Each side collects independently."
                    if sealed else
                    "The scheduler waits for each dependency. For daily price work set share_daily_closes=true "
                    "to pass verified fields along dependencies. Omit blind and budgets."
                )
                messages = [*messages, {"role": "user", "content": (
                    f"<system>Delegate this batch in ONE call now: {', '.join(batch)}. {guidance}</system>"
                )}]
        elif turn and self._priority_synthesis and not exhausted and not report_only:
            # Leave the analyst choice to the lead. Limit the first offer and
            # one reminder only. The normal scheduler still validates the batch.
            initial = not self._account.spent(self._owner)[1]
            selected = [schema for schema in tools or [] if schema["function"]["name"] == "delegate"]
            if selected and (initial or (
                not self._reminded_synthesis and self._follow_up_batch and self._follow_up_batch()
            )):
                tools = selected
                self._reminded_synthesis = not initial
                instruction = (
                    "Include the most relevant analyst who can retrieve the requested fields in the SAME call. "
                    "Skip optional steps that would repeat those sources or have no relevant data."
                    if initial else "Use the existing notes. Disclose gaps in any partial inputs."
                )
                messages = [*messages, {"role": "user", "content": (
                    f"<system>Delegate required step {self._priority_synthesis} now. {instruction} "
                    "The scheduler waits for its inputs. Omit blind.</system>"
                )}]
        elif turn and self._opening_group and not exhausted and not report_only and not self._account.spent(self._owner)[1]:
            # A large first retrieval can consume the lead allowance before either
            # side starts. Narrow the first offer only; never add a denied tool.
            selected = [schema for schema in tools or [] if schema["function"]["name"] == "delegate"]
            if selected:
                tools = deepcopy(selected)
                tools[0]["function"]["parameters"]["properties"]["steps"]["items"]["enum"] = list(self._opening_group)
                messages = [*messages, {"role": "user", "content": (
                    "<system>Open the independent debate now. Use one delegate call with blind=true "
                    f"and all of these steps: {', '.join(self._opening_group)}. Each side collects its own "
                    "evidence. After the opening, use the returned sources to check only missing facts.</system>"
                )}]
        elif turn and self._opening_group and not exhausted and not report_only and self._follow_up_batch:
            # Give the reviewers their turn before the lead broadens the search.
            # Reading the opening sources remains available for selecting what to share.
            batch = self._follow_up_batch()
            if batch == self._opening_group and any(t["function"]["name"] == "delegate" for t in tools or []):
                tools = [t for t in tools if t["function"]["name"] == "delegate"]
                messages = [*messages, {"role": "user", "content": (
                    "<system>The independent opening is incomplete. Use retry_opening now in a single "
                    f"delegate call: steps={', '.join(batch)}, blind=true, shared_evidence=[]. "
                    "Do not pass observations from the previous opening.</system>"
                )}]
            elif batch and any(t["function"]["name"] == "delegate" for t in tools or []):
                tools = [t for t in tools if t["function"]["name"] in {"delegate", "read_evidence"}]
                messages = [*messages, {"role": "user", "content": (
                    "<system>Both sides have finished. Delegate the remaining required steps together now: "
                    f"{', '.join(batch)}. Omit blind. Share the relevant original evidence IDs. "
                    "The scheduler waits for each prerequisite. Check remaining gaps after review.</system>"
                )}]
        if turn and exhausted and not report_only and self._required_steps is not None:
            ready = self._required_steps()
            if ready and ready not in self._coordination_attempts:
                selected = [schema for schema in tools or [] if schema["function"]["name"] == "delegate"]
                if selected:
                    coordinate = True
                    self._coordination_attempts.add(ready)
                    tools = deepcopy(selected)
                    tools[0]["function"]["parameters"]["properties"]["steps"]["items"]["enum"] = list(ready)
                    messages = [*messages, {"role": "user", "content": (
                        "<system>Use only delegate now. Submit the remaining required assignments "
                        f"that are ready: {', '.join(ready)}. Use blind=true only for a blind group. "
                        "Leave shared_evidence empty if uncertain. Prerequisite answers are supplied "
                        "to non-blind steps by the runtime.</system>"
                    )}]
        final = turn and (exhausted or report_only or close_step) and not coordinate
        ready = turn and not coordinate and not final and self._ready_to_write and self._ready_to_write()
        if ready and self._decision_focus:
            # Restore the question after long evidence pages, before sizing
            # the call. Never promote user-supplied text to a system message.
            messages = [*messages, {"role": "user", "content": (
                "Return to the original research focus after review:\n" + self._decision_focus +
                "\nKeep all required sections. Give each a distinct finding that changes the decision. "
                "For each decisive fact give source, observation date, unit and original field. "
                "Use the specified measures throughout. Express alternatives qualitatively. "
                "Explain which objection prevailed, when to review and what action follows reversal. "
                "Leave out unrelated metrics, other assets, tool attempts and access diagnostics. "
                "Preserve material gaps about the requested evidence."
            )}]
        note = self._comparison_note() if ready and self._comparison_note else ""
        if note:
            messages = [*messages, self._comparison_message(note)]
        # If the input alone is likely to use up the lead allowance, the
        # next tool call would be refused by tools_blocked after settlement.
        # Write on the ordinary research turn while it still fits. Admission
        # and the protected fallback below remain unchanged.
        # With verified prices and all seats finished, another tool call
        # also commits the lead to reading the context again to write.
        close_now = False
        if ready and tools and self._budget.tokens is not None:
            projected = self._estimate(messages, tools)[1]
            if note and self._mandatory_batch:
                projected = 2 * projected + output
            close_now = self._account.spent(self._owner)[0] + projected >= self._budget.tokens
        if close_now:
            tools = None
            messages = [*messages, {"role": "user", "content": (
                "<system>Required reviews are in. No further tool use fits the estimated research budget. "
                "Write the complete final report now from the available evidence and identify any gaps.</system>"
            )}]
        elif not final and not coordinate and turn and (
            warning or (self._owner == "lead" and self._account.spent()[0] * 5 >= self._account.research_tokens * 4)
        ):
            messages = [*messages, {
                "role": "user",
                "content": "<system>Research budget is running low. Wrap up outstanding work and prepare your answer now.</system>",
            }]
        if final:
            messages = self._closing_messages(original_messages, report=self._owner == "lead")
            tools = None

        response = self._submit(messages, tools, timeout, remaining, output, turn=turn,
                                final=final, exhausted=exhausted, coordinate=coordinate)
        if response is None and turn and self._owner == "lead" and not final and not self._stop.is_set():
            final = True
            coordinate = False
            messages = self._closing_messages(original_messages, report=True)
            response = self._submit(messages, None, timeout, remaining, output, turn=True,
                                    final=True, exhausted=exhausted, coordinate=False)
        if response is None:
            if not turn:
                raise SummaryUnavailable("Desk stopped before context compaction")
            self.reason = self._account.reason or "Desk request input or slot does not fit within the remaining budget"
            self._stop.set()
            return LLMResponse()
        if coordinate and response.has_tool_calls:
            response = replace(response, tool_calls=[call for call in response.tool_calls if call.name == "delegate"],
                               provider_items=[])
        if response.content and response.content.strip():
            self.last_content = response.content
        if self._step_tokens is not None and self._account.spent(self._owner)[0] > self._step_tokens:
            self.reason = "Desk step exceeded its allocated tokens"
        if final:
            if not (response.content or "").strip():
                self.reason = self.reason or "Desk report request returned no final text"
            if response.has_tool_calls:
                return replace(response, tool_calls=[], provider_items=[])
        return response

    def _submit(self, messages, tools, timeout, remaining, output, *, turn, final, exhausted, coordinate):
        # A refused preflight has sent no bytes and consumed no slot. Let
        # the SDK serialize a smaller report once, then recheck the exact
        # body under the accounting lock. Never replay a submitted request.
        for attempt in range(2):
            try:
                return self._send(messages, tools, timeout, remaining, output, turn=turn,
                                  final=final, exhausted=exhausted, coordinate=coordinate)
            except _AdmissionRefused as exc:
                remaining = self._stop.deadline - monotonic()
                if attempt or not final or self._owner != "lead" or remaining < 1 or exc.capacity <= 0:
                    return None
                output = exc.capacity

    def _send(self, messages, tools, timeout, remaining, output, *, turn, final, exhausted, coordinate):
        for retry in range(self._max_retries + 1):
            try:
                return self._send_once(messages, tools, timeout, remaining, output, turn=turn,
                                       final=final, exhausted=exhausted, coordinate=coordinate)
            except Exception as exc:
                # A submitted or unknown request is charged and never replayed.
                # Only the transport can assert that no request reached it.
                remaining = self._stop.deadline - monotonic()
                if (retry >= self._max_retries or not getattr(exc, "desk_no_response", False)
                        or isinstance(exc, _AdmissionRefused) or self._stop.is_set() or remaining < 1):
                    raise
        return None

    def _send_once(self, messages, tools, timeout, remaining, output, *, turn, final, exhausted, coordinate):
        size, estimated = self._estimate(messages, tools)
        report = self._owner == "lead" and final
        offer = dict(report=report, owner=self._owner, input_tokens=estimated, coordinate=coordinate)
        maximum = self._account._quote_output(**offer, output_tokens=output)
        if maximum == 0 or self._stop.is_set():
            return None

        configured = self._snapshot.options.timeout_seconds
        seconds = ceil(min(configured, remaining, timeout or configured))
        updates = {
            "max_retries": 0, "timeout_seconds": seconds,
            "langchain_max_tokens": maximum, "anthropic_max_tokens": maximum,
        }
        if report and self._snapshot.backend == "openai_compatible":
            snapshot = self._snapshot
            caps = get_provider_capabilities(snapshot.provider, snapshot.model)
            if caps.openrouter_reasoning_body or _sends_top_level_reasoning_effort(caps, snapshot.model, snapshot.base_url):
                updates["langchain_reasoning_effort"] = "low"
        if self._reasoning_effort is not None:
            # Hidden reasoning shares the output cap; an explicit Desk effort overrides the global one for every request.
            updates["langchain_reasoning_effort"] = self._reasoning_effort
        options = self._snapshot.options.model_copy(update=updates)

        request = None

        def admit(request_bytes, output_tokens):
            nonlocal request
            if output_tokens != maximum:
                raise ValueError("Desk provider altered the quoted output limit")
            if not self._stop.is_set():
                request = self._account.begin_request(
                    **offer, output_tokens=output_tokens, request_bytes=request_bytes,
                    calibration=self._input_calibration, advisory=not desk_capabilities(self._snapshot).metered_usage,
                )
            if request is None:
                capacity = self._account._output_capacity(request_bytes + self._input_calibration.overhead, self._owner)
                raise _AdmissionRefused(capacity if capacity < maximum else 0)
            if final:
                self._final_attempted = True
                self.used_report_reserve = report
                self.reason = "Desk agent soft budget exhausted" if exhausted and not report else None

        client = self._provider(policy=self._policy, snapshot=replace(self._snapshot, options=options))
        raw = None
        no_response = False
        try:
            presentation = self._present(messages) if turn and self._present is not None else None
            response = _submit_bounded_chat(client, messages, tools=tools, timeout=seconds, admit=admit)
            raw = response.usage_metadata
            if turn:
                self.finish_reason = response.finish_reason
            if (presentation is not None and self._accept_presentation is not None
                    and not self._stop.is_set() and response.content and response.content.strip()
                    and not response.has_tool_calls):
                self._accept_presentation(presentation)
            return response
        except Exception as exc:
            raw = getattr(exc, "usage_metadata", raw)
            no_response = getattr(exc, "desk_no_response", False)
            raise
        finally:
            try:
                if request is not None:
                    receipt = self._account.settle(request, raw, no_response=no_response)
                    if receipt:
                        if turn and receipt.get("input_tokens") is not None:
                            self._last_input = size, receipt["input_tokens"]
                        self._usage(receipt)
            finally:
                client.close()

    def _estimate(self, messages, tools) -> tuple[int, int]:
        size = estimate_tokens({"messages": messages, "tools": tools})
        estimate = size
        if self._last_input is not None:
            prior_size, prior_input = self._last_input
            estimate = max(size, prior_input + size - prior_size)
        return size, ceil(estimate * (1 + self._input_reservation_margin))

    @staticmethod
    def _comparison_message(note):
        return {"role": "user", "content": (
            "Dated fields and independently computed rows follow. These are original observations and "
            "computed changes. If they cover the question, write now without reading them again. "
            "Copy the supplied register rows exactly, including signs, precision and prior-price IDs. "
            "Never subtract rounded returns. Each comparison needs its own ordered operands. "
            "Name each spread as A minus B. For equal notionals that is long A, short B. "
            "Reversing the trade reverses the sign. Never cite that row as the reverse trade's return. "
            "Use the requested citation syntax. Otherwise repeat measures only as "
            "[signed value with unit](#metric_id). Show formulas with named operands.\n"
            + note +
            "\nDecide first. Resolve the strongest objection. Distinguish absolute gains from relative "
            "leadership. Shared legs make spreads dependent. One window cannot show persistence. "
            "Test the proposed reversal against the ranking. Next session each asset starts from its "
            "own latest close. Specify which must outperform which and the action if it does. "
            "Keep review and reversal distinct. Preserve required headings and lengths."
        )}

    def _closing_messages(self, messages, *, report: bool) -> list[dict]:
        instructions = self._final_instructions or "Write your final answer using the evidence already available."
        if report and self._report_protocol:
            instructions = f"{instructions}\n{self._report_protocol}"
            # A frozen trial embeds its protocol at the start of the user
            # objective. Move only this known prefix to the closing directive.
            prefix = self._report_protocol + "\n\n"
            if self._objective and self._objective.startswith(prefix):
                for index, message in enumerate(messages):
                    content = message.get("content")
                    if message["role"] == "user" and isinstance(content, str) and self._objective in content:
                        goal = self._objective.removeprefix(prefix)
                        messages = messages.copy()
                        messages[index] = {**message, "content": content.replace(self._objective, goal, 1)}
                        break
        directive = f"Research is closing. {instructions} Use plain prose with no tool calls."
        if self._final_instructions and messages and messages[0]["role"] == "system":
            # Replace the lead's earlier instruction to dispatch work. A final
            # user message alone cannot override that system instruction.
            role = messages[0]["content"].splitlines()[0]
            if not role.startswith("Designated report author:"):
                role = "You are the lead of an isolated research desk."
            system = f"{role} {directive}"
            messages = [{"role": "system", "content": system}, *messages[1:]]
            # The system message already carries the full contract. Repeating
            # it here can evict the very observations the writer needs.
            directive = "Write the final Markdown report now. Use plain prose with no tool calls."
        closing = [*messages, {"role": "user", "content": f"<system>{directive}</system>"}]
        if not report:
            return closing
        available = min(self._account.report_tokens, self._account.ceiling - self._account.spent()[0])
        input_target = available - min(self._output, available // 2)
        # Discard long transcripts before short observations. Break ties
        # oldest first and keep the tool-call pairs structurally intact.
        # Capture/verification sees these exact messages after the omissions.
        omitted = "[Earlier tool result omitted to preserve report output.]"
        candidates = [
            (index, message) for index, message in enumerate(closing)
            if message["role"] == "tool" and isinstance(message.get("content"), str)
            and len(message["content"]) > len(omitted)
        ]
        for index, message in sorted(candidates, key=lambda item: len(item[1]["content"]), reverse=True):
            if self._estimate(closing, None)[1] <= input_target:
                break
            closing[index] = {**message, "content": omitted}
        if self._comparison_note and (note := self._comparison_note()):
            # Never displace original evidence to make room for a summary.
            enriched = [*closing[:-1], self._comparison_message(note), closing[-1]]
            if self._estimate(enriched, None)[1] <= input_target:
                return enriched
        return closing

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
