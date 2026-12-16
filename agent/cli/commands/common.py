'Shared CLI paths, exit codes and presentation dependencies.'
from __future__ import annotations
import argparse as argparse
import csv as csv
import json as json
import os as os
import re as re
import shutil as shutil
import signal as signal
import subprocess as subprocess
import sys as sys
import threading as threading
import time as time
import uuid as uuid
from datetime import datetime as datetime
from pathlib import Path as Path
from typing import TYPE_CHECKING as TYPE_CHECKING, Any as Any, Dict as Dict, List as List, Optional as Optional
import warnings as warnings
from rich import box as box
from rich.columns import Columns as Columns
from rich.live import Live as Live
from rich.markup import escape as rich_escape  # noqa: F401 - shared rendering dependency
from rich.panel import Panel as Panel
from rich.prompt import Confirm as Confirm, IntPrompt as IntPrompt, Prompt as Prompt
from rich.syntax import Syntax as Syntax
from rich.table import Table as Table
from rich.text import Text as Text
from cli.theme import get_console as get_console
from src.config.accessor import get_env_config as get_env_config, reset_env_config as reset_env_config
from src.config.paths import get_runs_dir as get_runs_dir, get_sessions_dir as get_sessions_dir, get_swarm_runs_dir as get_swarm_runs_dir, get_uploads_dir as get_uploads_dir
from cli._version import __version__ as _VERSION  # noqa: F401 - command version
from src.providers.registry import setup_choices as setup_choices
from src.config.dotenv import render_env as _render_env_content  # noqa: F401 - setup dependency
from src.memory.store import KINDS as MEMORY_KINDS
for _s in ('stdout', 'stderr'):
    _r = getattr(getattr(sys, _s, None), 'reconfigure', None)
    if callable(_r):
        _r(encoding='utf-8', errors='replace')
console = get_console()
AGENT_DIR = Path(__file__).resolve().parents[2]
RUNS_DIR = get_runs_dir()
SWARM_DIR = get_swarm_runs_dir()
SESSIONS_DIR = get_sessions_dir()
UPLOADS_DIR = get_uploads_dir()
EXIT_SUCCESS = 0
EXIT_RUN_FAILED = 1
EXIT_USAGE_ERROR = 2
_PORTFOLIO_CLI_MAX_HOLDINGS = 25
RICH_TAG_PATTERN = re.compile('\\[/?[^\\]]+\\]')
SWARM_RUN_USAGE = 'desk run PRESET \'{"k":"v"}\''
SWARM_RUN_VARS_PREVIEW_CHARS = 80
if TYPE_CHECKING:
    from src.agent.runtime import AgentRuntime as AgentRuntime
_AGENT_STYLES = ['cyan', 'magenta', 'green', 'yellow', 'blue', 'bright_red', 'bright_cyan', 'bright_magenta']
_agent_color_map: dict[str, str] = {}
_INIT_ENV_PATH = Path.home() / '.vibe-trading' / '.env'
_PROVIDER_CHOICES = setup_choices()
_MEMORY_KIND_STYLES = {'preference': 'cyan', 'rule': 'yellow', 'fact': 'magenta', 'view': 'blue', 'context': 'green'}
assert set(_MEMORY_KIND_STYLES) == set(MEMORY_KINDS), f'KINDS vs _MEMORY_KIND_STYLES drift: kinds={sorted(MEMORY_KINDS)}, styles={sorted(_MEMORY_KIND_STYLES)}'

#: Lock owner for one-shot session commands (/fork, /compact) in the CLI.
CLI_SESSION_COMMAND_OWNER = "the CLI session command"


def run_with_session_service(store: Any, operation: Any) -> Any:
    """Run one operation on a session service that owns the sessions directory.

    Constructing a session service reconciles every pending or running turn on
    disk as interrupted, which is only valid for the single live owner of the
    directory. The CLI therefore claims the directory first, so a running
    ``vibe-trading serve`` refuses the command instead of losing its live turns.

    Args:
        store: Session store rooted at the sessions directory.
        operation: Callable taking the service and returning the result.

    Returns:
        Whatever ``operation`` returns.

    Raises:
        SessionsDirInUseError: If another process or owner serves the directory.
    """
    from src.session.events import EventBus
    from src.session.runtime_lock import claim_sessions_dir, release_sessions_dir
    from src.session.service import SessionService

    claim_sessions_dir(store.base_dir, CLI_SESSION_COMMAND_OWNER)
    try:
        service = SessionService(
            policy=_tool_policy(), store=store, event_bus=EventBus(), runs_dir=get_runs_dir()
        )
        return operation(service)
    finally:
        release_sessions_dir(store.base_dir, CLI_SESSION_COMMAND_OWNER)


def _tool_policy() -> Any:
    """Return the tool policy configured for this process."""
    from src.product.tool_policy import ToolPolicy

    return ToolPolicy.from_config(get_env_config())


def queue_prompt(ctx: Any, prompt: str) -> bool:
    """Queue a prompt for the next interactive turn.

    Args:
        ctx: Interactive command context, if available.
        prompt: User request for the next turn.

    Returns:
        Whether the context accepted the request.
    """
    if ctx is None or not hasattr(ctx, "pending_prompt"):
        return False
    try:
        ctx.pending_prompt = prompt
        return True
    except Exception:  # noqa: BLE001 — never crash the slash dispatch
        return False


def _dispatch_slash(group, handlers, ctx, command, *args) -> int:
    handler = handlers.get(command)
    if handler is None:
        get_console().print(Text(f"Unknown {group} command: /{command}", style="bold red"))
        return 1
    return handler(ctx, *args)
