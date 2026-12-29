"""Keep Agent shell computations in their host-assigned run.

The preflight prevents accidental broad searches. Filesystem enforcement for
scripts and child processes uses the same OS backends as other workspaces.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path

from src.tools.path_utils import safe_path
from src.tools.sandbox import SandboxSettings

# The host supplies this independently of the model's arguments.
active_run: ContextVar[str | None] = ContextVar("active_shell_run", default=None)
_SCOPE = (
    "Use files in this run only. Do not inspect other runs, parent directories or host files. "
    "For prior evidence use the project or report tools. For a tool error check its schema or skill."
)


def _preflight(command: str, workspace: Path) -> None:
    # Reject explicit outside targets before launching even a read-only search.
    # Commands and Python snippets are not sandboxed by token matching.
    # A Python heredoc is code, not a sequence of shell paths. Leave its
    # filesystem checks to the native boundary rather than rejecting division.
    header, _, body = command.partition("\n")
    marker = re.search(r"""<<-?\s*['"]?(\w+)['"]?\s*$""", header)
    if body and marker and re.match(r"^\s*(?:\S*/)?python[.\d]*\s", header):
        tail = body.splitlines()
        end = next((i for i, line in enumerate(tail) if line.strip() == marker[1]), len(tail))
        command = "\n".join([header, *tail[end + 1 :]])
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    for token in lexer:
        path = token.partition("=")[2] if "=" in token else token
        if path in {"/dev/null", sys.executable, "/bin/sh", "/bin/bash"}:
            continue
        if path.startswith(("~", "$HOME", "${HOME}", "$OLDPWD", "${OLDPWD}")):
            raise ValueError(_SCOPE)
        if re.search(r"(^|[/\\])\.\.([/\\]|$)", path):
            raise ValueError(_SCOPE)
        if path.startswith(("/", "\\")) or (
            len(path) < 1024 and ("/" in path or "\\" in path or (workspace / path).is_symlink())
        ):
            try:
                safe_path(path, workspace)
            except (OSError, ValueError, RuntimeError):
                raise ValueError(_SCOPE) from None


def scoped_settings(settings: SandboxSettings, command: str, requested: str | None) -> SandboxSettings:
    """Bind a foreground or background shell without changing shared settings.

    Args:
        settings: Registry sandbox policy.
        command: Policy-screened shell source.
        requested: Working directory from tool arguments.

    Returns:
        Existing settings for non-Agent and pinned node calls, otherwise a run sandbox.

    Raises:
        ValueError: The directory or command requests access outside the run.
    """
    bound = active_run.get()
    if not bound or settings.workspace is not None:
        return settings
    workspace = Path(bound).resolve(strict=True)
    if (
        not workspace.is_dir()
        or workspace == workspace.parent
        or (requested and Path(requested).resolve() != workspace)
    ):
        raise ValueError(_SCOPE)
    _preflight(command, workspace)
    # Never change an explicitly enabled sandbox's network or fail-closed policy.
    # macOS and Linux require a working native backend. Unsupported systems
    # retain the host policy and report unconfined operation.
    mode = "required" if sys.platform in {"darwin", "linux"} else "auto"
    return replace(
        settings, research=True, swarm_mode=mode, network=settings.network if settings.enabled else True
    ).for_workspace(workspace)


def shell_environment(settings: SandboxSettings) -> dict[str, str] | None:
    """Build the narrow process environment for a run-scoped shell.

    Args:
        settings: Workspace settings captured before process creation.

    Returns:
        Process variables without host credentials, or inherited defaults outside Agent runs.
    """
    if not settings.research:
        return None
    keys = {"PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keys}
    # The sandbox grants the running Python environment. A desktop launch may
    # otherwise pick an unrelated interpreter from the user's shell PATH.
    if sys.executable and sys.platform in {"darwin", "linux"}:
        bindir = str(Path(sys.executable).parent)
        env["PATH"] = os.pathsep.join(filter(None, (bindir, env.get("PATH"))))
    root = str(settings.workspace)
    env.update(
        HOME=root,
        USERPROFILE=root,
        TMPDIR=root,
        TEMP=root,
        TMP=root,
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=str(Path(__file__).resolve().parents[2]),
    )
    return env
