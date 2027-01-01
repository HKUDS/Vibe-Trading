from __future__ import annotations

from rich.console import Console

from cli.ui.banner import print_banner
from cli.ui.rail import RailRunDashboard
from cli.ui.transcript import render_answer, render_elapsed_status, render_prompt_footer, render_recap


def _render(renderable) -> str:
    console = Console(record=True, force_terminal=False, color_system=None, width=100)
    console.print(renderable)
    return console.export_text()


def test_rail_uses_codex_marker_and_output_branch() -> None:
    dash = RailRunDashboard("check price", 50)
    dash.handle_event('item.started', {"kind": 'tool.started', 'item': {'type': 'tool_result', 'name': 'get_market_data', 'arguments': {'symbol': 'AAPL'}}, 'live_id': "tool:" + str('')})
    dash.handle_event(
        'item.delta', {"kind": 'tool.progress', 'progress': {'tool': 'get_market_data', 'stage': 'fetch', 'current': 1, 'total': 2, 'message': 'downloaded candles'}, 'heartbeat': False, 'live_id': "tool:" + str('')},
    )
    dash.handle_event('item.completed', {"kind": 'tool.completed', 'item': {'type': 'tool_result', 'name': 'get_market_data', 'content': 'AAPL 195.00', 'status': 'ok', 'elapsed_ms': 1200}, 'live_id': "tool:" + str('')})
    dash.finish({"status": "success", "content": "AAPL is trading near 195.00."})

    out = _render(dash.render())

    assert "• Read market data AAPL" in out
    assert "└  AAPL" in out
    assert "└  fetch · 1/2 · downloaded candles" in out
    assert "•  Done." in out
    assert "●" not in out
    assert "⏺" not in out


def test_rail_renders_codex_style_shell_transcript() -> None:
    dash = RailRunDashboard("show status", 50)
    dash.handle_event(
        'item.started', {"kind": 'tool.started', 'item': {'type': 'tool_result', 'name': 'bash', 'arguments': {'command': 'git status --short agent\\cli\\main.py docs\\screenshots\\boot.png'}}, 'live_id': "tool:" + str('')},
    )
    dash.handle_event(
        'item.completed', {"kind": 'tool.completed', 'item': {'type': 'tool_result', 'name': 'bash', 'content': '{"status":"ok","stdout":"M  CHANGELOG.md\\n M agent/.env.example\\nM  agent/cli/main.py\\nA  docs/screenshots/boot.png\\nA  docs/screenshots/agent-run.png\\n","stderr":""}', 'status': 'ok', 'elapsed_ms': 200}, 'live_id': "tool:" + str('')},
    )

    out = _render(dash.render())

    assert "• Ran git status --short agent\\cli\\main.py docs\\screenshots\\boot.png" in out
    assert "└  M  CHANGELOG.md" in out
    assert "M agent/.env.example" in out
    assert "A  docs/screenshots/boot.png" in out


def test_run_elapsed_is_rendered_as_last_status_line() -> None:
    dash = RailRunDashboard("long command", 50)
    dash.handle_event(
        'item.started', {"kind": 'tool.started', 'item': {'type': 'tool_result', 'name': 'bash', 'arguments': {'command': 'python slow_task.py'}}, 'live_id': "tool:" + str('')},
    )
    dash.start_time -= 2.2

    out = _render(dash.render())
    dash.close()

    assert "Running python slow_task.py" in out
    assert "2s" in out
    assert "tokens" not in out
    assert out.rstrip().splitlines()[-1].startswith("· ")


def test_initial_rail_renders_status_line_without_steps() -> None:
    dash = RailRunDashboard("starting", 50)
    dash.start_time -= 1.2

    out = _render(dash.render())
    dash.close()

    assert out.rstrip().startswith("· ")
    assert "1s" in out


def test_banner_renders_large_logo_and_metadata() -> None:
    console = Console(record=True, force_terminal=False, color_system=None, width=100)
    print_banner(console, model="test-model", version="9.9.9")
    out = console.export_text()

    assert "__      ___ _" in out
    assert "vibe-trading v9.9.9  ·  cli  ·  test-model" in out


