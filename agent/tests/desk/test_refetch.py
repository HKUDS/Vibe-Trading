"""Exercise Desk refetch against the real file-backed evidence ledger."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import Mock

import pytest

from src.desk import ledger as ledger_module
from src.desk import refetch as refetch_module
from src.desk.contracts import (
    DataRequirement,
    DeskNode,
    EvidenceKind,
    EvidenceRecord,
    NodeKind,
    PortSpec,
    RefetchRequest,
    RefetchSelector,
)
from src.desk.definitions import load_definition
from src.desk.ledger import FileEvidenceLedger, evidence_content_hash
from src.desk.refetch import DEFAULT_REFETCH_LIMITS, InjectedRefetchBatch, RefetchController, RefetchTicket
from tests.module_os_helpers import patch_module_os


AS_OF = datetime(2026, 12, 10, tzinfo=timezone.utc)


def _need(need_id, surface="market.prices", tool="market_data", port="facts"):
    return DataRequirement(need_id=need_id, data_surface=surface, tool_name=tool, port=port)


def _node(node_id, kind, *needs):
    ports = tuple(PortSpec(name=name, schema="snapshot/v1") for name in ("facts", "other"))
    return DeskNode(node_id=node_id, kind=kind, inputs=ports, data_requirements=needs)


def _nodes():
    return {
        node.node_id: node for node in (
            _node("role", NodeKind.ROLE, _need("prices"), _need("rates", "market.rates")),
            _node("review", NodeKind.REVIEW, _need("quote"), _need("rates", "market.rates")),
            _node("chair", NodeKind.CHAIR, _need("prices"), _need("filings", "issuer.filings", "issuer_data")),
            _node("debate", NodeKind.DEBATE, _need("prices"), _need("rates", "market.rates")),
        )
    }


def _request(node_id="role", need_id="prices", port="facts", **selection):
    return RefetchRequest(
        node_id=node_id, need_id=need_id, port=port, reason="cross-check",
        selector=RefetchSelector(**({"subjects": ("DEMO",), "fields": ("close",), "limit": 2} | selection)),
    )


def _record(evidence_id, *, visibility=("role", "review", "chair", "debate")):
    record = EvidenceRecord(
        evidence_id=evidence_id, kind=EvidenceKind.OBSERVATION, subject="DEMO", source="fixture",
        locator="fixture#prices", value={"close": 17}, retrieved_at=AS_OF, available_at=AS_OF,
        content_hash="", visibility=visibility,
    )
    return replace(record, content_hash=evidence_content_hash(record))


def _open(run_dir, fetcher, *, nodes=None, as_of=AS_OF, **limit_overrides):
    nodes = _nodes() if nodes is None else nodes
    ledger = FileEvidenceLedger(run_dir, as_of=as_of, node_grants=dict.fromkeys(nodes, True))
    controller = RefetchController(
        ledger, fetcher, nodes=nodes, as_of=as_of, limits=replace(DEFAULT_REFETCH_LIMITS, **limit_overrides),
    )
    ledger.bind_refetch_controller(controller)
    return ledger, controller


def _settle(controller, request):
    return controller.wait(controller.submit(request).ticket_id, timeout=5)


def test_injected_field_mapping_and_row_window():
    """Admit only mapped scalar observations of the requested subject and time."""
    start = AS_OF - timedelta(hours=1)
    selector = _request(start=start, end=AS_OF, as_of=AS_OF, limit=1).selector
    accepted = replace(_record("retained"), field="settlement close", value="17.25", observed_at=start)
    rows = (
        accepted,
        replace(accepted, evidence_id="other-field", field="open"),
        replace(accepted, evidence_id="other-subject", subject="OTHER"),
        replace(accepted, evidence_id="before-start", observed_at=start - timedelta(seconds=1)),
        replace(accepted, evidence_id="late-publication", available_at=AS_OF + timedelta(seconds=1)),
        replace(accepted, evidence_id="missing-time", observed_at=None),
        replace(accepted, evidence_id="unscoped-value", value={"open": 12, "close": 17}),
    )
    sealed = tuple(replace(row, content_hash=evidence_content_hash(row)) for row in rows)
    assert InjectedRefetchBatch(sealed, {"close": "settlement close"})._scope(selector) == sealed[:1]
    with pytest.raises(ValueError, match="selector field mappings"):
        InjectedRefetchBatch(sealed, {"open": "open"})._scope(selector)


def test_frozen_market_window_uses_bar_close_and_selected_columns():
    """Scope replay by the observed close instant and preserve row availability."""
    observed = AS_OF - timedelta(minutes=5)
    selector = _request(start=observed, end=observed, as_of=AS_OF, limit=1).selector
    rows = [
        {"trade_date": "2026-12-09", "available_at": (observed - timedelta(seconds=1)).isoformat(), "close": "16.3"},
        {"trade_date": "2026-12-09", "available_at": observed.isoformat(), "close": "17.25", "volume": "300"},
        {"trade_date": "2026-12-09", "available_at": (AS_OF + timedelta(seconds=1)).isoformat(), "close": "18.9"},
        {"trade_date": "2026-12-09", "close": "19.1"},
    ]
    scoped = refetch_module._scoped_payload(
        "get_market_data", {"DEMO": rows, "OTHER": rows}, selector, interval="1D", frozen=True,
    )
    assert scoped == {
        "DEMO": [{"trade_date": "2026-12-09T00:00:00+00:00", "available_at": observed.isoformat(), "close": "17.25"}],
        "_provenance": {"DEMO": {}},
    }
    assert refetch_module._replay_available_at("get_market_data", scoped) == observed


def test_market_normalization_reserves_the_pinned_last_bar_for_each_symbol():
    """Keep real sampler output within a selector's total row allowance."""
    from src.market_data import cap_rows

    selector = _request(
        subjects=("A", "B"), start=AS_OF - timedelta(days=10), end=AS_OF, limit=6,
    ).selector
    arguments = {"codes": [" B ", "A"], "start_date": "2026-11-30", "end_date": "2026-12-10"}
    args = refetch_module._scoped_arguments("get_market_data", arguments, selector)
    assert args == {**arguments, "codes": ["A", "B"], "interval": "1D", "max_rows": 2}
    # Four rows with a cap of two exercise cap_rows' final-bar exception.
    sample = cap_rows(list(range(4)), args["max_rows"])
    assert sample["returned"] == 3 and len(args["codes"]) * len(sample["data"]) == selector.limit


