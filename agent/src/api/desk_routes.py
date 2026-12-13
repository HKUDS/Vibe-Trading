"""Authenticated Desk authoring and immutable run-artifact reads."""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import sys
from contextlib import contextmanager
from dataclasses import asdict, fields, replace
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Annotated, Any

import yaml
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Response

from src.api.helpers import _validate_path_param
from src.api.security import require_auth
from src.config.paths import get_runtime_root
from src.desk import definitions
from src.desk.budget import BudgetPool
from src.desk.contracts import (
    DEFAULT_BUDGET_PROFILE,
    DEFAULT_DEBATE_ROUNDS,
    BudgetProfile,
    DeskDefinition,
    NodeKind,
    validate_definition,
)
from src.desk.ledger import FileEvidenceLedger, _json_value
from src.projects.files import locked
from src.swarm.models import SwarmRun
from src.swarm.store import SwarmStore, swarm_runs_root
from src.tools.desk_runs_tool import desk_run_payload, read_lead_view

router = APIRouter(prefix="/api/desk", dependencies=[Depends(require_auth)])
_LOG = logging.getLogger(__name__)
_NODE_ID = re.compile(r"[A-Za-z0-9_-]+")
_LOCATION = re.compile(
    r"^(nodes(?:\[\d+\])?(?:\.\w+)*|playbook(?:\.\w+)*(?:\[\d+\])?|"
    r"edges|variables|definition_id|schema_version|as_of)(?=[:\s])"
)
_LENS_DIR = Path(__file__).resolve().parents[1] / "skills" / "investor-lenses" / "references"
INVALID_DEFINITION_DETAIL = {"code": "desk_definition_invalid", "message": "Stored Desk definition is invalid."}


def register_desk_routes(app: FastAPI) -> None:
    """Mount the Desk API using the same authorization as Swarm.

    Args:
        app: FastAPI application that serves the Desk frontend.
    """
    app.include_router(router)


def _definition_path(definition_id: str, *, writable: bool = False) -> Path:
    try:
        path = definitions._path(definition_id, roles=False)
    except definitions.UnsafeDeskPath as exc:
        raise HTTPException(400, "Desk definitions must use regular files and directories") from exc
    except ValueError as exc:
        raise HTTPException(400, "Expected a builtin/<id> or user/<id> definition") from exc
    if writable and not definition_id.startswith("user/"):
        raise HTTPException(403, "Built-in templates are read-only")
    return path


def _read_document(
    definition_id: str, *, path: Path | None = None, directory: int | None = None,
) -> dict[str, Any]:
    try:
        return definitions._read_yaml(
            path or _definition_path(definition_id), "definition_id", definition_id, directory=directory,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, "Desk definition not found") from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(422, INVALID_DEFINITION_DETAIL) from exc


@contextmanager
def _locked_directory(lock: Path):
    try:
        definitions._check_regular(lock)
        with definitions._directory_handle(lock.parent, create=True) as directory:
            if directory is None:
                with locked(lock):
                    definitions._check_directory(lock.parent)
                    yield None
            else:
                import fcntl

                flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
                fd = os.open(lock.name, flags, 0o600, dir_fd=directory)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise definitions.UnsafeDeskPath("Desk definition lock must be a regular file")
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    yield directory
                finally:
                    os.close(fd)
    except definitions.UnsafeDeskPath as exc:
        raise HTTPException(400, "Desk definitions must use regular files and directories") from exc


def _invalid(location: str, message: str) -> HTTPException:
    return HTTPException(422, detail=[{"loc": [location], "msg": message}])


def _compile(document: dict[str, Any]) -> DeskDefinition:
    try:
        definitions._split_ref(document.get("definition_id"), roles=False)
    except ValueError as exc:
        raise _invalid("definition_id", "Expected a builtin/<id> or user/<id> definition") from exc
    try:
        definition = definitions.compile_definition(document)
    except (ValueError, OverflowError) as exc:
        message = str(exc)
        match = _LOCATION.match(message)
        if match:
            location = match[0]
        elif any(word in message for word in ("edge", "dependencies", "binding", "ancestor", "schemas", "reach")):
            location = "edges"
        elif "port" in message or "node" in message or "Debate" in message:
            location = "nodes"
        else:
            location = "definition"
        # Role loader errors may contain a local filename. The field and role
        # reference are sufficient when reporting the failure to a client.
        if ".role_ref:" in message:
            raise _invalid(location, "The referenced role card could not be loaded") from exc
        raise _invalid(location, message.removeprefix(f"{location}: ")) from exc
    for index, node in enumerate(definition.nodes):
        if not _NODE_ID.fullmatch(node.node_id):
            raise _invalid(f"nodes[{index}].node_id", "Use letters A–Z, digits, underscores or hyphens")
    return definition


