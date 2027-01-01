"""CLI sessions commands and their helpers."""
from __future__ import annotations

from cli.commands import common

def cmd_archive(session_id: str, archived: bool) -> int:
    """Change a stored chat's archive state offline.

    Args:
        session_id: Local conversation identifier.
        archived: Whether to archive or restore.

    Returns:
        Zero on success, one for missing or busy sessions.
    """
    from src.session.models import AttemptStatus
    from src.session.store import SessionStore

    store = SessionStore(base_dir=common.SESSIONS_DIR)
    try:
        chat = store.get_session(session_id)
    except ValueError:
        chat = None
    if chat is None:
        common.console.print("Session not found")
        return 1
    if chat.last_attempt_id:
        attempt = store.get_attempt(session_id, chat.last_attempt_id)
        if attempt and attempt.status in (AttemptStatus.PENDING, AttemptStatus.RUNNING):
            common.console.print("Session is busy")
            return 1
    store.set_archived(chat, archived)
    common.console.print(chat.status.value)
    return 0


def cmd_sessions(*, archived: bool = False) -> None:
    """List chat sessions.

    Args:
        archived: Select the archive instead of recent chats.
    """
    from src.session.store import SessionStore

    store = SessionStore(base_dir=common.SESSIONS_DIR)
    sessions = store.list_sessions(archived=archived)

    if not sessions:
        common.console.print("[dim]No sessions yet[/dim]")
        return

    table = common.Table(title="Sessions", show_lines=False)
    table.add_column("Session ID", style="cyan", no_wrap=True)
    table.add_column("Title", max_width=30)
    table.add_column("Status", width=10)
    table.add_column("Messages", width=8, justify="right")
    table.add_column("Updated", width=20)

    for s in sessions:
        messages = store.get_messages(s.session_id, limit=None)
        sc = "green" if s.status.value == "active" else "dim"
        table.add_row(
            s.session_id,
            s.title or "[dim]untitled[/dim]",
            f"[{sc}]{s.status.value}[/{sc}]",
            str(len(messages)),
            s.updated_at[:19],
        )

    common.console.print(table)


def cmd_session_chat(session_id: str, max_iter: int, project: common.Optional[str] = None) -> int:
    """Continue a session through the canonical interactive loop.

    Args:
        session_id: ID of the session to resume.
        max_iter: Maximum agent iterations per turn in the interactive loop.
        project: Research project to attach first, pinned (``--project``), or None.

    Returns:
        The interactive exit status, or a nonzero code if the session cannot be opened.
    """
    from src.session.input_rules import check_session_id
    from src.session.store import SessionStore

    try:
        check_session_id(session_id)
    except ValueError:
        common.console.print("Invalid session ID.")
        return common.EXIT_USAGE_ERROR
    store = SessionStore(base_dir=common.SESSIONS_DIR)
    session = store.get_session(session_id)

    if session is None:
        common.console.print(f"[red]Session {session_id} not found[/red]")
        return 1
    if project:
        from src.projects import ProjectRefused
        from src.projects.session import pin_offline

        try:
            pin_offline(session_id, project, common.SESSIONS_DIR)
        except (ValueError, ProjectRefused) as exc:
            common.console.print(f"[red]{exc}[/red]")
            return 1

    messages = store.get_messages(session_id, limit=None)
    common.console.print(
        common.Panel(
            f"[bold cyan]Session: {session.title or session_id}[/bold cyan]\n"
            f"[dim]History: {len(messages)} messages | Type q or /quit to exit[/dim]",
            border_style="cyan",
        )
    )

    from cli.main import _interactive_loop

    return _interactive_loop(max_iter, resume_session_id=session_id, session_store=store)


def cmd_upload(file_path: str) -> None:
    """Copy a local file into the server's uploads directory.

    Args:
        file_path: Path to the source file. Its extension is preserved in the generated upload name.
    """
    src = common.Path(file_path)
    if not src.exists():
        common.console.print(f"[red]File not found: {file_path}[/red]")
        return
    if not src.is_file():
        common.console.print(f"[red]Not a file: {file_path}[/red]")
        return

    common.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    ext = src.suffix
    dest_name = f"{common.uuid.uuid4().hex[:12]}{ext}"
    dest = common.UPLOADS_DIR / dest_name

    common.shutil.copy2(str(src), str(dest))
    common.console.print(f"[green]Uploaded:[/green] {dest}")


def cmd_migrate_sessions() -> int:
    """Convert every pre-thread session into the canonical thread log.

    A session whose files cannot be read is reported and skipped, so one malformed
    session does not leave every later one unconverted.

    Returns:
        Zero when every session was converted or already current, one when any failed.
    """
    from src.session.migration import migrate_session

    root = common.Path(common.SESSIONS_DIR)
    session_dirs = (
        [path for path in sorted(root.iterdir()) if path.is_dir() and (path / "session.json").exists()]
        if root.exists() else []
    )
    migrated, failures = 0, []
    for session_dir in session_dirs:
        try:
            migrated += migrate_session(session_dir).migrated
        except ValueError as exc:
            failures.append((session_dir.name, str(exc)))
    common.console.print(f"Migrated {migrated} of {len(session_dirs)} sessions.")
    for session_id, reason in failures:
        common.console.print(
            f"[red]Not migrated[/red] {common.rich_escape(session_id)}: {common.rich_escape(reason)}"
        )
    return 1 if failures else 0


def cmd_merge_history(primary: str, incoming: str, output: str, apply: bool) -> int:
    """Preview or write an offline merge and print a machine-readable report.

    Args:
        primary: Runtime root whose conflicting memories stay active.
        incoming: Runtime root to import.
        output: Destination for the new copy.
        apply: Whether to write the copy.

    Returns:
        Zero on success, one on an unsafe or failed merge.
    """
    import json
    from pathlib import Path

    from src.product.history_merge import merge_history

    try:
        report = merge_history(Path(primary), Path(incoming), Path(output), dry_run=not apply)
    except (OSError, ValueError) as exc:
        report = {"ready": False, "created": False, "error": str(exc)}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ready"] else 1