def test_fred_normalizes_series_and_applies_bounded_observation_limit():
    """Use the FRED adapter's limit parameter, including when the model omits it."""
    selector = _request(
        subjects=("CPIAUCSL",), start=AS_OF - timedelta(days=10), end=AS_OF, limit=4,
    ).selector
    arguments = {"series_id": " cpiaucsl ", "start_date": "2026-11-30", "end_date": "2026-12-10"}
    assert refetch_module._scoped_arguments("get_macro_series", arguments, selector) == {
        **arguments, "series_id": "CPIAUCSL", "limit": 4,
    }
    with pytest.raises(ValueError, match="authorized refetch scope"):
        refetch_module._scoped_arguments("get_macro_series", {**arguments, "limit": 5}, selector)


def test_fred_response_scope_removes_out_of_window_rows_and_undeclared_fields():
    """Project the real FRED adapter envelope to its requested series, times and columns."""
    start = datetime.fromisoformat("2026-12-08T10:00:00+00:00")
    end = datetime.fromisoformat("2026-12-09T10:00:00+00:00")
    selector = _request(
        subjects=("CPIAUCSL",), fields=("value",), start=start, end=end, as_of=AS_OF, limit=1,
    ).selector
    payload = {"ok": True, "market": "US", "source": "fred", "data": {
        "series_id": "CPIAUCSL", "count": 3, "observations_available": 45,
        "observations": [
            {"date": "2026-12-08", "value": 321.0},
            {"date": "2026-12-09", "value": 322.0, "unrequested": 10},
            {"date": "2026-12-10", "value": 323.0},
        ],
    }}
    assert refetch_module._scoped_payload("get_macro_series", payload, selector, interval=None) == {
        "ok": True, "market": "US", "source": "fred",
        "data": {"series_id": "CPIAUCSL", "observations": [
            {"date": "2026-12-09T00:00:00+00:00", "value": 322.0},
        ]},
    }
    assert not refetch_module._scoped_payload(
        "get_macro_series", payload, replace(selector, fields=("missing",)), interval=None,
    )


