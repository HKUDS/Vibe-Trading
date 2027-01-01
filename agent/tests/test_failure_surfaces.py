"""Failure surfaces must never render provider diagnostics as explanation."""

from rich.console import Console


def test_cli_failure_has_one_safe_cause_and_no_traceback(capsys, monkeypatch):
    from cli.commands import execution, common
    from cli.main import _print_interactive_result
    from cli.ui.rail import RailRunDashboard

    result = {"status": "failed", "reason": "Traceback Error code: 402 org-secret", "content": "Traceback org-secret", "run_id": "run_test"}
    console = Console(force_terminal=False, width=160)
    monkeypatch.setattr(common, "console", console)
    for render in (lambda: execution._print_result(result, 1, no_rich=True),
                   lambda: execution._print_result(result, 1),
                   lambda: _print_interactive_result(console, result, 1)):
        render()
        output = capsys.readouterr().out
        assert "Traceback" not in output and "org-secret" not in output
        assert output.count("Model credit or quota exhausted") == 1
        assert "/show run_test" in output
    dashboard = RailRunDashboard("hello", 10)
    dashboard.finish(result)
    console.print(dashboard.render())
    assert "org-secret" not in capsys.readouterr().out
