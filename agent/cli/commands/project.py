"""``vibe-trading project``: research projects from the terminal (#2518).

Every subcommand goes through the two agent tools, like the REST routes:
reads through ``project``, writes through ``project_write`` with
``source="user"``, so a CLI write is user-owned and the model may not
overwrite it. ``attach`` / ``detach`` pin or release an idle session.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from cli.commands import common


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``project`` and its subcommands.

    Args:
        subparsers: Top-level subparser collection.
    """
    parser = subparsers.add_parser("project", help="Research projects: ideas, notes, runs and regime evidence")
    commands = parser.add_subparsers(dest="project_command", required=True)

    research = commands.add_parser("research", help="Read thesis history or strategy stages, or file validated research")
    research.add_argument("id")
    options = research.add_mutually_exclusive_group()
    options.add_argument("--query", help="index, revision ID, audit:<basket revision>, or rows:<panel revision>[:symbol]")
    research.add_argument("--offset", type=int, default=0, help="Skip this many computed panel rows")
    research.add_argument("--limit", type=int, default=20, help="Maximum panel rows (1–200)")
    options.add_argument("--file", help="JSON with schema and input (omit for read-only)")
    listing = commands.add_parser("list", help="List projects with idea, note and run counts")
    listing.add_argument("--status", choices=["active", "archived", "all"], default="active")

    show = commands.add_parser("show", help="Show a project, idea, note or exact project_revision from a review or investigation")
    show.add_argument("id")

    compare = commands.add_parser("compare", help="Compare two note revisions and their filed Paper evidence")
    compare.add_argument("id", help="Note ID")
    compare.add_argument("--from-revision", type=int, help="Starting revision number (default previous)")
    compare.add_argument("--to-revision", type=int, help="Ending revision number (default latest)")
    compare.add_argument("--from-identity", help="Expected identity_hash of the starting revision")
    compare.add_argument("--to-identity", help="Expected identity_hash of the ending revision")
    compare.add_argument("--format", choices=["markdown", "json"], default="json")

    export = commands.add_parser("export", help="Write a note series or an exact filed project_revision to stdout")
    export.add_argument("id")
    export.add_argument("--format", choices=["markdown", "json"], default="markdown")

    search = commands.add_parser("search", help="Search projects, ideas (evidence-gated) or notes")
    search.add_argument("query", nargs="?", default="")
    search.add_argument("--target", choices=["projects", "ideas", "notes"], default="projects")
    search.add_argument("--project", dest="project_id")
    search.add_argument("--ungated", action="store_true", help="List ideas without the evidence gates")
    search.add_argument("--limit", type=int, default=20)

    create = commands.add_parser("create", help="Create a project")
    create.add_argument("name")
    create.add_argument("--question", default="")

    from src.projects.models import KINDS, STAGES

    idea = commands.add_parser("idea", help="Save a new research hypothesis, strategy or factor in a project")
    idea.add_argument("project_id")
    idea.add_argument("title")
    idea.add_argument("--kind", choices=KINDS, default="hypothesis")
    idea.add_argument("--thesis", help="Claim to test")
    idea.add_argument("--universe", help="Target universe")
    idea.add_argument("--signal-definition", help="Signal or rule to evaluate")
    idea.add_argument("--stage", choices=STAGES, default="exploring")
    idea.add_argument("--data-source", dest="data_sources", action="append", help="Dataset or source (repeatable)")
    idea.add_argument("--instrument", dest="instruments", action="append", help="Instrument under study (repeatable)")

    archive = commands.add_parser("archive", help="Archive a project (--undo restores it)")
    archive.add_argument("project_id")
    archive.add_argument("--undo", action="store_true")

    note = commands.add_parser("note", help="Save a note in a project, or a new revision of one (--note)")
    note.add_argument("project_id", nargs="?", help="Project of a new note")
    note.add_argument("--note", dest="note_id", help="Existing note_ id to revise")
    note.add_argument("--subject")
    body = note.add_mutually_exclusive_group(required=True)
    body.add_argument("--body")
    body.add_argument("--body-file", type=Path)
    note.add_argument("--data-as-of", required=True, help="Date the note's data is as of (YYYY-MM-DD)")
    note.add_argument("--idea", dest="idea_id")

    link = commands.add_parser("link", help="Link runs, a memory thesis or a goal to a project, idea or note")
    link.add_argument("id")
    link.add_argument("--run-dir", action="append", default=[], help="Run directory (repeatable)")
    link.add_argument("--run-id", action="append", default=[], help="Local report ID")
    link.add_argument("--study-id", action="append", default=[], help="Completed Research Lab job ID")
    link.add_argument("--report-sha256", help="Require the observed digest with one --study-id or --run-id")
    link.add_argument("--investigation-id", action="append", default=[], help="Completed Agent investigation to save as a project note")
    link.add_argument("--include-weight-effects", action="store_true",
                      help="Share rechecked weight contributions with project Agents for one --investigation-id")
    link.add_argument("--paper-account-id", action="append", default=[], help="Paper account bound to a linked report")
    link.add_argument("--binding-id", help="Require this Paper attachment with --strategy-version")
    link.add_argument("--strategy-version", help="Require this strategy SHA-256 with --binding-id")
    link.add_argument("--thesis", dest="thesis_symbol")
    link.add_argument("--goal", dest="goal_id")

    refresh = commands.add_parser("refresh", help="Rebuild regime evidence from runs")
    source = refresh.add_mutually_exclusive_group(required=True)
    source.add_argument("--idea", dest="id", help="Use this idea's linked runs")
    source.add_argument("--manifest", dest="manifest_path")
    source.add_argument("--runs-json", type=Path, help="JSON file: [{strategy_id, run_dir}]")
    refresh.add_argument("--scope", dest="evidence_scope", choices=["strategies", "all"], default="all")

    adapt = commands.add_parser("adapt", help="Adapt a strategy idea under the evidence gates")
    adapt.add_argument("id", help="Parent strategy idea id")
    adapt.add_argument("--name", required=True)
    adapt.add_argument("--universe", required=True)
    adapt.add_argument("--config-file", type=Path, required=True, help="Backtest config JSON")
    adapt.add_argument("--position-sizing")

    scan = commands.add_parser("scan", help="Decay-scan active and monitoring strategies and factors")
    scan.add_argument("--project", dest="project_id")
    scan.add_argument("--universe")
    scan.add_argument("--kind", choices=["strategy", "factor"])
    scan.add_argument("--dry-run", action="store_true")

    enable = commands.add_parser("enable", help="Set an idea's lifecycle to active")
    enable.add_argument("id")
    disable = commands.add_parser("disable", help="Disable an idea")
    disable.add_argument("id")
    disable.add_argument("--reason", required=True)

    attach = commands.add_parser("attach", help="Attach a project to an idle session (pinned)")
    attach.add_argument("session_id")
    attach.add_argument("project_id")
    detach = commands.add_parser("detach", help="Detach a session's project")
    detach.add_argument("session_id")