def test_market_response_scope_uses_declared_timezone_and_rejects_unknown_naive_time():
    """Interpret naive intraday values only when provenance supplies a time zone."""
    end = datetime.fromisoformat("2026-12-09T15:00:00+00:00")
    selector = _request(start=end - timedelta(minutes=1), end=end, as_of=AS_OF, limit=1).selector
    payload = {
        "DEMO": [{"trade_date": "2026-12-09T10:00:00", "close": 17, "high": 100}],
        "_provenance": {"DEMO": {"timezone": "America/New_York"}},
    }
    assert refetch_module._scoped_payload("get_market_data", payload, selector, interval="1m")["DEMO"] == [
        {"trade_date": "2026-12-09T15:00:00+00:00", "close": 17},
    ]
    assert not refetch_module._scoped_payload(
        "get_market_data", {"DEMO": payload["DEMO"]}, selector, interval="1m",
    )
    excess = {**payload, "DEMO": [
        *payload["DEMO"], {"timestamp": "2026-12-09T14:59:00+00:00", "date": "2026-12-09", "close": 16},
    ]}
    assert not refetch_module._scoped_payload("get_market_data", excess, selector, interval="1m")


def test_default_refetch_limits():
    """Pin the fleet's default admission and dispatch limits."""
    limits = DEFAULT_REFETCH_LIMITS
    assert (limits.per_role_node, limits.per_debate_node) == (1, 1)
    assert (limits.max_subjects, limits.max_records, limits.fetch_timeout) == (50, 2_000, 60)


@pytest.mark.parametrize("field, value", [
    ("per_role_node", -1), ("per_debate_node", True), ("max_subjects", 1.5),
    ("max_records", -1), ("fetch_timeout", 0), ("fetch_timeout", float("inf")),
])
def test_refetch_limits_reject_invalid_configuration(field, value):
    """Refuse invalid counts and deadlines before accepting any requests."""
    with pytest.raises(ValueError, match=field):
        replace(DEFAULT_REFETCH_LIMITS, **{field: value})


@pytest.mark.parametrize("status, snapshot_id, reason", [
    ("pending", None, None), ("done", "result", None),
    ("refused", None, "not authorized"), ("failed", "failure", "timed out"),
])
def test_refetch_ticket_round_trips_as_json(status, snapshot_id, reason):
    """Serialize each ticket state using only plain JSON values."""
    ticket = RefetchTicket(
        ticket_id="ticket", node_id="role", need_id="prices", status=status,
        snapshot_id=snapshot_id, reason=reason,
    )
    assert RefetchTicket(**json.loads(json.dumps(asdict(ticket)))) == ticket


def test_compiled_debate_seat_demand_and_review_mode_determine_tool_domain(tmp_path):
    """Use the actual template, including the bear seat and the selected review mode."""
    nodes = {node.node_id: node for node in load_definition("builtin/investment_committee").nodes}
    fetcher = Mock(return_value=())
    _, controller = _open(tmp_path, fetcher, nodes=nodes)
    debate = nodes["bull_bear_debate"]
    review = nodes["independent_review"]
    option_request = _request(debate.node_id, "security.us_option_quotes", "snapshot")
    assert _settle(controller, option_request).status == "done"
    assert controller.submit(_request(debate.node_id, "security.price_history", "snapshot")).status == "refused"
    assert _settle(controller, _request(review.node_id, "security.price_history", "snapshot")).status == "done"
    assert "get_options_chain" in fetcher.call_args_list[0].args[1]
    assert fetcher.call_args_list[1].args[1] == frozenset(
        need.tool_name for need in review.data_requirements if need.tool_name is not None
    )


