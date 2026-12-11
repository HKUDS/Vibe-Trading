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
from src.providers.registry import get_provider_capabilities, provider_requires_key
from src.providers.request_guards import _validate_authorization_credential
from src.providers.selection import LLM_API_KEY_PLACEHOLDERS, is_configured_secret
from src.providers.settings import CONFIG_LOCK, current_settings, resolve_config
from src.swarm.models import RunStatus, SwarmEvent, SwarmRun
from src.swarm.runtime import cancel_indexed_run
from src.swarm.store import SwarmStore, _RunStateLockError

from .contracts import DeskDefinition
from .definitions import load_definition
from .model_client import ProviderModelClient
from .nodes import COMPUTE_TOOLS, ModelClient
from .runner import DeskInputError, InitialFetcher, RefetchFetcher, _frozen_admission, _report_language, run_desk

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


class DeskLaunchConfigurationError(ValueError):
    """Desk launch settings could not be loaded."""


class DeskVariableError(DeskInputError):
    """A definition-level input error with field names for the launch client.

    Args:
        code: Stable code identifying why the inputs were rejected.
        message: Explanation that omits the submitted values.
        fields: Names of the rejected or missing inputs.
    """

    def __init__(self, code: str, message: str, fields: list[str]) -> None:
        super().__init__(message)
        self.code = code
        self.fields = fields


