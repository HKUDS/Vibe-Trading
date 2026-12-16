"""Read the existing stores. References never grant access to the underlying result."""

from __future__ import annotations

import hashlib
import csv
import json
import sqlite3
from datetime import datetime

from src.config.paths import get_runs_dir, get_swarm_runs_dir
from src.reports import backtest
from src.reports.index import MetadataIndex
from src.session.input_rules import SAFE_ID_RE
from src.tools.report_artifacts import report_path, reports_root

SOURCES = ("backtest", "portfolio", "desk", "agent")
_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, sqlite3.Error, csv.Error)
_INDEX = MetadataIndex()


def _filter_status(status):
    # Group the shared "Completed" filter without rewriting the source status.
    return "completed" if status in ("success", "complete", "done") else status


class Changed(ValueError):
    """Previously visible content changed since selection."""


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _desk(key):
    from src.run_store.store import SwarmStore
    from src.desk.lead import read_committed_report

    store = SwarmStore(get_swarm_runs_dir())
    directory = store.run_dir(key)
    if directory.is_symlink() or (directory / "run.json").is_symlink():
        raise ValueError("Unavailable Desk run")
    run = store.load_run(key)
    if not run or run.id != key or run.kind != "desk" or not run.completed_at:
        return None
    title, text = read_committed_report(store, run)
    if not text:
        return None
    return run, title, text.encode("utf-8")


def _pdf(key):
    file = report_path(key)
    if not file or reports_root().is_symlink():
        raise ValueError("PDF unavailable")
    return file


def _row(source, key, created, parts, version, **fields):
    return dict(
        source=source,
        run_id=key,
        created_at=created,
        parts=parts,
        version=version,
        variant="",
        status="completed",
        **fields,
    )


def _directories(root):
    if root.is_dir() and not root.is_symlink():
        for path in root.iterdir():
            if not path.is_symlink() and path.is_dir() and SAFE_ID_RE.fullmatch(path.name):
                yield path


def _backtests(root, errors, *, reuse_index):
    parents = [p for p in _directories(root)
               if not p.name.startswith("personal-") and not (p.name.startswith("study-") and (p / "study.json").exists())]
    if not root.is_dir() or root.is_symlink():
        return
    if not reuse_index:
        # One-shot CLI listings cannot reuse an in-memory index. Use the
        # same reader, then the same visibility and version checks below.
        for number, parent in enumerate(parents):
            try:
                yield from _backtest_parent(root, parent, number, errors)
            except _ERRORS:
                errors.add("backtest")
        return
    yield from _INDEX.rows(
        root, parents,
        lambda parent, number, local: _backtest_parent(root, parent, number, local),
        errors,
    )


def _backtest_parent(root, parent, index, errors):
    from src.tools.backtest_runs_tool import _MAX_JSON_BYTES, _archive_is_a_listed_child, _read_json

    children = [
        p for p in parent.iterdir()
        if not p.is_symlink() and p.is_dir() and (p / "run_card.json").is_file()
    ]
    archived = (parent / ".archived_backtest.json").is_file()
    request = {}
    request_file = parent / "req.json"
    if children and not request_file.is_symlink():
        try:
            if request_file.stat().st_size <= _MAX_JSON_BYTES:
                request = backtest._read_metadata(request_file)
        except FileNotFoundError:
            if request_file.exists():
                raise
        request = request if isinstance(request, dict) else {}
    # Only a recorded session turn shares the question across variants.
    # Legacy folders may hold an independent question on the parent.
    context = request.get("context")
    turn_prompt = request.get("prompt") if isinstance(context, dict) and context.get("session_id") else ""
    duplicate = False
    for path in [*children, parent]:
        if path == parent and duplicate:
            continue
        variant = path.name if path != parent else ""
        try:
            if not (
                (path / "run_card.json").is_file()
                or any((path / name).is_file() for name in backtest.FILES.values())
            ):
                continue
            backtest.directory(root, parent.name, variant)
            if (path / "artifacts" / "metrics.csv").is_symlink():
                raise ValueError("Redirected metrics")
            row = backtest.summary(path, catalog_time=True, strict=True)
            if variant and archived and not duplicate:
                duplicate = _archive_is_a_listed_child(parent, [path], count_index=index)
                if duplicate and row["prompt"] == "Manual Analysis":
                    # The turn owns the original question and the actions
                    # attached to it. Prefer its intact copy for that case.
                    try:
                        backtest.directory(root, parent.name)
                        turn = backtest.summary(parent, catalog_time=True, strict=True)
                        if (
                            turn["prompt"] != row["prompt"]
                            and turn["status"] == row["status"]
                            and backtest.verify_manifest(parent, count_index=index)
                        ):
                            row, variant = turn, ""
                    except _ERRORS:
                        errors.add("backtest")
            if path != parent:
                row["_aliases"] = f"{path.name} {turn_prompt or ''}"
            elif archived:
                # The source may have been moved or failed verification.
                # Keep its recorded name searchable, never the filesystem path.
                name = _read_json(parent / ".archived_backtest.json", parent).get("source_run")
                if isinstance(name, str) and "/" not in name and "\\" not in name:
                    row["_aliases"] = name
            row.update(source="backtest", run_id=parent.name, variant=variant)
            yield row
        except _ERRORS:
            errors.add("backtest")