def test_transcript_helpers_render_prompt_recap_and_elapsed() -> None:
    recap = render_recap(
        [
            {"role": "user", "content": "check the price of AAPL"},
            {"role": "assistant", "content": "AAPL is trading near $217.61."},
        ]
    )

    assert recap is not None
    assert "※ recap:" in recap.plain
    assert "Last request: check the price of AAPL" in recap.plain
    assert render_elapsed_status(159).plain == "✻ Analyzed for 2m 39s"
    assert render_prompt_footer(width=16).plain == "────────────────"


def test_interactive_result_prints_elapsed_after_answer() -> None:
    from cli.main import _print_interactive_result

    console = Console(record=True, force_terminal=False, color_system=None, width=100)
    _print_interactive_result(
        console,
        {"status": "success", "content": "Final answer text."},
        56,
    )
    out = console.export_text()

    assert out.index("Final answer text.") < out.index("Analyzed for 56s")


def test_answer_renderer_upgrades_markdown_pipe_tables() -> None:
    content = """AAPL snapshot:

| Metric | Value |
|------|------|
| **Last** | **$217.61** |
| Change | -$1.90 (-0.86%) |
"""
    out = _render(render_answer(content))

    assert "$217.61" in out
    assert "Metric" in out
    assert "| **Last** | **$217.61** |" not in out


def test_answer_renderer_strips_standalone_horizontal_rules() -> None:
    """`---` HR lines render as ugly full-width terminal lines — drop them."""
    content = """## Section A

收益指标
- total_return: 15%

---

## Section B

风险指标
- max_drawdown: -8%

***

## Section C

更多内容
"""
    out = _render(render_answer(content))

    assert "Section A" in out
    assert "Section B" in out
    assert "Section C" in out
    # Rich's HR is rendered with U+2500. After stripping `---` / `***`
    # standalone lines, no run of three or more box-drawing chars should
    # appear in the rendered output (table borders are short and bracketed).
    assert "─" * 10 not in out


def test_failed_setup_is_reported_once_without_printing_credentials(monkeypatch, capsys):
    from cli.commands import common, execution
    from cli.main import _print_interactive_result

    def fail(*args, **kwargs):
        raise RuntimeError("api_key=private-test-detail")

    monkeypatch.setattr("src.session.model_selection.chat_llm_for_stored_session", fail)
    result = execution._run_agent("hello")
    assert result["status"] == "failed"
    assert "private-test-detail" not in str(result)
    assert execution._result_exit_code(result) == common.EXIT_RUN_FAILED
    console = Console(force_terminal=False, width=160)
    monkeypatch.setattr(common, "console", console)
    for render in (
        lambda: execution._print_result(result, 1, no_rich=True),
        lambda: execution._print_result(result, 1),
        lambda: execution._print_json_result(result),
        lambda: _print_interactive_result(console, result, 1),
    ):
        render()
        text = capsys.readouterr().out
        assert text.count("Model setup failed") == 1
        assert "Traceback" not in text and "private-test-detail" not in text


def test_failure_with_partial_content_is_not_reported_as_done():
    dash = RailRunDashboard("hello", 10)
    dash.finish({"status": "failed", "content": "partial", "reason": "request rejected"})
    text = _render(dash.render())
    assert "Failed" in text and "Done." not in text and "request rejected" not in text


def test_answer_renders_unbordered_table_without_swallowing_prose() -> None:
    from rich.table import Table

    blocks = list(render_answer("Metric | Value\n---|---\nA\\|B | 42\nuse a | b | c").renderables)
    assert isinstance(blocks[0], Table)
    assert blocks[0].row_count == 1
    assert "A|B" in _render(blocks[0])
    assert "use a | b | c" in _render(blocks[1])


def test_rail_counts_only_evicted_steps_and_keeps_failure_visible() -> None:
    dash = RailRunDashboard("question", 15)
    try:
        for i in range(12):
            item = {"name": "lookup", "tool_call_id": str(i)}
            dash.handle_event("tool.started", {"item": item})
        dash.handle_event("tool.failed", {"item": item})
        assert dash.steps[-1].status == "error"
        output = _render(dash.render())
        assert "2 earlier steps" in output
        assert output.count("•") == 10
    finally:
        dash.close()
