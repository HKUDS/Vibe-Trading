"""Classic BPF policies for the native Linux x86-64 and AArch64 syscall ABIs."""

import ctypes

# Linux v6.17: arch/x86/entry/syscalls/syscall_64.tbl and scripts/syscall.tbl
# (the arm64 table). socketcall exists only in compat ABIs, rejected by AUDIT_ARCH.
_MAX_SYSCALL = 469
_COMMON_DENIED = (425, 426, 427, 452, 463, 466, 469)
_X86_64_DENIED = (
    41,  # socket
    29, 30, 31, 64, 65, 66, 67, 68, 69, 70, 71, 220,  # SysV IPC
    248, 249, 250,  # keyrings
    90, 91, 92, 93, 94, 132, 235, 260, 261, 268, 280,  # modes, owners, timestamps
    188, 189, 190, 197, 198, 199,  # extended attributes
)
_AARCH64_DENIED = (
    198,  # socket
    186, 187, 188, 189, 190, 191, 192, 193, 194, 195, 196, 197,  # SysV IPC
    217, 218, 219,  # keyrings
    52, 53, 54, 55, 88,  # modes, owners, timestamps
    5, 6, 7, 14, 15, 16,  # extended attributes
)

_LD_WORD = 0x20
_JEQ = 0x15
_JGT = 0x25
_JSET = 0x45
_AND = 0x54
_RET = 0x06
_ALLOW = 0x7FFF0000
_ERRNO = 0x00050000
_DENY = _ERRNO | 1  # Linux EPERM
_ENOSYS = _ERRNO | 38  # Linux ENOSYS
_NR, _ARCH, _ARG1, _ARG2 = 0, 4, 24, 32
_X32_BIT = 0x40000000
_O_ACCMODE, _O_TRUNC = 3, 0o1000
_SOCK_STREAM, _SOCK_NONBLOCK, _SOCK_CLOEXEC = 1, 0o4000, 0o2000000
# TIOCSTI, TIOCLINUX, FS_IOC_SETFLAGS and FS_IOC_FSSETXATTR (LP64).
_DENIED_IOCTLS = (0x5412, 0x541C, 0x40086602, 0x401C5820)


class _Instruction(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_uint16),
        ("jump_true", ctypes.c_ubyte),
        ("jump_false", ctypes.c_ubyte),
        ("value", ctypes.c_uint32),
    ]


class _Program(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ushort), ("instructions", ctypes.POINTER(_Instruction))]


def _filter(machine: str, abi: int) -> list[tuple[int, int, int, int]]:
    if machine == "x86_64":
        arch, ioctl, socketpair, truncate = 0xC000003E, 16, 53, 76
        opens = ((2, _ARG1), (257, _ARG2))
        denied = _X86_64_DENIED
    elif machine == "aarch64":
        arch, ioctl, socketpair, truncate = 0xC00000B7, 29, 199, 45
        opens = ((56, _ARG2),)
        denied = _AARCH64_DENIED
    else:
        raise ValueError(f"Unsupported seccomp architecture: {machine}")

    code = [
        (_LD_WORD, 0, 0, _ARCH),
        (_JEQ, 1, 0, arch),
        (_RET, 0, 0, _DENY),
        (_LD_WORD, 0, 0, _NR),
    ]
    if machine == "x86_64":
        code.extend([(_JSET, 0, 1, _X32_BIT), (_RET, 0, 0, _DENY)])
    code.extend([(_JGT, 0, 1, _MAX_SYSCALL), (_RET, 0, 0, _ENOSYS)])
    code.extend([(_JEQ, 0, 1, 437), (_RET, 0, 0, _ENOSYS)])  # openat2
    for syscall in (*denied, *_COMMON_DENIED):
        code.extend([(_JEQ, 0, 1, syscall), (_RET, 0, 0, _DENY)])

    # Argument branches return directly so the accumulator always holds nr on
    # the fallthrough to the next syscall check.
    ioctl_policy = [(_LD_WORD, 0, 0, _ARG1)]
    for request in _DENIED_IOCTLS:
        ioctl_policy.extend([(_JEQ, 0, 1, request), (_RET, 0, 0, _DENY)])
    ioctl_policy.append((_RET, 0, 0, _ALLOW))
    code.extend([(_JEQ, 0, len(ioctl_policy), ioctl), *ioctl_policy])
    code.extend([
        (_JEQ, 0, 5, socketpair),
        (_LD_WORD, 0, 0, _ARG1),
        (_AND, 0, 0, ~(_SOCK_CLOEXEC | _SOCK_NONBLOCK) & 0xFFFFFFFF),
        (_JEQ, 1, 0, _SOCK_STREAM),
        (_RET, 0, 0, _DENY),
        (_RET, 0, 0, _ALLOW),
    ])

    if abi < 3:
        code.extend([(_JEQ, 0, 1, truncate), (_RET, 0, 0, _DENY)])
        for syscall, flags_offset in opens:
            code.extend([
                (_JEQ, 0, 7, syscall),
                (_LD_WORD, 0, 0, flags_offset),
                (_AND, 0, 0, _O_ACCMODE | _O_TRUNC),
                (_JEQ, 0, 1, _O_TRUNC),
                (_RET, 0, 0, _DENY),
                (_JEQ, 0, 1, _O_ACCMODE | _O_TRUNC),
                (_RET, 0, 0, _DENY),
                (_RET, 0, 0, _ALLOW),
            ])
    code.append((_RET, 0, 0, _ALLOW))
    return code


def _install(libc: ctypes.CDLL, machine: str, abi: int) -> bool:
    try:
        code = _filter(machine, abi)
    except ValueError:
        return False
    instructions = (_Instruction * len(code))(*(_Instruction(*entry) for entry in code))
    program = _Program(len(code), instructions)
    # PR_SET_SECCOMP, SECCOMP_MODE_FILTER. PR_SET_NO_NEW_PRIVS was installed by the launcher.
    return libc.prctl(22, 2, ctypes.byref(program), 0, 0) == 0
