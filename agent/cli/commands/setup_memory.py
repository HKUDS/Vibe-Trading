"""CLI setup memory commands and their helpers."""
from __future__ import annotations

from cli.commands import common
from src.providers.registry import get_provider_capabilities

def _validate_api_key(api_key: str, expected_prefix: str | None) -> bool:
    """Basic API-key format validation used during interactive setup."""
    from src.providers.selection import LLM_API_KEY_PLACEHOLDERS, is_configured_secret

    from src.providers.request_guards import _validate_authorization_credential

    try:
        _validate_authorization_credential(api_key, source="API key")
    except RuntimeError:
        return False
    return is_configured_secret(api_key, LLM_API_KEY_PLACEHOLDERS) and (
        not expected_prefix or api_key.startswith(expected_prefix)
    )


def utc_today():
    from src.memory.store import utc_now

    return utc_now().date()


def _store(memory_dir: common.Optional[common.Path]):
    from src.memory.store import MemoryStore

    return MemoryStore(memory_dir)


def _kind_cell(kind: str) -> str:
    style = common._MEMORY_KIND_STYLES.get(kind, "white")
    return f"[{style}]{kind}[/{style}]"


def _not_found(name: str) -> int:
    common.console.print(f"[red]Memory not found:[/red] {common.rich_escape(name)}")
    common.console.print("[dim]Run `vibe-trading memory list` to see available names.[/dim]")
    return common.EXIT_USAGE_ERROR


def cmd_memory_list(kind: common.Optional[str] = None, *, memory_dir: common.Optional[common.Path] = None) -> int:
    """List saved notes.

    Args:
        kind: Optional note kind filter.
        memory_dir: Optional override for the memory directory.

    Returns:
        Success after listing matching notes or reporting an empty result.
    """
    store = _store(memory_dir)
    today = utc_today()
    notes = [n for n in store.notes() if kind is None or n.kind == kind]
    if not notes:
        scope = f" kind={kind}" if kind else ""
        common.console.print(f"[dim]No notes found{scope}.[/dim]")
        common.console.print(f"[dim]Profile and rules: {common.rich_escape(str(store.profile_path))} (vibe-trading memory edit profile)[/dim]")
        return common.EXIT_SUCCESS

    notes.sort(key=lambda n: n.updated_at, reverse=True)
    table = common.Table(title="Memory notes", box=common.box.SIMPLE_HEAVY, show_lines=False)
    table.add_column("Name", style="bold")
    table.add_column("Kind")
    table.add_column("Description", overflow="fold")
    table.add_column("By", style="dim")
    table.add_column("Saved", style="dim")
    for n in notes:
        saved = n.updated_at.date().isoformat() + (" [yellow]STALE[/yellow]" if n.stale(today) else "")
        table.add_row(common.rich_escape(n.name), _kind_cell(n.kind), common.rich_escape(n.description) or "—", n.source, saved)
    common.console.print(table)
    common.console.print(f"[dim]{len(notes)} note{'' if len(notes) == 1 else 's'} in {common.rich_escape(str(store.notes_dir))}[/dim]")
    return common.EXIT_SUCCESS


def cmd_memory_show(name: str, *, memory_dir: common.Optional[common.Path] = None) -> int:
    """Show a note, a thesis (by symbol) or the profile (``profile``).

    Args:
        name: Note name or file stem, a thesis symbol, or ``profile``.
        memory_dir: Optional override for the memory directory.

    Returns:
        Success after printing it, or a usage error if nothing matches.
    """
    from src.memory.theses import get_thesis

    store = _store(memory_dir)
    if name == "profile":
        common.console.print(common.rich_escape(store.profile()) or f"[dim](empty) {common.rich_escape(str(store.profile_path))}[/dim]")
        return common.EXIT_SUCCESS
    try:
        note = store.find(name)
    except ValueError as exc:
        common.console.print(f"[red]{common.rich_escape(str(exc))}[/red]")
        return common.EXIT_USAGE_ERROR
    path = note.path if note else None
    if path is None:
        thesis = get_thesis(store, name)
        path = thesis.path if thesis else None
    if path is None:
        return _not_found(name)
    common.console.print(common.Panel(f"[dim]{common.rich_escape(str(path))}[/dim]", border_style="cyan"))
    common.console.print(common.rich_escape(path.read_text(encoding="utf-8").rstrip()))
    return common.EXIT_SUCCESS


