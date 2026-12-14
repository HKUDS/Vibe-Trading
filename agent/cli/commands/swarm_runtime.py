"""CLI swarm runtime commands and their helpers."""
from __future__ import annotations




from cli.commands import common

def _truncate_swarm_vars_preview(value: str) -> str:
    """Return a compact preview for a CLI JSON token."""
    if len(value) <= common.SWARM_RUN_VARS_PREVIEW_CHARS:
        return value
    return value[: common.SWARM_RUN_VARS_PREVIEW_CHARS - 3] + "..."


def _print_swarm_vars_json_error(vars_json: str, exc: common.json.JSONDecodeError) -> None:
    """Print actionable JSON diagnostics for ``--swarm-run`` vars."""
    preview = common.rich_escape(_truncate_swarm_vars_preview(vars_json))
    common.console.print(
        "[red]Invalid JSON for --swarm-run VARS.[/red]\n"
        f"Offending string: {preview}\n"
        f"JSON parse error: {common.rich_escape(str(exc))}\n"
        f"Correct usage: {common.SWARM_RUN_USAGE}\n"
        "shell quoting is the usual culprit; wrap the JSON in single quotes."
    )


def _parse_swarm_run_args(values: list[str]) -> tuple[str, common.Optional[str]] | None:
    """Validate ``--swarm-run`` values before starting the swarm."""
    if len(values) > 2:
        extras = ", ".join(common.rich_escape(repr(token)) for token in values[2:])
        common.console.print(
            "[red]Invalid --swarm-run arguments:[/red] "
            f"unexpected extra token(s): {extras}\n"
            f"Correct usage: {common.SWARM_RUN_USAGE}"
        )
        return None

    preset = values[0]
    vars_json = values[1] if len(values) > 1 else None
    if vars_json:
        try:
            common.json.loads(vars_json)
        except common.json.JSONDecodeError as exc:
            _print_swarm_vars_json_error(vars_json, exc)
            return None
    return preset, vars_json


def cmd_swarm_run_live(preset: str, vars_json: common.Optional[str] = None) -> common.Optional[int]:
    """Launch a Desk playbook and print its report when the lead finishes.

    Args:
        preset: Desk preset or namespaced definition ID.
        vars_json: Optional JSON object mapping input names to values.

    Returns:
        An exit code on failure or interruption, otherwise None.
    """
    from src.desk.entry import start_desk_run

    try:
        user_vars = common.json.loads(vars_json) if vars_json else {}
    except common.json.JSONDecodeError as exc:
        _print_swarm_vars_json_error(vars_json, exc)
        return common.EXIT_USAGE_ERROR

    try:
        run_id = start_desk_run(preset, user_vars)
    except (OSError, ValueError) as exc:
        common.console.print(f"Desk launch failed: {exc}", markup=False)
        return common.EXIT_USAGE_ERROR

    return _wait_for_desk(run_id)


def cmd_swarm_retry_live(run_id: str, resume: bool = False) -> common.Optional[int]:
    """Retry a stored research run through Desk.

    Args:
        run_id: Source archive ID.
        resume: Keep verified completed work.

    Returns:
        Exit code on failure, otherwise None.
    """
    from src.desk.checkpoint import retry_run
    from src.tools.redaction import redact_text
    from src.desk.lead import _store

    try:
        new_id = retry_run(_store(), run_id, resume=resume)
    except (OSError, LookupError, ValueError) as exc:
        common.console.print(f"Desk retry failed: {redact_text(exc)}", markup=False)
        return common.EXIT_USAGE_ERROR
    return _wait_for_desk(new_id)


def _wait_for_desk(run_id):
    from src.desk.lead import cancel_desk_run, read_desk_run

    common.console.print(f"{run_id}  /desk/runs/{run_id}", markup=False)
    try:
        while (view := read_desk_run(run_id)).status in {"pending", "running"}:
            common.time.sleep(0.25)
    except KeyboardInterrupt:
        cancel_desk_run(run_id)
        return 130
    if view.report_markdown:
        common.console.print(view.report_markdown, markup=False)
    common.console.print(f"Desk {view.status}" + (f" — {view.error}" if view.error else ""), markup=False)
    return common.EXIT_RUN_FAILED if view.status == "failed" else None


def cmd_swarm_presets() -> None:
    """List available swarm presets."""
    from src.swarm.presets import list_presets

    presets = list_presets()
    if not presets:
        common.console.print("[dim]No presets available[/dim]")
        return

    table = common.Table(title="Desk Presets", show_lines=False)
    table.add_column("Name", style="cyan", no_wrap=True)
    table.add_column("Title")
    table.add_column("Agents", width=8, justify="right")
    table.add_column("Variables")
    table.add_column("Description", max_width=40)

    for p in presets:
        raw_vars = p.get("variables", [])
        var_names = [
            v["name"] if isinstance(v, dict) else str(v) for v in raw_vars
        ]
        vars_str = ", ".join(var_names)
        table.add_row(
            p["name"],
            p.get("title", ""),
            str(p.get("agent_count", 0)),
            vars_str,
            p.get("description", "")[:40],
        )

    common.console.print(table)