def _read(**kwargs: Any) -> dict[str, Any]:
    from src.tools.project_tool import ProjectTool

    return json.loads(ProjectTool().execute(**kwargs))


def _write(**kwargs: Any) -> dict[str, Any]:
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from src.tools.project_tool import ProjectWriteTool

    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api), source="user")
    return json.loads(tool.execute(**{k: v for k, v in kwargs.items() if v is not None}))


def _emit(payload: dict[str, Any]) -> int:
    status = payload.get("status", "ok")
    if status in ("ok", "success"):
        common.console.print_json(data=payload)
        return common.EXIT_SUCCESS
    common.console.print(f"[red]{payload.get('error') or payload.get('reason') or status}[/red]")
    return common.EXIT_RUN_FAILED


def _list(status: str) -> int:
    from src.api.project_routes import project_summaries

    rows = project_summaries(status)
    if not rows:
        common.console.print("[dim]No projects.[/dim]")
        return common.EXIT_SUCCESS
    table = common.Table(title="Research projects")
    for column in ("id", "name", "status", "ideas", "notes", "runs", "updated"):
        table.add_column(column)
    for row in rows:
        table.add_row(row["project_id"], row["name"], row["status"], str(row["idea_count"]),
                      str(row["note_count"]), str(row["run_count"]), row["updated_at"][:19])
    common.console.print(table)
    return common.EXIT_SUCCESS


def _pin(session_id: str, project_id: str | None) -> int:
    from src.projects import ProjectRefused
    from src.projects.session import pin_offline

    try:
        value = pin_offline(session_id, project_id, common.SESSIONS_DIR)
    except (ValueError, ProjectRefused) as exc:
        common.console.print(f"[red]{exc}[/red]")
        return common.EXIT_RUN_FAILED
    common.console.print_json(data={"status": "ok", "session_id": session_id, "project": value})
    return common.EXIT_SUCCESS