def cmd_memory_search(query: str, max_results: int = 5, *, memory_dir: common.Optional[common.Path] = None) -> int:
    """Search notes and the journal the way recall does.

    Args:
        query: Search text.
        max_results: Maximum notes and journal lines to display.
        memory_dir: Optional override for the memory directory.

    Returns:
        Success after printing matches or reporting an empty result.
    """
    from src.memory import journal
    from src.memory.recall import relevant_notes

    store = _store(memory_dir)
    notes = relevant_notes(store, query, count=max_results)
    lines = journal.search(store, query, max_results)
    if not notes and not lines:
        common.console.print(f"[dim]No matches for[/dim] [bold]{common.rich_escape(query)}[/bold]")
        return common.EXIT_SUCCESS
    if notes:
        table = common.Table(title=f"Notes: {common.rich_escape(query)}", box=common.box.SIMPLE_HEAVY, show_lines=False)
        table.add_column("Rank", style="dim", width=4)
        table.add_column("Name", style="bold")
        table.add_column("Kind")
        table.add_column("Description", overflow="fold")
        for rank, n in enumerate(notes, start=1):
            table.add_row(str(rank), common.rich_escape(n.name), _kind_cell(n.kind), common.rich_escape(n.description) or "—")
        common.console.print(table)
    if lines:
        common.console.print("[bold]Journal[/bold]")
        for line in lines:
            common.console.print(f"  {common.rich_escape(line)}")
    return common.EXIT_SUCCESS


def cmd_memory_forget(name: str, *, yes: bool = False, memory_dir: common.Optional[common.Path] = None) -> int:
    """Delete a note, including one the user wrote.

    Args:
        name: Note name or file stem.
        yes: Whether to delete without prompting.
        memory_dir: Optional override for the memory directory.

    Returns:
        Success after removal or a declined confirmation, or a usage error for an unknown note
        or unavailable confirmation input.
    """
    store = _store(memory_dir)
    try:
        note = store.find(name)
    except ValueError as exc:
        common.console.print(f"[red]{common.rich_escape(str(exc))}[/red]")
        return common.EXIT_USAGE_ERROR
    if note is None:
        return _not_found(name)
    if not yes:
        common.console.print(
            f"About to forget [bold]{common.rich_escape(note.name)}[/bold] "
            f"({_kind_cell(note.kind)}, {common.rich_escape(note.path.name)})."
        )
        try:
            proceed = common.Confirm.ask("Proceed?", default=False)
        except EOFError:
            common.console.print("[dim]No input available; use --yes for non-interactive deletes.[/dim]")
            return common.EXIT_USAGE_ERROR
        if not proceed:
            common.console.print("[dim]Aborted.[/dim]")
            return common.EXIT_SUCCESS
    store.forget(note, by_user=True)
    common.console.print(f"[green]Forgot[/green] {common.rich_escape(note.name)}")
    return common.EXIT_SUCCESS


