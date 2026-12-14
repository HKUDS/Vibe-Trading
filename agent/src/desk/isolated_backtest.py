"""Run a legacy authored backtest inside the required role sandbox."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from src.config.paths import get_runtime_root
from src.tools.sandbox import sandbox_command

from .handoffs import _bytes, _inside
from .script_execution import _RoleSandbox

_RESULT = '.desk-backtest-result.json'


def run_authored_backtest(
    root: Path, inputs: dict[str, bytes], outputs: tuple[Path, ...], *, timeout_seconds: float,
) -> dict:
    """Confine frozen authored code and read its persisted tool result.

    Args:
        root: Compute workspace to receive the outputs.
        inputs: Verified frozen bytes including the strategy and configuration.
        outputs: Specific engine files eligible for copying back.
        timeout_seconds: Maximum aggregate sandbox execution time.

    Returns:
        Backtest tool result including the isolation backend.

    Raises:
        ValueError: The sandbox cannot be established or no valid result exists.
        OSError: A process or result cannot be created.
    """
    from src.config.accessor import get_env_config

    deadline = monotonic() + timeout_seconds
    root = root.resolve()
    with TemporaryDirectory(prefix="desk-backtest-") as directory:
        isolated = Path(directory).resolve()
        for name, raw in inputs.items():
            dest = _inside(isolated, name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if name == "config.json":
                config = json.loads(raw)
                relative = Path(config["frozen_data_manifest"]).relative_to(root)
                config["frozen_data_manifest"] = str(_inside(isolated, relative.as_posix()))
                raw = json.dumps(config).encode()
            dest.write_bytes(raw)
        settings = _RoleSandbox(
            runtime_root=get_runtime_root(), enabled=True, network=False, swarm_mode="required",
            source_run=root.parents[2], allow_worker=True,
        ).for_workspace(isolated)
        with (root / "sandbox.log").open("wb") as log:
            payload = _run_worker(isolated, settings, log, deadline)
        if payload["status"] == "ok":
            maximum = get_env_config().swarm.swarm_handoff_max_file_bytes
            for name in outputs:
                origin = _inside(isolated, name.as_posix(), exists=True)
                data = _bytes(origin, maximum)
                dest = _inside(root, name.as_posix())
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        return payload


def _run_worker(root, settings, log, deadline):
    result = root / _RESULT
    code = ('import json,sys;from pathlib import Path;'
            'from src.config.accessor import get_env_config;'
            'from src.product.tool_policy import ToolPolicy;'
            'from src.tools.backtest_tool import BacktestTool;'
            f'Path({_RESULT!r}).write_text(BacktestTool(roots=ToolPolicy.from_config(get_env_config()).file_roots)'
            '.execute(run_dir=str(Path.cwd())))')
    command = shlex.join([sys.executable, '-c', code])
    argv, profile = sandbox_command(command, root, settings)
    agent_root = Path(__file__).resolve().parents[2]
    home = root / ".home"
    env = {
        "PATH": os.defpath, "PYTHONPATH": str(agent_root), "PYTHONDONTWRITEBYTECODE": "1",
        "HOME": str(home), "USERPROFILE": str(home), "VIBE_TRADING_HOME": str(home),
        "VIBE_TRADING_ALLOWED_RUN_ROOTS": str(root), "VIBE_TRADING_ALLOWED_WRITE_ROOTS": str(root),
        "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
    }
    try:
        home.mkdir(exist_ok=True)
        if deadline <= monotonic():
            return {"status": "error", "error": "Desk authored backtest timed out"}
        process = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, start_new_session=True)
        try:
            process.wait(timeout=max(0, deadline - monotonic()))
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            return {"status": "error", "error": "Desk authored backtest timed out"}
        if process.returncode != 0 or not result.is_file() or result.is_symlink():
            raise ValueError('Desk authored backtest failed in its required sandbox; inspect sandbox.log')
        payload = json.loads(result.read_text())
        if not isinstance(payload, dict):
            raise ValueError('Invalid sandbox backtest result')
        return {**payload, 'isolation': {'network': False, 'backend': settings.resolved_backend()}}
    finally:
        if profile is not None:
            profile.unlink(missing_ok=True)
