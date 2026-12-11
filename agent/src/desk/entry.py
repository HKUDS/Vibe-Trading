"""Route compatibility starts and launch Desk through the shared Swarm store."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from src.config.accessor import get_env_value
from src.product.tool_policy import ToolPolicy
from src.swarm.models import SwarmEvent, SwarmRun
from src.swarm.runtime import cancel_indexed_run
from src.swarm.store import SwarmStore

from .definitions import load_definition
from .model_client import ProviderModelClient
from .nodes import COMPUTE_TOOLS, ModelClient
from .runner import InitialFetcher, RefetchFetcher, run_desk

if TYPE_CHECKING:
    from src.agent.tools import ToolRegistry
    from src.swarm.runtime import SwarmRuntime

_LOG = logging.getLogger(__name__)
_CONFIG_PATH = Path(__file__).with_name("desk.yaml")
_FAMILIES_PATH = Path(__file__).with_name("families.yaml")
_CARD_PATH = Path("desk") / "run_card.json"
_MIGRATION_MODULE = "src.desk.migrate"
DESK_RETRY_ERROR = "Desk checkpoints cannot be retried through Swarm. Start a new run explicitly."


class DeskRevisionConflict(ValueError):
    """Signal that the requested revision differs from the loaded definition."""


def _mapping(value: object, source: str) -> dict:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError(f"{source} must contain a mapping with string keys")
    return value


def _yaml(path: Path) -> dict:
    try:
        return _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), path.name)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Cannot load {path.name}") from exc


def _modes(value: object, source: str) -> dict:
    modes = _mapping(value, source)
    if any(mode not in ("classic", "desk") for mode in modes.values()):
        raise ValueError(f"{source} modes must be classic or desk")
    return modes


def _desk_config() -> tuple[dict, bool, bool]:
    config = _yaml(_CONFIG_PATH)
    rollback, preview = config.get("rollback_to_classic"), config.get("preview")
    if type(rollback) is not bool or type(preview) is not bool:
        raise ValueError("desk.yaml requires boolean preview and rollback_to_classic")
    return config, rollback, preview


def _selection(preset_id: str) -> tuple[bool, bool]:
    if not isinstance(preset_id, str) or not _FAMILIES_PATH.is_file():
        return False, True
    preset_id = preset_id.strip()
    config, rollback, preview = _desk_config()
    if rollback:
        return False, preview

    family = _yaml(_FAMILIES_PATH).get(preset_id)
    if not isinstance(family, str):
        return False, preview

    # A classic user YAML can shadow a built-in with the same name.
    from src.swarm import presets

    path = presets.resolve_preset_path(preset_id)
    if path is not None and path.parent == presets.USER_PRESETS_DIR:
        return False, preview

    modes = _modes(config.get("families"), "desk.yaml families")
    raw = get_env_value("VIBE_TRADING_DESK_FAMILIES")
    if raw:
        try:
            overrides = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("VIBE_TRADING_DESK_FAMILIES must be a JSON object") from exc
        modes = {**modes, **_modes(overrides, "VIBE_TRADING_DESK_FAMILIES")}
    return modes.get(family) == "desk", preview


def _migrate() -> None:
    try:
        module = import_module(_MIGRATION_MODULE)
        migrate = getattr(module, "ensure_user_presets_migrated", None)
        if migrate is not None:
            migrate()
    except ModuleNotFoundError as exc:
        if exc.name != _MIGRATION_MODULE:
            _LOG.warning("Desk user-preset migration could not load a dependency", exc_info=True)
    except Exception:
        _LOG.warning("Desk user-preset migration failed", exc_info=True)


def start_desk_run(
    preset_id: str,
    user_vars: Mapping[str, str],
    *,
    store: SwarmStore,
    policy: ToolPolicy,
    preview: bool = True,
    session_id: str | None = None,
    live_callback: Callable[[SwarmEvent], None] | None = None,
    record_usage: Callable[[dict], None] | None = None,
    registry: ToolRegistry | None = None,
    model_client: ModelClient | None = None,
    initial_fetch: InitialFetcher | None = None,
    refetch_fetch: RefetchFetcher | None = None,
    revision: int | None = None,
    as_of: str | None = None,
) -> SwarmRun:
    """Start a Desk run and return its persisted pending snapshot.

    Args:
        preset_id: A compatibility preset name or a namespaced Desk definition ID.
        user_vars: Template input values.
        store: Shared run and event storage used by the calling surface.
        policy: Caller policy used to construct a local-only registry.
        preview: Whether this run is marked as a preview.
        session_id: Optional session that owns the run.
        live_callback: Optional callback for events already persisted to disk.
        record_usage: Optional usage sink for the calling turn.
        registry: Optional registry supplied by a trusted host or offline harness.
        model_client: Optional model client for offline or host-controlled execution.
        initial_fetch: Optional frozen or host-controlled initial collector.
        refetch_fetch: Optional frozen or host-controlled collector for late selectors.
        revision: Optional expected revision of the definition shown to the caller.
        as_of: Optional ISO 8601 historical cutoff requiring both frozen collectors.

    Returns:
        The run with its ID, tasks, agents and pending status.

    Raises:
        FileNotFoundError: If the requested definition does not exist.
        DeskRevisionConflict: If the expected revision differs from the loaded definition.
        ValueError: If the definition, inputs or point-in-time collectors cannot be used.
    """
    _migrate()
    definition_id = preset_id.strip()
    if "/" not in definition_id:
        definition_id = f"builtin/{definition_id}"
    definition = load_definition(definition_id)
    if revision is not None:
        if type(revision) is not int or revision < 1:
            raise ValueError("Desk revision must be a positive integer.")
        if definition.revision != revision:
            raise DeskRevisionConflict(
                f"Desk definition revision changed from {revision} to {definition.revision}. Refresh the plan and try again."
            )
    if as_of is not None and not isinstance(as_of, str):
        raise ValueError("Desk as_of must be an ISO 8601 string.")
    if (as_of or definition.as_of is not None) and (initial_fetch is None or refetch_fetch is None):
        raise ValueError("Historical Desk runs require frozen collectors. Live research tools are disabled.")
    if as_of:
        definition = replace(definition, as_of=datetime.fromisoformat(as_of))
    if registry is None:
        from src.tools import build_swarm_registry

        names = {need.tool_name for node in definition.nodes for need in node.data_requirements if need.tool_name}
        registry = build_swarm_registry(sorted(names | COMPUTE_TOOLS.keys()), policy=policy)
    return run_desk(
        definition, variables=user_vars, store=store, registry=registry, initial_fetch=initial_fetch,
        refetch_fetch=refetch_fetch, model_client=model_client or ProviderModelClient(registry),
        session_id=session_id, preset_name=preset_id, preview=preview, background=True,
        live_callback=live_callback, record_usage=record_usage,
    )


def start_swarm_run(
    runtime: SwarmRuntime,
    preset_id: str,
    user_vars: dict[str, str],
    *,
    definition_id: str | None = None,
    revision: int | None = None,
    as_of: str | None = None,
    **kwargs,
) -> SwarmRun:
    """Dispatch an explicit Desk start or a compatibility start.

    Args:
        runtime: Calling surface's classic Swarm runtime.
        preset_id: Legacy preset name.
        user_vars: Legacy template input values.
        definition_id: Explicit built-in or user Desk definition, independent of the family toggle.
        revision: Expected revision for an explicit Desk launch.
        as_of: Optional historical cutoff for an explicit Desk launch.
        **kwargs: Existing runtime launch options.

    Returns:
        Pending snapshot from the selected engine.

    Raises:
        FileNotFoundError: If the preset selected by the dispatcher is missing.
        ValueError: If the config, preset, or launch parameters are invalid.
    """
    prior = kwargs.get("resume_from")
    if prior is not None and getattr(prior, "kind", None) == "desk":
        raise ValueError(DESK_RETRY_ERROR)
    desk_options = {key: kwargs[key] for key in ("session_id", "live_callback", "record_usage") if key in kwargs}
    if definition_id is not None:
        if prior is not None:
            raise ValueError(DESK_RETRY_ERROR)
        _, rollback, preview = _desk_config()
        if rollback:
            raise ValueError("Desk launches are disabled while rollback_to_classic is enabled.")
        if not isinstance(definition_id, str) or not definition_id.startswith(("builtin/", "user/")):
            raise ValueError("Expected a builtin/<id> or user/<id> definition.")
        if not isinstance(user_vars, dict) or not all(isinstance(value, str) for value in user_vars.values()):
            raise ValueError("Desk user_vars must map input names to strings.")
        return start_desk_run(
            definition_id, user_vars, store=runtime._store, policy=runtime.policy, preview=preview,
            revision=revision, as_of=as_of, **desk_options,
        )
    if revision is not None or as_of not in (None, ""):
        raise ValueError("Desk revision and as_of require definition_id.")
    use_desk, preview = _selection(preset_id) if prior is None else (False, False)
    if not use_desk:
        _migrate()
        return runtime.start_run(preset_id, user_vars, **kwargs)
    return start_desk_run(preset_id, user_vars, store=runtime._store, policy=runtime.policy, preview=preview, **desk_options)


def cancel_swarm_run(runtime: SwarmRuntime, store: SwarmStore, run_id: str) -> bool:
    """Cancel a run through its owner, with cross-process support for Desk.

    Args:
        runtime: Classic runtime available to the caller.
        store: Shared storage for the target run.
        run_id: ID of the run to cancel.

    Returns:
        Whether the owner signalled cancellation or the Desk store queued it.
    """
    if runtime.cancel_run(run_id) or cancel_indexed_run(run_id):
        return True
    try:
        run = store.load_run(run_id)
        return run is not None and run.kind == "desk" and store.request_cancel(run_id)
    except (OSError, ValueError):
        return False


def desk_card_fields(store: SwarmStore, run: SwarmRun) -> dict[str, str | bool]:
    """Project run-card metadata pinned at Desk launch.

    Args:
        store: Shared storage containing the run.
        run: Current run snapshot.

    Returns:
        Desk card metadata or an empty mapping for a classic run.
    """
    if run.kind != "desk":
        return {}
    try:
        preview = json.loads((store.run_dir(run.id) / _CARD_PATH).read_text(encoding="utf-8")).get("preview")
    except (AttributeError, OSError, ValueError):
        preview = None
    return {"kind": "desk", **({"preview": preview} if type(preview) is bool else {})}