class DeskModelConfigurationError(ValueError):
    """An actionable local model configuration error.

    Args:
        code: Stable code for clients that translate launch errors.
        message: Safe explanation that excludes configuration values.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _mapping(value: object, source: str) -> dict:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError(f"{source} must contain a mapping with string keys")
    return value


def _yaml(path: Path) -> dict:
    try:
        return _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), path.name)
    except (OSError, UnicodeError, yaml.YAMLError, RecursionError) as exc:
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
    _modes(config.get("families"), "desk.yaml families")
    return config, rollback, preview


def select_swarm_engine(preset_id: str) -> tuple[bool, bool]:
    """Choose the compatibility engine and Desk preview setting.

    Args:
        preset_id: Classic preset name as used by both launch and inspect.

    Returns:
        Whether to use Desk, followed by its preview setting.
    """
    if not isinstance(preset_id, str):
        return False, True
    preset_id = preset_id.strip()
    try:
        config, rollback, preview = _desk_config()
        index = _yaml(_FAMILIES_PATH)
        if any(not isinstance(family, str) for family in index.values()):
            raise ValueError("families.yaml requires string family names")
        modes = config["families"]
        overrides = {}
        raw = get_env_value("VIBE_TRADING_DESK_FAMILIES")
        if raw and not rollback:
            overrides = _modes(json.loads(raw), "VIBE_TRADING_DESK_FAMILIES")
    except (ValueError, RecursionError):
        _LOG.warning("Invalid Desk family configuration; falling back to classic")
        return False, True
    for source, configured in (("desk.yaml", modes), ("VIBE_TRADING_DESK_FAMILIES", overrides)):
        unknown = configured.keys() - set(index.values())
        if unknown:
            _LOG.warning("Unknown Desk family keys in %s: %r", source, sorted(unknown))
    family = index.get(preset_id)
    if rollback or family is None:
        return False, preview

    # A classic user YAML can shadow a built-in with the same name.
    from src.swarm.presets import USER_PRESETS_DIR, resolve_preset_path

    path = resolve_preset_path(preset_id)
    if path is not None and path.parent == USER_PRESETS_DIR:
        return False, preview
    modes = {**modes, **overrides}
    return modes.get(family) == "desk", preview


def migrate_presets_best_effort() -> None:
    """Try user preset migration and log any failure without blocking the caller."""
    try:
        module = import_module(_MIGRATION_MODULE)
        report = module.ensure_user_presets_migrated()
    except Exception:
        _LOG.warning("Desk user-preset migration failed", exc_info=True)
    else:
        failures = sum(preset.status == "failed" for preset in report.presets)
        if failures:
            _LOG.warning("Desk migration failed for %d user presets; see the migration report", failures)


def _provider_model_client(registry: ToolRegistry) -> ProviderModelClient:
    settings: dict[str, str] = {}
    try:
        with CONFIG_LOCK:
            settings = current_settings()
            snapshot = resolve_config(environment=settings)
    except Exception as exc:
        # Custom credentials are read through optional OS vault backends with their own errors.
        if settings.get("LANGCHAIN_PROVIDER", "").strip().lower() == "custom":
            raise DeskModelConfigurationError(
                "desk_custom_provider_unavailable", "Activate a custom provider with an API key in Settings.",
            ) from exc
        if not isinstance(exc, (RuntimeError, ValueError, OSError)):
            raise
        raise DeskModelConfigurationError(
            "desk_model_configuration_invalid", "Check the model provider configuration in Settings.",
        ) from exc

    try:
        client = ProviderModelClient(registry, snapshot=snapshot)
    except ValueError as exc:
        raise DeskModelConfigurationError(
            "desk_model_provider_unsupported", "Select a provider that supports Desk's output-token limits in Settings.",
        ) from exc
    if not snapshot.model.strip():
        raise DeskModelConfigurationError("desk_model_missing", "Select a model in Settings.")

    caps = get_provider_capabilities(snapshot.provider, snapshot.model)
    secret = snapshot.api_key or (snapshot.auth_token if snapshot.backend == "anthropic" else "")
    if provider_requires_key(caps.name) and not is_configured_secret(secret, LLM_API_KEY_PLACEHOLDERS):
        raise DeskModelConfigurationError("desk_model_key_missing", "Add an API key for the model provider in Settings.")
    try:
        _validate_authorization_credential(secret, source="Desk model credential")
    except RuntimeError as exc:
        raise DeskModelConfigurationError(
            "desk_model_configuration_invalid", "Check the model provider configuration in Settings.",
        ) from exc
    return client


def _validate_launch_variables(definition: DeskDefinition, user_vars: Mapping[str, str]) -> None:
    """Apply the runner's input rules before assembling launch dependencies."""
    declared = {spec.name for spec in definition.variables}
    undeclared = sorted(user_vars.keys() - declared)
    if undeclared:
        raise DeskVariableError(DeskInputError.code, "Desk user_vars contains undeclared inputs", undeclared)

    missing = []
    for spec in definition.variables:
        if spec.required:
            default = "" if spec.default is None else str(spec.default)
            if not user_vars.get(spec.name, default).strip():
                missing.append(spec.name)
    if missing:
        raise DeskVariableError("desk_missing_user_vars", "Desk user_vars is missing required inputs", missing)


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
    language: str | None = None,
    actual_token_limit: int | None = None,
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
        as_of: Optional ISO 8601 historical cutoff requiring frozen collection and refetch.
        language: Optional UI locale recorded at launch.
        actual_token_limit: Optional cap on actual provider input and output tokens.

    Returns:
        The run with its ID, tasks, agents and pending status.

    Raises:
        FileNotFoundError: If the requested definition does not exist.
        DeskModelConfigurationError: If the configured model cannot launch a Desk run.
        DeskRevisionConflict: If the expected revision differs from the loaded definition.
        DeskVariableError: If the inputs include undeclared fields or omit required fields.
        ValueError: If the definition, inputs, language or point-in-time collectors cannot be used.
    """
    language = _report_language(language)
    migrate_presets_best_effort()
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
    if as_of:
        definition = replace(definition, as_of=datetime.fromisoformat(as_of))
    # Fail before constructing a default provider. The runner applies the same
    # check to callers that bypass this entry point.
    _frozen_admission(definition.as_of, model_client, initial_fetch, refetch_fetch)
    _validate_launch_variables(definition, user_vars)
    if registry is None:
        from src.tools import build_swarm_registry

        names = {need.tool_name for node in definition.nodes for need in node.data_requirements if need.tool_name}
        registry = build_swarm_registry(sorted(names | COMPUTE_TOOLS.keys()), policy=policy)
    return run_desk(
        definition, variables=user_vars, store=store, registry=registry, initial_fetch=initial_fetch,
        refetch_fetch=refetch_fetch, model_client=model_client or _provider_model_client(registry),
        session_id=session_id, preset_name=preset_id, preview=preview, background=True,
        live_callback=live_callback, record_usage=record_usage, language=language,
        actual_token_limit=actual_token_limit,
    )


def start_swarm_run(
    runtime: SwarmRuntime,
    preset_id: str,
    user_vars: dict[str, str],
    *,
    definition_id: str | None = None,
    revision: int | None = None,
    as_of: str | None = None,
    language: str | None = None,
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
        language: Optional UI locale for a Desk launch.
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
        try:
            _, rollback, preview = _desk_config()
        except ValueError as exc:
            raise DeskLaunchConfigurationError("Desk launch configuration is invalid.") from exc
        if rollback:
            raise ValueError("Desk launches are disabled while rollback_to_classic is enabled.")
        if not isinstance(definition_id, str) or not definition_id.startswith(("builtin/", "user/")):
            raise ValueError("Expected a builtin/<id> or user/<id> definition.")
        if not isinstance(user_vars, dict) or not all(isinstance(value, str) for value in user_vars.values()):
            raise ValueError("Desk user_vars must map input names to strings.")
        return start_desk_run(
            definition_id, user_vars, store=runtime._store, policy=runtime.policy, preview=preview,
            revision=revision, as_of=as_of, language=language, **desk_options,
        )
    use_desk, preview = select_swarm_engine(preset_id) if prior is None else (False, False)
    if not use_desk:
        migrate_presets_best_effort()
        return runtime.start_run(preset_id, user_vars, **kwargs)
    return start_desk_run(
        preset_id, user_vars, store=runtime._store, policy=runtime.policy, preview=preview,
        language=language, **desk_options,
    )


def cancel_swarm_run(
    runtime: SwarmRuntime, store: SwarmStore, run_id: str, *, raise_lock_errors: bool = False,
) -> bool:
    """Cancel a run through its owner or the shared cross-process marker.

    Args:
        runtime: Classic runtime available to the caller.
        store: Shared storage for the target run.
        run_id: ID of the run to cancel.
        raise_lock_errors: Propagate store lock refusals to a caller that can distinguish them.

    Returns:
        Whether the owner signalled cancellation or the store queued it.

    Raises:
        ValueError: If the run state lock refused cancellation and raise_lock_errors is set.
    """
    try:
        run = store.load_run(run_id)
        status = store.reconcile_run(run, write=False).status if run is not None else None
        active = status in (RunStatus.pending, RunStatus.running)
        if run is not None and run.kind != "desk" and not active:
            return False
        return runtime.cancel_run(run_id) or cancel_indexed_run(run_id) or (active and store.request_cancel(run_id))
    except _RunStateLockError:
        if raise_lock_errors:
            raise
        return False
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
        card = json.loads((store.run_dir(run.id) / _CARD_PATH).read_text(encoding="utf-8"))
        preview, language = card.get("preview"), card.get("language")
    except (AttributeError, OSError, ValueError):
        preview, language = None, None
    return {
        "kind": "desk",
        **({"preview": preview} if type(preview) is bool else {}),
        **({"language": language} if isinstance(language, str) else {}),
    }
