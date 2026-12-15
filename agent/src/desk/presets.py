"""Legacy user preset lookup and Desk summaries."""

from __future__ import annotations

from dataclasses import asdict
from importlib.resources import files
from pathlib import Path

import yaml


USER_PRESETS_DIR = Path.home() / ".vibe-trading" / "swarm" / "presets"


def _validate_preset_name(name: str) -> str:
    """Reject names that are empty or could escape a presets directory."""
    cleaned = (name or "").strip()
    if not cleaned or cleaned in {".", ".."} or "/" in cleaned or "\\" in cleaned:
        raise ValueError(f"invalid preset name: {name!r}")
    return cleaned


def resolve_preset_path(name: str) -> Path | None:
    """Locate a legacy user preset for migration.

    Args:
        name: Preset name without the .yaml extension.

    Returns:
        Path to the user file, or None if absent.

    Raises:
        ValueError: If the name is blank, dot-only as . or .., or contains a path separator.
    """
    cleaned = _validate_preset_name(name)
    path = USER_PRESETS_DIR / f"{cleaned}.yaml"
    return path if path.is_file() else None


def list_presets() -> list[dict]:
    """List current Desk definitions for clients using the old preset URL.

    Returns:
        Preset summaries with user definitions taking precedence by name.
    """
    from src.desk.definitions import list_definition_ids, load_definition
    from src.desk.entry import migrate_presets_best_effort

    migrate_presets_best_effort()
    labels = yaml.safe_load(files("src.desk").joinpath("template_labels.yaml").read_text(encoding="utf-8"))
    rows = {}
    for ref in sorted(list_definition_ids()):
        scope, name = ref.split("/", 1)
        try:
            definition = load_definition(ref)
        except (OSError, ValueError):
            continue
        label = labels.get(name, {}) if scope == "builtin" else {}
        rows[name] = {
            "name": name, "title": definition.display_name or label.get("title") or name,
            "description": label.get("description", ""),
            "agent_count": sum(
                len(node.parameters.seats) if node.kind == "debate" else int(node.role_ref is not None)
                for node in definition.nodes
            ),
            "variables": [asdict(item) for item in definition.variables],
            "source": "bundled" if scope == "builtin" else "user",
        }
    return [rows[key] for key in sorted(rows)]