def dispatch(args: argparse.Namespace) -> int:
    """Run one ``project`` subcommand.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code: success, run failure for a refused or failed action, usage error for bad input.
    """
    command = args.project_command
    if command == "research":
        if not args.file:
            query = getattr(args, "query", None) or ""
            paging = dict(offset=args.offset, limit=args.limit) if query.startswith("rows:") else {}
            return _emit(_read(action="research", id=args.id, query=query, **paging))
        try:
            config = json.loads(Path(args.file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return _emit({"status": "error", "error": str(exc)})
        return _emit(_write(action="research", id=args.id, config=config))
    if command == "list":
        return _list(args.status)
    if command == "show":
        return _emit(_read(action="get", id=args.id))
    if command in {"export", "compare"}:
        import sys

        options = {}
        if command == "compare":
            options.update(from_revision=args.from_revision, to_revision=args.to_revision,
                           from_identity=args.from_identity, to_identity=args.to_identity)
        result = _read(action=command, id=args.id, format=args.format, **options)
        if result.get("status") != "ok":
            print(result.get("error") or "Note export failed.", file=sys.stderr)
            return common.EXIT_RUN_FAILED
        sys.stdout.buffer.write(result["export"]["content"].encode("utf-8"))
        return common.EXIT_SUCCESS
    if command == "search":
        return _emit(_read(action="search", target=args.target, query=args.query, project_id=args.project_id,
                           gated=not args.ungated, limit=args.limit))
    if command == "create":
        return _emit(_write(action="save", target="project", name=args.name, question=args.question))
    if command == "idea":
        return _emit(_write(action="save", target="idea", project_id=args.project_id, title=args.title,
                            kind=args.kind, thesis=args.thesis, universe=args.universe, stage=args.stage,
                            signal_definition=args.signal_definition, data_sources=args.data_sources,
                            instruments=args.instruments))
    if command == "archive":
        from src.projects import ProjectRefused
        from src.projects.shared import get_store

        try:
            project = get_store().update_project(args.project_id, status="active" if args.undo else "archived",
                                                 source="user")
        except (KeyError, ValueError, ProjectRefused) as exc:
            common.console.print(f"[red]{exc.args[0] if exc.args else exc}[/red]")
            return common.EXIT_RUN_FAILED
        return _emit({"status": "ok", "project": project.to_dict()})
    if command == "note":
        if bool(args.project_id) == bool(args.note_id):
            common.console.print("[red]give a project id for a new note, or --note for a new revision[/red]")
            return common.EXIT_USAGE_ERROR
        text = args.body if args.body is not None else args.body_file.read_text(encoding="utf-8")
        return _emit(_write(action="save", target="note", project_id=args.project_id, id=args.note_id,
                            subject=args.subject, body=text, data_as_of=args.data_as_of, idea_id=args.idea_id))
    if command == "link":
        runs = [{key: value} for key in ("run_dir", "run_id", "study_id", "paper_account_id", "investigation_id")
                for value in getattr(args, key, [])] or None
        binding_id = getattr(args, "binding_id", None)
        version = getattr(args, "strategy_version", None)
        if binding_id is not None or version is not None:
            if not binding_id or not version or not runs or len(runs) != 1 or "paper_account_id" not in runs[0]:
                common.console.print("[red]Use --binding-id and --strategy-version with one --paper-account-id[/red]")
                return common.EXIT_USAGE_ERROR
            runs[0].update(binding_id=binding_id, version=version)
        if getattr(args, "report_sha256", None) is not None:
            if not runs or len(runs) != 1 or not ({"run_id", "study_id"} & runs[0].keys()):
                common.console.print("[red]Use --report-sha256 with one --study-id or --run-id[/red]")
                return common.EXIT_USAGE_ERROR
            runs[0]["report_sha256"] = args.report_sha256
        if getattr(args, "include_weight_effects", False):
            if not runs or len(runs) != 1 or "investigation_id" not in runs[0]:
                common.console.print("[red]Use --include-weight-effects with one --investigation-id[/red]")
                return common.EXIT_USAGE_ERROR
            runs[0]["include_weight_effects"] = True
        return _emit(_write(action="link", id=args.id, runs=runs, thesis_symbol=args.thesis_symbol,
                            goal_id=args.goal_id))
    if command in {"refresh", "adapt"}:
        from src.research_lab.provenance import evidence_json

        path = args.runs_json if command == "refresh" else args.config_file
        try:
            data = evidence_json(path.read_text(encoding="utf-8")) if path else None
        except (ValueError, OSError) as exc:
            common.console.print(f"Check the project input file. {exc}", style="red", markup=False)
            return common.EXIT_USAGE_ERROR
        if command == "refresh":
            return _emit(_write(action="refresh_evidence", id=args.id, manifest_path=args.manifest_path, runs=data,
                                evidence_scope=None if args.id else args.evidence_scope))
        return _emit(_write(action="adapt", id=args.id, name=args.name, universe=args.universe, config=data,
                            position_sizing=args.position_sizing))
    if command == "scan":
        return _emit(_write(action="scan", project_id=args.project_id, universe=args.universe, kind=args.kind,
                            dry_run=args.dry_run))
    if command == "enable":
        return _emit(_write(action="enable", id=args.id))
    if command == "disable":
        return _emit(_write(action="disable", id=args.id, reason=args.reason))
    if command == "attach":
        return _pin(args.session_id, args.project_id)
    if command == "detach":
        return _pin(args.session_id, None)
    common.console.print(f"[red]unknown project command: {command}[/red]")
    return common.EXIT_USAGE_ERROR
