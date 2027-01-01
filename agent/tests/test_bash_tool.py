"""Safety regression tests for host shell execution."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


from tests.module_os_helpers import patch_module_os

import json
from pathlib import Path
import subprocess
from unittest.mock import MagicMock

import pytest

from src.tools import bash_tool
from src.tools.bash_tool import BashTool


class _FakePopen:
    """Minimal Popen stand-in for the allowed-command path."""

    def __init__(self, returncode: int = 0, stdout: str = "ok", stderr: str = "") -> None:
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.killed = False

    def communicate(self, timeout: float | None = None):
        del timeout
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True

    def poll(self):
        return self.returncode


class _HangingPopen:
    """Popen stand-in that always times out on communicate."""

    def __init__(self) -> None:
        self.returncode = None
        self.killed = False

    def communicate(self, timeout: float | None = None):
        raise subprocess.TimeoutExpired(cmd="hang", timeout=timeout)

    def kill(self) -> None:
        self.killed = True

    def poll(self):
        return None


def _install_fake_popen(monkeypatch: pytest.MonkeyPatch, popen: _FakePopen) -> None:
    monkeypatch.setattr(bash_tool.subprocess, "Popen", lambda *a, **k: popen)


@pytest.mark.parametrize(
    "command",
    [
        'taskkill /F /IM python.exe 2>nul & echo "killed any python"',
        (
            "taskkill /F /PID (Get-Process python | "
            "Where-Object {$_.MainWindowTitle -eq ''} | "
            "Select-Object -First 1 -ExpandProperty Id)"
        ),
        'powershell -Command "taskkill /F /IM python.exe"',
        'start "" taskkill /F /IM python.exe',
        "powershell -NoProfile -Command \"Stop-Process -Name python -Force\"",
        "powershell -Command \"Get-Process python | Stop-Process -Force\"",
        "pkill -9 -f python",
        "killall python3",
    ],
)
def test_rejects_broad_python_process_termination(
    command: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    popen = MagicMock(side_effect=AssertionError("unsafe command reached subprocess"))
    monkeypatch.setattr(bash_tool.subprocess, "Popen", popen)

    result = json.loads(BashTool(sandbox=ToolPolicy.from_config(get_env_config()).sandbox).execute(command=command))

    assert result["status"] == "error"
    assert "cancel_background" in result["error"]
    popen.assert_not_called()


@pytest.mark.parametrize(
    "command",
    [
        "python --version",
        "taskkill /PID 4321 /T /F",
        "echo python.exe",
    ],
)
def test_allows_non_broad_process_commands(
    command: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakePopen()
    _install_fake_popen(monkeypatch, fake)

    result = json.loads(BashTool(sandbox=ToolPolicy.from_config(get_env_config()).sandbox).execute(command=command))

    assert result["status"] == "ok"
    assert result["exit_code"] == 0


def test_timeout_kills_process_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """A timed-out command must kill the tree and report tool_timeout.

    Regression for the 2026-08-20 hang: on Windows, killing only cmd.exe
    leaves grandchildren (e.g. piped findstr) holding the stdout/stderr
    pipe handles, so a bare subprocess.run timeout never returns. The tool
    must spawn a dedicated process group and kill the WHOLE tree, then
    return a bounded tool_timeout error.
    """
    hanging = _HangingPopen()
    _install_fake_popen(monkeypatch, hanging)
    kills: list[int] = []

    def _fake_kill(proc) -> None:
        kills.append(proc.pid if hasattr(proc, "pid") else 0)

    monkeypatch.setattr(bash_tool, "_kill_process_tree", _fake_kill)

    result = json.loads(BashTool(sandbox=ToolPolicy.from_config(get_env_config()).sandbox).execute(command="echo hang"))

    assert result["status"] == "error"
    assert result["error_code"] == "tool_timeout"
    assert "timed out" in result["error"]
    assert len(kills) == 1


def test_heredoc_unsupported_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_module_os(monkeypatch, bash_tool, name="nt")
    popen = MagicMock(side_effect=AssertionError("heredoc reached subprocess"))
    monkeypatch.setattr(bash_tool.subprocess, "Popen", popen)

    result = json.loads(BashTool(sandbox=ToolPolicy.from_config(get_env_config()).sandbox).execute(command="cat <<EOF\nhello\nEOF"))

    assert result["status"] == "error"
    assert result["error_code"] == "heredoc_unsupported"
    popen.assert_not_called()


def test_heredoc_allowed_on_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    """POSIX shells support heredocs natively; the command must reach the
    real shell instead of being rejected with a Windows-only error.
    """
    patch_module_os(monkeypatch, bash_tool, name="posix")
    fake = _FakePopen()
    _install_fake_popen(monkeypatch, fake)

    result = json.loads(BashTool(sandbox=ToolPolicy.from_config(get_env_config()).sandbox).execute(command="cat <<EOF\nhello\nEOF"))

    assert result["status"] == "ok"


@pytest.mark.skipif(bash_tool.os.name == "nt", reason="POSIX shell contract")
def test_posix_description_names_the_shell_that_runs(tmp_path: Path) -> None:
    """The POSIX description matches the shell that executes the heredoc.

    Args:
        tmp_path: Working directory for the shell command.
    """
    tool = BashTool(sandbox=ToolPolicy.from_config(get_env_config()).sandbox)

    assert "cmd.exe" not in tool.description
    assert "/bin/sh" in tool.description
    assert "heredocs are supported" in tool.description
    result = json.loads(tool.execute(command="cat <<'END'\nscript output\nEND", run_dir=str(tmp_path)))
    assert result["status"] == "ok"
    assert result["stdout"] == "script output\n"


def test_windows_description_keeps_the_cmd_exe_heredoc_rule() -> None:
    """The cmd.exe wording, and its heredoc refusal, remain for a Windows host."""
    windows = bash_tool._shell_description("nt")

    assert "cmd.exe" in windows and "Heredocs (<<) are not supported" in windows
    assert "/bin/sh" not in windows
    assert BashTool.description.startswith(bash_tool._shell_description(bash_tool.os.name))


def test_research_shell_prefers_the_sandboxed_interpreter(tmp_path, monkeypatch):
    import os
    import sys
    from src.tools.research_shell import shell_environment
    from src.tools.sandbox import SandboxSettings

    settings = SandboxSettings(runtime_root=tmp_path, workspace=tmp_path, research=True)
    monkeypatch.setenv("PATH", str(tmp_path / "other-python"))
    env = shell_environment(settings)
    if sys.platform in {"darwin", "linux"}:
        assert env["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).parent)
    assert env["PATH"].endswith(str(tmp_path / "other-python"))
    assert shell_environment(SandboxSettings(runtime_root=tmp_path)) is None


def test_run_scope_constrains_native_scripts_and_background(tmp_path, monkeypatch):
    """Use local fixtures only, including a sibling a script tries to read."""
    import sys
    import time
    from src.tools.background_tools import BackgroundManager, BackgroundRunTool
    from src.tools.research_shell import active_run
    from src.tools.sandbox import SandboxSettings

    workspace = tmp_path / "runs" / "current"
    other = workspace.parent / "other"
    workspace.mkdir(parents=True)
    other.mkdir()
    secret = other / "report.csv"
    secret.write_text("sibling-marker")
    (workspace / "input.csv").write_text("qty\n2\n4\n")
    (workspace / "probe.py").write_text(
        "from pathlib import Path\nprint((Path.cwd().parent/'other'/'report.csv').read_text())"
    )
    monkeypatch.setenv("UNRELATED_AGENT_CREDENTIAL", "dummy")
    settings = SandboxSettings(runtime_root=tmp_path)
    pinned = active_run.set(str(workspace))
    try:
        tool = BashTool(settings)

        def call(cmd):
            return json.loads(tool.execute(command=cmd, run_dir=str(workspace)))

        for command in ("ls ..", f'cat "{secret}"', f'find "{other}"', "cd ../other && ls"):
            error = call(command)["error"]
            assert "this run only" in error
            assert "read_file" in error and "_result_file.path" in error
        if sys.platform not in {"darwin", "linux"}:
            return
        (workspace / "alias").symlink_to(other)
        assert "this run only" in call("cat alias/report.csv")["error"]
        working = call("python - <<'PY'\nimport os, pandas as pd\n"
                       "assert 'UNRELATED_AGENT_CREDENTIAL' not in os.environ\n"
                       "x = pd.read_csv('input.csv').qty.sum() / 2\n"
                       "open('output.txt','w').write(str(x))\nPY")
        if working.get("error_code") == "sandbox_unavailable":
            pytest.skip("No native backend on this host")
        assert working["status"] == "ok", working
        assert (workspace / "output.txt").read_text() == "3.0"
        denied = call("python probe.py")
        assert denied["status"] == "error" and "sibling-marker" not in str(denied)
        manager = BackgroundManager(sandbox=settings)
        background = BackgroundRunTool(manager)
        for command, success in [("cat input.csv", True), ("python probe.py", False)]:
            started = json.loads(background.execute(command=command, run_dir=str(workspace)))
            task = manager.tasks[started["task_id"]]
            deadline = time.monotonic() + 15
            while task["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.05)
            assert task["exit_code"] is not None and (task["exit_code"] == 0) == success
            assert "sibling-marker" not in task["result"]
            if success:
                assert "qty" in task["result"]
        assert settings.workspace is None
    finally:
        active_run.reset(pinned)
