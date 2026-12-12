"""Install paper's independent Landlock and seccomp layers in the strategy child."""

import ctypes
import os
import platform
import stat
import struct
import sys
from pathlib import Path

from . import _seccomp

_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_EXECUTE, _WRITE_FILE, _READ_FILE, _READ_DIR = 1, 2, 4, 8
_REFER, _TRUNCATE, _IOCTL_DEV = 1 << 13, 1 << 14, 1 << 15
_SIGNAL_SCOPE = 1 << 1
_READ = _READ_FILE | _READ_DIR


class _Ruleset(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
        ("scoped", ctypes.c_uint64),
    ]


class _PathRule(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def _elf_loader(executable: Path) -> Path | None:
    """Read PT_INTERP from a native ELF64 interpreter without executing a loader."""
    with executable.open("rb") as handle:
        header = handle.read(64)
        if header[:6] != b"\x7fELF\x02\x01" or len(header) != 64:
            return None
        offset = struct.unpack_from("<Q", header, 32)[0]
        size, count = struct.unpack_from("<HH", header, 54)
        for index in range(count):
            handle.seek(offset + index * size)
            kind, _, start, _, _, length = struct.unpack("<IIQQQQ", handle.read(40))
            if kind == 3 and 1 < length <= 4096:  # PT_INTERP
                handle.seek(start)
                return Path(os.fsdecode(handle.read(length).rstrip(b"\0")))
    return None


def _filesystem_policy(abi: int) -> tuple[_Ruleset, int]:
    rights, size = (1 << 13) - 1, 8
    if abi >= 2:
        rights |= _REFER
    if abi >= 3:
        rights |= _TRUNCATE
    if abi >= 4:
        size = 16
    if abi >= 5:
        rights |= _IOCTL_DEV
    if abi >= 6:
        size = 24
    return _Ruleset(rights, 0, _SIGNAL_SCOPE if abi >= 6 else 0), size


def _add_path(libc, ruleset: int, path: str | Path, rights: int) -> bool:
    try:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except FileNotFoundError:
        # Optional runtime paths can be absent, e.g. an unpopulated user site.
        return True
    except OSError:
        return False
    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            rights &= _EXECUTE | _READ_FILE | _WRITE_FILE | _TRUNCATE
        return libc.syscall(_ADD_RULE, ruleset, 1, ctypes.byref(_PathRule(rights, fd)), 0) == 0
    finally:
        os.close(fd)


def _landlock(libc, abi: int, spec: dict) -> bool:
    attr, size = _filesystem_policy(abi)
    ruleset = libc.syscall(_CREATE_RULESET, ctypes.byref(attr), size, 0)
    if ruleset < 0:
        return False
    try:
        executable = Path(sys.executable).resolve()
        loader = _elf_loader(executable)
        grants = [
            *((path, _READ) for path in spec["read"]),
            (spec["agent"], _READ_DIR),
            (executable, _READ_FILE | _EXECUTE),
            *((path, attr.handled_access_fs & ~(_EXECUTE | _IOCTL_DEV)) for path in spec["write"]),
            *((path, _READ_FILE | _WRITE_FILE) for path in ("/dev/null", "/dev/urandom")),
        ]
        if loader is not None:
            grants.append((loader, _READ_FILE | _EXECUTE))
        if not all(_add_path(libc, ruleset, path, rights) for path, rights in grants):
            return False
        return libc.syscall(_RESTRICT_SELF, ruleset, 0) == 0
    except (OSError, struct.error):
        return False
    finally:
        os.close(ruleset)


def _install(spec: dict) -> bool:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    abi = libc.syscall(_CREATE_RULESET, None, 0, 1)
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        return False
    machine = platform.machine()
    if sys.byteorder != "little" or ctypes.sizeof(ctypes.c_void_p) != 8:
        machine = ""
    landlock = abi >= 1 and _landlock(libc, abi, spec)
    # Without Landlock's truncate right, install the stricter seccomp policy
    # even if this host cannot provide the filesystem layer at all.
    seccomp = _seccomp._install(libc, machine, abi if landlock else 0)
    return landlock and seccomp