def _portfolio_service():
    from src.portfolio.service import PortfolioService

    from src.config.paths import get_runtime_root

    path = get_runtime_root() / "portfolio" / "portfolio.sqlite3"
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Redirected portfolio store")
    return PortfolioService() if path.is_file() else None


def _portfolio():
    service = _portfolio_service()
    if service is None:
        return
    for key, created, complete, symbols in service.report_history():
        row = _row("portfolio", key, created, ["positions", "analysis"], key, _aliases=symbols)
        if not complete:
            row["status"] = "partial"
        yield row


def _other(source, errors, root):
    if source == "portfolio":
        yield from _portfolio()
        return
    root = reports_root() if source == "agent" else get_swarm_runs_dir()
    for directory in _directories(root):
        key = directory.name
        try:
            if source == "agent":
                file = _pdf(key)
                with file.open("rb") as stream:
                    if stream.read(5) != b"%PDF-":
                        raise ValueError("Invalid PDF")
                yield _row(
                    source,
                    key,
                    datetime.fromtimestamp(file.stat().st_mtime).astimezone().isoformat(),
                    ["pdf"],
                    None,
                    prompt=file.name,
                )
            else:
                result = _desk(key)
                if result:
                    run, title, data = result
                    row = _row(source, key, run.completed_at, ["markdown"], _digest(data),
                               prompt=title, _aliases=run.preset_name)
                    row["status"] = "partial" if run.report_is_partial else run.status.value
                    yield row
        except _ERRORS:
            errors.add(source)


def _stamp(row):
    return datetime.fromisoformat(row["created_at"]).timestamp()


def _resolve_row(row, root, *, selected, index):
    """Exclude damaged manifests before they can occupy a page slot."""
    if row["source"] == "backtest":
        path = backtest.directory(root, row["run_id"], row["variant"])
        if not selected:
            backtest.verify_manifest(path, count_index=index)
            return
        version, pin, parts = backtest.version(path, variant=row["variant"])
        latest = backtest.summary(path, catalog_time=True)
        if any(
            latest.get(k) != row.get(k)
            for k in (
                "total_return",
                "sharpe",
                "status",
                "prompt",
                "codes",
                "start_date",
                "end_date",
                "created_at",
            )
        ):
            raise Changed()
        row.update(version=version, report_sha256=pin, parts=parts)
    elif selected and row["source"] == "agent":
        file = _pdf(row["run_id"])
        with file.open("rb") as stream:
            if (
                file.name != row["prompt"]
                or datetime.fromtimestamp(file.stat().st_mtime).astimezone().isoformat() != row["created_at"]
            ):
                raise Changed()
            row["version"] = hashlib.file_digest(stream, "sha256").hexdigest()


