from src.product.tool_results import _is_tool_success


def test_is_error_result_top_level_error():
    assert (not _is_tool_success('{"status": "error", "error": "bad key"}')) is True
    assert (not _is_tool_success('{"status":"error"}')) is True


def test_is_error_result_top_level_ok():
    assert (not _is_tool_success('{"status": "ok", "content": "..."}')) is False


def test_is_error_result_nested_error_no_false_positive():
    """A nested ``status`` (e.g. inside ``data``) must NOT count — only the
    envelope status matters for the deliverable contract."""
    nested = '{"status": "ok", "data": {"status": "error", "detail": "x"}}'
    assert (not _is_tool_success(nested)) is False


def test_is_error_result_error_past_substring_head():
    """G2: an error envelope where ``status`` sits past the 160-char head
    (long preamble in another field). Substring head-match used to miss
    this; JSON parse catches it."""
    long_field = "x" * 200
    payload = '{"meta": "' + long_field + '", "status": "error"}'
    assert (not _is_tool_success(payload)) is True


def test_is_error_result_truncated_falls_back_to_substring():
    """Truncated / unparseable JSON still gets the original substring
    classifier; the function must never raise on the worker hot path."""
    truncated = '{"status": "error", "trace": "...'  # missing closing quote
    assert (not _is_tool_success(truncated)) is True


def test_is_error_result_non_json_safe():
    assert (not _is_tool_success("")) is False
    assert (not _is_tool_success(None)) is False  # type: ignore[arg-type]
    assert (not _is_tool_success("plain text output")) is False
    assert (not _is_tool_success("[1, 2, 3]")) is False  # JSON array, not envelope


def test_is_error_result_other_status_values():
    """Only ``"error"`` counts; ``"warning"`` / ``"degenerate"`` etc. are
    not error envelopes (the worker still credits them as a tool call)."""
    assert (not _is_tool_success('{"status": "degenerate", "warning": "T=0"}')) is False
    assert (not _is_tool_success('{"status": "warning"}')) is False


def test_is_error_result_ok_false_envelope_no_status_key():
    """A failure reported only via ``ok: false`` (no top-level ``status``,
    e.g. get_stock_news's real failure shape) must count as an error. This
    is the exact envelope that let a failed tool call be silently credited
    as a completed data tool call before this fix."""
    assert (
        (not _is_tool_success('{"ok": false, "error": "eastmoney news fetch failed"}'))
        is True
    )


def test_is_error_result_success_false_envelope_no_status_key():
    assert (not _is_tool_success('{"success": false, "error": "boom"}')) is True


def test_is_error_result_ok_true_is_not_an_error():
    assert (not _is_tool_success('{"ok": true, "data": []}')) is False


def test_is_error_result_nested_ok_false_no_false_positive():
    """A nested ``ok: false`` (e.g. inside ``data``) must NOT count. Only
    the envelope's own ``ok``/``success`` matters, mirroring the existing
    nested-``status`` guarantee."""
    nested = '{"status": "ok", "data": {"ok": false, "detail": "x"}}'
    assert (not _is_tool_success(nested)) is False
