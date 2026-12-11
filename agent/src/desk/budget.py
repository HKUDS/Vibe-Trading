"""In-memory, run-wide Desk budget admission and usage accounting."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from math import inf
from threading import Lock
from time import monotonic
from types import MappingProxyType

from .contracts import (
    DEFAULT_BUDGET_PROFILE,
    Allocation,
    BudgetPool as BudgetPoolProtocol,
    BudgetProfile,
    NodeKind,
    Reservation,
    UsageRecord,
)


_ADMISSION_FIELDS = ("tokens", "requests")
_USAGE_FIELDS = (*_ADMISSION_FIELDS, "seconds")


@dataclass(frozen=True, slots=True)
class UsageTotals:
    """Reservation and settlement totals for one group.

    Attributes:
        reserved: Original estimates of all admissions, including released work.
        pending: Estimates of work with no known outcome.
        actual: Known settled usage. An unmeasured dimension is None. Seconds
            sum observed durations, which may overlap on the run's wall clock.
    """

    reserved: Allocation
    pending: Allocation
    actual: Allocation


@dataclass(frozen=True, slots=True)
class BudgetSummary:
    """Read-only accounting snapshot.

    Attributes:
        total: Run-wide reservation and settlement totals.
        by_node: Totals indexed by node ID.
        by_kind: Totals indexed by node kind. None groups unclassified nodes.
        overruns: Positive differences from estimates, indexed by reservation ID.
        settlements: Full usage records, including I/O and billing metadata.
    """

    total: UsageTotals
    by_node: Mapping[str, UsageTotals]
    by_kind: Mapping[NodeKind | None, UsageTotals]
    overruns: Mapping[str, Allocation]
    settlements: tuple[UsageRecord, ...]


@dataclass(slots=True)
class _Entry:
    reservation: Reservation
    for_report: bool
    usage: UsageRecord | None = None
    released: bool = False


def _sum_allocations(allocations: list[Allocation]) -> Allocation:
    totals = {}
    for field in _USAGE_FIELDS:
        measured = [getattr(allocation, field) for allocation in allocations]
        measured = [value for value in measured if value is not None]
        totals[field] = sum(measured) if measured else None
    return Allocation(**totals)


def _totals(entries: list[_Entry]) -> UsageTotals:
    return UsageTotals(
        reserved=_sum_allocations([entry.reservation.allocation for entry in entries]),
        pending=_sum_allocations([
            entry.reservation.allocation for entry in entries if entry.usage is None and not entry.released
        ]),
        actual=_sum_allocations([entry.usage.used for entry in entries if entry.usage is not None]),
    )


def _overrun(reserved: Allocation, actual: Allocation) -> Allocation | None:
    excess = {}
    for field in _USAGE_FIELDS:
        estimate, used = getattr(reserved, field), getattr(actual, field)
        if estimate is not None and used is not None and used > estimate:
            excess[field] = used - estimate
    return Allocation(**excess) if excess else None


class BudgetPool(BudgetPoolProtocol):
    """Atomic resource accounting for one Desk run.

    The pool applies run limits and protects downstream node allocations.
    The scheduler owns step-level limits and cancellation of submitted work.
    """

    def __init__(
        self,
        profile: BudgetProfile = DEFAULT_BUDGET_PROFILE,
        *,
        node_kinds: Mapping[str, NodeKind] | None = None,
        node_limits: Mapping[str, Allocation] | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """Start a run with the configured report hold.

        Args:
            profile: Effective run limits and report reserve.
            node_kinds: Optional node categories for usage summaries.
            node_limits: Effective limits in serial execution order, used to
                hold downstream capacity before work begins.
            clock: Monotonic clock in seconds, sampled once to start the run.

        Raises:
            ValueError: If a configured report hold exceeds a finite run limit.
        """
        for field in _USAGE_FIELDS:
            limit = getattr(profile.run, field)
            if limit is not None and (getattr(profile.report_reserve, field) or 0) > limit:
                raise ValueError(f"report reserve exceeds run {field} limit")

        started = clock()
        self._deadline = inf if profile.run.seconds is None else started + profile.run.seconds
        self._research_deadline = self._deadline - (profile.report_reserve.seconds or 0)
        self._limits = profile.run
        self._report_reserve = profile.report_reserve
        self._clock = clock
        self._node_kinds = dict(node_kinds or {})
        self._downstream = self._node_holds(node_limits or {})
        self._entries: dict[str, _Entry] = {}
        self._research: Counter[str] = Counter()
        self._report: Counter[str] = Counter()
        self._lock = Lock()

    @property
    def deadline(self) -> float:
        """Return the run deadline on the pool clock, or infinity if uncapped."""
        return self._deadline

    @property
    def research_deadline(self) -> float:
        """Return the cutoff that opens the final report window."""
        return self._research_deadline

    def node_deadline(self, node_id: str) -> float:
        """Return the latest finish time before downstream nodes need their time.

        Args:
            node_id: Node whose work is about to start.

        Returns:
            Absolute monotonic deadline on the pool clock.
        """
        downstream = self._downstream.get(node_id, Allocation())
        return self._deadline - (downstream.seconds or 0)

    def _node_holds(self, limits: Mapping[str, Allocation]) -> dict[str, Allocation]:
        holds = {}
        downstream = Counter()
        seconds_limit = self._limits.seconds
        report_seconds = self._report_reserve.seconds or 0
        seconds_above_floor = {}
        for node_id, limit in limits.items():
            floor = report_seconds if self._node_kinds.get(node_id) is NodeKind.REPORT else 0
            seconds_above_floor[node_id] = max(0, (limit.seconds or 0) - floor)
        total_seconds = sum(seconds_above_floor.values())
        scale = 1.0
        if seconds_limit is not None and total_seconds > seconds_limit - report_seconds:
            # Divide a short wall-clock window proportionally after the report floor.
            scale = (seconds_limit - report_seconds) / total_seconds
        for node_id, limit in reversed(limits.items()):
            holds[node_id] = Allocation(**{field: downstream[field] for field in _USAGE_FIELDS})
            report = self._node_kinds.get(node_id) is NodeKind.REPORT
            for field in _ADMISSION_FIELDS:
                reserve = getattr(self._report_reserve, field) if report else None
                downstream[field] += max(getattr(limit, field) or 0, reserve or 0)
            downstream["seconds"] += seconds_above_floor[node_id] * scale + (report_seconds if report else 0)
        return holds

    def reserve(
        self,
        node_id: str,
        allocation: Allocation,
        *,
        reservation_id: str,
        for_report: bool = False,
    ) -> Reservation | None:
        """Atomically admit a new submission or return an active reservation on replay.

        Args:
            node_id: Node requesting execution.
            allocation: Full input plus maximum output, estimated submissions
                and optional duration. Capped token and request dimensions
                require an explicit estimate, including zero where applicable.
            reservation_id: Stable key for one application submission.
            for_report: Trusted report-node marker.

        Returns:
            Admitted reservation, or None when barred or already finalized.

        Raises:
            ValueError: If the request is invalid or the key identifies different work.
        """
        if not isinstance(node_id, str) or not node_id or not isinstance(reservation_id, str) or not reservation_id:
            raise ValueError("node_id and reservation_id must be non-empty strings")
        if not isinstance(allocation, Allocation) or type(for_report) is not bool:
            raise ValueError("reserve requires an Allocation and a boolean for_report")
        for field in _ADMISSION_FIELDS:
            if getattr(self._limits, field) is not None and getattr(allocation, field) is None:
                raise ValueError(f"reservation requires a concrete {field} estimate")

        reservation = Reservation(reservation_id=reservation_id, node_id=node_id, allocation=allocation)
        with self._lock:
            prior = self._entries.get(reservation_id)
            if prior is not None:
                if prior.reservation != reservation or prior.for_report != for_report:
                    raise ValueError(f"reservation key {reservation_id!r} identifies different work")
                return None if prior.released or prior.usage is not None else prior.reservation

            cutoff = self._deadline if for_report else min(self._research_deadline, self.node_deadline(node_id))
            # Zero-token, zero-request data fetches use their caller's wall deadline.
            if allocation.tokens == allocation.requests == 0:
                cutoff = self._deadline if for_report else self._research_deadline
            now = self._clock()
            if now >= cutoff or (allocation.seconds or 0) > cutoff - now:
                return None

            holds = self._downstream.get(node_id, Allocation())
            for field in _ADMISSION_FIELDS:
                limit = getattr(self._limits, field)
                if limit is None:
                    continue
                research = self._research[field]
                report = self._report[field]
                requested = getattr(allocation, field)
                downstream = getattr(holds, field) or 0
                if research + report + requested > limit:
                    return None
                if requested and research + report + requested + downstream > limit:
                    return None
                if not for_report and research + requested > limit - (getattr(self._report_reserve, field) or 0):
                    return None

            entry = _Entry(reservation, for_report)
            self._adjust_charge(entry, allocation)
            self._entries[reservation_id] = entry
            return reservation

    def settle(self, usage: UsageRecord) -> None:
        """Replace a pending estimate with observed usage, including late overruns.

        Args:
            usage: Actual usage for the original reservation and node.

        Raises:
            LookupError: If the reservation is unknown.
            ValueError: If usage conflicts with the reservation, omits a
                positive reserved token or request dimension, or conflicts with a
                terminal record.
        """
        if not isinstance(usage, UsageRecord) or not isinstance(usage.used, Allocation):
            raise ValueError("settle requires a UsageRecord with an Allocation")
        with self._lock:
            entry = self._lookup(usage.reservation_id)
            if entry.usage == usage:
                return
            if entry.released or entry.usage is not None or entry.reservation.node_id != usage.node_id:
                raise ValueError(f"conflicting settlement for {usage.reservation_id!r}")

            estimate = entry.reservation.allocation
            for field in _ADMISSION_FIELDS:
                if getattr(estimate, field) and getattr(usage.used, field) is None:
                    raise ValueError(f"settlement for {usage.reservation_id!r} requires actual {field}")

            self._adjust_charge(entry, estimate, sign=-1)
            self._adjust_charge(entry, usage.used)
            entry.usage = usage

    def release(self, reservation_id: str) -> None:
        """Return a reservation once the caller knows it incurred no usage.

        Args:
            reservation_id: ID of an admitted zero-usage submission. The caller
                leaves the reservation pending while its outcome is unknown.

        Raises:
            LookupError: If the reservation is unknown.
            ValueError: If the reservation was already settled.
        """
        with self._lock:
            entry = self._lookup(reservation_id)
            if entry.usage is not None:
                raise ValueError(f"reservation {reservation_id!r} was already charged")
            if not entry.released:
                self._adjust_charge(entry, entry.reservation.allocation, sign=-1)
                entry.released = True

    def summary(self) -> BudgetSummary:
        """Capture a consistent view of reservations, usage and overruns.

        Returns:
            Run totals, grouped totals, per-reservation overruns and usage records.
        """
        by_node = defaultdict(list)
        by_kind = defaultdict(list)
        overruns = {}
        settlements = []
        with self._lock:
            entries = list(self._entries.values())
            for entry in entries:
                reservation = entry.reservation
                by_node[reservation.node_id].append(entry)
                kind = NodeKind.REPORT if entry.for_report else self._node_kinds.get(reservation.node_id)
                by_kind[kind].append(entry)
                if entry.usage is not None:
                    settlements.append(entry.usage)
                    excess = _overrun(reservation.allocation, entry.usage.used)
                    if excess is not None:
                        overruns[reservation.reservation_id] = excess
            return BudgetSummary(
                total=_totals(entries),
                by_node=MappingProxyType({node_id: _totals(group) for node_id, group in by_node.items()}),
                by_kind=MappingProxyType({kind: _totals(group) for kind, group in by_kind.items()}),
                overruns=MappingProxyType(overruns),
                settlements=tuple(settlements),
            )

    def _lookup(self, reservation_id: str) -> _Entry:
        try:
            return self._entries[reservation_id]
        except KeyError:
            raise LookupError(f"unknown reservation {reservation_id!r}") from None

    def _adjust_charge(self, entry: _Entry, allocation: Allocation, *, sign: int = 1) -> None:
        counter = self._report if entry.for_report else self._research
        for field in _ADMISSION_FIELDS:
            counter[field] += sign * (getattr(allocation, field) or 0)