def catalog(
    *, source="", limit=30, offset=0, root=None, search="", status="", order="created_desc", since=None, until=None,
    reuse_index=True,
):
    """Filter published results before paging, with a stable tie breaker.

    Args:
        source: Optional source name.
        limit: Page size from 1 to 100.
        offset: Index in filtered results.
        root: Host's trusted run root.
        search: Literal title, ID or symbol filter.
        status: Optional execution status.
        order: Date or metric order.
        since: Inclusive epoch seconds.
        until: Exclusive epoch seconds.
        reuse_index: Maintain a process-local metadata index for repeated queries.

    Returns:
        Summaries, total, available statuses and degraded sources.
    """
    root = root or get_runs_dir()
    errors, statuses = set(), set()
    status = _filter_status(status)
    rows = []
    for name in SOURCES:
        if source and name != source:
            continue
        try:
            entries = _backtests(root, errors, reuse_index=reuse_index) if name == "backtest" else _other(name, errors, root)
            for row in entries:
                aliases = row.pop("_aliases", "")
                if row["variant"]:
                    aliases += f" {row['run_id']} / {row['variant']}"
                if (
                    search
                    and search.casefold() not in aliases.casefold()
                    and search.casefold()
                    not in " ".join(
                        str(row.get(k) or "")
                        for k in (
                            "source",
                            "run_id",
                            "variant",
                            "prompt",
                            "codes",
                            "start_date",
                            "end_date",
                            "status",
                        )
                    ).casefold()
                ):
                    continue
                try:
                    stamp = _stamp(row)
                except (TypeError, ValueError, OverflowError):
                    errors.add(name)
                    continue
                if (since is not None and stamp < since) or (until is not None and stamp >= until):
                    continue
                rows.append(row)
        except _ERRORS:
            errors.add(name)
    rows.sort(key=lambda r: (_stamp(r), r["source"], r["run_id"], r["variant"]), reverse=order != "created_asc")
    if order in ("return_desc", "sharpe_desc"):
        key = "total_return" if order == "return_desc" else "sharpe"
        rows.sort(key=lambda r: r[key] if r.get(key) is not None else float("-inf"), reverse=True)
    selected = []
    total = 0
    for row in rows:
        group = _filter_status(row["status"])
        matches = not status or group == status
        # One verified result suffices for each other filter option.
        if not matches and group in statuses:
            continue
        include = matches and offset <= total < offset + limit
        try:
            _resolve_row(row, root, selected=include, index=total)
        except _ERRORS:
            errors.add(row["source"])
            continue
        statuses.add(group)
        if not matches:
            continue
        total += 1
        if not include:
            continue
        selected.append(row)
    return dict(items=selected, total=total, statuses=sorted(statuses), errors=sorted(errors))


def export(source, key, version, part, *, variant="", root=None):
    """Resolve and reauthorize one named part of an exact result.

    Args:
        source: Report source.
        key: Opaque resource identifier.
        version: Version returned by catalog.
        part: Published part identifier, never a path.
        variant: Optional direct child of a backtest run.
        root: Trusted host runs directory.

    Returns:
        Content bytes, media type and suggested filename.

    Raises:
        ValueError: Invalid, missing, changed or revoked result.
    """
    if not SAFE_ID_RE.fullmatch(key) or not version or (variant and source != "backtest"):
        raise ValueError("Invalid report")
    if source == "portfolio" and part in ("positions", "analysis") and version == key:
        service = _portfolio_service()
        if service is None:
            raise ValueError("Snapshot unavailable")
        if part == "positions":
            text = service.export_csv(key)
            if text:
                return text.encode(), "text/csv", f"portfolio-{key}.csv"
        else:
            context = service.analysis_context(snapshot_id=key)
            if context:
                return (
                    json.dumps(context, ensure_ascii=False, allow_nan=False, indent=2).encode(),
                    "application/json",
                    f"portfolio-{key}.json",
                )
    if source == "backtest" and part in backtest.FILES:
        root = root or get_runs_dir()
        path = backtest.directory(root, key, variant)
        try:
            current, _, parts = backtest.version(path, variant=variant)
        except ValueError as exc:
            raise Changed() from exc
        if current != version:
            raise Changed()
        if part in parts:
            data = (path / backtest.FILES[part]).read_bytes()
            if backtest.version(backtest.directory(root, key, variant), variant=variant)[0] != version:
                raise Changed()
            return data, "text/csv", f"{key}{'-' + variant if variant else ''}-{part}.csv"
    if source == "agent" and part == "pdf":
        data = _pdf(key).read_bytes()
        if not data.startswith(b"%PDF-") or _digest(data) != version:
            raise Changed()
        return data, "application/pdf", f"report-{key}.pdf"
    if source == "desk" and part == "markdown":
        result = _desk(key)
        if result:
            _, _, data = result
            if _digest(data) != version:
                raise Changed()
            return data, "text/markdown", f"desk-{key}.md"
    raise ValueError("Report unavailable")