def cmd_memory_edit(name: str, *, memory_dir: common.Optional[common.Path] = None) -> int:
    """Open the profile, a note or a thesis in ``$EDITOR``; an edited note or thesis becomes the user's.

    Args:
        name: ``profile``, a note name or file stem, or a thesis symbol.
        memory_dir: Optional override for the memory directory.

    Returns:
        Success after the editor exits, a usage error if nothing matches, or failure if the
        editor cannot be started or exits non-zero.
    """
    import shlex
    import subprocess

    from src.config.accessor import get_env_or
    from src.memory.theses import get_thesis

    store = _store(memory_dir)
    if name == "profile":
        path = store.profile_path
        if not path.exists():
            path.write_text("# About me\n\n## Rules\n\n- \n", encoding="utf-8")
    else:
        try:
            note = store.find(name)
        except ValueError as exc:
            common.console.print(f"[red]{common.rich_escape(str(exc))}[/red]")
            return common.EXIT_USAGE_ERROR
        thesis = None if note else get_thesis(store, name)
        path = note.path if note else (thesis.path if thesis else None)
        if path is None:
            return _not_found(name)
    before = path.read_bytes()
    editor = get_env_or("VISUAL", "EDITOR", "vi")
    try:
        code = subprocess.call([*shlex.split(editor), str(path)])
    except OSError as exc:
        common.console.print(f"[red]Cannot start editor {common.rich_escape(editor)}:[/red] {common.rich_escape(str(exc))}")
        return common.EXIT_RUN_FAILED
    if code != 0:
        common.console.print(f"[red]Editor exited with {code}; nothing marked.[/red]")
        return common.EXIT_RUN_FAILED
    if name != "profile" and path.exists() and path.read_bytes() != before:
        store.mark_user_owned(path)
        common.console.print(f"[green]Saved[/green] {common.rich_escape(path.name)} [dim](now yours: the agent can no longer change it)[/dim]")
    return common.EXIT_SUCCESS


def cmd_memory_theses(*, memory_dir: common.Optional[common.Path] = None) -> int:
    """List investment theses with their latest fixed-horizon review.

    Args:
        memory_dir: Optional override for the memory directory.

    Returns:
        Success after listing theses or reporting none.
    """
    from src.memory.theses import list_theses

    store = _store(memory_dir)
    theses = list_theses(store)
    if not theses:
        common.console.print("[dim]No theses yet. Ask the agent to record one (remember action=thesis).[/dim]")
        return common.EXIT_SUCCESS
    today = utc_today()
    table = common.Table(title="Theses", box=common.box.SIMPLE_HEAVY, show_lines=False)
    table.add_column("Symbol", style="bold")
    table.add_column("Opened")
    table.add_column("Entry")
    table.add_column("Status")
    table.add_column("By", style="dim")
    table.add_column("Latest review", overflow="fold")
    table.add_column("Due", style="yellow")
    for t in theses:
        due = ", ".join(f"{m}M" for m in t.due(today)) if t.status == "open" else ""
        table.add_row(
            t.symbol, t.opened_at.isoformat(), f"{t.entry_price} ({t.entry_as_of})", t.status, t.source,
            common.rich_escape(t.reviews[-1]) if t.reviews else "—", due or "—",
        )
    common.console.print(table)
    return common.EXIT_SUCCESS


