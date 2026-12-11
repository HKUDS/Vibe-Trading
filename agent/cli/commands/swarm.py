"""Slash routing for the swarm command family."""

from __future__ import annotations

import json

import cli.commands.swarm_runtime as _cmd_swarm_runtime

from cli.theme import get_console


def dispatch(argument_text: str) -> int:
    """Dispatch a swarm slash command.

    Args:
        argument_text: Text after the slash command, including an optional subcommand and its
            arguments. Empty input lists presets.

    Returns:
        Zero after invoking the selected handler or printing a usage diagnostic.
    """

    console = get_console()
    argument_text = argument_text.strip()
    if not argument_text:
        _cmd_swarm_runtime.cmd_swarm_presets()
        return 0

    parts = argument_text.split(maxsplit=1)
    command = parts[0].lower()
    argument = parts[1].strip() if len(parts) > 1 else ""

    if command == "run":
        from src.tools.swarm_tool import start_desk_from_request

        run_parts = argument.split(maxsplit=1)
        if not run_parts:
            console.print("[red]Usage: /desk run <research request> or /desk run <preset> <vars_json>[/red]")
            return 0
        if len(run_parts) == 2 and run_parts[1].startswith("{"):
            try:
                variables = json.loads(run_parts[1])
            except json.JSONDecodeError as exc:
                console.print(f"Desk inputs: {exc}", markup=False)
                return 1
            result = start_desk_from_request(preset_name=run_parts[0], variables=variables)
        else:
            result = start_desk_from_request(argument)
        console.print(result.get("error") or f"{result['run_id']}  {result['panel_url']}", markup=False)
        return int(result["status"] == "error")
    if command in {"runs", "status", "read"}:
        from src.tools.desk_runs_tool import desk_runs

        result = desk_runs("list" if command == "runs" else command, argument or None)
        console.print(result, markup=False)
        return int(json.loads(result).get("status") == "error")
    if command == "inspect":
        if argument:
            _cmd_swarm_runtime.cmd_swarm_inspect(argument)
        else:
            console.print("[red]Usage: /swarm inspect <preset>[/red]")
        return 0
    if command == "list":
        _cmd_swarm_runtime.cmd_swarm_list()
        return 0
    if command == "show":
        if argument:
            _cmd_swarm_runtime.cmd_swarm_show(argument)
        else:
            console.print("[red]Usage: /swarm show <run_id>[/red]")
        return 0
    if command == "cancel":
        if argument:
            _cmd_swarm_runtime.cmd_swarm_cancel(argument)
        else:
            console.print("[red]Usage: /swarm cancel <run_id>[/red]")
        return 0
    if command == "retry":
        retry_parts = argument.split()
        if len(retry_parts) == 1:
            _cmd_swarm_runtime.cmd_swarm_retry_live(retry_parts[0])
        elif len(retry_parts) == 2 and retry_parts[1] == "--resume":
            _cmd_swarm_runtime.cmd_swarm_retry_live(retry_parts[0], resume=True)
        else:
            console.print("[red]Usage: /swarm retry <run_id> [--resume][/red]")
        return 0

    console.print(f"[red]Unknown swarm command: {command}[/red]")
    return 0


__all__ = ["dispatch"]