@pytest.mark.parametrize(("node_id", "need_id", "port"), [
    ("unknown", "prices", "facts"), ("role", "undeclared", "facts"), ("role", "prices", "other"),
    ("role", "prices", "missing"), ("collect", "prices", "facts"), ("report", "prices", "facts"),
    ("role", "ambiguous", "facts"), ("role", "unbound", "facts"),
])
def test_refuses_unauthorized_request_before_dispatch(tmp_path, node_id, need_id, port):
    """Authorize only a unique route to an input of a supported compiled node."""
    nodes = _nodes()
    nodes["role"] = replace(nodes["role"], data_requirements=(
        *nodes["role"].data_requirements, _need("ambiguous"), _need("ambiguous", "market.other"),
        _need("unbound", port=None),
    ))
    for kind in (NodeKind.COLLECT, NodeKind.REPORT):
        nodes[kind.value] = _node(kind.value, kind, _need("prices"))
    fetcher = Mock(return_value=())
    ledger, controller = _open(tmp_path, fetcher, nodes=nodes)
    request = _request(node_id, need_id, port)
    ticket = controller.submit(request)
    assert ticket.status == "refused" and ticket.snapshot_id is None
    assert "authorized" in ticket.reason
    assert controller.submit(request).status == "refused"
    fetcher.assert_not_called()
    with pytest.raises(LookupError):
        ledger.get_snapshot()


def test_explicit_toolless_need_uses_empty_tool_domain(tmp_path):
    """Support registered data supplied through a bound need without a named tool."""
    nodes = {"role": _node("role", NodeKind.ROLE, _need("stored", tool=None))}
    fetcher = Mock(return_value=())
    _, controller = _open(tmp_path, fetcher, nodes=nodes)
    ticket = _settle(controller, _request(need_id="stored"))
    assert ticket.status == "done"
    assert fetcher.call_args.args[1] == frozenset()


@pytest.mark.parametrize(("selection", "reason"), [
    ({"subjects": ("DEMO", "OTHER")}, "subject limit"),
    ({"limit": 3}, "record limit"),
    ({"as_of": AS_OF + timedelta(days=1)}, "cutoff"),
    ({"start": AS_OF + timedelta(seconds=1)}, "cutoff"),
    ({"fields": (" ",)}, "non-empty"),
])
def test_refuses_selector_outside_limits_without_charging(tmp_path, selection, reason):
    """Refuse before dispatch and let another valid need use the node's quota."""
    fetcher = Mock(return_value=())
    _, controller = _open(tmp_path, fetcher, max_subjects=1, max_records=2)
    refused = controller.submit(_request(**selection))
    assert refused.status == "refused" and reason in refused.reason
    fetcher.assert_not_called()
    assert _settle(controller, _request(need_id="rates")).status == "done"
    fetcher.assert_called_once()


@pytest.mark.parametrize("kind", [NodeKind.ROLE, NodeKind.REVIEW, NodeKind.CHAIR, NodeKind.DEBATE])
def test_node_kind_selects_its_own_quota(tmp_path, kind):
    """A terminal empty fetch still uses the quota for that compiled node kind."""
    limits = {"per_role_node": 2, "per_debate_node": 1}
    allowed = limits["per_debate_node" if kind is NodeKind.DEBATE else "per_role_node"]
    needs = tuple(_need(f"need{index}", str(index)) for index in range(3))
    nodes = {"role": _node("role", kind, *needs)}
    fetcher = Mock(return_value=())
    _, controller = _open(tmp_path, fetcher, nodes=nodes, **limits)
    for need in needs[:allowed]:
        assert _settle(controller, _request(need_id=need.need_id)).status == "done"
    refused = controller.submit(_request(need_id=needs[allowed].need_id))
    assert refused.status == "refused" and "quota" in refused.reason
    assert fetcher.call_count == allowed