def _profile(definition: DeskDefinition) -> BudgetProfile:
    base = DEFAULT_BUDGET_PROFILE
    if definition.budget_override is None:
        return base
    overrides = {key: value for key, value in asdict(definition.budget_override).items() if value is not None}
    profile = replace(base, run=replace(base.run, **overrides))
    try:
        BudgetPool(profile)
    except ValueError as exc:
        raise _invalid("budget_override", str(exc)) from exc
    return profile


def _write_document(
    path: Path, document: dict[str, Any], definition: DeskDefinition, directory: int | None,
) -> dict[str, Any]:
    pinned = {
        **document,
        "nodes": [
            {**raw, "role_ref": asdict(node.role_ref)} if node.role_ref is not None else raw
            for raw, node in zip(document["nodes"], definition.nodes, strict=True)
        ],
    }
    content = yaml.safe_dump(pinned, allow_unicode=True, sort_keys=False)
    definitions._atomic_text_at(path, content, directory)
    return pinned


@router.get("/catalog")
def _catalog():
    ids = definitions.list_definition_ids()
    catalog = {
        "templates": [ref for ref in ids if ref.startswith("builtin/")],
        "definitions": [ref for ref in ids if ref.startswith("user/")],
    }
    report_path = get_runtime_root() / "desk" / "migration_report.md"
    try:
        report = definitions._regular_bytes(report_path).decode("utf-8")
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        _LOG.warning("Desk migration report could not be read", exc_info=True)
    else:
        return {**catalog, "migration_report": report}
    return catalog


@router.get("/roles")
def _roles():
    return {
        "cards": [
            asdict(definitions.load_role_card(ref))
            for ref in definitions.list_role_ids() if ref.startswith("builtin/")
        ],
        "lenses": sorted(path.stem for path in _LENS_DIR.glob("*.md") if path.is_file()),
        "max_debate_rounds": DEFAULT_DEBATE_ROUNDS,
    }


@router.post("/definitions/copy", status_code=201)
def _copy_definition(source_id: Annotated[str, Query()], definition_id: Annotated[str, Query()]):
    if not source_id.startswith("builtin/"):
        raise HTTPException(400, "Choose a built-in template to copy")
    return _create_definition(definition_id, _read_document(source_id))


@router.post("/definitions", status_code=201)
def _blank_definition(definition_id: Annotated[str, Query()]):
    return _create_definition(definition_id, {
        "schema_version": 1,
        "variables": [{"name": "goal", "value_type": "string", "required": True}],
        "nodes": [
            {"kind": "collect", "node_id": "collect", "outputs": [{"name": "snapshot", "schema": "snapshot/v1"}]},
            {"kind": "report", "node_id": "report", "inputs": [{"name": "main_result", "schema": "decision/v1"}],
             "outputs": [{"name": "report_md", "schema": "report_md/v1"}]},
        ],
        "edges": [{"source": "collect", "target": "report"}],
    })


