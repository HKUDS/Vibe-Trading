"""Trusted bootstrap for a single paper strategy subprocess."""

import errno
import json
import os
import runpy
import site
import socket
import sys
from pathlib import Path

_DENIALS = {errno.EACCES, errno.EPERM}


def _denied(operation, *args, errors=_DENIALS):
    try:
        result = operation(*args)
    except OSError as exc:
        return exc.errno in errors
    if isinstance(result, int):
        os.close(result)
    elif isinstance(result, socket.socket):
        result.close()
    return False


def _connect():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
        client.settimeout(0.2)
        # Seatbelt refuses before any connection attempt, even if port 9 is unused.
        client.connect(("127.0.0.1", 9))


def _probe(backend, spec):
    witness = spec["witness"]
    read = _denied(os.open, witness, os.O_RDONLY)
    write = _denied(os.open, witness, os.O_WRONLY)
    source_write = _denied(os.open, __file__, os.O_WRONLY, errors=_DENIALS | {errno.EROFS})
    if backend == "linux":
        unix = _denied(socket.socket, socket.AF_UNIX, errors={errno.EPERM})
        inet = _denied(socket.socket, socket.AF_INET, errors={errno.EPERM})
        # Only the disposable witness is ever passed to destructive probes.
        for flags in (os.O_RDONLY | os.O_TRUNC, os.O_ACCMODE | os.O_TRUNC):
            if not _denied(os.open, witness, flags):
                return False
        return all((read, write, source_write, unix, inet, _denied(os.truncate, witness, 0)))
    return all((read, write, source_write, _denied(os.chmod, witness, 0o644), _denied(_connect)))


def _main():
    backend, raw_spec, script = sys.argv[1:]
    spec = json.loads(raw_spec)
    # The original stdout is exclusively for the launcher status and caller's
    # protocol. Redirect fd 1 before importing site or executing strategy code.
    protocol_fd = os.dup(1)
    if os.name == "nt":
        import msvcrt

        msvcrt.setmode(protocol_fd, os.O_BINARY)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    isolated = backend == "seatbelt"
    if backend == "linux":
        sys.path.insert(0, spec["agent"])
        from src.paper.sandbox._linux import _install

        isolated = _install(spec)
    if isolated:
        isolated = _probe(backend, spec)
    os.write(protocol_fd, b"isolated\n" if isolated else b"none\n")
    site.main()
    sys.path.insert(0, spec["agent"])
    sys.path.insert(0, str(Path(script).parent))
    sys.argv[:] = [script]
    runpy.run_path(script, run_name="__main__", init_globals={"sandbox_stdout_fd": protocol_fd})


if __name__ == "__main__":
    _main()
