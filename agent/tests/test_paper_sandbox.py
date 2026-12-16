"""Exercise the paper runner under the host's native sandbox."""

import ctypes
import errno
import importlib.util
import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import src.paper.sandbox as sandbox


def _strategy(snapshot, body):
    script = snapshot / "strategy.py"
    script.write_text(body, encoding="utf-8")
    return script


def _with_report(snapshot, body):
    return _strategy(
        snapshot,
        """
import errno, json, os, socket, sys, tempfile
from pathlib import Path

def error(operation, *args):
    try:
        operation(*args)
    except OSError as exc:
        return exc.errno
    return None
"""
        + body
        + '\nos.write(sandbox_stdout_fd, json.dumps(result).encode())\n',
    )


def _linux_abi():
    if sys.platform != "linux" or platform.machine() not in ("x86_64", "aarch64"):
        return 0
    return ctypes.CDLL(None).syscall(444, None, 0, 1)


@pytest.fixture
def snapshot(tmp_path):
    """Provide a dedicated writable snapshot.

    Args:
        tmp_path: Pytest's per-test directory.
    """
    snap = tmp_path / "snapshot"
    snap.mkdir()
    return snap


def test_fallback_keeps_protocol_env_and_session(snapshot, monkeypatch):
    """Exercise the healthy fallback with a narrow environment and noisy writes.

    Args:
        snapshot: Dedicated writable snapshot.
        monkeypatch: Pytest fixture for altering launcher capabilities and parent environment.
    """
    monkeypatch.setattr(sandbox, "_SEATBELT", "/not-installed")
    monkeypatch.setattr(sandbox, "_SYSTEM_READ", {})
    monkeypatch.setenv("PAPER_TEST_SECRET", "parent-only inert token")
    script = _with_report(snapshot, """
print("Python noise")
os.write(1, b"C-level noise")
result = {
    "secret": os.environ.get("PAPER_TEST_SECRET"),
    "stdin": os.read(0, 1).decode(),
    "tmp": tempfile.gettempdir(),
    "home": str(Path.home()),
    "session": os.getsid(0) if hasattr(os, "getsid") else None,
    "pid": os.getpid(),
}
""")
    if sys.platform == "linux":
        return_run = sandbox._run

        def without_kernel(argv, **kwargs):
            # Feed the normal child bootstrap the same none backend used on
            # platforms without native OS isolation.
            argv = ["none" if arg == "linux" else arg for arg in argv]
            return return_run(argv, **kwargs)

        monkeypatch.setattr(sandbox, "_run", without_kernel)
    data, level = sandbox.run_strategy(snapshot, sys.executable, script, 30)
    actual = json.loads(data)
    assert level == "none"
    assert actual["secret"] is None
    assert actual["stdin"] == ""
    assert Path(actual["tmp"]) == Path(actual["home"])
    assert actual["session"] is None or actual["session"] == actual["pid"]
    assert not Path(actual["tmp"]).exists()


@pytest.mark.parametrize("expires", [True, False])
def test_launches_share_deadline(snapshot, monkeypatch, expires):
    script = _strategy(snapshot, "pass")
    clock = [100]
    budgets = []

    def launch(argv, *, timeout, **kwargs):
        budgets.append(timeout)
        if len(budgets) == 1:
            clock[0] += 10 if expires else 3
            output = json.dumps([sys.executable, [], None, None]).encode()
        else:
            clock[0] += 1
            output = b"isolated\n{}"
        return subprocess.CompletedProcess(argv, 0, output, b"")

    monkeypatch.setattr(sandbox, "monotonic", lambda: clock[0])
    monkeypatch.setattr(sandbox, "_run", launch)
    if expires:
        with pytest.raises(subprocess.TimeoutExpired):
            sandbox.run_strategy(snapshot, sys.executable, script, 20, deadline=110)
        assert budgets == [10]
    else:
        assert sandbox.run_strategy(snapshot, sys.executable, script, 20, deadline=110) == (b"{}", "isolated")
        assert budgets == ([10, 7, 6] if sys.platform == "darwin" and os.path.isfile(sandbox._SEATBELT) else [10, 7])


