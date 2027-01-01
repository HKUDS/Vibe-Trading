"""Desk cancellation hints retain the actual stop source and specific errors."""

from threading import Event

import pytest

from src.desk.lead import _role_stop_reason
from src.run_store.node import NodeStop


@pytest.mark.parametrize("reason", ["cancelled by user", "Desk agent cancelled or deadline reached"])
def test_role_deadline_is_not_reported_as_user_cancellation(reason):
    stop = NodeStop(None, 0)
    assert _role_stop_reason(reason, stop, user_cancelled=False, run_ended=False) == (
        "Desk role execution deadline reached"
    )


def test_terminal_drain_is_distinct_from_a_user_cancel():
    parent = Event()
    stop = NodeStop(parent, 60)
    parent.set()
    assert _role_stop_reason("cancelled by user", stop, user_cancelled=False, run_ended=True) == (
        "Desk run ended before this role completed"
    )
    assert _role_stop_reason("cancelled by user", stop, user_cancelled=True, run_ended=True) == (
        "Desk run cancelled by user"
    )
    assert _role_stop_reason("cancelled by user", stop, user_cancelled=False, run_ended=False) == (
        "Desk role stopped by its parent"
    )


def test_no_confirmed_stop_or_specific_failure_is_not_relabelled():
    healthy = NodeStop(None, 60)
    assert _role_stop_reason("cancelled by user", healthy, user_cancelled=False, run_ended=False) == (
        "cancelled by user"
    )
    expired = NodeStop(None, 0)
    reason = "reached max iterations (6) without final answer"
    assert _role_stop_reason(reason, expired, user_cancelled=False, run_ended=True) == reason