def _create_definition(definition_id: str, source: dict[str, Any]):
    path = _definition_path(definition_id, writable=True)
    if not definitions.valid_definition_name(path.stem):
        raise HTTPException(400, "Expected a portable slug for the new definition ID")
    with _locked_directory(path.parent / ".definitions.lock") as directory:
        try:
            os.stat(path if directory is None else path.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise HTTPException(409, "A definition with that ID already exists")
        document = {**source, "definition_id": definition_id, "revision": 1}
        document.pop("migrated_from", None)
        # Template coordinates are defaults, not moves made in the editor.
        document["nodes"] = [
            {key: value for key, value in node.items() if key != "position"}
            for node in document["nodes"]
        ]
        definition = _compile(document)
        _profile(definition)
        return _write_document(path, document, definition, directory)


@router.get("/definitions/{definition_id:path}")
def _get_definition(definition_id: str):
    return _read_document(definition_id)


@router.put("/definitions/{definition_id:path}")
def _save_definition(definition_id: str, document: dict[str, Any]):
    path = _definition_path(definition_id, writable=True)
    if document.get("definition_id") != definition_id:
        raise _invalid("definition_id", "Definition ID must match the document URL")
    from src.desk.migrate import record_migration_edit, trusted_migration

    migration_lock = path.parent.parent / ".migration.lock"
    with _locked_directory(migration_lock) as state_dir, _locked_directory(path.parent / ".definitions.lock") as directory:
        existing = _read_document(definition_id, path=path, directory=directory)
        if existing["revision"] != document.get("revision"):
            raise HTTPException(409, "This definition changed. Reopen it before saving.")
        source = existing.get("migrated_from")
        if not isinstance(source, str) or not trusted_migration(definition_id, source, existing["revision"]):
            source = None
        if "migrated_from" in document and document["migrated_from"] != source:
            raise _invalid("migrated_from", "Migration provenance is managed by the migrator")
        document = {**document, "migrated_from": source} if source is not None else document
        checked = _compile(document)
        _profile(checked)
        saved = {**document, "revision": checked.revision + 1}
        if source is not None:
            record_migration_edit(definition_id, source, checked.revision, directory=state_dir)
        return _write_document(path, saved, checked, directory)


@router.delete("/definitions/{definition_id:path}", status_code=204)
def _delete_definition(definition_id: str, revision: Annotated[int, Query(ge=1)]):
    path = _definition_path(definition_id, writable=True)
    with _locked_directory(path.parent / ".definitions.lock") as directory:
        if _read_document(definition_id, path=path, directory=directory).get("revision") != revision:
            raise HTTPException(409, "This definition changed. Reopen it before deleting.")
        if directory is None:
            definitions._check_directory(path.parent)
        os.unlink(path if directory is None else path.name, dir_fd=directory)
    return Response(status_code=204)


@router.post("/validate")
def _validate(document: dict[str, Any]):
    source = document.get("migrated_from")
    if source is not None:
        from src.desk.migrate import trusted_migration

        definition_id = document.get("definition_id")
        if not isinstance(definition_id, str):
            raise _invalid("migrated_from", "Migration provenance is managed by the migrator")
        try:
            existing = _read_document(definition_id)
        except HTTPException as exc:
            raise _invalid("migrated_from", "Migration provenance is managed by the migrator") from exc
        if existing.get("migrated_from") != source:
            raise _invalid("migrated_from", "Migration provenance is managed by the migrator")
        revision = document.get("revision")
        current_revision = existing.get("revision")
        if revision != current_revision:
            # Older receipts may only prove the publication still on disk.
            if (type(revision) is int and type(current_revision) is int and 1 <= revision < current_revision
                    and trusted_migration(definition_id, source, current_revision)):
                raise HTTPException(409, "This definition changed. Reopen it before saving.")
            raise _invalid("migrated_from", "Migration provenance is managed by the migrator")
    _profile(_compile(document))
    return {"valid": True}


@router.get("/plan")
def _plan(definition_id: str, as_of: str | None = None):
    document = _read_document(definition_id)
    if as_of is not None:
        document["as_of"] = as_of
    definition = _compile(document)
    profile = _profile(definition)
    collect = next(node for node in definition.nodes if node.kind is NodeKind.COLLECT)
    return {
        "definition_id": definition.definition_id,
        "revision": definition.revision,
        "schema_version": definition.schema_version,
        "as_of": definition.as_of,
        "variables": [asdict(variable) for variable in definition.variables],
        "data_requirements": [asdict(need) for need in collect.data_requirements],
        "budget": asdict(profile.run),
    }


@router.post("/runs")
def _launch(payload: dict[str, Any]):
    return launch_from_payload(payload)


def launch_from_payload(payload: dict[str, Any], *, compatibility: bool = False) -> dict:
    """Start a lead run using a Desk definition or a legacy preset name.

    Args:
        payload: Requested definition, inputs, revision and optional cutoff.
        compatibility: Also accept the legacy preset_name field.

    Returns:
        The pending run acknowledgment.

    Raises:
        HTTPException: If the definition, inputs or provider cannot be used.
    """
    from src.desk.entry import DeskModelConfigurationError, DeskRevisionConflict, DeskVariableError, start_desk_run

    definition_id = payload.get("definition_id")
    if definition_id is not None or not compatibility:
        if not isinstance(definition_id, str):
            raise HTTPException(400, "Expected a builtin/<id> or user/<id> definition.")
        _definition_path(definition_id)
        preset = definition_id
    else:
        preset = payload.get("preset_name", "")

    try:
        run_id = start_desk_run(
            preset, payload.get("user_vars", {}), revision=payload.get("revision"),
            as_of=payload.get("as_of"), language=payload.get("language"),
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, "Desk definition not found") from exc
    except DeskRevisionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except definitions.InvalidDeskDefinition:
        raise HTTPException(422, INVALID_DEFINITION_DETAIL) from None
    except DeskModelConfigurationError as exc:
        raise HTTPException(
            422, {"code": exc.code, "message": str(exc), "settings_path": "/settings"},
        ) from None
    except DeskVariableError as exc:
        raise HTTPException(422, {"code": exc.code, "message": str(exc), "fields": exc.fields}) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": run_id, "status": "pending", "preset_name": preset}


def _load_desk_run(run_id: str) -> tuple[SwarmStore, SwarmRun]:
    _validate_path_param(run_id, "run_id")
    store = SwarmStore(swarm_runs_root())
    run = store.load_run(run_id)
    if run is None or run.kind != "desk":
        raise HTTPException(404, "Desk run not found")
    return store, run


def _read_artifact(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise HTTPException(404, "Desk artifact is not available") from exc


def _run_definition(run_dir: Path) -> DeskDefinition:
    return validate_definition(_read_artifact(run_dir / "desk" / "definition.json"))


def _read_run_definition_snapshot(store: SwarmStore, run_id: str) -> dict[str, Any]:
    """Read the optional frozen definition used by the run projections.

    Args:
        store: Storage for the Desk run.
        run_id: ID of the Desk run.

    Returns:
        Frozen definition snapshot, or an empty mapping if unavailable.
    """
    try:
        run_dir = store.run_dir(run_id)
        document = _read_artifact(run_dir / "desk" / "definition.json")
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        return {}
    except (OSError, ValueError):
        _LOG.warning("Desk run definition snapshot could not be read", exc_info=True)
        return {}
    return document if isinstance(document, dict) else {}


def _run_definition_metadata(document: dict[str, Any]) -> dict[str, str | int]:
    definition_id = document.get("definition_id")
    revision = document.get("revision")
    if not isinstance(definition_id, str) or not definition_id.strip() or type(revision) is not int or revision < 1:
        return {}

    metadata: dict[str, str | int] = {"definition_id": definition_id, "revision": revision}
    for key in ("display_name", "title"):
        name = document.get(key)
        if isinstance(name, str) and name.strip():
            metadata["display_name"] = name
            break
    return metadata


def _run_step_labels(document: dict[str, Any], run: SwarmRun) -> dict[str, dict[str, str]]:
    if not document:
        return {}
    try:
        definition = validate_definition(document)
    except (ValueError, TypeError):
        _LOG.warning("Desk run definition could not be read for step labels", exc_info=True)
        return {}

    labels = {}
    saved_roles = {agent.id: agent.role for agent in run.agents}
    for node in definition.nodes:
        label = {"kind": node.kind.value}
        labels[node.node_id] = label
        if node.role_ref is None:
            continue
        if name := saved_roles.get(node.node_id):
            label["name_en"] = name
        try:
            card = definitions.load_role_card(node.role_ref.role_id)
        except (OSError, ValueError):
            continue
        if card.revision == node.role_ref.revision:
            label.update(name_en=card.name_en, name_zh=card.name_zh)
    return labels


def _run_item(store: SwarmStore, run: SwarmRun) -> dict:
    lead = read_lead_view(run.id)
    if lead is not None:
        settled, _ = store.project_run(run)
        return {
            "id": run.id, "definition_id": run.preset_name, "status": settled.status,
            "created_at": run.created_at, "display_name": lead.title,
            "lead": desk_run_payload(lead, store),
        }
    return {
        "id": run.id, "definition_id": run.preset_name, "status": run.status,
        "created_at": run.created_at,
        **_run_definition_metadata(_read_run_definition_snapshot(store, run.id)),
    }


@router.get("/runs")
def _list_runs(limit: Annotated[int, Query(ge=1, le=100)] = 20, session_id: str | None = None):
    store = SwarmStore(swarm_runs_root())
    runs = (
        run for run in store.list_runs(limit=sys.maxsize)
        if run.kind == "desk" and (session_id is None or run.session_id == session_id)
    )
    return [_run_item(store, run) for run in islice(runs, limit)]


@router.get("/runs/{run_id}/evidence")
def _evidence(run_id: str, node_id: str | None = None, snapshot_id: str | None = None):
    store, run = _load_desk_run(run_id)
    run_dir = store.run_dir(run_id)
    if read_lead_view(run_id) is not None:
        from src.desk.lead import _ledger

        if node_id not in (None, "lead"):
            raise HTTPException(404, "Desk evidence consumer not found")
        cutoff = next((event.data.get("as_of") for event in store.read_events(run_id)
                       if event.type == "desk.started"), None)
        ledger = _ledger(run_dir, datetime.fromisoformat(cutoff) if cutoff else None)
        return _evidence_projection(ledger, "lead", snapshot_id)

    definition = _run_definition(run_dir)
    grants = dict.fromkeys((node.node_id for node in definition.nodes), True)
    report_id = next(node.node_id for node in definition.nodes if node.kind is NodeKind.REPORT)
    if node_id is None:
        node_id = report_id
    if node_id not in grants or not _NODE_ID.fullmatch(node_id):
        raise HTTPException(404, "Desk evidence consumer not found")
    if node_id == report_id or snapshot_id is None:
        if node_id == report_id:
            artifact = store.read_desk_report_node(run, node_id)
            if artifact is None:
                raise HTTPException(404, "Desk artifact is not available")
        else:
            artifact = _read_artifact(run_dir / "desk" / "nodes" / f"{node_id}.json")
        artifact_snapshot = next(
            (item["snapshot_id"] for item in artifact["result"]["artifacts"] if item.get("snapshot_id")), None,
        )
        if snapshot_id is not None and snapshot_id != artifact_snapshot:
            raise HTTPException(404, "Desk evidence snapshot is not available")
        snapshot_id = artifact_snapshot
    if snapshot_id is None:
        raise HTTPException(404, "Desk evidence snapshot is not available")

    ledger = FileEvidenceLedger(run_dir / "desk", as_of=definition.as_of, node_grants=grants)
    return _evidence_projection(ledger, node_id, snapshot_id)


def _evidence_projection(ledger: FileEvidenceLedger, node_id: str, snapshot_id: str | None) -> Response:
    try:
        snapshot = ledger.get_snapshot(snapshot_id)
        projection = ledger.project(snapshot.snapshot_id, node_id=node_id)
    except LookupError as exc:
        raise HTTPException(404, "Desk evidence snapshot not found") from exc
    except ValueError as exc:
        raise HTTPException(409, "Desk evidence failed integrity verification") from exc
    # Snapshot membership is filtered to the projection before returning it;
    # membership in the ledger alone does not confer node visibility.
    visible = frozenset(record.evidence_id for record in projection.records)
    record_payloads = [
        {field.name: getattr(record, field.name) for field in fields(record)}
        for record in projection.records
    ]
    return Response(
        json.dumps({
            "node_id": node_id,
            "snapshot": asdict(replace(snapshot, evidence_ids=visible)),
            "projection": {
                "snapshot_id": projection.snapshot_id,
                "version": projection.version,
                "as_of": projection.as_of,
                "projection_hash": projection.projection_hash,
                "records": record_payloads,
            },
        }, default=_json_value),
        media_type="application/json",
    )


@router.get("/runs/{run_id}/debates")
def _debates(run_id: str):
    store, run = _load_desk_run(run_id)
    if read_lead_view(run_id) is not None:
        return []
    run_dir = store.run_dir(run_id)
    definition = _run_definition(run_dir)
    debates = []
    for node in definition.nodes:
        if node.kind is not NodeKind.DEBATE or not _NODE_ID.fullmatch(node.node_id):
            continue
        try:
            artifact = _read_artifact(run_dir / "desk" / "nodes" / f"{node.node_id}.json")
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            continue
        if artifact["debate"] is not None:
            debates.append({"node_id": node.node_id, **artifact["debate"]})
    return debates


@router.get("/runs/{run_id}/report")
def _report(run_id: str):
    store, run = _load_desk_run(run_id)
    lead = read_lead_view(run_id)
    markdown = lead.report_markdown if lead is not None else store.committed_desk_report(run)
    if not markdown:
        raise HTTPException(404, "Desk report is not available")
    return Response(
        markdown, media_type="text/markdown",
        headers={"Content-Disposition": 'attachment; filename="report.md"'},
    )
