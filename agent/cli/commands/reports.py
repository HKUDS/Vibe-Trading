"""Local reads of the same results and configuration as the web client."""

import json
import os
from pathlib import Path
import sys


def register(subparsers):
    """Add local report reads and setup diagnostics.

    Args:
        subparsers: CLI command registry.
    """
    subparsers.add_parser("setup-status", help="Check local configuration without contacting external services")
    parser = subparsers.add_parser("reports", help="List published reports or export one pinned result")
    parser.add_argument(
        "--source", choices=("agent", "desk", "backtest", "portfolio", "research", "review"), help="Limit results to a source"
    )
    parser.add_argument("--limit", type=int, default=30, help="Results per page (1 to 100)")
    parser.add_argument("--offset", type=int, default=0, help="Matching results to skip")
    parser.add_argument("--search", default="", help="Find by ID, symbol or title")
    parser.add_argument("--id", help="Resource ID from the catalog")
    parser.add_argument("--variant", default="", help="Child backtest identifier")
    parser.add_argument("--version", help="Version from the same row")
    parser.add_argument("--part", help="One of the row's parts")
    parser.add_argument("--output", type=Path, help="New file to create, never overwritten")


def execute(args):
    """Read local results and optionally create a new export file.

    Args:
        args: Parsed arguments.

    Returns:
        Zero on success, nonzero for invalid arguments or unavailable resources.
    """
    if args.command == "setup-status":
        from src.setup_status import inspect_setup

        print(json.dumps(inspect_setup()))
        return 0
    from src.reports import catalog

    if any((args.id, args.variant, args.version, args.part, args.output)):
        if not all((args.source, args.id, args.version, args.part, args.output)):
            print("Use --source, --id, --version, --part and --output from one report.", file=sys.stderr)
            return 2
        try:
            data, _, _ = catalog.export(args.source, args.id, args.version, args.part, variant=args.variant)
            with open(args.output, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
                f.write(data)
        except FileExistsError:
            print("Choose a new output file.", file=sys.stderr)
            return 1
        except (ValueError, OSError, TypeError, KeyError):
            print("Cannot export this version. Refresh reports and check the destination.", file=sys.stderr)
            return 1
        return 0
    if not 1 <= args.limit <= 100 or args.offset < 0:
        print("Use --limit 1 to 100 and a nonnegative --offset.", file=sys.stderr)
        return 2
    print(
        json.dumps(
            catalog.catalog(
                source=args.source, limit=args.limit, offset=args.offset, search=args.search, reuse_index=False,
            ),
            ensure_ascii=False,
            allow_nan=False,
        )
    )
    return 0
