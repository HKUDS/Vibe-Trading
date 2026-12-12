"""Pin the BPF policy independently of the test runner's kernel and CPU."""

import struct

import pytest

from src.paper.sandbox._seccomp import _filter

ALLOW, EPERM, ENOSYS = 0x7FFF0000, 0x00050001, 0x00050026

# Expected Linux UAPI inputs, independent of the production tables and compiler.
X86, ARM = 0xC000003E, 0xC00000B7
ARCHES = [
    ("x86_64", X86, 16, 53, 76, ((2, 1), (257, 2))),
    ("aarch64", ARM, 29, 199, 45, ((56, 2),)),
]
SYSCALLS = [
    ("socket", 41, 198),
    ("io_uring_setup", 425, 425), ("io_uring_enter", 426, 426), ("io_uring_register", 427, 427),
    ("chmod", 90, None), ("fchmod", 91, 52), ("fchmodat", 268, 53), ("fchmodat2", 452, 452),
    ("chown", 92, None), ("fchown", 93, 55), ("fchownat", 260, 54), ("lchown", 94, None),
    ("utime", 132, None), ("utimes", 235, None), ("futimesat", 261, None), ("utimensat", 280, 88),
    ("setxattr", 188, 5), ("lsetxattr", 189, 6), ("fsetxattr", 190, 7), ("setxattrat", 463, 463),
    ("removexattr", 197, 14), ("lremovexattr", 198, 15), ("fremovexattr", 199, 16),
    ("removexattrat", 466, 466), ("file_setattr", 469, 469),
    ("shmget", 29, 194), ("shmat", 30, 196), ("shmctl", 31, 195), ("shmdt", 67, 197),
    ("semget", 64, 190), ("semop", 65, 193), ("semctl", 66, 191), ("semtimedop", 220, 192),
    ("msgget", 68, 186), ("msgsnd", 69, 189), ("msgrcv", 70, 188), ("msgctl", 71, 187),
    ("add_key", 248, 217), ("request_key", 249, 218), ("keyctl", 250, 219),
    ("openat2", 437, 437),
]


def _evaluate(program, arch, nr, args):
    data = struct.pack("<IIQ6Q", nr, arch, 0, *args, *([0] * (6 - len(args))))
    accumulator = pc = 0
    while True:
        opcode, jt, jf, value = program[pc]
        if opcode == 0x20:
            accumulator = struct.unpack_from("<I", data, value)[0]
        elif opcode == 0x54:
            accumulator &= value
        elif opcode == 0x06:
            return value, pc
        else:
            branch = {
                0x15: accumulator == value,
                0x25: accumulator > value,
                0x45: bool(accumulator & value),
            }[opcode]
            pc += jt if branch else jf
        pc += 1


def _assert_guard(program, arch, nr, args, expected):
    result, guard = _evaluate(program, arch, nr, args)
    assert result == expected
    # Remove the decision reached by this input, keeping all jump offsets fixed.
    mutant = program.copy()
    mutant[guard] = (0x06, 0, 0, ALLOW)
    assert _evaluate(mutant, arch, nr, args)[0] != expected


@pytest.mark.parametrize("label,x86,arm", SYSCALLS, ids=[entry[0] for entry in SYSCALLS])
def test_each_denied_linux_syscall(label, x86, arm):
    """Check each v6.17 native syscall against its own BPF decision.

    Args:
        label: Linux syscall name, also used as the pytest case ID.
        x86: Native x86-64 number, or None when unavailable.
        arm: Native arm64 number, or None when unavailable.
    """
    expected = ENOSYS if label == "openat2" else EPERM
    for (machine, arch, *_), syscall in zip(ARCHES, (x86, arm)):
        if syscall is not None:
            _assert_guard(_filter(machine, 6), arch, syscall, (), expected)


@pytest.mark.parametrize("machine,arch,ioctl,socketpair,truncate,opens", ARCHES)
def test_linux_bpf_arguments_and_architecture(machine, arch, ioctl, socketpair, truncate, opens):
    """Check architecture, argument guards, older ABIs, and adjacent allowed cases.

    Args:
        machine: Architecture name expected by the compiler.
        arch: Native audit architecture number.
        ioctl: Native ioctl syscall number.
        socketpair: Native socketpair syscall number.
        truncate: Native truncate syscall number.
        opens: Native open syscalls and their flag argument positions.
    """
    program = _filter(machine, 6)
    harmless = 39 if machine == "x86_64" else 172  # getpid
    assert _evaluate(program, arch, harmless, ())[0] == ALLOW
    assert _evaluate(program, arch, 468, ())[0] == ALLOW  # file_getattr
    _assert_guard(program, arch, 470, (), ENOSYS)
    _assert_guard(program, 0x40000003, 102, (), EPERM)  # i386 socketcall
    _assert_guard(program, 0x40000028, 1, (), EPERM)  # AArch32 compat
    if machine == "x86_64":
        _assert_guard(program, arch, 0x40000000 | harmless, (), EPERM)
        assert _evaluate(program, arch, 102, ())[0] == ALLOW  # native getuid
    for request in (0x5412, 0x541C, 0x40086602, 0x401C5820):
        _assert_guard(program, arch, ioctl, (0, request), EPERM)
    assert _evaluate(program, arch, ioctl, (0, 0x5413))[0] == ALLOW  # TIOCGWINSZ
    for flags in (0, 0o4000, 0o2000000, 0o2004000):
        assert _evaluate(program, arch, socketpair, (1, 1 | flags))[0] == ALLOW
        for socket_type in (2, 3, 5):  # DGRAM, RAW, SEQPACKET
            _assert_guard(program, arch, socketpair, (1, socket_type | flags), EPERM)

    for abi in (0, 1, 2):
        old = _filter(machine, abi)
        _assert_guard(old, arch, truncate, (), EPERM)
        for nr, flags_position in opens:
            prefix = (0,) * flags_position
            for status_flags in (0, 0o2000000):
                for access_mode in (0, 3):
                    args = (*prefix, 0o1000 | access_mode | status_flags)
                    _assert_guard(old, arch, nr, args, EPERM)
                    assert _evaluate(program, arch, nr, args)[0] == ALLOW
                for flags in (0, 1, 2, 0o1001, 0o1002):
                    assert _evaluate(old, arch, nr, (*prefix, flags | status_flags))[0] == ALLOW
    assert _evaluate(program, arch, truncate, ())[0] == ALLOW
