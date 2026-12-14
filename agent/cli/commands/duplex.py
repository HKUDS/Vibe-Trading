"""Live terminal client for the same single-owner session runtime as Web."""

import asyncio
import re
import sys

from cli.commands import common
from src.session.input_rules import MAX_MESSAGE_CHARS
from src.session.models import SessionBusyError
from src.session.pending_inputs import PendingInputLimitError
from src.session.store import SessionStore


def run(session_id: str | None) -> int:
    """Serve an interactive, non-shell conversation on this terminal.

    Args:
        session_id: Existing session ID or None to start one.

    Returns:
        An exit code, including a diagnostic for an unavailable session store.
    """
    from src.session.runtime_lock import SessionsDirInUseError

    if session_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
        print("Invalid session ID", file=sys.stderr)
        return 2
    store = SessionStore(base_dir=common.SESSIONS_DIR)
    try:
        return common.run_with_session_service(store, lambda service: asyncio.run(_chat(service, session_id)))
    except SessionsDirInUseError:
        print("Another host owns these sessions. Continue in its Web chat or stop that host first.", file=sys.stderr)
        return 1


async def _chat(service, session_id):
    from prompt_toolkit import PromptSession
    from prompt_toolkit.patch_stdout import patch_stdout
    from cli.main import _is_halt_turn, _trip_halt_from_repl

    session = service.get_session(session_id) if session_id else service.create_session()
    if not session:
        print("Session not found. Run vibe-trading sessions to list sessions.", file=sys.stderr)
        return 1
    sid = session.session_id
    service.event_bus.set_loop(asyncio.get_running_loop())

    def display(event):
        if event.session_id != sid:
            return
        data = event.data
        if event.event_type == "background.started":
            print(f"[background] {data['task_id']} {data['tool']}", flush=True)
        elif event.event_type == "background.completed":
            print(f"[{data['status']}] {data['task_id']}", flush=True)
        elif event.event_type in {"run.completed", "run.failed", "run.cancelled"}:
            print(data.get("summary") or data.get("error") or data["status"], flush=True)

    service.event_bus.add_listener(display)
    print(f"Session {sid} · /jobs · /cancel [task_id] · /quit", flush=True)
    prompt = PromptSession() if sys.stdin.isatty() else None
    try:
        with patch_stdout():
            while True:
                try:
                    text = (await prompt.prompt_async("> ") if prompt else await asyncio.to_thread(input)).strip()
                except EOFError:
                    break
                except KeyboardInterrupt:
                    service.cancel_current(sid)
                    continue
                if not text:
                    continue
                command, _, arg = text.partition(" ")
                if command == "/quit":
                    break
                if command.lower() in {"/halt", "/stop"} or _is_halt_turn(text):
                    _trip_halt_from_repl(common.console, reason="duplex terminal halt")
                elif command == "/cancel":
                    accepted = (
                        service.cancel_background(sid, arg.strip()) if arg.strip() else service.cancel_current(sid)
                    )
                    print("Cancellation requested" if accepted else "No active task")
                elif command == "/jobs":
                    for job in service.background_tasks(sid):
                        print(job["task_id"], job["tool"], job["status"])
                elif command.startswith("/"):
                    print("Available commands: /jobs · /cancel [task_id] · /quit")
                elif len(text) > MAX_MESSAGE_CHARS:
                    print(f"Shorten the message to {MAX_MESSAGE_CHARS} characters.")
                else:
                    try:
                        receipt = await service.send_message(sid, text, queue_if_busy=True)
                        if receipt.get("status") == "queued":
                            print(f"Queued · {receipt['position']}")
                    except (SessionBusyError, PendingInputLimitError, ValueError) as exc:
                        print(str(exc))
    finally:
        service.event_bus.remove_listener(display)
        await asyncio.to_thread(service.shutdown)
    return 0
