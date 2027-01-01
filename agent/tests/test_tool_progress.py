"""Focused tests for per-run tool progress and no-progress recovery."""

from __future__ import annotations

import json

from src.product.tool_progress import (
    FAILURE_BLOCK_THRESHOLD,
    NO_PROGRESS_LIMIT,
    ToolProgress,
)


def test_new_readonly_observation_resets_stall_chain() -> None:
    progress = ToolProgress()
    assert progress.finish_iteration() is False
    assert progress.stalled_iterations == 1

    progress.record(
        "read_url",
        ("read_url", '{"url":"https://example.test"}'),
        '{"status":"ok","body":"new"}',
        success=True,
        is_readonly=True,
    )
    assert progress.finish_iteration() is False
    assert progress.stalled_iterations == 0


def test_identical_readonly_observation_is_not_new_progress() -> None:
    progress = ToolProgress()
    key = ("read_url", '{"url":"https://example.test"}')
    result = '{"status":"ok","body":"same"}'

    progress.record("read_url", key, result, success=True, is_readonly=True)
    assert progress.finish_iteration() is False
    assert progress.stalled_iterations == 0

    progress.record("read_url", key, result, success=True, is_readonly=True)
    assert progress.finish_iteration() is False
    assert progress.stalled_iterations == 1


def test_web_search_progress_depends_on_hits_across_queries() -> None:
    progress = ToolProgress()
    a = {"url": "https://example.test/a", "snippet": "revenue"}
    b = {"url": "https://example.test/b", "snippet": "profit"}

    def search(query, hits):
        result = json.dumps({"query": query, "results": hits})
        return progress.record("web_search", ("web_search", query), result, success=True)

    assert search("annual", [a])
    assert search("report", [a, b])
    assert not search("filing", [b, a])
    assert not progress.finish_iteration()
    assert progress.stalled_iterations == 0
    for i in range(NO_PROGRESS_LIMIT):
        assert not search(str(i), [b] if i % 2 else [])
        assert progress.finish_iteration() == (i == NO_PROGRESS_LIMIT - 1)
    assert "found no results" in progress.recovery_message()


def test_new_snippet_on_the_same_page_is_progress() -> None:
    progress = ToolProgress()
    for snippet in ("revenue", "cash flow"):
        result = json.dumps({"results": [{"url": "https://example.test", "snippet": snippet}]})
        assert progress.record("web_search", None, result, success=True)


def test_context_restore_grants_one_grace_without_resetting_stall_history() -> None:
    progress = ToolProgress()
    assert progress.finish_iteration() is False
    assert progress.stalled_iterations == 1

    progress.mark_context_restored()
    assert progress.finish_iteration() is False
    assert progress.stalled_iterations == 1

    assert progress.finish_iteration() is False
    assert progress.stalled_iterations == 2


def test_context_restore_does_not_create_external_observation() -> None:
    progress = ToolProgress()
    progress.mark_context_restored()
    assert progress._observations == set()
    assert progress.finish_iteration() is False
    assert progress.stalled_iterations == 0


def test_repeated_context_restore_cannot_make_no_progress_unbounded() -> None:
    progress = ToolProgress()
    # The first restore may hold the counter for one iteration. Every later
    # replay-only iteration must consume the ordinary no-progress budget.
    for iteration in range(NO_PROGRESS_LIMIT + 1):
        progress.mark_context_restored()
        stopped = progress.finish_iteration()
        if stopped:
            break
    assert stopped is True
    assert progress.stalled_iterations == NO_PROGRESS_LIMIT
    assert iteration <= NO_PROGRESS_LIMIT


def test_exact_failure_is_blocked_only_after_threshold() -> None:
    progress = ToolProgress()
    key = ("read_url", '{"url":"https://example.test/missing"}')

    for attempt in range(FAILURE_BLOCK_THRESHOLD):
        assert progress.is_blocked(key) is (attempt >= FAILURE_BLOCK_THRESHOLD)
        progress.record(
            "read_url",
            key,
            '{"status":"error","message":"missing"}',
            success=False,
            is_readonly=True,
        )

    assert progress.is_blocked(key) is True


