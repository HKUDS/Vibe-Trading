"""Memory command parser registration."""
from __future__ import annotations
import argparse

def register(subparsers: argparse._SubParsersAction, positive_int) -> None:
    """Register commands for inspecting and editing cross-session memory.

    Args:
        subparsers: Parent subparser collection for the memory command.
        positive_int: Argument converter that validates a positive search result limit.
    """
    from src.memory.store import KINDS
    memory_parser = subparsers.add_parser("memory", help="Inspect and edit cross-session memory")
    memory_subparsers = memory_parser.add_subparsers(dest="memory_command")
    memory_list_parser = memory_subparsers.add_parser("list", help="List notes")
    memory_list_parser.add_argument("--kind", dest="memory_kind", choices=KINDS, help="Filter by note kind")
    memory_show_parser = memory_subparsers.add_parser("show", help="Show a note, a thesis (by symbol) or `profile`")
    memory_show_parser.add_argument("name", help="Note name, thesis symbol or `profile`")
    memory_search_parser = memory_subparsers.add_parser("search", help="Search notes and the journal")
    memory_search_parser.add_argument("query", help="Search text")
    memory_search_parser.add_argument("--limit", dest="memory_limit", type=positive_int, default=5, help="Maximum matches (default: 5)")
    memory_forget_parser = memory_subparsers.add_parser("forget", help="Delete a note")
    memory_forget_parser.add_argument("name", help="Note name or filename stem")
    memory_forget_parser.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")
    memory_edit_parser = memory_subparsers.add_parser("edit", help="Edit `profile`, a note or a thesis in $EDITOR")
    memory_edit_parser.add_argument("name", help="`profile`, a note name or a thesis symbol")
    memory_subparsers.add_parser("theses", help="List investment theses and their reviews")
