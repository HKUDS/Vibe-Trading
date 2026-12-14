"""Parser registration for Desk preset commands."""

from __future__ import annotations

import argparse
from pathlib import Path


def register(subparsers: argparse._SubParsersAction) -> None:
    """Register the Desk command family.

    Args:
        subparsers: Top-level subcommand collection.
    """
    desk = subparsers.add_parser("desk", help="Run Desk research and manage definitions")
    commands = desk.add_subparsers(dest="desk_command", required=True)
    import_parser = commands.add_parser("import", help="Import one Swarm YAML preset")
    import_parser.add_argument("file", type=Path, help="Path to a Swarm preset YAML file")
    commands.add_parser("migrate", help="Migrate all user Swarm presets")
    commands.add_parser("list", help="List Desk definitions")
    compose = commands.add_parser("compose", help="Build and save an editable Desk team for a task")
    compose.add_argument("--proposal", help="JSON file with seats, sections, deliver_by, adaptive and locked options")
    compose.add_argument("prompt", help="Research question and any team preferences")
    commands.add_parser("presets", help="Describe available Desk presets")
    commands.add_parser("runs", help="List research runs")
    run = commands.add_parser("run", help="Run a Desk definition and print the report")
    run.add_argument("preset", help="Preset name or definition ID")
    run.add_argument("variables", nargs="?", help="JSON object of definition inputs")
    inspect = commands.add_parser("inspect", help="Show Desk inputs and roles")
    inspect.add_argument("preset", help="Preset name or definition ID")
    for action, help_text in (("show", "Show a research run"), ("cancel", "Cancel a research run")):
        command = commands.add_parser(action, help=help_text)
        command.add_argument("run_id", help="Research run ID")
    retry = commands.add_parser("retry", help="Retry a Desk run")
    retry.add_argument("run_id", help="Research run ID")
    retry.add_argument("--resume", action="store_true", help="Reuse verified checkpoints")