def test_successful_mutation_clears_failed_call_ledger() -> None:
    progress = ToolProgress()
    key = ("read_url", '{"url":"https://example.test/missing"}')
    for _ in range(FAILURE_BLOCK_THRESHOLD):
        progress.record(
            "read_url",
            key,
            '{"status":"error"}',
            success=False,
            is_readonly=True,
        )
    assert progress.is_blocked(key) is True

    progress.record(
        "write_file",
        ("write_file", '{"path":"note.md"}'),
        '{"status":"ok"}',
        success=True,
        is_readonly=False,
    )
    assert progress.is_blocked(key) is False


def test_no_progress_limit_remains_bounded() -> None:
    progress = ToolProgress()
    for _ in range(NO_PROGRESS_LIMIT - 1):
        assert progress.finish_iteration() is False
    assert progress.finish_iteration() is True
    assert progress.stalled_iterations == NO_PROGRESS_LIMIT


def test_stop_message_names_what_kept_happening() -> None:
    """The fixed text described one scenario (an answer lost to compaction)
    for every stop; the stop now says which tool did what, how often."""
    from src.product.tool_progress import NO_PROGRESS_LIMIT, RECOVERY_MESSAGE, ToolProgress

    progress = ToolProgress()
    key = ("get_financial_statements", '{"code": "002555.SZ"}')
    progress.record("get_financial_statements", key, '{"ok": true, "v": 1}', success=True)
    assert progress.finish_iteration() is False  # first result is new
    for i in range(NO_PROGRESS_LIMIT):
        progress.record("get_financial_statements", key, '{"ok": true, "v": 1}', success=True)
        if i == 0:
            progress.note("blocked", "get_financial_statements", "identity_mismatch")
        stopped = progress.finish_iteration()
    assert stopped
    message = progress.recovery_message()
    assert message != RECOVERY_MESSAGE
    assert f"{NO_PROGRESS_LIMIT} tool rounds in a row" in message
    assert f"get_financial_statements returned results it had already returned x{NO_PROGRESS_LIMIT}" in message
    assert "get_financial_statements was refused before running (identity_mismatch) x1" in message
    assert "rerun" in message and "path" in message


def test_progress_forgets_the_notes_of_an_earlier_stall() -> None:
    from src.product.tool_progress import ToolProgress

    progress = ToolProgress()
    progress.record("a", ("a", "{}"), '{"status": "error", "error_code": "timeout"}', success=False)
    progress.finish_iteration()
    progress.record("b", ("b", "{}"), '{"ok": true}', success=True)  # new -> progress
    progress.finish_iteration()
    progress.record("c", ("c", "{}"), '{"status": "error", "error": "boom"}', success=False)
    progress.finish_iteration()
    message = progress.recovery_message()
    assert "c failed (boom) x1" in message
    assert "timeout" not in message


def test_a_mutation_that_affects_no_other_tool_clears_only_its_own_failures() -> None:
    """history_data / remember success must not unblock another tool's repeated failure."""
    progress = ToolProgress()
    quote = ("get_market_data", '{"codes":["AAPL.US"]}')
    rows = ("history_data", '{"action":"rows","job":"j1"}')
    for _ in range(FAILURE_BLOCK_THRESHOLD):
        progress.record("get_market_data", quote, '{"status":"error"}', success=False)
        progress.record("history_data", rows, '{"status":"error"}', success=False)

    progress.record(
        "history_data", ("history_data", '{"action":"status","job":"j1"}'),
        '{"status":"ok","state":"complete"}', success=True, is_readonly=False,
        affects_other_tools=False,
    )

    assert progress.failed == {quote: FAILURE_BLOCK_THRESHOLD}


def test_web_receipts_are_not_new_pages():
    progress = ToolProgress()

    def read(snapshot, offset, timestamp):
        result = json.dumps(dict(snapshot=snapshot, offset=offset, retrieved_at=timestamp,
                                 source_result={"path": f"{timestamp}.json"}))
        return progress.record("read_url", None, result, success=True)

    assert read("a", 0, 1)
    assert not read("a", 0, 2)
    assert read("a", 8000, 3)
    assert read("b", 0, 4)


def test_statement_field_reordering_and_recombination_do_not_reset_stalls():
    progress = ToolProgress()

    def read(**row):
        payload = {"statement": "income", "data": {"AAA": {"periods": [row]}}}
        return progress.record("get_financial_statements", None, json.dumps(payload), success=True)

    assert read(profit=0)
    assert read(revenue=2)
    assert not read(revenue=2, profit=0)
    assert not read(profit=0, revenue=2)
    assert read(profit=1)