def cmd_init() -> int:
    """Configure the default provider and optional data credentials interactively.

    Returns:
        Zero after saving the settings or declining to overwrite an existing configuration.
    """
    common.console.print(common.Panel("[bold cyan]Vibe-Trading setup[/bold cyan]\n[dim]Configure the default LLM provider and data tokens.[/dim]", border_style="cyan"))

    if common._INIT_ENV_PATH.exists():
        common.console.print(f"[yellow]Config already exists:[/yellow] {common._INIT_ENV_PATH}")
        if not common.Confirm.ask("Overwrite it?", default=False):
            common.console.print("[dim]Aborted.[/dim]")
            return 0

    provider_table = common.Table(title="LLM Providers", box=common.box.SIMPLE_HEAVY, show_lines=False, border_style="dim")
    provider_table.add_column("#", justify="right", style="dim", width=3)
    provider_table.add_column("Provider", style="cyan")
    provider_table.add_column("Default model", style="dim")
    provider_table.add_column("Credential", style="dim")
    for idx, option in enumerate(common._PROVIDER_CHOICES, start=1):
        credential = "OAuth" if get_provider_capabilities(str(option["provider"])).backend == "openai_codex" else "none" if option["key_env"] is None else str(option["key_env"])
        provider_table.add_row(str(idx), str(option["label"]), str(option["model"]), credential)
    common.console.print(provider_table)

    choice = common.IntPrompt.ask(
        "Provider",
        choices=[str(i) for i in range(1, len(common._PROVIDER_CHOICES) + 1)],
        default=1,
        show_choices=False,
    )
    selected = common._PROVIDER_CHOICES[choice - 1]

    provider = str(selected["provider"])
    key_env = selected["key_env"]
    base_env = str(selected["base_env"])
    default_base_url = str(selected["base_url"])
    default_model = str(selected["model"])
    key_prefix = selected["key_prefix"]

    env_values: dict[str, str] = {
        "LANGCHAIN_TEMPERATURE": "0.0",
        "LANGCHAIN_PROVIDER": provider,
        "LANGCHAIN_MODEL_NAME": default_model,
        "TIMEOUT_SECONDS": "120",
        "MAX_RETRIES": "2",
    }

    if key_env is not None:
        while True:
            api_key = common.Prompt.ask(
                f"Enter your {provider.capitalize()} API key (blank to cancel)",
                default="",
                password=True,
                show_default=False,
            ).strip()
            if not api_key:
                common.console.print("[dim]Setup cancelled. No config written.[/dim]")
                return common.EXIT_SUCCESS
            if _validate_api_key(api_key, str(key_prefix) if key_prefix is not None else None):
                env_values[str(key_env)] = api_key
                break
            common.console.print(
                "[red]Enter a valid API key.[/red]"
                + (f" Expected prefix [bold]{key_prefix}[/bold]." if key_prefix else "")
            )
    elif get_provider_capabilities(provider).backend == "openai_codex":
        common.console.print("[dim]OpenAI Codex uses ChatGPT OAuth, not an API key.[/dim]")
        common.console.print("[dim]After setup, run: vibe-trading provider login openai-codex[/dim]")
    else:
        common.console.print("[dim]Ollama does not require an API key.[/dim]")

    from src.providers.discovery import _validate_model_base_url

    env_values[base_env] = common.Prompt.ask(
        "Base URL",
        default=default_base_url,
        show_default=True,
    ).strip()

    try:
        _validate_model_base_url(env_values[base_env])
        if get_provider_capabilities(provider).backend == "openai_codex":
            from src.providers.openai_codex import validate_codex_base_url

            validate_codex_base_url(env_values[base_env])
    except ValueError as exc:
        common.console.print(f"[red]{exc}[/red] No config written.")
        return common.EXIT_USAGE_ERROR

    env_values["LANGCHAIN_MODEL_NAME"] = common.Prompt.ask(
        "Select default model",
        default=default_model,
        show_default=True,
    ).strip()

    tushare_token = common.Prompt.ask(
        "(Optional) Enter Tushare token for China A-share data",
        default="",
        show_default=False,
    ).strip()
    if tushare_token:
        env_values["TUSHARE_TOKEN"] = tushare_token

    from src.providers.settings import SettingsStore

    SettingsStore(path=common._INIT_ENV_PATH).persist(env_values, replace=True)

    next_steps = common.Table.grid(expand=True)
    next_steps.add_column(width=10, style="dim")
    next_steps.add_column(ratio=1)
    next_steps.add_row("Config", f"[cyan]{common._INIT_ENV_PATH}[/cyan]")
    next_steps.add_row("Run", "[bold]vibe-trading[/bold]")
    if get_provider_capabilities(provider).backend == "openai_codex":
        next_steps.add_row("OAuth", "[bold]vibe-trading provider login openai-codex[/bold]")
    common.console.print(common.Panel(next_steps, title="Setup complete", border_style="green", padding=(0, 1)))
    return 0


def _is_windows() -> bool:
    """True when running on a Windows-like platform (win32, including Cygwin/MSYS)."""
    return common.sys.platform == "win32"


def _resolve_node_and_npm() -> tuple[common.Optional[str], common.Optional[str]]:
    """Return ``(node_path, npm_path)`` if both are on PATH, else ``(None, None)``."""
    node = common.shutil.which("node")
    npm = common.shutil.which("npm")
    return node, npm