def test_protocol_publishes_at_current_head_and_reuses_the_same_ticket(tmp_path):
    """Delegate on the real ledger, pin the new version and preserve earlier snapshots."""
    entered, release = Event(), Event()

    def fetch(_request, _domain):
        entered.set()
        assert release.wait(5)
        return (_record("new"),)

    ledger, controller = _open(tmp_path, fetch)
    root = ledger.publish((_record("root"),), parent_snapshot_id=None)
    request = _request()
    try:
        assert ledger.submit_refetch(request) is None
        assert entered.wait(5)
        pending = controller.submit(request)
        assert pending.status == "pending"
        assert controller.wait(pending.ticket_id, timeout=0) == pending
        assert controller.status(pending.ticket_id) == pending
        assert controller.submit(_request(subjects=("OTHER",))).status == "refused"
        latest = ledger.publish((_record("intervening"),), parent_snapshot_id=root.snapshot_id)
    finally:
        release.set()

    done = controller.wait(pending.ticket_id, timeout=5)
    assert done.status == "done" and done.ticket_id == pending.ticket_id
    result = ledger.get_snapshot(done.snapshot_id)
    assert result.parent_snapshot_id == latest.snapshot_id
    assert result.evidence_ids == {"root", "intervening", "new"}
    assert ledger.get_snapshot(root.snapshot_id) == root
    assert controller.submit(request) == done
    assert ledger.get_snapshot() == result


def test_deduplicates_by_surface_normalized_selector_and_identical_tool_set(tmp_path):
    """Alias needs share one snapshot while a broader tool domain remains isolated."""
    def fetch(request, _domain):
        return (_record(request.node_id), _record(f"{request.node_id}-private", visibility=("role",)))

    fetcher = Mock(side_effect=fetch)
    ledger, controller = _open(tmp_path, fetcher)
    east = timezone(timedelta(hours=8))
    one = _settle(controller, _request(
        subjects=(" OTHER", "DEMO", "DEMO"), fields=("volume", "close"), as_of=AS_OF.astimezone(east),
        start=(AS_OF - timedelta(days=1)).astimezone(east), venue=" TEST ",
    ))
    two = _settle(controller, _request(
        "review", "quote", subjects=("DEMO", "OTHER"), fields=("close", "volume"),
        start=AS_OF - timedelta(days=1), venue="TEST",
    ))
    assert (one.status, two.status) == ("done", "done")
    assert one.ticket_id != two.ticket_id and one.snapshot_id == two.snapshot_id
    fetcher.assert_called_once()
    sent, domain = fetcher.call_args.args
    assert (sent.selector.subjects, sent.selector.fields) == (("DEMO", "OTHER"), ("close", "volume"))
    assert sent.selector.as_of == AS_OF and sent.selector.as_of.tzinfo is timezone.utc
    assert domain == {"market_data"}
    assert {record.evidence_id for record in ledger.project(one.snapshot_id, node_id="review").records} == {"role"}
    assert ledger.project(one.snapshot_id, node_id="chair").records == ()
    three = _settle(controller, replace(sent, node_id="chair"))
    assert three.status == "done" and three.snapshot_id != one.snapshot_id
    assert fetcher.call_count == 2
    assert fetcher.call_args.args[1] == {"market_data", "issuer_data"}
    assert {record.evidence_id for record in ledger.project(three.snapshot_id, node_id="chair").records} == {"chair"}


@pytest.mark.parametrize("change", [
    {"fields": ("volume",)}, {"as_of": AS_OF - timedelta(days=1)}, {"limit": 1}, {"currency": "USD"},
])
def test_selector_differences_do_not_share_results(tmp_path, change):
    """Keep distinct fields, cutoffs, limits and market qualifiers in the key."""
    fetcher = Mock(return_value=())
    _, controller = _open(tmp_path, fetcher)
    first = _settle(controller, _request())
    second = _settle(controller, _request("review", "quote", **change))
    assert first.status == second.status == "done"
    assert first.snapshot_id != second.snapshot_id and fetcher.call_count == 2


