"""Exercise Desk budget admission, reconciliation and reporting without I/O."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from threading import Barrier

import pytest

from src.desk.budget import BudgetPool
from src.desk.contracts import DEFAULT_BUDGET_PROFILE, Allocation, BudgetProfile, NodeKind, UsageRecord


@pytest.fixture
def profile() -> BudgetProfile:
    """Return small run limits with a protected report quota in every dimension."""
    return replace(
        DEFAULT_BUDGET_PROFILE,
        run=Allocation(tokens=100, requests=4, seconds=60),
        report_reserve=Allocation(tokens=30, requests=1, seconds=15),
    )


def test_concurrent_reservations_cannot_oversubscribe_last_tokens(profile):
    """Simultaneous applicants contend for the same final research quota."""
    pool = BudgetPool(profile)
    assert pool.reserve("collect", Allocation(tokens=60, requests=1), reservation_id="initial")
    barrier = Barrier(8, timeout=5)

    def attempt(index):
        barrier.wait()
        return pool.reserve(f"role-{index}", Allocation(tokens=10, requests=1), reservation_id=f"request-{index}")

    with ThreadPoolExecutor(max_workers=8) as workers:
        results = list(workers.map(attempt, range(8)))

    assert sum(result is not None for result in results) == 1
    assert pool.summary().total.pending == Allocation(tokens=70, requests=2)


def test_report_tokens_and_requests_stay_protected(profile):
    """Research cannot draw the report quota in either counted dimension."""
    pool = BudgetPool(profile)
    assert pool.reserve("collect", Allocation(tokens=69, requests=3), reservation_id="collect")
    assert pool.reserve("role", Allocation(tokens=2, requests=0), reservation_id="too-many-tokens") is None
    assert pool.reserve("role", Allocation(tokens=1, requests=1), reservation_id="too-many-requests") is None
    assert pool.reserve("report", Allocation(tokens=30, requests=1), reservation_id="report", for_report=True)
    assert pool.summary().total.pending == Allocation(tokens=99, requests=4)


def test_node_holds_preserve_downstream_tokens_submissions_and_time(profile):
    """Collect can spend its own remainder while review and report keep their shares."""
    now = 0
    pool = BudgetPool(
        profile, clock=lambda: now, node_kinds={"report": NodeKind.REPORT},
        node_limits={
            "collect": Allocation(tokens=90, requests=4, seconds=25),
            "review": Allocation(tokens=40, requests=2, seconds=20),
            "report": Allocation(tokens=30, requests=1, seconds=15),
        },
    )
    assert pool.reserve("collect", Allocation(tokens=31, requests=1), reservation_id="collect-over-tokens") is None
    assert pool.reserve("collect", Allocation(tokens=30, requests=2), reservation_id="collect-over-requests") is None
    now = 24
    assert pool.reserve("collect", Allocation(tokens=30, requests=1, seconds=2), reservation_id="collect-over-time") is None
    assert pool.reserve("collect", Allocation(tokens=30, requests=1, seconds=1), reservation_id="collect")
    now = 25
    assert pool.reserve("review", Allocation(tokens=40, requests=2, seconds=20), reservation_id="review")
    now = 45
    assert pool.reserve("report", Allocation(tokens=30, requests=1, seconds=15), reservation_id="report", for_report=True)
    assert pool.summary().total.pending == Allocation(tokens=100, requests=4, seconds=36)


def test_report_can_use_free_research_quota_within_run_limit(profile):
    """The protected report quota is a floor on access within the run cap."""
    pool = BudgetPool(profile)
    assert pool.reserve("report", Allocation(tokens=60, requests=2), reservation_id="report", for_report=True)
    assert pool.reserve("role", Allocation(tokens=41, requests=1), reservation_id="too-many-tokens") is None
    assert pool.reserve("role", Allocation(tokens=40, requests=3), reservation_id="too-many-requests") is None
    assert pool.reserve("role", Allocation(tokens=40, requests=2), reservation_id="role")
    assert pool.reserve("report", Allocation(tokens=1, requests=0), reservation_id="extra", for_report=True) is None


def test_settlement_charges_and_records_overruns(profile):
    """Learned usage can exceed estimates and caps, and it still posts exactly once."""
    pool = BudgetPool(profile)
    assert pool.reserve("roles", Allocation(tokens=65, requests=2, seconds=5), reservation_id="model")
    usage = UsageRecord(
        reservation_id="model",
        node_id="roles",
        used=Allocation(tokens=101, requests=3, seconds=7),
        physical_attempts=4,
        token_source="provider",
    )
    pool.settle(usage)
    pool.settle(usage)

    summary = pool.summary()
    assert summary.overruns == {"model": Allocation(tokens=36, requests=1, seconds=2)}
    assert summary.total.actual == usage.used
    assert summary.total.pending == Allocation()
    assert summary.settlements == (usage,)
    assert pool.unfunded("model") == Allocation(tokens=31)
    assert pool.reserve("report", Allocation(tokens=30, requests=1), reservation_id="report", for_report=True)


def test_release_returns_capacity_once(profile):
    """Double release cannot create quota or reactivate a terminal request key."""
    pool = BudgetPool(profile)
    estimate = Allocation(tokens=70, requests=1)
    assert pool.reserve("role", estimate, reservation_id="cancelled")
    pool.release("cancelled")
    pool.release("cancelled")

    assert pool.reserve("role", estimate, reservation_id="cancelled") is None
    assert pool.reserve("role", estimate, reservation_id="replacement")
    assert pool.reserve("role", Allocation(tokens=1, requests=1), reservation_id="extra") is None
    assert pool.summary().total.reserved == Allocation(tokens=140, requests=2)
    assert pool.summary().total.pending == estimate
    with pytest.raises(ValueError, match="conflicting settlement"):
        pool.settle(UsageRecord(reservation_id="cancelled", node_id="role", used=estimate))


def test_unknown_in_flight_outcome_keeps_estimate_until_late_settlement(profile):
    """An unknown response keeps the hold, while confirmed usage releases the difference."""
    now = 0
    pool = BudgetPool(profile, clock=lambda: now)
    estimate = Allocation(tokens=70, requests=3)
    assert pool.reserve("collect", estimate, reservation_id="in-flight")
    assert pool.reserve("role", Allocation(tokens=1, requests=1), reservation_id="extra") is None
    with pytest.raises(ValueError, match="actual tokens"):
        pool.settle(UsageRecord(reservation_id="in-flight", node_id="collect", used=Allocation(requests=1)))
    assert pool.summary().total.pending == estimate

    now = pool.deadline + 1
    actual = Allocation(tokens=15, requests=1)
    pool.settle(UsageRecord(reservation_id="in-flight", node_id="collect", used=actual))
    summary = pool.summary()
    assert summary.total.reserved == estimate
    assert summary.total.pending == Allocation()
    assert summary.total.actual == actual


def test_settlement_returns_unused_allowance(profile):
    """Only actual settled tokens and requests are charged against later work."""
    pool = BudgetPool(profile)
    assert pool.reserve("first", Allocation(tokens=70, requests=3), reservation_id="first")
    pool.settle(UsageRecord(reservation_id="first", node_id="first", used=Allocation(tokens=10, requests=1)))
    assert pool.reserve("second", Allocation(tokens=60, requests=2), reservation_id="second")
    assert pool.reserve("third", Allocation(tokens=1, requests=0), reservation_id="third") is None


def test_wall_clock_keeps_report_window_available_until_run_deadline(profile):
    """Two wall-clock cutoffs apply at their boundaries, including estimated duration."""
    now = 100
    pool = BudgetPool(profile, clock=lambda: now)
    assert pool.research_deadline == 145
    assert pool.deadline == 160

    now = 140
    assert pool.reserve("role", Allocation(tokens=1, requests=1, seconds=6), reservation_id="too-late") is None
    assert pool.reserve("role", Allocation(tokens=1, requests=1, seconds=5), reservation_id="fits")
    now = 145
    assert pool.reserve("role", Allocation(tokens=0, requests=0), reservation_id="at-cutoff") is None
    report = Allocation(tokens=30, requests=1, seconds=15)
    assert pool.reserve("report", report, reservation_id="report", for_report=True)
    now = 160
    assert pool.reserve("report", Allocation(tokens=0, requests=0), reservation_id="ended", for_report=True) is None


def test_wall_clock_reservations_may_overlap(profile):
    """Parallel estimates share elapsed wall time before the research cutoff."""
    pool = BudgetPool(profile, clock=lambda: 0)
    estimate = Allocation(tokens=1, requests=1, seconds=45)
    assert pool.reserve("first", estimate, reservation_id="first")
    assert pool.reserve("second", estimate, reservation_id="second")
    assert pool.summary().total.pending.seconds == 90


def test_reservation_keys_and_terminal_operations(profile):
    """Replays preserve capacity and mismatched operations raise contract errors."""
    pool = BudgetPool(profile)
    estimate = Allocation(tokens=70, requests=3)
    original = pool.reserve("role", estimate, reservation_id="stable")
    assert original is not None
    assert pool.reserve("role", estimate, reservation_id="stable") is original
    with pytest.raises(ValueError, match="different work"):
        pool.reserve("role", estimate, reservation_id="stable", for_report=True)
    with pytest.raises(ValueError, match="different work"):
        pool.reserve("other", estimate, reservation_id="stable")
    with pytest.raises(LookupError, match="unknown reservation"):
        pool.release("missing")
    usage = UsageRecord(reservation_id="stable", node_id="role", used=estimate)
    with pytest.raises(LookupError, match="unknown reservation"):
        pool.settle(replace(usage, reservation_id="missing"))
    with pytest.raises(ValueError, match="conflicting settlement"):
        pool.settle(replace(usage, node_id="other"))
    pool.settle(usage)
    with pytest.raises(ValueError, match="conflicting settlement"):
        pool.settle(replace(usage, used=Allocation(tokens=68, requests=3)))
    with pytest.raises(ValueError, match="already charged"):
        pool.release("stable")
    assert pool.reserve("role", estimate, reservation_id="stable") is None


def test_summary_groups_usage_by_node_and_kind(profile):
    """Snapshots group measured and reserved figures separately and retain metadata."""
    pool = BudgetPool(profile, node_kinds={"first": NodeKind.ROLE, "second": NodeKind.ROLE})
    estimate = Allocation(tokens=10, requests=1, seconds=10)
    assert pool.reserve("first", estimate, reservation_id="first")
    assert pool.reserve("second", estimate, reservation_id="second")
    assert pool.reserve("report", estimate, reservation_id="report", for_report=True)
    assert pool.reserve("unknown", Allocation(tokens=0, requests=0), reservation_id="unknown")
    before = pool.summary()
    usage = UsageRecord(
        reservation_id="first",
        node_id="first",
        used=Allocation(tokens=6, requests=1),
        billed_tokens=4,
        billed_amount=Decimal("0.01"),
        billing_currency="USD",
        io_requests=2,
        io_bytes=1024,
    )
    pool.settle(usage)
    after = pool.summary()

    assert before.by_node["first"].pending == estimate
    assert before.by_node["first"].actual == Allocation()
    assert after.by_node["first"].reserved == estimate
    assert after.by_node["first"].pending == Allocation()
    assert after.by_node["first"].actual == usage.used
    assert after.by_kind[NodeKind.ROLE].reserved == Allocation(tokens=20, requests=2, seconds=20)
    assert after.by_kind[NodeKind.ROLE].pending == estimate
    assert after.by_kind[NodeKind.ROLE].actual == usage.used
    assert after.by_kind[NodeKind.REPORT].pending == estimate
    assert after.by_kind[None].pending == Allocation(tokens=0, requests=0)
    assert after.total.actual == usage.used
    assert after.settlements == (usage,)
    with pytest.raises(TypeError):
        after.by_node["first"] = before.by_node["first"]


def test_report_hold_must_fit_run_and_capped_estimates_must_be_explicit(profile):
    """Misconfiguration and missing estimates cannot weaken admission."""
    with pytest.raises(ValueError, match="report reserve exceeds run tokens"):
        BudgetPool(replace(profile, run=Allocation(tokens=29)))
    pool = BudgetPool(profile)
    with pytest.raises(ValueError, match="concrete tokens estimate"):
        pool.reserve("role", Allocation(requests=1), reservation_id="no-tokens")
    with pytest.raises(ValueError, match="concrete requests estimate"):
        pool.reserve("role", Allocation(tokens=1), reservation_id="no-requests")


def test_uncapped_dimensions(profile):
    """Optional run limits leave their corresponding dimensions uncapped."""
    pool = BudgetPool(replace(profile, run=Allocation()), clock=lambda: 0)
    estimate = Allocation(tokens=1000, seconds=1000)
    assert pool.reserve("role", estimate, reservation_id="large")
    assert pool.summary().total.pending == estimate
