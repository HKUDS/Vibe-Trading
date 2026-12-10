"""Load namespaced Desk YAML and compile role instances into frozen definitions."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import TypeVar

import yaml

from src.config.paths import get_runtime_root
from src.desk.contracts import (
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

_PACKAGE_DIR = Path(__file__).resolve().parent
_T = TypeVar("_T")


def _directory(namespace: str, *, roles: bool) -> Path:
    if namespace == "builtin":
        return _PACKAGE_DIR / ("roles" if roles else "templates")
    return get_runtime_root() / "desk" / ("roles" if roles else "definitions")


def _path(ref: str, *, roles: bool) -> Path:
    try:
        RoleRef(role_id=ref, revision=1)
    except ValueError as exc:
        raise ValueError(f"Expected a builtin/<id> or user/<id> reference, got {ref!r}") from exc
    namespace, name = ref.split("/", 1)
    return _directory(namespace, roles=roles) / f"{name}.yaml"


def _list_ids(*, roles: bool) -> tuple[str, ...]:
    return tuple(
        f"{namespace}/{path.stem}"
        for namespace in ("builtin", "user")
        for path in sorted(_directory(namespace, roles=roles).glob("*.yaml"))
        if path.is_file()
    )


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


def _read_yaml(path: Path, id_field: str, ref: str) -> dict:
    try:
        raw = _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), id_field)
    except (ValueError, yaml.YAMLError) as exc:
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


def compile_definition(document: Mapping[str, object]) -> DeskDefinition:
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

    Returns:
        The normalized definition after contract and graph validation.

    Raises:
        ValueError: If a role reference, revision, field or graph is invalid.
    """
    raw = _mapping(document, "definition")
    definition_id = raw.get("definition_id")
    migrated_from = raw.get("migrated_from")
    migrated = (
        isinstance(definition_id, str) and definition_id.startswith("user/")
        and isinstance(migrated_from, str) and bool(migrated_from.strip()) and migrated_from.isprintable()
    )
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
    return validate_definition({**raw, "nodes": nodes})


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
    path = _path(definition_id, roles=False)
    raw = _read_yaml(path, "definition_id", definition_id)
    try:
        return compile_definition(raw)
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
