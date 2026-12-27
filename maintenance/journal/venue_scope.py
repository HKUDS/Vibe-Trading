"""Read a bounded synthetic event archive. No venue connection or order operations."""

import argparse
from pathlib import Path
import sys

from . import venue_access
from .exception_cases import _read
from .strategy_card import encode
from .venue_events import combine, project


def _snapshot(root, key, *, at, **request):
    scope, bindings = venue_access._authorize(root, key, at=at, **request)
    panels = []
    for venue, expected in bindings.items():
        files = venue_access.load(root, venue, expected)
        panels.append(project(venue, files, scope))
    return combine(scope, panels)


def read(root, key, *, venues, account, month, as_of, action=venue_access.READ):
    """Always evaluate grant lifetime against the local clock, not historical as_of."""
    return _snapshot(
        root,
        key,
        at=venue_access._now(),
        venues=venues,
        account=account,
        month=month,
        action=action,
        as_of=as_of,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest="command", required=True)
    init = cmd.add_parser("init")
    init.add_argument("root", type=Path)
    init.add_argument("--venues", nargs="+", required=True)
    init.add_argument("--starts", required=True)
    init.add_argument("--expires", required=True)
    cmd.add_parser("revoke").add_argument("root", type=Path)
    query = cmd.add_parser("read")
    query.add_argument("root", type=Path)
    query.add_argument("--key", type=Path, required=True)
    query.add_argument("--venues", nargs="+", required=True)
    query.add_argument("--account", required=True)
    query.add_argument("--month", required=True)
    query.add_argument("--as-of", required=True)
    query.add_argument("--action", default=venue_access.READ)
    query.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            from .examples.scope_samples import samples

            sources = samples("index")
            if any(v not in sources for v in args.venues):
                raise ValueError("unknown venue")
            venue_access.provision(
                args.root, {v: sources[v] for v in args.venues}, starts=args.starts, expires=args.expires
            )
        elif args.command == "revoke":
            if not (args.root / "grant.json").is_file():
                raise ValueError("unknown grant")
            venue_access.revoke(args.root)
        else:
            from .scope_receipt import render

            data = read(
                args.root,
                _read(args.key),
                venues=args.venues,
                account=args.account,
                month=args.month,
                as_of=args.as_of,
                action=args.action,
            )
            if args.output.resolve().is_relative_to(args.root.resolve()):
                raise ValueError("choose an output outside the read-only archive")
            html = render(data)
            args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
            (args.output / "index.html").write_bytes(html)
            (args.output / "result.json").write_bytes(encode(data) + b"\n")
            return 0 if data["complete"] else 1
        return 0
    except PermissionError as error:
        print("denied", error, file=sys.stderr)
        return 3
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