def test_timeout(snapshot):
    """Stop a strategy that exceeds its subprocess deadline.

    Args:
        snapshot: Dedicated writable snapshot.
    """
    script = _strategy(snapshot, 'import os, time; os.write(sandbox_stdout_fd, b"started"); time.sleep(90)')
    with pytest.raises(subprocess.TimeoutExpired) as timeout:
        sandbox.run_strategy(snapshot, sys.executable, script, 15)
    assert timeout.value.output.endswith(b"started")


@pytest.mark.skipif(os.name != "posix", reason="POSIX controlling terminal")
def test_parent_controlling_terminal_is_not_inherited(snapshot):
    """Start with a disposable controlling terminal and compare both sides.

    Args:
        snapshot: Dedicated writable snapshot.
    """
    script = _with_report(snapshot, """
result = [os.getsid(0) == os.getpid(), error(os.open, "/dev/tty", os.O_RDONLY)]
""")
    parent = f"""
import json, os, pty, sys
import src.paper.sandbox as sandbox

master, slave = pty.openpty()
terminal = os.open(os.ttyname(slave), os.O_RDONLY)
assert os.isatty(terminal)
check = os.open("/dev/tty", os.O_RDONLY)
os.close(check)
data, _ = sandbox.run_strategy({str(snapshot)!r}, sys.executable, {str(script)!r}, 45)
print(data.decode())
"""
    output = subprocess.check_output(
        [sys.executable, "-B", "-c", parent],
        cwd=sandbox._AGENT, start_new_session=True, timeout=65,
    )
    session, tty_errno = json.loads(output)
    assert session
    assert tty_errno in (errno.ENXIO, errno.EACCES, errno.EPERM)


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="POSIX user-site layout")
def test_user_site_available_with_private_home(snapshot, tmp_path, monkeypatch):
    """Load a dependency installed only in the selected interpreter's user site.

    Args:
        snapshot: Dedicated writable snapshot.
        tmp_path: Parent directory for the simulated real HOME.
        monkeypatch: Pytest fixture for setting interpreter environment preferences.
    """
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("PYTHONNOUSERSITE", raising=False)
    monkeypatch.delenv("PYTHONUSERBASE", raising=False)
    interpreter = Path(sys.executable).resolve()
    directory = subprocess.check_output(
        [interpreter, "-P", "-S", "-B", "-c", "import site; print(site.getusersitepackages())"],
        env={"HOME": str(home)}, timeout=30, text=True,
    ).strip()
    user_site = Path(directory)
    user_site.mkdir(parents=True)
    (user_site / "paper_user_only.py").write_text("VALUE = 42\n", encoding="utf-8")
    script = _with_report(snapshot, """
import importlib.util
found = importlib.util.find_spec("paper_user_only")
if found:
    from paper_user_only import VALUE
    result = VALUE
else:
    result = None
""")
    data, _ = sandbox.run_strategy(snapshot, interpreter, script, 45)
    assert json.loads(data) == 42
    monkeypatch.setenv("PYTHONNOUSERSITE", "1")
    data, _ = sandbox.run_strategy(snapshot, interpreter, script, 45)
    assert json.loads(data) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="real Seatbelt integration")
