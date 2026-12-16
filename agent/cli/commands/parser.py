"""Argparse registry assembled from command-family modules."""
from __future__ import annotations
import argparse

from cli.commands import channels_parser, connector_parser, core, data_parser, desk_parser, memory_parser
from cli.commands import portfolio_parser, provider_parser, reports, research_parser, session_parser


def build_parser() -> argparse.ArgumentParser:
    """Build the public command-line parser.

    Returns:
        Argument parser with top-level flags and all command families registered.
    """
    parser = argparse.ArgumentParser(description="Vibe-Trading CLI")
    core.register_global_arguments(parser)
    parser.add_argument("--swarm-presets", action="store_true", help="List presets for Desk (formerly swarm)")
    parser.add_argument("--swarm-inspect", metavar="PRESET", help="Inspect a Desk preset without running it")
    parser.add_argument("--swarm-run", nargs="+", metavar=("PRESET", "VARS"), help="Run a Desk preset")
    parser.add_argument("--swarm-list", action="store_true", help="List Desk runs")
    parser.add_argument("--swarm-show", metavar="RUN_ID", help="Show a Desk run")
    parser.add_argument("--swarm-cancel", metavar="RUN_ID", help="Cancel a Desk run")
    parser.add_argument("--swarm-retry", metavar="RUN_ID", help="Retry a prior Desk run")
    parser.add_argument("--swarm-resume", action="store_true", help="Keep completed tasks when retrying a Desk run")
    parser.add_argument("--sessions", action="store_true", help="List sessions")
    parser.add_argument("--session-chat", metavar="SESSION_ID", help="Continue a session chat")
    parser.add_argument("--upload", metavar="FILE_PATH", help="Upload a file")
    subparsers = parser.add_subparsers(dest="command")
    duplex = subparsers.add_parser("duplex", help="Chat while research tools run in the background")
    duplex.add_argument("--session", help="Resume a local session by ID")
    inbox = subparsers.add_parser("inbox", help="Manage research tasks, event subscriptions and an independent worker")
    inbox.add_argument("operation", choices=["status", "worker", "stop", "submit", "subscribe", "event", "steer",
                                             "approve", "cancel", "retry", "pause", "resume"])
    inbox.add_argument("payload", nargs="?", help="Task/rule ID or a JSON object for submit, subscribe or event")
    automation = subparsers.add_parser("automation", help="Inspect and control local tracking")
    automation.add_argument("operation", choices=["status", "worker", "check", "pause", "resume", "ai_on", "ai_off"])
    automation.add_argument("key", nargs="?")
    session_parser.register(subparsers)
    core.register_subcommands(subparsers)
    provider_parser.register(subparsers)
    data_parser.register(subparsers)
    channels_parser.register(subparsers)
    core.register_inspection_subcommands(subparsers)
    memory_parser.register(subparsers, core.positive_int)
    portfolio_parser.register(subparsers)
    reports.register(subparsers)
    connector_parser.register(subparsers)
    research_parser.register(subparsers)
    desk_parser.register(subparsers)
    return parser
