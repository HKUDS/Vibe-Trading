"""Parser registration for Desk preset commands."""

from __future__ import annotations

import argparse
from pathlib import Path


def register(subparsers: argparse._SubParsersAction) -> None:
    """Register the Desk command family.

    Args:
        subparsers: Top-level subcommand collection.
    """
    desk = subparsers.add_parser("desk", help="Manage Desk definitions")
    commands = desk.add_subparsers(dest="desk_command", required=True)
    import_parser = commands.add_parser("import", help="Import one Swarm YAML preset")
    import_parser.add_argument("file", type=Path, help="Path to a Swarm preset YAML file")
    commands.add_parser("migrate", help="Migrate all user Swarm presets")
    commands.add_parser("list", help="List Desk definitions")
    compose = commands.add_parser("compose", help="Build and save an editable Desk team for a task")
    compose.add_argument("--proposal", help="JSON file with seats, sections, deliver_by, adaptive and locked options")
    compose.add_argument("prompt", help="Research question and any team preferences")