def test_seatbelt_allowlist_and_network(snapshot, tmp_path, monkeypatch):
    """Deny reads, writes, chmod and three endpoints while preserving snapshot I/O.

    Args:
        snapshot: Dedicated writable snapshot.
        tmp_path: Parent directory containing files outside the snapshot.
        monkeypatch: Pytest fixture for selectively removing denial in the policy.
    """
    private = tmp_path / "private"
    private.write_bytes(b"private data")
    private.chmod(0o600)
    repo_source = sandbox._CHILD
    # UNIX pathname sockets have a small sockaddr limit on Darwin.
    unix_fd = socket.socket(socket.AF_UNIX)
    inet_fd = socket.socket(socket.AF_INET)
    with unix_fd, inet_fd, tempfile.TemporaryDirectory(prefix="pt-", dir="/tmp") as sock_dir:
        unix_path = str(Path(sock_dir, "s").resolve())
        unix_fd.bind(unix_path)
        unix_fd.listen()
        inet_fd.bind(("127.0.0.1", 0))
        inet_fd.listen()
        script = _with_report(snapshot, f"""
def connect(family, address):
    with socket.socket(family, socket.SOCK_STREAM) as client:
        client.settimeout(1)
        client.connect(address)

Path("output").write_bytes(b"working")
tmp = Path(tempfile.gettempdir(), "output")
tmp.write_bytes(b"working")
result = {{
    "read": error(Path({str(private)!r}).read_bytes),
    "write": error(os.open, {str(repo_source)!r}, os.O_WRONLY),
    "chmod": error(os.chmod, {str(private)!r}, 0o644),
    "tcp": error(connect, socket.AF_INET, {inet_fd.getsockname()!r}),
    "unix": error(connect, socket.AF_UNIX, {unix_path!r}),
    "external": error(connect, socket.AF_INET, ("192.0.2.1", 443)),
    "snapshot_ok": Path("output").read_bytes() == b"working",
    "tmp_ok": tmp.read_bytes() == b"working",
}}
""")
        payload, level = sandbox.run_strategy(snapshot, sys.executable, script, 45)
        assert level == "isolated"
        result = json.loads(payload)
        for key in ("read", "write", "chmod", "tcp", "unix", "external"):
            assert result[key] in (errno.EPERM, errno.EACCES), (key, result)
        assert result["snapshot_ok"] and result["tmp_ok"]
        assert private.read_bytes() == b"private data"
        assert private.stat().st_mode & 0o777 == 0o600

        profile = sandbox._seatbelt
        # Permit precisely the disposable loopback test listener in the mutant.
        # Leave the other addresses guarded.
        port = inet_fd.getsockname()[1]
        monkeypatch.setattr(sandbox, "_seatbelt", lambda *args: profile(*args) +
                            f'\n(allow network-outbound (remote ip "localhost:{port}"))')
        data, level = sandbox.run_strategy(snapshot, sys.executable, script, 45)
        assert level == "isolated"
        assert json.loads(data)["tcp"] is None
        assert json.loads(data)["unix"] in (errno.EPERM, errno.EACCES)

        def permit_witness_and_test_unix(*args):
            return profile(*args) + (
                f'\n(allow file-read-data file-write-mode (literal {json.dumps(str(private.resolve()))}))'
                f'\n(allow file-read* file-write* (literal {json.dumps(str(Path(unix_path).resolve()))}))'
                '\n(allow network-outbound)'
            )

        monkeypatch.setattr(sandbox, "_seatbelt", permit_witness_and_test_unix)
        # Never attempt the external address under the deliberately weakened profile.
        script.write_text(
            script.read_text().replace('error(connect, socket.AF_INET, ("192.0.2.1", 443))', "None"),
            encoding="utf-8",
        )
        data, _ = sandbox.run_strategy(snapshot, sys.executable, script, 45)
        mutant = json.loads(data)
        assert mutant["read"] is None and mutant["chmod"] is None and mutant["unix"] is None


