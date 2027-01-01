"""Session-related global option registration."""
from __future__ import annotations
import argparse

def register(subparsers: argparse._SubParsersAction) -> None:
    """Register session maintenance commands.

    Args:
        subparsers: Parent subparser collection for the sessions command.
    """
    sessions = subparsers.add_parser("sessions", help="Manage chat sessions")
    commands = sessions.add_subparsers(dest="sessions_command")
    commands.add_parser("archived", help="List archived chats")
    for action in ("archive", "restore"):
        command = commands.add_parser(action, help=f"{action.capitalize()} an idle chat offline")
        command.add_argument("session_id", help="Chat session ID")
    commands.add_parser("migrate", help="Migrate pre-thread sessions")
    merge = commands.add_parser("merge", help="Preview a merge of two offline runtime histories")
    merge.add_argument("primary", help="Primary runtime root (wins conflicting memories)")
    merge.add_argument("incoming", help="Second runtime root")
    merge.add_argument("--output", required=True, help="New directory outside both inputs")
    merge.add_argument("--apply", action="store_true", help="Create the merged copy after validation")
