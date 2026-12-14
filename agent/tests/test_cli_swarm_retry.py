"""Regression tests for swarm retry and resume CLI entry points."""

from __future__ import annotations

import cli.commands.swarm_runtime as _cmd_swarm_runtime

from unittest.mock import patch

import pytest


def test_swarm_retry_dispatches_full_retry_by_default() -> None:
    from cli.commands.common import EXIT_SUCCESS
    from cli.commands.dispatch import main

    with patch('cli.commands.swarm_runtime.cmd_swarm_retry_live', return_value=0) as retry:
        rc = main(["--swarm-retry", "run-123"])

    assert rc == EXIT_SUCCESS
    retry.assert_called_once_with("run-123", resume=False)


def test_swarm_retry_dispatches_resume_opt_in() -> None:
    from cli.commands.common import EXIT_SUCCESS
    from cli.commands.dispatch import main

    with patch('cli.commands.swarm_runtime.cmd_swarm_retry_live', return_value=0) as retry:
        rc = main(["--swarm-retry", "run-123", "--swarm-resume"])

    assert rc == EXIT_SUCCESS
    retry.assert_called_once_with("run-123", resume=True)


def test_swarm_resume_requires_retry_id(capsys: pytest.CaptureFixture[str]) -> None:
    from cli.commands.common import EXIT_USAGE_ERROR
    from cli.commands.dispatch import main

    rc = main(["--swarm-resume"])

    assert rc == EXIT_USAGE_ERROR
    assert "requires --swarm-retry" in capsys.readouterr().out


def test_swarm_retry_slash_command_accepts_resume_opt_in() -> None:
    from cli.commands.swarm import dispatch

    with patch('cli.commands.swarm_runtime.cmd_swarm_retry_live') as retry:
        dispatch("retry run-123 --resume")

    retry.assert_called_once_with("run-123", resume=True)


@pytest.mark.parametrize("resume", [False, True])
def test_cli_uses_the_shared_desk_retry_handler(resume):
    with patch("src.desk.checkpoint.retry_run", return_value="new") as retry, (
        patch.object(_cmd_swarm_runtime, "_wait_for_desk", return_value=0)
    ) as wait:
        assert _cmd_swarm_runtime.cmd_swarm_retry_live("old", resume=resume) == 0
    assert retry.call_args.args[1] == "old"
    assert retry.call_args.kwargs == {"resume": resume}
    wait.assert_called_once_with("new")