def _build_frontend_cmd(frontend_dir: common.Path) -> list[list[str]]:
    """Return the ordered list of subprocess invocations needed to build the frontend."""
    is_win = _is_windows()
    if is_win:
        # `npm exec --package=typescript tsc -b` is the safe form on Windows;
        # plain `npx tsc` will fetch the abandoned `tsc@2.0.4` package.
        return [
            ["npm", "install", "--no-audit", "--no-fund"],
            ["npm", "exec", "--package=typescript", "--", "tsc", "-b"],
            ["npm", "exec", "--package=vite", "--", "vite", "build"],
        ]
    return [
        ["npm", "install", "--no-audit", "--no-fund"],
        ["npm", "run", "build"],
    ]


def _run_step(
    description: str,
    cmd: list[str],
    cwd: common.Path,
) -> bool:
    """Run one subprocess step, returning True on success."""
    common.console.print(f"[dim]  {description} …[/dim]")
    try:
        result = common.subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            check=False,
        )
    except FileNotFoundError as exc:
        common.console.print(f"[red]  failed:[/red] {exc}")
        return False
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        # Show the last 20 lines to keep noise manageable.
        tail = "\n".join(err.splitlines()[-20:]) if err else "(no output)"
        common.console.print(f"[red]  {description} failed:[/red]\n{tail}")
        return False
    return True


def cmd_setup(frontend_dir: common.Path) -> int:
    """Install frontend dependencies and build the production bundle.

    Args:
        frontend_dir: Frontend project directory in which to install dependencies and run the build.

    Returns:
        Success after building, a usage error for a missing directory or tools, or failure if a
        setup step fails.
    """
    common.console.print(
        common.Panel(
            f"[bold cyan]Vibe-Trading frontend setup[/bold cyan]\n"
            f"[dim]{frontend_dir}[/dim]",
            border_style="cyan",
            padding=(0, 1),
        )
    )

    if not frontend_dir.exists():
        common.console.print(
            f"[red]Frontend directory not found:[/red] {frontend_dir}\n"
            "[dim]Pass --frontend-dir to point at a different location.[/dim]"
        )
        return common.EXIT_USAGE_ERROR

    node, npm = _resolve_node_and_npm()
    if not node or not npm:
        missing = [name for name, path_ in (("node", node), ("npm", npm)) if not path_]
        common.console.print(
            f"[red]Required tool not on PATH:[/red] {', '.join(missing)}\n"
            "[dim]Install Node.js (>= 18) from https://nodejs.org and retry.[/dim]"
        )
        return common.EXIT_USAGE_ERROR

    # Resolve npm explicitly because Windows subprocess lookup skips PATHEXT.
    npm_path = npm
    if _is_windows():
        steps = [
            [npm_path, *step[1:]] if step and step[0] == "npm" else step
            for step in _build_frontend_cmd(frontend_dir)
        ]
    else:
        steps = _build_frontend_cmd(frontend_dir)
    for step in steps:
        description = " ".join(step[:3])  # e.g. "npm install --no-audit"
        if not _run_step(description, step, frontend_dir):
            return common.EXIT_RUN_FAILED

    common.console.print(
        common.Panel(
            "[green]Frontend built.[/green]\n"
            f"  Artifacts: [cyan]{frontend_dir / 'dist'}[/cyan]\n"
            "[dim]Run [bold]vibe-trading serve[/bold] to serve everything on one port.[/dim]",
            border_style="green",
            padding=(0, 1),
        )
    )
    return common.EXIT_SUCCESS


