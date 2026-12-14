"""Load namespaced Desk YAML and compile role instances into frozen definitions."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from errno import ELOOP, ENOTDIR
from graphlib import TopologicalSorter
from pathlib import Path, PureWindowsPath
from typing import Any, TypeVar
from uuid import uuid4

import yaml

from src.config.paths import get_runtime_root
from src.desk.contracts import (
    DEFAULT_DEBATE_ROUNDS,
    Allocation,
    DataRequirement,
    DeskDefinition,
    NodeKind,
    PortSpec,
    RoleCard,
    RoleMode,
    RoleRef,
    validate_definition,
)
from src.projects.files import locked, write_atomic

_PACKAGE_DIR = Path(__file__).resolve().parent
_T = TypeVar("_T")
_DEFINITION_NAME = re.compile(r"[a-z0-9_-]+")
_RESERVED_NAME = re.compile(r"con|prn|aux|nul|com[1-9]|lpt[1-9]")


class UnsafeDeskPath(ValueError):
    """The requested Desk file or a directory below its trusted root is unsafe."""


class InvalidDeskDefinition(ValueError):
    """A stored definition exists but cannot be loaded or compiled."""


def valid_definition_name(name: str) -> bool:
    """Check a definition stem against the portable Desk naming rules.

    Args:
        name: Definition ID without its namespace.

    Returns:
        Whether it is a slug usable as a YAML filename on supported platforms.
    """
    return bool(_DEFINITION_NAME.fullmatch(name) and not _RESERVED_NAME.fullmatch(name))


def _check_regular(path: Path, *, directory: bool = False) -> None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    if directory:
        valid = stat.S_ISDIR(mode) and not getattr(path, "is_junction", lambda: False)()
    else:
        valid = stat.S_ISREG(mode)
    if not valid:
        raise UnsafeDeskPath("Desk paths must use regular files and directories")


def _trusted_directory(directory: Path) -> tuple[Path, tuple[str, ...]]:
    if directory.parent == _PACKAGE_DIR:
        return _PACKAGE_DIR, (directory.name,)
    runtime = get_runtime_root().absolute()
    if runtime == runtime.parent:
        return runtime, directory.absolute().relative_to(runtime).parts
    return runtime.parent.resolve(), (runtime.name, *directory.absolute().relative_to(runtime).parts)


def _check_directory(directory: Path) -> None:
    root, components = _trusted_directory(directory)
    for part in components:
        root /= part
        _check_regular(root, directory=True)


@contextmanager
def _directory_handle(directory: Path, *, create: bool = False):
    if os.open not in os.supports_dir_fd:  # Windows
        _check_directory(directory)
        if create:
            directory.mkdir(parents=True, exist_ok=True)
        yield None
        return

    root, components = _trusted_directory(directory)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    if create:
        root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, flags)
    try:
        for part in components:
            if create:
                try:
                    os.mkdir(part, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, flags, dir_fd=fd)
            except OSError as exc:
                if exc.errno in (ELOOP, ENOTDIR):
                    raise UnsafeDeskPath("Desk paths must use regular files and directories") from exc
                raise
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read_bytes_at(path: Path, directory: int | None) -> bytes:
    if directory is None:
        _check_directory(path.parent)
        _check_regular(path)
    name = path if directory is None else path.name
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise UnsafeDeskPath("Desk paths must use regular files and directories")
        return stream.read()


def _regular_bytes(path: Path) -> bytes:
    _check_regular(path)
    with _directory_handle(path.parent) as directory:
        return _read_bytes_at(path, directory)


def _atomic_text_at(path: Path, content: str, directory: int | None) -> None:
    if directory is None:
        _check_directory(path.parent)
        write_atomic(path, content)
        return
    temporary = f".{uuid4().hex}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def _directory(namespace: str, *, roles: bool) -> Path:
    if namespace == "builtin":
        return _PACKAGE_DIR / ("roles" if roles else "templates")
    return get_runtime_root() / "desk" / ("roles" if roles else "definitions")


def _split_ref(ref: str, *, roles: bool) -> tuple[str, str]:
    try:
        RoleRef(role_id=ref, revision=1)
    except ValueError as exc:
        raise ValueError(f"Expected a builtin/<id> or user/<id> reference, got {ref!r}") from exc
    namespace, name = ref.split("/", 1)
    if not roles and os.name == "nt":
        # A legacy stem may contain punctuation, but cannot address an NTFS
        # alternate stream or a Windows device.
        if re.search(r'[<>:"|?*]', name) or PureWindowsPath(f"{name}.yaml").is_reserved():
            raise ValueError("Invalid Desk definition filename")
    return namespace, name


def _path(ref: str, *, roles: bool) -> Path:
    namespace, name = _split_ref(ref, roles=roles)
    directory = _directory(namespace, roles=roles)
    _check_directory(directory)
    path = directory / f"{name}.yaml"
    _check_regular(path)
    return path


def _list_ids(*, roles: bool) -> tuple[str, ...]:
    refs = []
    for namespace in ("builtin", "user"):
        directory = _directory(namespace, roles=roles)
        try:
            _check_directory(directory)
        except UnsafeDeskPath:
            continue
        for path in sorted(directory.glob("*.yaml")):
            if path.is_symlink() or not path.is_file():
                continue
            ref = f"{namespace}/{path.stem}"
            if not roles:
                try:
                    _split_ref(ref, roles=False)
                except ValueError:
                    continue
            refs.append(ref)
    return tuple(refs)


def list_role_ids() -> tuple[str, ...]:
    """List packaged and user role file references in namespace order.

    Returns:
        Namespaced role IDs. Individual files are validated when loaded.
    """
    return _list_ids(roles=True)


def list_definition_ids() -> tuple[str, ...]:
    """List packaged template and user definition file references.

    Returns:
        Namespaced definition IDs. Individual files are validated when loaded.
    """
    return _list_ids(roles=False)


def _mapping(value: object, field: str) -> dict:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{field}: expected a mapping with string keys")
    return dict(value)


def _read_yaml(path: Path, id_field: str, ref: str, *, directory: int | None = None) -> dict:
    try:
        data = _regular_bytes(path) if directory is None else _read_bytes_at(path, directory)
        raw = _mapping(yaml.safe_load(data.decode("utf-8")), id_field)
    except (ValueError, yaml.YAMLError, RecursionError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if raw.setdefault(id_field, ref) != ref:
        raise ValueError(f"{path}: {id_field} must match {ref!r}")
    return raw


def _sequence(value: object, field: str) -> list | tuple:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field}: expected a sequence")
    return value


def _many(
    value: object, field: str, parse: Callable[[object, str], _T],
) -> tuple[_T, ...]:
    return tuple(parse(item, f"{field}[{index}]") for index, item in enumerate(_sequence(value, field)))


def _struct(cls: type[_T], value: object, field: str) -> _T:
    fields = _mapping(value, field)
    try:
        return cls(**fields)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field}: {exc}") from exc


def _nonempty_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}: expected a non-empty string")
    return value


def _parse_port(value: object, field: str) -> PortSpec:
    port = _struct(PortSpec, value, field)
    _nonempty_text(port.name, f"{field}.name")
    _nonempty_text(port.schema, f"{field}.schema")
    if type(port.multiple) is not bool:
        raise ValueError(f"{field}.multiple: expected a boolean")
    return port


def _parse_need(value: object, field: str) -> DataRequirement:
    need = _struct(DataRequirement, value, field)
    for name in ("need_id", "data_surface", "tool_name", "port"):
        item = getattr(need, name)
        if item is not None:
            _nonempty_text(item, f"{field}.{name}")
    return need


def _parse_card_fields(raw: dict, prefix: str = "") -> None:
    parsers = {
        "methods": _nonempty_text,
        "skills": _nonempty_text,
        "input_ports": _parse_port,
        "output_fields": _parse_port,
        "data_requirements": _parse_need,
    }
    for name, parse in parsers.items():
        if name in raw and (not prefix or raw[name] is not None):
            raw[name] = _many(raw[name], f"{prefix}{name}", parse)
    if "requires_compute" in raw and raw["requires_compute"] is not None:
        if type(raw["requires_compute"]) is not bool:
            raise ValueError(f"{prefix}requires_compute: expected a boolean")


def _parse_mode(value: object, field: str) -> RoleMode:
    raw = _mapping(value, field)
    _nonempty_text(raw.get("name"), f"{field}.name")
    _parse_card_fields(raw, f"{field}.")
    return _struct(RoleMode, raw, field)


def _effective(card: RoleCard, mode: RoleMode | None, field: str):
    override = getattr(mode, field, None)
    return getattr(card, field) if override is None else override


def _check_card_ports(card: RoleCard, mode: RoleMode | None, prefix: str) -> None:
    for field in ("input_ports", "output_fields"):
        ports = _effective(card, mode, field)
        if len({item.name for item in ports}) != len(ports):
            raise ValueError(f"{prefix}{field}: duplicate port name")
    inputs = {port.name for port in _effective(card, mode, "input_ports")}
    for index, need in enumerate(_effective(card, mode, "data_requirements")):
        if need.port is not None and need.port not in inputs:
            raise ValueError(f"{prefix}data_requirements[{index}].port: unknown input {need.port!r}")


def load_role_card(role_id: str) -> RoleCard:
    """Load a role from exactly the given namespace.

    Args:
        role_id: Namespaced YAML file reference, without an extension.

    Returns:
        The immutable role card and its declared modes.

    Raises:
        FileNotFoundError: If the specified role file does not exist.
        ValueError: If the namespace, YAML, or role fields are invalid.
    """
    path = _path(role_id, roles=True)
    raw = _read_yaml(path, "role_id", role_id)
    try:
        for field in ("name_zh", "name_en", "group"):
            _nonempty_text(raw.get(field), field)
        _parse_card_fields(raw)
        if "requires_compute" in raw and raw["requires_compute"] is None:
            raise ValueError("requires_compute: expected a boolean")
        if "source_refs" in raw:
            raw["source_refs"] = _many(raw["source_refs"], "source_refs", _nonempty_text)
        if raw.get("default_budget") is not None:
            raw["default_budget"] = _struct(Allocation, raw["default_budget"], "default_budget")
        raw["modes"] = _many(raw.get("modes", ()), "modes", _parse_mode)
        card = _struct(RoleCard, raw, "role card")
        if len({mode.name for mode in card.modes}) != len(card.modes):
            raise ValueError("modes: duplicate name")
        _check_card_ports(card, None, "")
        for index, mode in enumerate(card.modes):
            _check_card_ports(card, mode, f"modes[{index}].")
        return card
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def _find_mode(card: RoleCard, name: object, field: str) -> RoleMode | None:
    if name is None:
        return None
    for mode in card.modes:
        if mode.name == name:
            return mode
    raise ValueError(f"{field}: unknown mode {name!r} on {card.role_id}")


def _resolve_node(value: object, field: str, cards: dict[str, RoleCard], *, migrated: bool) -> dict:
    node = _mapping(value, field)
    try:
        kind = NodeKind(node.get("kind"))
    except ValueError as exc:
        raise ValueError(f"{field}.kind: {exc}") from exc
    if "migration_source" in node:
        raise ValueError(f"{field}.migration_source: derived from definition migrated_from")
    if "custom_instructions" in node and not migrated:
        raise ValueError(f"{field}.custom_instructions: requires a user definition with migrated_from")
    limited_tools = None
    if "data_requirement_tools" in node:
        tools_field = f"{field}.data_requirement_tools"
        if not migrated or kind is not NodeKind.ROLE:
            raise ValueError(f"{tools_field}: requires a migrated user role node")
        limited_tools = frozenset(_many(node.pop("data_requirement_tools"), tools_field, _nonempty_text))
    if node.get("role_ref") is None:
        return node

    ref_field = f"{field}.role_ref"
    raw_ref = _mapping(node["role_ref"], ref_field)
    role_id = _nonempty_text(raw_ref.get("role_id"), f"{ref_field}.role_id")
    if role_id not in cards:
        try:
            cards[role_id] = load_role_card(role_id)
        except (OSError, ValueError) as exc:
            raise ValueError(f"{ref_field}: {exc}") from exc
    card = cards[role_id]
    raw_ref.setdefault("revision", card.revision)
    ref = _struct(RoleRef, raw_ref, ref_field)
    if ref.revision != card.revision:
        raise ValueError(f"{ref_field}.revision: {role_id} has revision {card.revision}, requested {ref.revision}")

    for key in ("inputs", "outputs", "data_requirements"):
        if key in node:
            raise ValueError(f"{field}.{key}: declared by {card.role_id}")
    mode = _find_mode(card, node.get("mode"), f"{field}.mode")
    inputs = _effective(card, mode, "input_ports")
    inputs += _many(node.pop("additional_inputs", ()), f"{field}.additional_inputs", _parse_port)
    requirements = _effective(card, mode, "data_requirements")
    if limited_tools is not None:
        extra = limited_tools - {need.tool_name for need in requirements}
        if extra:
            raise ValueError(f"{tools_field}: tools outside {card.role_id}: {', '.join(sorted(extra))}")
        requirements = tuple(need for need in requirements if need.tool_name is None or need.tool_name in limited_tools)
    if kind is NodeKind.DEBATE and node.get("parameters") is not None:
        params_field = f"{field}.parameters"
        parameters = _mapping(node["parameters"], params_field)
        for index, raw_seat in enumerate(_sequence(parameters.get("seats", ()), f"{params_field}.seats")):
            seat_field = f"{params_field}.seats[{index}]"
            seat = _mapping(raw_seat, seat_field)
            seat_mode = _find_mode(card, seat.get("mode"), f"{seat_field}.mode")
            if seat_mode is not None:
                requirements += _effective(card, seat_mode, "data_requirements")

    return {
        **node,
        "role_ref": ref,
        "inputs": inputs,
        "outputs": _effective(card, mode, "output_fields"),
        "data_requirements": tuple(dict.fromkeys(requirements)),
    }


def _collect_requirements(requirements: Iterable[DataRequirement]) -> tuple[DataRequirement, ...]:
    by_surface: dict[tuple[str, str | None], DataRequirement] = {}
    for need in requirements:
        key = (need.data_surface, need.tool_name)
        existing = by_surface.get(key)
        if existing is None:
            by_surface[key] = replace(need, port=None)
        elif need.required and not existing.required:
            by_surface[key] = replace(existing, required=True)
    return tuple(by_surface.values())


@dataclass(frozen=True)
class _PlaybookOptions:
    adaptive: bool = False
    deliver_by: str | None = None
    synthesis_only: bool = False
    supplied_only: bool = False
    locked: tuple[str, ...] = ()
    stages: tuple[tuple[str, ...], ...] | None = None
    required: Mapping[str, bool] | None = None
    blind_pairs: tuple[tuple[str, str], ...] = ()
    pair_rounds: Mapping[str, int] | None = None
    report_sections: tuple[str, ...] | None = None
    goal: str | None = None
    decision_sections: tuple[str, ...] = ()


def _control_predecessors(definition: DeskDefinition) -> dict[str, list[str]]:
    parents: dict[str, list[str]] = {node.node_id: [] for node in definition.nodes}
    for edge in definition.edges:
        if edge.binding is None:
            parents[edge.target].append(edge.source)
    return parents


def _control_stages(definition: DeskDefinition) -> tuple[tuple[str, ...], ...]:
    """Group delegable roles by their earliest stage in the control graph."""
    order = {node.node_id: index for index, node in enumerate(definition.nodes)}
    roles = {node.node_id for node in definition.nodes if node.kind not in (NodeKind.COLLECT, NodeKind.REPORT)}
    sorter = TopologicalSorter(_control_predecessors(definition))
    sorter.prepare()
    stages = []
    while sorter.is_active():
        ready = sorter.get_ready()
        stage = tuple(sorted(roles.intersection(ready), key=order.__getitem__))
        if stage:
            stages.append(stage)
        sorter.done(*ready)
    return tuple(stages)


def _playbook_options(value: object, definition: DeskDefinition) -> _PlaybookOptions:
    raw = _mapping(value, "playbook")
    if raw.keys() - {"stages", "required", "blind_pairs", "pair_rounds", "report_sections", "goal", "adaptive", "deliver_by", "locked", "synthesis_only", "supplied_only"}:
        raise ValueError("playbook: unknown fields")
    roles = {
        node.node_id: node for node in definition.nodes if node.kind not in (NodeKind.COLLECT, NodeKind.REPORT)
    }
    stages = None
    if "stages" in raw:
        stages = _many(raw["stages"], "playbook.stages", lambda row, field: _many(row, field, _nonempty_text))
        ids = [node_id for stage in stages for node_id in stage]
        if not all(stages) or len(ids) != len(roles) or set(ids) != roles.keys():
            raise ValueError("playbook.stages: each role must appear exactly once in a non-empty stage")
    required = _mapping(raw.get("required", {}), "playbook.required")
    if required.keys() - roles.keys() or any(type(flag) is not bool for flag in required.values()):
        raise ValueError("playbook.required: expected a boolean for each named role")

    pairs = []
    if "blind_pairs" in raw:
        stage_of = {
            node_id: index
            for index, stage in enumerate(stages if stages is not None else _control_stages(definition))
            for node_id in stage
        }
        paired = set()
        for index, pair in enumerate(_sequence(raw["blind_pairs"], "playbook.blind_pairs")):
            field = f"playbook.blind_pairs[{index}]"
            ids = _many(pair, field, _nonempty_text)
            if len(ids) != 2 or ids[0] == ids[1] or paired.intersection(ids):
                raise ValueError(f"{field}: expected two distinct roles that are each paired only once")
            bull, bear = ids
            if any(node_id not in roles or roles[node_id].kind is not NodeKind.ROLE for node_id in ids):
                raise ValueError(f"{field}: expected two ordinary role steps")
            if stage_of[bull] != stage_of[bear]:
                raise ValueError(f"{field}: both roles must be in the same stage")
            pairs.append((bull, bear))
            paired.update(ids)
    pair_rounds = _mapping(raw.get("pair_rounds", {}), "playbook.pair_rounds")
    if pair_rounds.keys() - {bull for bull, _ in pairs} or any(
        type(n) is not int or not 1 <= n <= DEFAULT_DEBATE_ROUNDS for n in pair_rounds.values()
    ):
        raise ValueError("playbook.pair_rounds: specify one or two rounds keyed by the first seat of a blind pair")
    sections = None
    decisions = []
    if "report_sections" in raw:
        headings = []
        for index, section in enumerate(_sequence(raw["report_sections"], "playbook.report_sections")):
            field = f"playbook.report_sections[{index}]"
            if isinstance(section, Mapping):
                if section.keys() != {"title", "role"} or section["role"] != "decision":
                    raise ValueError(f"{field}: expected a title and role: decision")
                heading = _nonempty_text(section["title"], f"{field}.title")
                decisions.append(heading)
            else:
                heading = _nonempty_text(section, field)
            headings.append(heading)
        if decisions and len({title.casefold() for title in headings}) != len(headings):
            raise ValueError("playbook.report_sections: decision headings must be unique")
        sections = tuple(headings)
    goal = _nonempty_text(raw["goal"], "playbook.goal") if "goal" in raw else None
    adaptive = raw.get("adaptive", False)
    deliver_by = raw.get("deliver_by")
    locked = _many(raw.get("locked", []), "playbook.locked", _nonempty_text)
    if type(adaptive) is not bool or len(set(locked)) != len(locked) or not set(locked) <= roles.keys():
        raise ValueError("Use a boolean adaptive flag and unique existing locked seats")
    if deliver_by is not None and (not isinstance(deliver_by, str) or deliver_by not in roles):
        raise ValueError("deliver_by must identify a role in the workflow")
    synthesis_only = raw.get("synthesis_only", False)
    supplied_only = raw.get("supplied_only", False)
    if type(synthesis_only) is not bool or type(supplied_only) is not bool:
        raise ValueError("synthesis_only and supplied_only must be booleans")
    if supplied_only and any(n.handoffs or n.evidence_handoffs or n.tool_allowlist or n.skill_allowlist
                             for n in definition.nodes):
        raise ValueError("supplied_only cannot run explicit tools or artifact handoffs")
    if synthesis_only:
        if not deliver_by or len(roles) < 2:
            raise ValueError("synthesis_only requires a named author and a separate research contributor")
        author = roles[deliver_by]
        downstream = any(e.source == deliver_by and e.target in roles for e in definition.edges)
        if (author.kind is NodeKind.DEBATE or any(deliver_by in pair for pair in pairs)
                or (stages and deliver_by not in stages[-1]) or downstream
                or author.handoffs or author.evidence_handoffs
                or any(h["source"] == deliver_by for node in definition.nodes
                       for h in (*node.handoffs, *node.evidence_handoffs))):
            raise ValueError("synthesis_only needs an individual terminal seat without research handoffs")
    return _PlaybookOptions(
        synthesis_only=synthesis_only, supplied_only=supplied_only,
        adaptive=adaptive, deliver_by=deliver_by, locked=locked,
        stages=stages, required=required, blind_pairs=tuple(pairs), pair_rounds=pair_rounds,
        report_sections=sections, goal=goal, decision_sections=tuple(decisions),
    )


def compile_definition(
    document: Mapping[str, object], *, _migration: tuple[str, str, int] | None = None,
) -> DeskDefinition:
    """Resolve a Desk authoring document into the frozen graph contract.

    The document uses the contract field names. Nodes with a ``role_ref``
    derive their ports and needs from the selected card and mode. A role
    instance can declare ``additional_inputs`` for workflow-specific bindings
    using distinct port names. An omitted role revision pins the currently
    loaded card. The collect node receives the union of card needs, keyed by
    data surface and tool. A migrated user role may narrow its card's
    tool-backed needs via ``data_requirement_tools``; a migrated user definition
    may preserve step text in ``custom_instructions``. Node-local ports stay on
    their consuming nodes.

    Args:
        document: Parsed authoring definition with references to role cards.
        _migration: Internal authorization for a migration undergoing publication.

    Returns:
        The normalized definition after contract and graph validation.

    Raises:
        ValueError: If a role reference, revision, field or graph is invalid.
    """
    return _compile_document(document, _migration=_migration)[0]


def _compile_document(
    document: Mapping[str, object], *, _migration: tuple[str, str, int] | None = None,
) -> tuple[DeskDefinition, _PlaybookOptions]:
    raw = _mapping(document, "definition")
    options = raw.pop("playbook", {})
    definition_id = raw.get("definition_id")
    migrated_from = raw.get("migrated_from")
    claims_migration = (
        isinstance(definition_id, str) and definition_id.startswith("user/")
        and isinstance(migrated_from, str) and bool(migrated_from.strip()) and migrated_from.isprintable()
    )
    migrated = False
    if claims_migration:
        from src.desk.migrate import trusted_migration

        identity = (definition_id, migrated_from, raw.get("revision"))
        migrated = _migration == identity or trusted_migration(*identity)
    cards: dict[str, RoleCard] = {}
    nodes = [
        _resolve_node(value, f"nodes[{index}]", cards, migrated=migrated)
        for index, value in enumerate(_sequence(raw.get("nodes"), "nodes"))
    ]
    collect_needs = _collect_requirements(
        need for node in nodes if node.get("role_ref") is not None
        for need in node["data_requirements"]
    )
    for index, node in enumerate(nodes):
        if node.get("kind") == NodeKind.COLLECT:
            if "data_requirements" in node:
                raise ValueError(f"nodes[{index}].data_requirements: derived from role nodes")
            node["data_requirements"] = collect_needs
    if migrated_from is not None and not migrated:
        raise ValueError("migrated_from: expected a trusted migration receipt")
    definition = validate_definition({**raw, "nodes": nodes})
    return definition, _playbook_options(options, definition)


def load_definition_document(definition_id: str) -> dict:
    """Read the authoring YAML, including its optional playbook settings.

    Args:
        definition_id: Namespaced YAML file reference, without an extension.

    Returns:
        The authoring document to pass to `compile_playbook`.

    Raises:
        FileNotFoundError: If the referenced definition does not exist.
        ValueError: If the name or YAML is invalid.
        OSError: If the file cannot be read.
    """
    return _read_yaml(_path(definition_id, roles=False), "definition_id", definition_id)


def load_definition(definition_id: str) -> DeskDefinition:
    """Load and compile a packaged template or user definition.

    Args:
        definition_id: Namespaced YAML file reference, without an extension.

    Returns:
        The validated definition with role revisions, ports and needs resolved.

    Raises:
        FileNotFoundError: If the referenced definition file does not exist.
        ValueError: If the namespace, file contents, or resolved graph is invalid.
    """
    path = None
    try:
        path = _path(definition_id, roles=False)
        raw = _read_yaml(path, "definition_id", definition_id)
        return compile_definition(raw)
    except FileNotFoundError:
        raise
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        raise InvalidDeskDefinition(f"{path or definition_id}: {exc}") from exc


@contextmanager
def _locked_directory(lock: Path):
    _check_regular(lock)
    with _directory_handle(lock.parent, create=True) as directory:
        if directory is None:
            with locked(lock):
                _check_directory(lock.parent)
                yield None
        else:
            import fcntl

            # Concurrent nonexclusive O_CREAT | O_NOFOLLOW can return ENOENT on macOS.
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                fd = os.open(lock.name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            except FileExistsError:
                fd = os.open(lock.name, flags, dir_fd=directory)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise UnsafeDeskPath("Desk definition lock must be a regular file")
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield directory
            finally:
                os.close(fd)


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
    _atomic_text_at(path, content, directory)
    return pinned