@pytest.mark.skipif(sys.platform != "darwin", reason="native macOS dependency import integration")
@pytest.mark.skipif(
    any(importlib.util.find_spec(name) is None for name in ("numpy", "pandas", "scipy")),
    reason="scientific dependencies are not installed",
)
def test_seatbelt_imports_worktree_and_scientific_dependencies(snapshot):
    """Load the numerical libraries and inspect worktree package origins.

    Args:
        snapshot: Dedicated writable snapshot.
    """
    script = _with_report(snapshot, """
import numpy, pandas, scipy, src.quantlib, src.factors
result = [src.quantlib.__file__, src.factors.__file__]
""")
    data, level = sandbox.run_strategy(snapshot, sys.executable, script, 60)
    assert level == "isolated"
    assert all(Path(path).is_relative_to(sandbox._AGENT) for path in json.loads(data))


@pytest.mark.skipif(_linux_abi() < 1, reason="native Linux Landlock unavailable")
def test_linux_kernel_blocks_socket_metadata_ioctls_and_truncation(snapshot, tmp_path):
    """Verify real kernel denials and healthy file, stream socket and NSS operations.

    Args:
        snapshot: Dedicated writable snapshot.
        tmp_path: Parent directory containing the truncation witness.
    """
    witness = tmp_path / "private"
    witness.write_bytes(b"preserve")
    witness.chmod(0o600)
    script = _with_report(snapshot, f"""
import ctypes, fcntl, platform, pwd
witness = {str(witness)!r}
libc = ctypes.CDLL(None, use_errno=True)
ioctl_nr = 29 if platform.machine() == "aarch64" else 16

def syscall(nr, *args):
    rc = libc.syscall(nr, *args)
    return ctypes.get_errno() if rc == -1 else None

Path("output").write_bytes(b"working")
with open("output", "rb") as fd:
    flags_ioctl = error(fcntl.ioctl, fd, 0x40086602, bytes(8))
a, b = socket.socketpair()
with a, b:
    a.sendall(b"x")
    stream_ok = b.recv(1) == b"x"
result = {{
    "unix": error(socket.socket, socket.AF_UNIX),
    "inet": error(socket.socket, socket.AF_INET),
    "udp": error(socket.socket, socket.AF_INET, socket.SOCK_DGRAM),
    "dgram_pair": error(socket.socketpair, socket.AF_UNIX, socket.SOCK_DGRAM),
    "io_uring_setup": syscall(425, 0, 0),
    "io_uring_enter": syscall(426, -1, 0, 0, 0, 0, 0),
    "io_uring_register": syscall(427, -1, 0, 0, 0),
    "fchmodat2": syscall(452, -1, 0, 0, 0),
    "setxattrat": syscall(463, -1, 0, 0, 0, 0, 0),
    "flags_ioctl": flags_ioctl,
    "tiocsti": syscall(ioctl_nr, -1, 0x5412, 0),
    "tioclinux": syscall(ioctl_nr, -1, 0x541c, 0),
    "chmod": error(os.chmod, witness, 0o644),
    "openat2": syscall(437, -1, 0, 0, 0),
    "read": error(os.open, witness, os.O_RDONLY),
    "proc_read": error(os.open, f"/proc/{{os.getppid()}}/environ", os.O_RDONLY),
    "write": error(os.open, {str(sandbox._CHILD)!r}, os.O_WRONLY),
    "readonly_trunc": error(os.open, witness, os.O_RDONLY | os.O_TRUNC),
    "mode3_trunc": error(os.open, witness, 3 | os.O_TRUNC),
    "path_trunc": error(os.truncate, witness, 0),
    "nss_ok": pwd.getpwuid(os.getuid()).pw_uid == os.getuid(),
    "stream_ok": stream_ok,
    "snapshot_ok": Path("output").read_bytes() == b"working",
    "fresh_session": os.getsid(0) == os.getpid(),
}}
""")
    payload, level = sandbox.run_strategy(snapshot, sys.executable, script, 30)
    assert level == "isolated"
    result = json.loads(payload)
    for key in ("unix", "inet", "udp", "dgram_pair", "io_uring_setup", "io_uring_enter",
                "io_uring_register", "fchmodat2", "setxattrat", "flags_ioctl", "tiocsti",
                "tioclinux", "chmod"):
        assert result[key] == errno.EPERM, (key, result)
    for key in ("read", "proc_read", "readonly_trunc", "mode3_trunc", "path_trunc"):
        assert result[key] in (errno.EACCES, errno.EPERM), (key, result)
    assert result["write"] in (errno.EACCES, errno.EPERM, errno.EROFS)
    assert result["openat2"] == errno.ENOSYS
    assert all(result[key] for key in ("nss_ok", "stream_ok", "snapshot_ok", "fresh_session"))
    assert witness.read_bytes() == b"preserve"
    assert witness.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(_linux_abi() < 1, reason="native Linux Landlock unavailable")