def cmd_swarm_inspect(preset: str) -> int:
    """Show the steps from the current Desk playbook.

    Args:
        preset: Desk preset or namespaced definition ID.

    Returns:
        The exit code for the inspection.
    """
    from src.desk.definitions import _compile_document, load_definition_document
    from src.desk.entry import resolve_desk_definition
    from src.desk.playbook import compile_playbook

    try:
        document = load_definition_document(resolve_desk_definition(preset))
        definition, _ = _compile_document(document)
        placeholders = {
            item.name: f"{{{{{item.name}}}}}"
            for item in definition.variables if item.required and not item.default
        }
        playbook = compile_playbook(document, placeholders, "en")
    except (OSError, ValueError) as exc:
        common.console.print(f"Desk inspection failed: {exc}", markup=False)
        return common.EXIT_USAGE_ERROR

    common.console.print(f"Desk definition {playbook.definition_id} (revision {playbook.revision})", markup=False)
    common.console.print("Variables: " + (", ".join(item.name for item in definition.variables) or "-"), markup=False)
    plan = common.Table(title="Desk Playbook")
    for title in ("Step", "Role", "Parallel group", "Recommended after"):
        plan.add_column(title)
    for step in playbook.steps:
        plan.add_row(step.step_id, step.role_id, step.parallel_group or "-", ", ".join(step.after) or "-")
    common.console.print(plan)
    return common.EXIT_SUCCESS


def cmd_swarm_list() -> None:
    """List swarm run history."""
    from src.run_store.store import SwarmStore

    store = SwarmStore(base_dir=common.SWARM_DIR)
    runs = store.list_runs()

    if not runs:
        common.console.print("[dim]No swarm runs yet[/dim]")
        return

    table = common.Table(title="Swarm Runs", show_lines=False)
    table.add_column("Run ID", style="cyan", no_wrap=True)
    table.add_column("Preset")
    table.add_column("Status", width=12)
    table.add_column("Tasks", width=6, justify="right")
    table.add_column("Created", width=20)

    for run in runs:
        sc = {
            "completed": "green",
            "failed": "red",
            "cancelled": "yellow",
            "running": "blue",
        }.get(run.status.value, "dim")
        table.add_row(
            run.id,
            run.preset_name,
            f"[{sc}]{run.status.value}[/{sc}]",
            str(len(run.tasks)),
            run.created_at[:19],
        )

    common.console.print(table)


def cmd_swarm_show(run_id: str) -> None:
    """Show the persisted swarm snapshot and its task and report previews.

    Args:
        run_id: ID of the swarm run to display.
    """
    from src.run_store.store import SwarmStore
    from src.run_store.models import TaskStatus

    store = SwarmStore(base_dir=common.SWARM_DIR)
    run = store.load_run(run_id)

    if run is None:
        common.console.print(f"[red]Swarm run {run_id} not found[/red]")
        return

    status_color = {
        "completed": "green",
        "failed": "red",
        "cancelled": "yellow",
        "running": "blue",
    }.get(run.status.value, "dim")

    lines = [
        f"[bold]Status:[/bold] [{status_color}]{run.status.value.upper()}[/{status_color}]",
        f"[bold]Preset:[/bold] {run.preset_name}",
        f"[bold]Created:[/bold] {run.created_at}",
    ]
    if run.completed_at:
        lines.append(f"[bold]Completed:[/bold] {run.completed_at}")
    if run.user_vars:
        lines.append(f"[bold]Variables:[/bold] {common.json.dumps(run.user_vars, ensure_ascii=False)}")

    tokens_in = run.total_input_tokens
    tokens_out = run.total_output_tokens
    if tokens_in or tokens_out:
        lines.append(f"[bold]Tokens:[/bold] ~{tokens_in + tokens_out:,} (in: {tokens_in:,} out: {tokens_out:,})")

    lines.append(f"\n[bold]Tasks ({len(run.tasks)}):[/bold]")
    for task in run.tasks:
        tc = "green" if task.status == TaskStatus.completed else "red" if task.status == TaskStatus.failed else "dim"
        dep_str = f" (deps: {', '.join(task.depends_on)})" if task.depends_on else ""
        task_line = f"  [{tc}]{task.id}[/{tc}] -> {task.agent_id}{dep_str} [{task.status.value}]"
        lines.append(task_line)
        if task.summary:
            lines.append(f"    {task.summary[:100]}")
        if task.error:
            lines.append(f"    [red]{task.error[:100]}[/red]")

    report = store.committed_desk_report(run) if run.kind == "desk" else run.final_report
    if report:
        lines.append(f"\n[bold]Final Report:[/bold]\n{report[:800]}")

    common.console.print(common.Panel("\n".join(lines), border_style=status_color, title=run_id))


def cmd_swarm_cancel(run_id: str) -> int:
    """Request cooperative cancellation from the run owner.

    Args:
        run_id: ID of the pending or running swarm to signal.

    Returns:
        Zero if the request is recorded or already queued, or one if it cannot be requested.
    """
    from src.desk.entry import cancel_desk_run_in_store
    from src.run_store.runtime import cancel_indexed_run
    from src.run_store.store import SwarmStore

    store = SwarmStore(base_dir=common.SWARM_DIR)
    try:
        run = store.load_run(run_id)
        if run is not None and run.kind == "desk":
            accepted = cancel_desk_run_in_store(store, run_id)
        else:
            accepted = store.request_cancel(run_id)
    except ValueError as exc:
        common.console.print(f"[red]{common.rich_escape(str(exc))}[/red]")
        return 1
    if accepted:
        cancel_indexed_run(run_id)
        common.console.print(f"[yellow]Cancellation requested: {common.rich_escape(run_id)}[/yellow]")
        return 0
    common.console.print(f"[red]Run {common.rich_escape(run_id)} not found or already finished[/red]")
    return 1