def cmd_dev(
    backend_port: int = 8899,
    frontend_port: int = 5899,
    frontend_dir: common.Optional[common.Path] = None,
) -> int:
    """Run the API and Vite development servers under one foreground command.

    Args:
        backend_port: Port on which to start the API server.
        frontend_port: Port on which to start Vite.
        frontend_dir: Optional frontend directory, defaulting to the checkout's frontend directory.

    Returns:
        Child exit code if a child exits with an error, a usage error for missing prerequisites,
        failure on a launch error, or success on normal exit.
    """
    frontend_dir = frontend_dir or (common.AGENT_DIR.parent / "frontend")
    if not frontend_dir.exists():
        common.console.print(
            f"[red]Frontend directory not found:[/red] {frontend_dir}\n"
            "[dim]Pass --frontend-dir to point at a different location.[/dim]"
        )
        return common.EXIT_USAGE_ERROR

    # Check for local Vite so missing dependencies lead to setup instructions.
    vite_bin = frontend_dir / "node_modules" / ".bin" / ("vite.cmd" if _is_windows() else "vite")
    if not vite_bin.exists():
        common.console.print(
            common.Panel(
                f"[red]Frontend dependencies not installed.[/red]\n"
                f"  Missing: [dim]{frontend_dir / 'node_modules'}[/dim]\n\n"
                "Run this first:\n"
                "  [cyan]vibe-trading setup[/cyan]\n\n"
                "[dim]Or, to start the dev mode anyway and install on the fly,\n"
                "run [bold]vibe-trading setup[/bold] in another terminal.[/dim]",
                title="vibe-trading dev",
                border_style="red",
                padding=(0, 1),
            )
        )
        return common.EXIT_USAGE_ERROR

    node, npm = _resolve_node_and_npm()
    if not node or not npm:
        missing = [name for name, path_ in (("node", node), ("npm", npm)) if not path_]
        common.console.print(
            f"[red]Required tool not on PATH:[/red] {', '.join(missing)}\n"
            "[dim]Install Node.js (>= 18) from https://nodejs.org and retry.[/dim]"
        )
        return common.EXIT_USAGE_ERROR

    backend_cmd = [common.sys.executable, "-m", "cli", "serve", "--port", str(backend_port)]
    # Resolve npm explicitly so Windows can launch npm.cmd.
    npm_executable = npm if _is_windows() else "npm"
    frontend_cmd = [npm_executable, "run", "dev", "--", "--port", str(frontend_port)]

    common.console.print(
        common.Panel(
            f"[bold cyan]Vibe-Trading dev[/bold cyan]\n"
            f"  Backend  → [cyan]http://127.0.0.1:{backend_port}[/cyan]  "
            f"(cwd: {common.AGENT_DIR})\n"
            f"  Frontend → [cyan]http://localhost:{frontend_port}[/cyan]  "
            f"(cwd: {frontend_dir})",
            border_style="cyan",
            padding=(0, 1),
        )
    )
    common.console.print("[dim]Press Ctrl+C to stop both servers.[/dim]\n")

    children: common.List[common.subprocess.Popen] = []
    exit_code = common.EXIT_SUCCESS

    def _terminate_all() -> None:
        for child in children:
            if child.poll() is None:
                try:
                    child.terminate()
                except OSError:
                    pass

    try:
        backend = common.subprocess.Popen(backend_cmd, cwd=str(common.AGENT_DIR))
        children.append(backend)
        frontend = common.subprocess.Popen(frontend_cmd, cwd=str(frontend_dir))
        children.append(frontend)

        # Install signal handlers after tracking both children so shutdown can reach them.
        if common.threading.current_thread() is common.threading.main_thread():
            try:
                common.signal.signal(common.signal.SIGINT, lambda *_: _terminate_all())
            except (ValueError, OSError):
                pass
            try:
                common.signal.signal(common.signal.SIGTERM, lambda *_: _terminate_all())
            except (AttributeError, ValueError, OSError):
                pass

        # Wait for whichever process exits first; if it's the backend we
        # bring the frontend down too, and vice versa.
        while True:
            common.time.sleep(0.5)
            return_codes = [backend.poll(), frontend.poll()]
            if any(code is not None for code in return_codes):
                exit_code = next(
                    (code for code in return_codes if code not in (None, common.EXIT_SUCCESS)),
                    common.EXIT_SUCCESS,
                )
                break
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        common.console.print(f"[red]Failed to start development server:[/red] {exc}")
        exit_code = common.EXIT_RUN_FAILED
    finally:
        _terminate_all()
        # Give the children a brief grace period, then force-kill.
        deadline = common.time.time() + 5
        for child in children:
            remaining = max(0.0, deadline - common.time.time())
            try:
                child.wait(timeout=remaining)
            except common.subprocess.TimeoutExpired:
                try:
                    child.kill()
                except OSError:
                    pass
                try:
                    child.wait(timeout=1.0)
                except (OSError, common.subprocess.TimeoutExpired):
                    pass

    return exit_code
