"""Local CLI handlers for Desk definitions and migration reports."""

from __future__ import annotations

from argparse import Namespace

import yaml

from cli.commands import common, execution, swarm_runtime


def dispatch(args: Namespace) -> int:
    """Dispatch a parsed Desk command and print its local result.

    Args:
        args: Parsed Desk command and arguments.

    Returns:
        Zero on success, one when a migration needs review or fails.
    """
    command = args.desk_command
    if command == "run":
        result = swarm_runtime.cmd_swarm_run_live(args.preset, args.variables)
    elif command == "retry":
        result = swarm_runtime.cmd_swarm_retry_live(args.run_id, resume=args.resume)
    elif command == "presets":
        result = swarm_runtime.cmd_swarm_presets()
    elif command == "inspect":
        result = swarm_runtime.cmd_swarm_inspect(args.preset)
    elif command == "runs":
        result = swarm_runtime.cmd_swarm_list()
    elif command == "show":
        result = swarm_runtime.cmd_swarm_show(args.run_id)
    elif command == "cancel":
        result = swarm_runtime.cmd_swarm_cancel(args.run_id)
    else:
        return _definitions(args)
    return execution._coerce_exit_code(result)


def dispatch_alias(args: Namespace) -> int | None:
    """Translate historical flags without changing their precedence or syntax.

    Args:
        args: Parsed top-level CLI options.

    Returns:
        Desk exit status or None when no historical flag was given.
    """
    if args.swarm_presets:
        return dispatch(Namespace(desk_command="presets"))
    if args.swarm_inspect:
        return dispatch(Namespace(desk_command="inspect", preset=args.swarm_inspect))
    if args.swarm_run:
        parsed = swarm_runtime._parse_swarm_run_args(args.swarm_run)
        if parsed is None:
            return common.EXIT_USAGE_ERROR
        return dispatch(Namespace(desk_command="run", preset=parsed[0], variables=parsed[1]))
    if args.swarm_list:
        return dispatch(Namespace(desk_command="runs"))
    if args.swarm_show:
        return dispatch(Namespace(desk_command="show", run_id=args.swarm_show))
    if args.swarm_cancel:
        return dispatch(Namespace(desk_command="cancel", run_id=args.swarm_cancel))
    if args.swarm_retry:
        return dispatch(Namespace(desk_command="retry", run_id=args.swarm_retry, resume=args.swarm_resume))
    if args.swarm_resume:
        common.console.print("[red]--swarm-resume requires --swarm-retry RUN_ID[/red]")
        return common.EXIT_USAGE_ERROR
    return None


def _definitions(args: Namespace) -> int:
    """Dispatch a parsed Desk command and print its local result.

    Args:
        args: Parsed Desk command and arguments.

    Returns:
        Zero on success, one when a migration needs review or fails.
    """
    from src.desk.definitions import list_definition_ids

    try:
        if args.desk_command == "compose":
            from src.desk.compose import compose_desk

            if path := getattr(args, "proposal", None):
                import json
                from pathlib import Path

                proposal = json.loads(Path(path).read_text(encoding="utf-8"))
                if not isinstance(proposal, dict):
                    raise ValueError("Expected a JSON proposal object")
                result = compose_desk(args.prompt, proposal=proposal)
            else:
                result = compose_desk(args.prompt)
            document = result["definition"]
            common.console.print(f"{document['display_name']}  {document['definition_id']}", markup=False)
            for node in document["nodes"]:
                if "role_ref" in node:
                    common.console.print(f"{node['node_id']}  {node['role_ref']['role_id']}", markup=False)
            common.console.print(result["editor_url"], markup=False)
            return common.EXIT_SUCCESS
        if args.desk_command == "list":
            from src.desk.entry import migrate_presets_best_effort

            migrate_presets_best_effort()
            for definition_id in list_definition_ids():
                common.console.print(definition_id, markup=False)
            return common.EXIT_SUCCESS

        from src.desk.migrate import ensure_user_presets_migrated, import_user_preset

        if args.desk_command == "import":
            report = import_user_preset(args.file)
        else:
            report = ensure_user_presets_migrated()
    except (OSError, ValueError, yaml.YAMLError) as exc:
        common.console.print(f"Desk: {exc}", markup=False)
        return common.EXIT_RUN_FAILED

    for preset in report.presets:
        target = f" ({preset.definition_id})" if preset.definition_id else ""
        common.console.print(f"{preset.source}: {preset.status}{target}", markup=False)
    if not report.presets:
        common.console.print("No Swarm YAML presets found.")
    common.console.print(f"Report: {report.report_path}", markup=False)
    if any(preset.status in ("needs review", "failed", "backup_missing") or preset.backup_missing for preset in report.presets):
        return common.EXIT_RUN_FAILED
    return common.EXIT_SUCCESS