@pytest.mark.parametrize("fetch_failure", ["exception", "too_many_records", "bad_hash"])
def test_publishes_and_shares_failures(tmp_path, fetch_failure):
    """Record a fetch exception or invalid batch without appending any rejected evidence."""
    def fetch(_request, _domain):
        if fetch_failure == "exception":
            raise TimeoutError("fixture provider exception")
        if fetch_failure == "too_many_records":
            return tuple(_record(str(index)) for index in range(3))
        return (replace(_record("tampered"), content_hash="bad"),)

    fetcher = Mock(side_effect=fetch)
    ledger, controller = _open(tmp_path, fetcher)
    root = ledger.publish((), parent_snapshot_id=None)
    ticket = _settle(controller, _request())
    shared = _settle(controller, _request("review", "quote"))
    assert ticket.status == shared.status == "failed"
    assert ticket.snapshot_id == shared.snapshot_id and ticket.reason == shared.reason
    committed = ledger.get_snapshot()
    assert committed.snapshot_id == ticket.snapshot_id and committed.parent_snapshot_id == root.snapshot_id
    failure, = ledger.project(committed.snapshot_id, node_id="review").records
    assert failure.kind is EvidenceKind.FAILURE
    assert failure.value == {"reason": ticket.reason}
    assert committed.evidence_ids == {failure.evidence_id}
    fetcher.assert_called_once()


def test_timeout_is_published_and_late_result_is_only_logged(tmp_path, monkeypatch):
    """Finalize a blocked fetch before letting the callback return a late record."""
    entered, release, logged = Event(), Event(), Event()
    messages = []

    def warning(message, *args):
        messages.append(message % args)
        logged.set()

    def fetch(_request, _domain):
        entered.set()
        assert release.wait(5)
        return (_record("late-record"),)

    monkeypatch.setattr(refetch_module, "_LOGGER", Mock(warning=warning))
    ledger, controller = _open(tmp_path, fetch, fetch_timeout=0.5)
    try:
        pending = controller.submit(_request())
        assert entered.wait(5)
        assert controller.wait(pending.ticket_id, timeout=0).status == "pending"
        failed = controller.wait(pending.ticket_id, timeout=5)
        assert failed.status == "failed" and "timed out" in failed.reason
        committed = ledger.get_snapshot()
        assert committed.snapshot_id == failed.snapshot_id
        failure, = ledger.project(committed.snapshot_id, node_id="role").records
        assert failure.kind is EvidenceKind.FAILURE
        before_late = (tmp_path / "refetch.json").read_bytes()
    finally:
        release.set()
    assert logged.wait(5)
    assert messages[0].startswith("Ignored late refetch completion")
    assert ledger.get_snapshot() == committed
    assert controller.status(pending.ticket_id) == failed
    assert (tmp_path / "refetch.json").read_bytes() == before_late


def test_concurrent_equal_keys_start_one_fetch_and_share_a_snapshot(tmp_path):
    """Race duplicate submissions from two nodes while the fetch is held in flight."""
    callers = Barrier(8)
    entered, release = Event(), Event()

    def fetch(_request, _domain):
        entered.set()
        assert release.wait(5)
        return (_record("once"),)

    def submit(index):
        callers.wait(timeout=5)
        return controller.submit(_request() if index % 2 else _request("review", "quote"))

    fetcher = Mock(side_effect=fetch)
    ledger, controller = _open(tmp_path, fetcher)
    with ThreadPoolExecutor(max_workers=8) as pool:
        try:
            pending = tuple(pool.map(submit, range(8)))
            assert entered.wait(5)
            assert {ticket.status for ticket in pending} == {"pending"}
            assert len({ticket.ticket_id for ticket in pending}) == 2
        finally:
            release.set()
    done = {controller.wait(ticket.ticket_id, timeout=5).snapshot_id for ticket in pending}
    assert done == {ledger.get_snapshot().snapshot_id}
    assert ledger.get_snapshot().version == 1
    assert ledger.get_snapshot().evidence_ids == {"once"}
    fetcher.assert_called_once()


