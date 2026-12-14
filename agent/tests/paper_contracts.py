"""Regression-only validators for archived paper simulation payloads."""

import json
from pathlib import Path
from typing import Any

from src.paper.matching.schema import (
    SCHEMA_VERSIONS, SCHEMA_VERSION, SCHEMA_VERSION_V1_2, SCHEMA_VERSION_V1_3, SCHEMA_VERSION_V1_4,
)

_CONTRACT_SCHEMA_DIR = Path(__file__).parent / "fixtures" / "paper_trade" / "contracts"
_CONTRACT_SCHEMA_PATHS: dict[str, Path] = {
    SCHEMA_VERSION: _CONTRACT_SCHEMA_DIR / "paper_trade_step-v1.1.json",
    SCHEMA_VERSION_V1_2: _CONTRACT_SCHEMA_DIR / "paper_trade_step-v1.2.json",
    SCHEMA_VERSION_V1_3: _CONTRACT_SCHEMA_DIR / "paper_trade_step-v1.3.json",
    SCHEMA_VERSION_V1_4: _CONTRACT_SCHEMA_DIR / "paper_trade_step-v1.4.json",
}


# ── Contract schema loading + dependency-free subset validation ──


def load_contract_schema(
    name: str = "result", *, version: str = SCHEMA_VERSION
) -> dict[str, Any]:
    """Load one named jsonschema from a VD-13 contract file.

    ``name`` is ``"result"`` (success out-param) or ``"error_envelope"``;
    ``version`` is one of :data:`SCHEMA_VERSIONS` and defaults to the frozen
    pt-v1.1 file, so every existing caller keeps reading the same document.
    A v1.1 result validates ONLY against ``version="pt-v1.1"``; a v1.2 result
    (``engine_fingerprint`` present) validates against ``version="pt-v1.2"``;
    a v1.3 result additionally carries ``order_states`` and validates against
    ``version="pt-v1.3"``.  Read-only.
    """
    try:
        path = _CONTRACT_SCHEMA_PATHS[version]
    except KeyError:
        raise KeyError(
            f"unknown contract version {version!r}; available: {list(SCHEMA_VERSIONS)}"
        ) from None
    document = json.loads(path.read_text(encoding="utf-8"))
    schemas = document.get("schemas", {})
    if name not in schemas:
        raise KeyError(f"unknown contract schema {name!r}; available: {sorted(schemas)}")
    return schemas[name]


_TYPE_CHECKS: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list, tuple),
    "string": (str,),
    "boolean": (bool,),
}


def _type_matches(instance: Any, json_type: str) -> bool:
    if json_type == "null":
        return instance is None
    if json_type == "integer":
        return isinstance(instance, int) and not isinstance(instance, bool)
    if json_type == "number":
        return isinstance(instance, (int, float)) and not isinstance(instance, bool)
    if json_type == "boolean":
        return isinstance(instance, bool)
    expected = _TYPE_CHECKS.get(json_type)
    if expected is None or (json_type == "object" and isinstance(instance, bool)):
        return True  # unknown keyword value — not this validator's call
    return isinstance(instance, expected)


def _validate_node(instance: Any, schema: dict[str, Any], path: str, errors: list[str]) -> None:
    """Recursive subset validator: type/const/enum/required/properties/items/
    additionalProperties(bool).  Unknown keywords are ignored — the skeleton
    stays inside this subset so the hand-rolled pass is faithful."""
    if not isinstance(schema, dict):
        return
    json_type = schema.get("type")
    if isinstance(json_type, str) and not _type_matches(instance, json_type):
        errors.append(f"{path}: expected type {json_type!r}, got {type(instance).__name__}")
        return
    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {instance!r}")
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: value {instance!r} not in enum {schema['enum']}")
    if isinstance(instance, dict):
        for key in schema.get("required", ()):
            if key not in instance:
                errors.append(f"{path}: missing required property {key!r}")
        properties = schema.get("properties", {})
        for key, sub_schema in properties.items():
            if key in instance:
                _validate_node(instance[key], sub_schema, f"{path}.{key}", errors)
        if schema.get("additionalProperties") is False and properties:
            unknown = sorted(set(instance) - set(properties))
            for key in unknown:
                errors.append(f"{path}: additional property {key!r} is not allowed")
    if isinstance(instance, (list, tuple)):
        items_schema = schema.get("items")
        if isinstance(items_schema, dict):
            for i, item in enumerate(instance):
                _validate_node(item, items_schema, f"{path}[{i}]", errors)


def validate_payload(payload: Any, schema: dict[str, Any]) -> list[str]:
    """Validate ``payload`` against a contract schema; return error strings.

    Empty list = valid.  Deterministic order: schema-declared order for
    required/properties, index order for arrays.
    """
    errors: list[str] = []
    _validate_node(payload, schema, "$", errors)
    return errors
