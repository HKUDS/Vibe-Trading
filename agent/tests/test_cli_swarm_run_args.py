"""Regression tests for ``desk run`` argument handling."""

from __future__ import annotations

from unittest.mock import patch

import pytest


def test_swarm_run_rejects_extra_tokens(capsys: pytest.CaptureFixture[str]) -> None:
    """Extra vars tokens must fail explicitly instead of being dropped."""
    from cli.commands.common import EXIT_USAGE_ERROR
    from cli.commands.dispatch import main

    with patch('cli.commands.swarm_runtime.cmd_swarm_run_live') as run:
        assert main(["desk", "run", "investment_committee", '{"k":"v"}', "dropped"]) == EXIT_USAGE_ERROR
    assert "dropped" in capsys.readouterr().err
    run.assert_not_called()


def test_swarm_run_invalid_json_reports_offending_string(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Invalid vars JSON should include the bad input and parser detail."""
    from cli.commands.common import EXIT_USAGE_ERROR
    from cli.commands.dispatch import main

    bad_vars = "{k:v}"
    with patch('src.desk.entry.start_desk_run') as run:
        rc = main(["desk", "run", "investment_committee", bad_vars])

    out = capsys.readouterr().out
    assert rc == EXIT_USAGE_ERROR
    assert bad_vars in out
    assert "Expecting property name enclosed in double quotes" in out
    assert """desk run PRESET '{"k":"v"}'""" in out
    assert "shell quoting" in out
    run.assert_not_called()


def test_swarm_run_one_arg_dispatches_without_vars() -> None:
    """A preset without vars remains valid for backwards compatibility."""
    from cli.commands.common import EXIT_SUCCESS
    from cli.commands.dispatch import main

    with patch('cli.commands.swarm_runtime.cmd_swarm_run_live', return_value=0) as run:
        rc = main(["desk", "run", "investment_committee"])

    assert rc == EXIT_SUCCESS
    run.assert_called_once_with("investment_committee", None)


def test_swarm_run_two_args_dispatches_with_vars() -> None:
    """A preset plus one JSON vars token dispatches unchanged."""
    from cli.commands.common import EXIT_SUCCESS
    from cli.commands.dispatch import main

    vars_json = '{"ticker":"AAPL"}'
    with patch('cli.commands.swarm_runtime.cmd_swarm_run_live', return_value=0) as run:
        rc = main(["desk", "run", "investment_committee", vars_json])

    assert rc == EXIT_SUCCESS
    run.assert_called_once_with("investment_committee", vars_json)


@pytest.mark.parametrize(("command", "flag", "handler", "args"), [
    ("presets", "presets", "presets", []),
    ("runs", "list", "list", []),
    ("show", "show", "show", ["run-1"]),
    ("cancel", "cancel", "cancel", ["run-1"]),
    ("inspect", "inspect", "inspect", ["investment_committee"]),
    ("run", "run", "run_live", ["investment_committee", '{"target":"MSFT"}']),
])
def test_desk_replaces_swarm_flags(command, flag, handler, args):
    from cli.commands.common import EXIT_USAGE_ERROR
    from cli.commands.dispatch import main

    with patch(f"cli.commands.swarm_runtime.cmd_swarm_{handler}", return_value=1) as action:
        assert main(["desk", command, *args]) == 1
        action.assert_called_once_with(*args)

    assert main(["--swarm-" + flag, *args]) == EXIT_USAGE_ERROR


@pytest.mark.parametrize("resume", [True, False])
def test_desk_retry_dispatches_with_checkpoints(resume):
    from cli.commands.dispatch import main

    with patch("cli.commands.swarm_runtime.cmd_swarm_retry_live", return_value=0) as retry:
        assert main(["desk", "retry", "run-1", *(["--resume"] if resume else [])]) == 0
        retry.assert_called_once_with("run-1", resume=resume)