@pytest.mark.parametrize("abi", [1, 2, 3, 6])
def test_landlock_abi_layers_against_disposable_files(snapshot, tmp_path, abi):
    """Use the real kernel with the requested size and access rights.

    Args:
        snapshot: Dedicated writable snapshot.
        tmp_path: Parent directory containing the external witness.
        abi: Landlock ABI policy applied by the trusted test process.
    """
    if _linux_abi() < abi:
        pytest.skip(f"host does not implement Landlock ABI {abi}")
    witness = tmp_path / "private"
    setup = f"""
import ctypes, errno, json, os, platform, sys
from src.paper.sandbox import _linux, _seccomp

abi, layer = int(sys.argv[1]), sys.argv[2]
path = {str(witness)!r}
libc = ctypes.CDLL(None, use_errno=True)
assert libc.prctl(38, 1, 0, 0, 0) == 0
spec = {{"read": [], "agent": {str(sandbox._AGENT)!r}, "write": [{str(snapshot)!r}]}}
if layer != "no-landlock":
    assert _linux._landlock(libc, abi, spec)
if layer == "both":
    assert _seccomp._install(libc, platform.machine(), abi)

def refusal(op, *args):
    try:
        fd = op(*args)
        if fd is not None:
            os.close(fd)
    except OSError as error:
        return error.errno
    return None

print(json.dumps([
    refusal(os.open, path, os.O_RDONLY),
    refusal(os.open, path, os.O_WRONLY),
    refusal(os.open, path, os.O_RDONLY | os.O_TRUNC),
    refusal(os.open, path, 3 | os.O_TRUNC),
    refusal(os.truncate, path, 0),
    refusal(os.kill, os.getppid(), 0),
]))
"""
    def checks(layer):
        witness.write_bytes(b"preserve")
        output = subprocess.check_output(
            [sys.executable, "-B", "-c", setup, str(abi), layer],
            cwd=sandbox._AGENT, timeout=30,
        )
        return json.loads(output)

    fully_guarded = checks("both")
    assert all(code in (errno.EACCES, errno.EPERM) for code in fully_guarded[:5])
    assert witness.read_bytes() == b"preserve"
    assert fully_guarded[5] == (errno.EPERM if abi >= 6 else None)

    # On ABI 1/2 Landlock alone cannot detect path truncation. On newer ABIs
    # removing Landlock loses both its file restrictions and its signal scope.
    mutant = checks("no-seccomp" if abi < 3 else "no-landlock")
    if abi < 3:
        assert all(code in (errno.EACCES, errno.EPERM) for code in mutant[:2])
        assert mutant[4] is None
    else:
        assert mutant == [None] * 6
    assert witness.read_bytes() == b""


@pytest.mark.skipif(sys.platform != "darwin", reason="real Seatbelt integration")
def test_invalid_profile_never_runs_strategy(snapshot, monkeypatch):
    """An invalid local profile must not silently start an unrestricted strategy."""
    monkeypatch.setattr(sandbox, "_seatbelt", lambda *args: "(invalid-profile)")
    script = _with_report(snapshot, 'Path("started").touch()\nresult = {}')
    with pytest.raises(subprocess.CalledProcessError):
        sandbox.run_strategy(snapshot, sys.executable, script, 30)
    assert not (snapshot / "started").exists()
