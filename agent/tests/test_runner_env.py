"""Regression tests for generated backtest subprocess environment handling."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from src.core import runner as runner_mod
from src.core.runner import (
    Runner,
    _rlimit_bootstrap_argv,
    _prepare_sandbox_home,
    _resolve_sandbox_credentials,
)


def test_backtest_runtime_env_keeps_market_data_configuration(
    monkeypatch,
    tmp_path: Path,
) -> None:
    allowed_values = {
        "TUSHARE_TOKEN": "tushare-token",
        "FINNHUB_API_KEY": "finnhub-key",
        "ALPHAVANTAGE_API_KEY": "alpha-key",
        "TIINGO_API_KEY": "tiingo-key",
        "FMP_API_KEY": "fmp-key",
        "FRED_API_KEY": "fred-key",
        "VIBE_TRADING_IWENCAI_KEY": "iwencai-key",
        "VIBE_TRADING_SEC_UA": "Research Bot bot@example.com",
        "VIBE_TRADING_DATA_CACHE": "1",
        "VIBE_TRADING_ALLOWED_RUN_ROOTS": str(tmp_path),
        "VIBE_GATEWAY_SOURCE_TIMEOUT": "25",
        "VIBE_GATEWAY_REQUEST_TIMEOUT": "50",
        "VIBE_GATEWAY_HTTP_TIMEOUT": "12",
        "VIBE_TRADING_FMP_MIN_INTERVAL": "0.5",
        "CCXT_EXCHANGE": "okx",
        "CCXT_TIMEOUT_MS": "12000",
        "OKX_TIMEOUT_S": "20",
        "OKX_FETCH_BUDGET_S": "90",
        "RSSHUB_BASE_URL": "https://rss.example.test",
        "RSSHUB_TIMEOUT_S": "12",
        "RSSHUB_FETCH_BUDGET_S": "45",
        "FUTU_HOST": "127.0.0.1",
        "FUTU_PORT": "11111",
        "HTTPS_PROXY": "http://proxy.example.test:8080",
        "REQUESTS_CA_BUNDLE": "/tmp/ca.pem",
        "LC_ALL": "C.UTF-8",
    }
    for key, value in allowed_values.items():
        monkeypatch.setenv(key, value)

    env = Runner(timeout=1)._build_runtime_env(tmp_path)

    for key, value in allowed_values.items():
        assert env[key] == value
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUTF8"] == "1"


def test_backtest_runtime_env_scrubs_service_and_broker_secrets(
    monkeypatch,
    tmp_path: Path,
) -> None:
    sensitive_keys = [
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "DEEPSEEK_API_KEY",
        "LANGCHAIN_PROVIDER",
        "LANGCHAIN_MODEL_NAME",
        "API_AUTH_KEY",
        "VIBE_TRADING_API_KEY",
        "VIBE_TRADING_ENABLE_SHELL_TOOLS",
        "VIBE_TRADING_ENABLE_ADVISORY",
        "INVINOVERITAS_API_KEY",
        "FUTU_TRADE_PWD_MD5",
        "BINANCE_API_SECRET",
        "ALPACA_API_KEY",
        "LONGPORT_APP_SECRET",
        "SHOONYA_PASSWORD",
    ]
    for key in sensitive_keys:
        monkeypatch.setenv(key, f"{key.lower()}-secret")

    env = Runner(timeout=1)._build_runtime_env(tmp_path)

    for key in sensitive_keys:
        assert key not in env


def test_backtest_runtime_env_prepends_runtime_pythonpath(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("PYTHONPATH", "existing-path")
    pythonpath_extra = tmp_path / "agent"

    env = Runner(timeout=1)._build_runtime_env(tmp_path, pythonpath_extra=pythonpath_extra)

    assert env["PYTHONPATH"] == f"{pythonpath_extra}{os.pathsep}existing-path"


def test_backtest_runtime_env_adds_exact_current_run_root(
    monkeypatch,
    tmp_path: Path,
) -> None:
    configured_root = tmp_path / "configured-runs"
    run_dir = tmp_path / "state-root" / "runs" / "run-1"
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(configured_root))

    env = Runner(timeout=1)._build_runtime_env(run_dir)

    assert env["VIBE_TRADING_ALLOWED_RUN_ROOTS"].split(",") == [
        str(configured_root),
        str(run_dir.resolve()),
    ]


@pytest.mark.parametrize("run_bucket", ("runs", "shadow_runs"))
def test_execute_keeps_runtime_run_valid_after_home_is_sandboxed(
    monkeypatch,
    tmp_path: Path,
    run_bucket: str,
) -> None:
    real_home = tmp_path / "real-home"
    run_dir = real_home / ".vibe-trading" / run_bucket / "run-1"
    run_dir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(real_home))
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.delenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", raising=False)

    entry = _probe_entry(
        tmp_path,
        "import sys\n"
        "from src.config.accessor import get_env_config\n"
        "from src.tools.path_utils import FileRoots, safe_run_dir\n"
        "print(safe_run_dir(sys.argv[1], roots=FileRoots.from_config(get_env_config().api)))\n",
    )
    agent_root = Path(runner_mod.__file__).resolve().parents[2]

    result = Runner(timeout=60).execute(
        entry,
        run_dir,
        cwd=agent_root,
        cli_args=[str(run_dir)],
    )

    assert result.success, result.stderr
    assert str(run_dir.resolve()) in result.stdout


# --------------------------------------------------------------------------- #
# VT-001 runtime defense-in-depth: ephemeral HOME, UID-drop fallback, rlimits.
# --------------------------------------------------------------------------- #


def test_sandbox_credentials_absent_in_this_environment() -> None:
    # No vibe-sandbox account here, so the UID-drop pre-check returns None and
    # execute() must run WITHOUT a user= kwarg (the graceful fallback path).
    assert _resolve_sandbox_credentials() is None


def test_prepare_sandbox_home_reexposes_only_loader_paths(tmp_path: Path) -> None:
    real_home = tmp_path / "home"
    vt = real_home / ".vibe-trading"
    (vt / "cache").mkdir(parents=True)
    (vt / "memory").mkdir(parents=True)
    (vt / ".env").write_text("SECRET=1", encoding="utf-8")

    sandbox = _prepare_sandbox_home(real_home)
    try:
        dst_vt = sandbox / ".vibe-trading"
        # Loader-owned paths re-exposed (symlinked)...
        assert (dst_vt / "cache").exists()
        # ...persistent secrets/state are NOT.
        assert not (dst_vt / "memory").exists()
        assert not (dst_vt / ".env").exists()
        assert sandbox != real_home
    finally:
        import shutil

        shutil.rmtree(sandbox, ignore_errors=True)
    # Cleanup removes the ephemeral home; symlink targets (real cache) survive.
    assert not sandbox.exists()
    assert (vt / "cache").exists()


def test_prepare_sandbox_home_reexposes_mt5_config_without_credentials(tmp_path: Path) -> None:
    """The backtest sandbox must reach the already-running MT5 terminal without
    ever shipping broker credentials to strategy code (#1589).

    The full mt5.json carries login/password/server, so it can never join the
    generic re-expose list; the sandbox gets a secret-free subset
    (terminal_path, timeout) instead.
    """
    real_home = tmp_path / "home"
    vt = real_home / ".vibe-trading"
    vt.mkdir(parents=True)
    (vt / "mt5.json").write_text(
        json.dumps(
            {
                "terminal_path": "C:/MT5/terminal64.exe",
                "timeout": 60,
                "symbol_suffix": "m",
                "login": 12345678,
                "password": "broker-secret",
                "server": "Exness-Demo",
            }
        ),
        encoding="utf-8",
    )

    sandbox = _prepare_sandbox_home(real_home)
    try:
        sandbox_cfg = sandbox / ".vibe-trading" / "mt5.json"
        assert sandbox_cfg.exists()
        subset = json.loads(sandbox_cfg.read_text(encoding="utf-8"))
        assert subset == {"terminal_path": "C:/MT5/terminal64.exe", "timeout": 60, "symbol_suffix": "m"}
        for secret in ("login", "password", "server"):
            assert secret not in subset
    finally:
        import shutil

        shutil.rmtree(sandbox, ignore_errors=True)


def test_prepare_sandbox_home_copy_fallback_when_symlink_privileges_missing(
    monkeypatch, tmp_path: Path
) -> None:
    """Windows cannot always create symlinks; the copy fallback must still work.

    On Windows, ``symlink_to`` can raise OSError 1314 (privilege not held) even
    in an otherwise healthy environment. ``_prepare_sandbox_home`` must then copy
    the loader-owned paths so the subprocess still sees them, and must still keep
    persistent secrets/state out of the ephemeral home.
    """
    real_home = tmp_path / "home"
    vt = real_home / ".vibe-trading"
    (vt / "cache").mkdir(parents=True)
    (vt / "data-bridge").mkdir(parents=True)

    def _deny_symlink(*args, **kwargs):
        raise OSError(1314, "A required privilege is not held by the client")

    monkeypatch.setattr(Path, "symlink_to", _deny_symlink)

    sandbox = _prepare_sandbox_home(real_home)
    try:
        dst_vt = sandbox / ".vibe-trading"
        # Symlinks were impossible, yet the loader paths are still present...
        assert (dst_vt / "cache").is_dir()
        assert (dst_vt / "data-bridge").is_dir()
        # ...and the persistent secrets/state are still NOT re-exposed.
        assert not (dst_vt / ".env").exists()
        assert not (dst_vt / "memory").exists()
    finally:
        import shutil

        shutil.rmtree(sandbox, ignore_errors=True)
    assert not sandbox.exists()


def test_rlimit_bootstrap_argv_shape_on_posix() -> None:
    # Structural check only; test_execute_applies_address_space_rlimit below
    # proves the ceiling really lands, end-to-end through a real exec.
    argv = _rlimit_bootstrap_argv()
    if runner_mod.resource is None:
        assert argv is None
        return
    assert argv[0] == "-c"
    assert argv[1] == runner_mod._SANDBOX_RLIMIT_BOOTSTRAP
    # The two ceilings are resolved in the parent and passed as literal argv,
    # so the child never re-parses the env.
    assert int(argv[2]) == runner_mod._rlimit_as_bytes()
    assert int(argv[3]) == runner_mod._SANDBOX_RLIMIT_NOFILE


def test_rlimit_bootstrap_is_valid_python() -> None:
    import ast

    ast.parse(runner_mod._SANDBOX_RLIMIT_BOOTSTRAP)


def test_execute_never_passes_preexec_fn(monkeypatch, tmp_path: Path) -> None:
    """#1355: preexec_fn runs Python bytecode in the forked child of a
    multi-threaded parent (``vibe-trading serve``), which POSIX leaves
    undefined and which SIGSEGVs on aarch64/glibc 2.34. The rlimit ceiling must
    reach the child through the exec'd bootstrap instead, never through a fork
    callback."""
    seen: list[dict] = []
    real_run = runner_mod.subprocess.run

    def _spy_run(cmd, **kwargs):
        seen.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(runner_mod.subprocess, "run", _spy_run)

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    entry = _probe_entry(tmp_path, "print('no-preexec')\n")

    result = Runner(timeout=60).execute(entry, run_dir, cwd=tmp_path)

    assert result.success, result.stderr
    assert "no-preexec" in result.stdout
    assert seen, "subprocess.run was never called"
    assert all("preexec_fn" not in call["kwargs"] for call in seen)
    if runner_mod.resource is not None:
        # ...and the ceiling is genuinely still requested, so a future patch
        # cannot satisfy this test by simply dropping the sandbox limits.
        launch = seen[-1]["cmd"]
        assert "-c" in launch
        assert launch[launch.index("-c") + 1] == runner_mod._SANDBOX_RLIMIT_BOOTSTRAP


def test_execute_bootstrap_preserves_argv_and_script_dir(tmp_path: Path) -> None:
    # The -c wrapper must be transparent to the entry script: argv[0] is the
    # script, argv[1:] are the caller's cli_args, __name__ is "__main__", and
    # the script's own directory is importable exactly as with `python x.py`.
    # The script lives in its OWN directory, NOT in cwd — otherwise the `-c`
    # interpreter already has cwd on sys.path and the sibling import would
    # succeed even if the bootstrap never added the script dir at all.
    script_dir = tmp_path / "strategy"
    script_dir.mkdir()
    (script_dir / "sibling_mod.py").write_text(
        "VALUE = 'imported-from-script-dir'\n", encoding="utf-8"
    )
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    entry = _probe_entry(
        script_dir,
        "import sys\n"
        "import sibling_mod\n"
        "print('name=' + __name__)\n"
        "print('argv0=' + sys.argv[0])\n"
        "print('rest=' + ','.join(sys.argv[1:]))\n"
        "print('sibling=' + sibling_mod.VALUE)\n",
    )

    result = Runner(timeout=60).execute(
        entry, run_dir, cwd=tmp_path, cli_args=["--alpha", "7"]
    )

    assert result.success, result.stderr
    out = result.stdout
    assert "name=__main__" in out
    assert f"argv0={entry}" in out
    assert "rest=--alpha,7" in out
    assert "sibling=imported-from-script-dir" in out


def test_execute_bootstrap_propagates_nonzero_exit(tmp_path: Path) -> None:
    # A failing strategy must still surface its own exit code and traceback,
    # not be swallowed or remapped by the bootstrap.
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    entry = _probe_entry(tmp_path, "import sys\nsys.exit(3)\n")

    result = Runner(timeout=60).execute(entry, run_dir, cwd=tmp_path)

    assert not result.success
    assert result.exit_code == 3


def test_rlimit_as_bytes_respects_env_override(monkeypatch) -> None:
    monkeypatch.setenv("VIBE_TRADING_SANDBOX_RLIMIT_AS_MB", "256")
    assert runner_mod._rlimit_as_bytes() == 256 * 1024 * 1024


def test_rlimit_as_bytes_falls_back_on_invalid_env(monkeypatch) -> None:
    monkeypatch.setenv("VIBE_TRADING_SANDBOX_RLIMIT_AS_MB", "not-a-number")
    assert runner_mod._rlimit_as_bytes() == runner_mod._DEFAULT_RLIMIT_AS_MB * 1024 * 1024


def _probe_entry(tmp_path: Path, body: str) -> Path:
    entry = tmp_path / "probe.py"
    entry.write_text(body, encoding="utf-8")
    return entry


@pytest.mark.parametrize("exit_code", (0, 7))
@pytest.mark.parametrize("with_credentials", (False, True), ids=("plain", "credentials"))
def test_execute_redacts_output_before_first_write(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    exit_code: int,
    with_credentials: bool,
) -> None:
    """Check the first log writes and returned text for a real offline subprocess.

    Args:
        monkeypatch: Pytest fixture for observing the real log writes.
        tmp_path: Isolated directory for the child script and run.
        capsys: Pytest fixture for capturing Runner's console output.
        exit_code: Exit status emitted by the child.
        with_credentials: Whether the child emits synthetic credentials.
    """
    plain_stdout = "  completed\t行情 \n\n"
    plain_stderr = "  diagnostic\t例 "
    api_key_marker = "synthetic-runner-api-key-value"
    private_key_marker = "synthetic-runner-private-key-body"
    stdout = expected_stdout = plain_stdout
    stderr = expected_stderr = plain_stderr
    if with_credentials:
        stdout = f"api_key={api_key_marker}\n{plain_stdout}"
        expected_stdout = f"api_key=[redacted]\n{plain_stdout}"
        stderr = (
            "-----BEGIN PRIVATE KEY-----\n"
            f"{private_key_marker}\n"
            f"-----END PRIVATE KEY-----\n{plain_stderr}"
        )
        expected_stderr = f"[redacted]\n{plain_stderr}"

    entry = _probe_entry(
        tmp_path,
        "import sys\n"
        f"sys.stdout.write({stdout!r})\n"
        f"sys.stderr.write({stderr!r})\n"
        f"sys.exit({exit_code})\n",
    )
    run_dir = tmp_path / "run"
    stdout_path = run_dir / "logs" / "runner_stdout.txt"
    stderr_path = run_dir / "logs" / "runner_stderr.txt"
    writes: list[tuple[Path, str]] = []
    write_text = Path.write_text

    def record_write(path: Path, data: str, **kwargs) -> int:
        if path in (stdout_path, stderr_path):
            writes.append((path, data))
        return write_text(path, data, **kwargs)

    monkeypatch.setattr(Path, "write_text", record_write)
    result = Runner(timeout=60).execute(entry, run_dir, cwd=tmp_path)

    assert result.exit_code == exit_code
    assert result.success is (exit_code == 0)
    assert writes == [(stdout_path, expected_stdout), (stderr_path, expected_stderr)]
    assert stdout_path.read_bytes() == expected_stdout.replace("\n", os.linesep).encode("utf-8")
    assert stderr_path.read_bytes() == expected_stderr.replace("\n", os.linesep).encode("utf-8")
    assert result.stdout == expected_stdout
    assert result.stderr == expected_stderr
    console_output = capsys.readouterr().err
    assert "Runner stdout:" in console_output
    assert "Runner stderr:" in console_output
    assert api_key_marker not in console_output
    assert private_key_marker not in console_output


def test_execute_uses_ephemeral_home_and_cleans_up(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    entry = _probe_entry(
        tmp_path,
        "import os, sys\nsys.stdout.write(os.environ.get('HOME', '') + '\\n')\n",
    )

    result = Runner(timeout=60).execute(entry, run_dir, cwd=tmp_path)

    assert result.success, result.stderr
    home_line = result.stdout.strip()
    # The subprocess saw an ephemeral HOME, not the real one...
    assert "vibe-sandbox-home-" in home_line
    # ...and it was cleaned up after the process exited.
    assert not Path(home_line).exists()


def test_execute_falls_back_without_uid_drop_and_succeeds(tmp_path: Path) -> None:
    # With no vibe-sandbox user, execute() must NOT pass user=/group= and must
    # complete normally — this is the path that fires in CI / dev / non-Docker.
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    entry = _probe_entry(tmp_path, "print('ran-without-uid-drop')\n")

    result = Runner(timeout=60).execute(entry, run_dir, cwd=tmp_path)

    assert result.success, result.stderr
    assert "ran-without-uid-drop" in result.stdout


def test_execute_retries_without_uid_drop_when_drop_fails(
    monkeypatch, tmp_path: Path
) -> None:
    # Simulate a host where vibe-sandbox exists but the drop is not permitted:
    # execute() must catch the failure, warn, and re-run without user=/group=.
    monkeypatch.setattr(
        runner_mod,
        "_resolve_sandbox_credentials",
        lambda: ("vibe-sandbox", "vibe-sandbox"),
    )
    real_run = runner_mod.subprocess.run
    attempts: list[bool] = []

    def _fake_run(cmd, **kwargs):
        used_user = "user" in kwargs
        attempts.append(used_user)
        if used_user:
            raise PermissionError("Operation not permitted")
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(runner_mod.subprocess, "run", _fake_run)

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    entry = _probe_entry(tmp_path, "print('after-fallback')\n")

    result = Runner(timeout=60).execute(entry, run_dir, cwd=tmp_path)

    # The interpreter-readiness probe also calls subprocess.run (never with a
    # UID drop); what matters is the execute() call itself: drop attempted, then
    # retried without it.
    assert attempts[-2:] == [True, False]
    assert attempts.count(True) == 1
    assert result.success, result.stderr
    assert "after-fallback" in result.stdout


@pytest.mark.skipif(runner_mod.resource is None, reason="POSIX resource module required")
def test_execute_applies_address_space_rlimit(monkeypatch, tmp_path: Path) -> None:
    # Prove the exec'd bootstrap actually applied the limits by reading back
    # RLIMIT_NOFILE (RLIMIT_AS is a no-op on macOS but NOFILE is portable).
    import resource as _resource

    _soft, hard = _resource.getrlimit(_resource.RLIMIT_NOFILE)
    expected = 512 if hard == _resource.RLIM_INFINITY else min(512, hard)

    monkeypatch.setenv("VIBE_TRADING_SANDBOX_RLIMIT_AS_MB", "4096")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    entry = _probe_entry(
        tmp_path,
        "import resource\n"
        "print(resource.getrlimit(resource.RLIMIT_NOFILE)[0])\n",
    )

    result = Runner(timeout=60).execute(entry, run_dir, cwd=tmp_path)

    assert result.success, result.stderr
    assert result.stdout.strip().splitlines()[-1] == str(expected)


@pytest.mark.parametrize("value", [{"password": "must-not-copy"}, ["must-not-copy"], True, float("inf")])
def test_mt5_sandbox_allowlist_rejects_nonprimitive_settings(tmp_path, value):
    from src.core.runner import _reexpose_mt5_config
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "mt5.json").write_text(json.dumps({"terminal_path": value, "timeout": value, "symbol_suffix": value, "login": "private"}))
    _reexpose_mt5_config(source, target)
    assert not (target / "mt5.json").exists()


@pytest.mark.parametrize("value", ["", "m" * 17, "m\x00", "../x", "a b"])
def test_mt5_sandbox_allowlist_rejects_malformed_symbol_suffix(tmp_path, value):
    from src.core.runner import _reexpose_mt5_config
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "mt5.json").write_text(json.dumps({"symbol_suffix": value, "login": "private"}))
    _reexpose_mt5_config(source, target)
    assert not (target / "mt5.json").exists()


def _landlock_spec(monkeypatch, tmp_path: Path) -> dict:
    """Confine a command as runner does on a Landlock host; return the spec it was given."""
    import src.tools.sandbox as sandbox

    monkeypatch.setattr(sandbox, "_probe_landlock", lambda network: None)
    root = tmp_path / "home"
    for name in ("data-bridge", "uploads", "sessions", "memory", "live", "agent"):
        (root / name).mkdir(parents=True)
    (root / ".env").write_text("OPENAI_API_KEY=secret\n")
    (root / "sessions.db").write_text("")
    (root / "uploads" / "prices.csv").write_text("date,close\n")
    monkeypatch.setenv("VIBE_TRADING_HOME", str(root))
    run_dir = root / "runs" / "r1"
    run_dir.mkdir(parents=True)
    argv = runner_mod._landlock_confined(["python", "entry.py"], run_dir=run_dir, sandbox_home=None, real_home=None)
    assert argv[1:3] == ["-I", str(sandbox.LANDLOCK_EXEC)] and argv[-2:] == ["python", "entry.py"]
    spec = json.loads(Path(argv[3]).read_text())
    Path(argv[3]).unlink()
    return spec


def test_landlock_hides_secrets_and_conversations_from_generated_code(monkeypatch, tmp_path: Path) -> None:
    spec = _landlock_spec(monkeypatch, tmp_path)

    root = (tmp_path / "home").resolve()
    for secret in (".env", "sessions", "sessions.db", "memory", "live"):
        assert str(root / secret) not in spec["read"], secret
    assert {str(root / "runs" / "r1"), str(root / "cache")} <= set(spec["write"])
    assert spec["net"] is True


def test_landlock_keeps_the_users_own_data_readable(monkeypatch, tmp_path: Path) -> None:
    # Backtests read uploaded CSVs and data-bridge sources that live under the runtime root.
    spec = _landlock_spec(monkeypatch, tmp_path)

    root = (tmp_path / "home").resolve()
    assert {str(root / "uploads"), str(root / "data-bridge"), str(root / "agent")} <= set(spec["read"])


def test_landlock_lets_the_loaders_write_the_cache_the_ephemeral_home_links_to(monkeypatch, tmp_path: Path) -> None:
    # With VIBE_TRADING_HOME elsewhere, the gateway cache the child reaches through its ephemeral
    # HOME is the server HOME's cache, not the runtime root's (CI: mkdir cache/gateway was denied).
    import src.tools.sandbox as sandbox

    monkeypatch.setattr(sandbox, "_probe_landlock", lambda network: None)
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "root"))
    monkeypatch.setenv("VIBE_GATEWAY_CACHE_DIR", str(tmp_path / "gateway-cache"))
    (tmp_path / "gateway-cache").mkdir()
    real_home = tmp_path / "home"
    (real_home / ".vibe-trading" / "cache").mkdir(parents=True)
    run_dir = tmp_path / "root" / "runs" / "r1"
    run_dir.mkdir(parents=True)

    argv = runner_mod._landlock_confined(["python", "e.py"], run_dir=run_dir, sandbox_home=None, real_home=real_home)

    spec = json.loads(Path(argv[3]).read_text())
    Path(argv[3]).unlink()
    assert str((real_home / ".vibe-trading" / "cache").resolve()) in spec["write"]
    assert str((tmp_path / "gateway-cache").resolve()) in spec["write"]


def test_without_landlock_the_command_is_unchanged(monkeypatch, tmp_path: Path) -> None:
    import src.tools.sandbox as sandbox

    monkeypatch.setattr(sandbox, "_probe_landlock", lambda network: "Landlock is Linux-only")

    assert runner_mod._landlock_confined(["python", "e.py"], run_dir=tmp_path,
                                         sandbox_home=None, real_home=None) == ["python", "e.py"]


def test_execute_starts_the_generated_code_through_landlock(monkeypatch, tmp_path: Path) -> None:
    seen: list = []

    def _confine(cmd, **kwargs):
        seen.append(kwargs)
        return [sys.executable, "-c", "print('ran-the-confined-command')"]

    monkeypatch.setattr(runner_mod, "_landlock_confined", _confine)
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    result = Runner(timeout=60).execute(_probe_entry(tmp_path, "print('ran')\n"), run_dir, cwd=tmp_path)

    assert result.success, result.stderr
    assert "ran-the-confined-command" in result.stdout, "execute() must spawn the command Landlock wrapped"
    assert seen and seen[0]["run_dir"] == run_dir


def _user_site_python() -> str:
    """Return an interpreter whose user site is enabled.

    A virtualenv without system site-packages turns the user site off, so a
    test run from the repo ``.venv`` uses the base interpreter it was built from.
    """
    import site

    if site.ENABLE_USER_SITE:
        return sys.executable
    base = getattr(sys, "_base_executable", "")
    if base and base != sys.executable and os.path.exists(base):
        return base
    pytest.skip("no interpreter with the user site enabled")


def _user_site_under(home: Path, python: str) -> Path:
    """Return the user site-packages directory ``python`` uses for ``home``."""
    import subprocess

    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONUSERBASE", "PYTHONNOUSERSITE"}}
    env["HOME"] = str(home)
    out = subprocess.run(
        [python, "-c", "import site; print(site.getusersitepackages())"],
        env=env, capture_output=True, text=True, check=True,
    ).stdout.strip()
    return Path(out)


def test_execute_keeps_user_site_packages_importable_under_the_ephemeral_home(
    monkeypatch, tmp_path: Path,
) -> None:
    """A dependency installed with ``pip install --user`` must import in the backtest.

    The ephemeral HOME used to move Python's user base along with it, so numpy /
    dateutil installed under ``~/.local`` vanished and every backtest failed with
    ``No module named 'numpy'`` while the interpreter probe (run under the real
    HOME) had passed.
    """
    real_home = tmp_path / "real-home"
    real_home.mkdir()
    monkeypatch.setenv("HOME", str(real_home))
    monkeypatch.delenv("PYTHONUSERBASE", raising=False)
    monkeypatch.delenv("PYTHONNOUSERSITE", raising=False)
    python = _user_site_python()
    monkeypatch.setattr(Runner, "_pick_python_interpreter", lambda self: python)
    user_site = _user_site_under(real_home, python)
    user_site.mkdir(parents=True)
    (user_site / "vt_user_site_probe.py").write_text("VALUE = 'from-user-site'\n", encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    entry = _probe_entry(
        tmp_path,
        "import os, vt_user_site_probe\n"
        "print(vt_user_site_probe.VALUE, os.environ['HOME'])\n",
    )

    result = Runner(timeout=60).execute(entry, run_dir, cwd=tmp_path)

    assert result.success, result.stderr
    value, home = result.stdout.split()[-2:]
    assert value == "from-user-site"
    assert "vibe-sandbox-home-" in home  # the HOME sandbox itself is unchanged


def test_execute_respects_disabled_user_site(monkeypatch, tmp_path: Path) -> None:
    """``PYTHONNOUSERSITE`` set by the operator still disables the user site in the child."""
    real_home = tmp_path / "real-home"
    real_home.mkdir()
    monkeypatch.setenv("HOME", str(real_home))
    monkeypatch.setenv("PYTHONNOUSERSITE", "1")
    monkeypatch.delenv("PYTHONUSERBASE", raising=False)
    python = _user_site_python()
    monkeypatch.setattr(Runner, "_pick_python_interpreter", lambda self: python)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    entry = _probe_entry(
        tmp_path,
        "import os, site\nprint(site.ENABLE_USER_SITE, os.environ.get('PYTHONUSERBASE', '-'))\n",
    )

    result = Runner(timeout=60).execute(entry, run_dir, cwd=tmp_path)

    assert result.success, result.stderr
    assert result.stdout.split()[-2:] == ["False", "-"]


@pytest.mark.parametrize("available", [True, False])
def test_probe_only_alternative_interpreters(tmp_path, monkeypatch, available):
    monkeypatch.setattr(runner_mod, "__file__", str(tmp_path / "src/core/runner.py"))
    alternative = tmp_path / ".venv/bin/python"
    alternative.parent.mkdir(parents=True)
    alternative.touch()
    runner = Runner()
    probed = []

    def ready(cmd):
        probed.append(cmd)
        return available

    monkeypatch.setattr(runner, "_python_ready", ready)
    assert runner._pick_python_interpreter() == (str(alternative) if available else sys.executable)
    assert probed == [str(alternative)]
    monkeypatch.setattr(sys, "executable", str(alternative))
    assert runner._pick_python_interpreter() == str(alternative)
    assert probed == [str(alternative)]


def test_execute_forwards_gateway_timeouts_to_backtest_subprocess(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """Operator-configured data-gateway timeout overrides must reach backtest loaders."""
    real_home = tmp_path / "real-home"
    run_dir = real_home / ".vibe-trading" / "runs" / "run-gateway-timeout"
    run_dir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(real_home))
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.delenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", raising=False)
    monkeypatch.setenv("VIBE_GATEWAY_SOURCE_TIMEOUT", "25")
    monkeypatch.setenv("VIBE_GATEWAY_REQUEST_TIMEOUT", "50")
    monkeypatch.setenv("VIBE_GATEWAY_HTTP_TIMEOUT", "12")

    entry = _probe_entry(
        tmp_path,
        "from src.data_gateway.config import Config\n"
        "from src.config.accessor import get_env_value\n"
        "cfg = Config.from_env()\n"
        "print(cfg.source_timeout, cfg.request_timeout, get_env_value('VIBE_GATEWAY_HTTP_TIMEOUT', ''))\n",
    )
    agent_root = Path(runner_mod.__file__).resolve().parents[2]

    result = Runner(timeout=60).execute(entry, run_dir, cwd=agent_root)

    assert result.success, result.stderr
    assert result.stdout.split()[-3:] == ["25.0", "50.0", "12"]