def test_reopen_keeps_terminal_tickets_deduplication_and_node_counts(tmp_path):
    """Restore admitted and refused tickets and keep coalescing without another fetch."""
    fetcher = Mock(return_value=(_record("before-restart"),))
    ledger, controller = _open(tmp_path, fetcher)
    original = _settle(controller, _request())
    refusal = controller.submit(_request(need_id="rates"))
    head = ledger.get_snapshot()

    reboot_fetcher = Mock(return_value=())
    ledger, controller = _open(tmp_path, reboot_fetcher)
    assert controller.status(original.ticket_id) == original
    assert controller.wait(refusal.ticket_id, timeout=0) == refusal
    assert controller.submit(_request()) == original
    assert controller.submit(_request(subjects=("OTHER",))).status == "refused"
    assert _settle(controller, _request("review", "quote")).snapshot_id == original.snapshot_id
    assert "quota" in controller.submit(_request("review", "rates")).reason
    assert ledger.get_snapshot() == head
    reboot_fetcher.assert_not_called()


@pytest.mark.parametrize("crash_stage", ["during_fetch", "after_publication"])
def test_restart_recovers_a_pending_ticket_without_replaying_fetch(tmp_path, crash_stage):
    """Use a new process for both sides of the ledger publication boundary."""
    child = """
import os
import sys
from pathlib import Path
from src.desk import refetch
from tests.desk.test_refetch import _open, _request

stage, path = sys.argv[1:]
save = refetch._atomic_write_json

def exit_before_terminal_write(destination, state):
    if state["submissions"][0]["ticket"]["status"] == "done":
        os._exit(74)
    save(destination, state)

def fetch(_request, _domain):
    if stage == "during_fetch":
        os._exit(73)
    return ()

refetch._atomic_write_json = exit_before_terminal_write
_, controller = _open(Path(path), fetch)
controller.wait(controller.submit(_request()).ticket_id, timeout=5)
"""
    result = subprocess.run(
        [sys.executable, "-c", child, crash_stage, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=10, check=False,
    )
    expected_code = 73 if crash_stage == "during_fetch" else 74
    assert result.returncode == expected_code, result.stderr.decode()
    state = json.loads((tmp_path / "refetch.json").read_bytes())
    pending = RefetchTicket(**state["submissions"][0]["ticket"])
    assert pending.status == "pending" and state["counts"] == {"role": 1}

    observer = FileEvidenceLedger(tmp_path, as_of=AS_OF, node_grants={"role": True})
    original = observer.get_snapshot() if crash_stage == "after_publication" else None
    if original is not None:
        later = observer.publish((), parent_snapshot_id=original.snapshot_id)
    else:
        with pytest.raises(LookupError):
            observer.get_snapshot()
    reboot_fetcher = Mock(return_value=())
    ledger, controller = _open(tmp_path, reboot_fetcher)
    restored = controller.status(pending.ticket_id)
    if original is None:
        assert restored.status == "failed" and "restart" in restored.reason
        failure, = ledger.project(restored.snapshot_id, node_id="role").records
        assert failure.kind is EvidenceKind.FAILURE
        assert ledger.get_snapshot().version == 1
    else:
        assert restored.status == "done" and restored.snapshot_id == original.snapshot_id
        assert ledger.get_snapshot() == later
    assert controller.submit(_request()) == restored
    assert "quota" in controller.submit(_request(need_id="rates")).reason
    reboot_fetcher.assert_not_called()


def test_refetch_replace_failure_keeps_previous_state_and_cleans_stage(tmp_path, monkeypatch):
    """Fail the real replace and verify unchanged bytes, no dispatch and usable recovery."""
    fetcher = Mock(return_value=())
    ledger, controller = _open(tmp_path, fetcher, per_role_node=2)
    first = _settle(controller, _request())
    head = ledger.get_snapshot()
    path = tmp_path / "refetch.json"
    before = path.read_bytes()

    def fail_replace(source, target):
        assert source.parent == tmp_path and source != target == path
        assert json.loads(source.read_bytes())["counts"] == {"role": 2}
        raise OSError("refetch fixture replace denied")

    with monkeypatch.context() as patch:
        patch_module_os(patch, ledger_module, replace=fail_replace)
        with pytest.raises(OSError, match="refetch fixture replace denied"):
            controller.submit(_request(need_id="rates"))
    assert path.read_bytes() == before
    assert set(tmp_path.iterdir()) == {path, tmp_path / "ledger.json"}
    assert ledger.get_snapshot() == head
    fetcher.assert_called_once()

    resumed_fetcher = Mock(return_value=())
    ledger, resumed = _open(tmp_path, resumed_fetcher, per_role_node=2)
    assert resumed.status(first.ticket_id) == first
    second = _settle(resumed, _request(need_id="rates"))
    assert second.status == "done" and ledger.get_snapshot().parent_snapshot_id == first.snapshot_id
    resumed_fetcher.assert_called_once()


@pytest.mark.parametrize("target_name", ["ledger.json", "refetch.json"])
def test_background_write_failure_can_be_recovered_without_refetching(tmp_path, monkeypatch, target_name):
    """Handle write failures independently before and after committing evidence."""
    fetcher = Mock(return_value=(_record("fetched"),))
    ledger, controller = _open(tmp_path, fetcher)
    initial = ledger.publish((), parent_snapshot_id=None)
    replace_file = ledger_module.os.replace

    def fail_result_write(source, target):
        raw = json.loads(source.read_bytes())
        if target.name == target_name and (
            target_name == "ledger.json" or raw["submissions"][0]["ticket"]["status"] == "done"
        ):
            raise OSError("fixture commit failure")
        replace_file(source, target)

    with monkeypatch.context() as patch:
        patch_module_os(patch, ledger_module, replace=fail_result_write)
        pending = controller.submit(_request())
        if target_name == "ledger.json":
            with pytest.raises(RuntimeError, match="Could not publish refetch") as caught:
                controller.wait(pending.ticket_id, timeout=5)
            assert isinstance(caught.value.__cause__, OSError)
            assert ledger.get_snapshot() == initial
        else:
            done = controller.wait(pending.ticket_id, timeout=5)
            assert done.status == "done"
            assert ledger.get_snapshot(done.snapshot_id).evidence_ids == {"fetched"}
    assert fetcher.call_count == 1
    assert {path.name for path in tmp_path.iterdir()} == {"ledger.json", "refetch.json"}
    state = json.loads((tmp_path / "refetch.json").read_bytes())
    assert state["submissions"][0]["ticket"]["status"] == "pending"

    reboot_fetcher = Mock(return_value=())
    ledger, reopened = _open(tmp_path, reboot_fetcher)
    ticket = reopened.status(pending.ticket_id)
    head = ledger.get_snapshot()
    assert head.snapshot_id == ticket.snapshot_id and head.parent_snapshot_id == initial.snapshot_id
    if target_name == "ledger.json":
        assert ticket.status == "failed"
        record, = ledger.project(head.snapshot_id, node_id="role").records
        assert record.kind is EvidenceKind.FAILURE
    else:
        assert ticket == done and head.evidence_ids == {"fetched"}
    reboot_fetcher.assert_not_called()


def test_reopen_rejects_refetch_counts_that_disagree_with_tickets(tmp_path):
    """Fail closed if persisted accounting no longer matches admitted submissions."""
    _, controller = _open(tmp_path, Mock(return_value=()))
    assert _settle(controller, _request()).status == "done"
    path = tmp_path / "refetch.json"
    corrupt = json.loads(path.read_bytes())
    corrupt["counts"] = {}
    path.write_text(json.dumps(corrupt), encoding="utf-8")
    with pytest.raises(ValueError, match="counts do not match"):
        _open(tmp_path, Mock(return_value=()))


def test_refetch_cutoff_must_match_ledger_cutoff(tmp_path):
    """Reject mismatched run times before publishing or accepting submissions."""
    ledger = FileEvidenceLedger(tmp_path, as_of=AS_OF, node_grants={})
    with pytest.raises(ValueError, match="must match"):
        RefetchController(
            ledger, Mock(), nodes={}, as_of=AS_OF + timedelta(days=1), limits=DEFAULT_REFETCH_LIMITS,
        )
    assert not tuple(tmp_path.iterdir())
