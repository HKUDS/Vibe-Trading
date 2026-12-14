"""Compile user-facing Desk requests for the lead runtime."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING

from src.config.paths import get_runtime_root
from src.providers.registry import get_provider_capabilities, provider_requires_key
from src.providers.request_guards import _validate_authorization_credential
from src.providers.selection import LLM_API_KEY_PLACEHOLDERS, is_configured_secret
from src.providers.settings import CONFIG_LOCK, ProviderConfig, current_settings, resolve_config
from src.run_store.models import RunStatus, SwarmRun
from src.run_store.runtime import cancel_indexed_run
from src.run_store.store import SwarmStore, _RunStateLockError

from .contracts import DEFAULT_BUDGET_PROFILE, DeskDefinition
from .definitions import InvalidDeskDefinition, _compile_document, list_definition_ids, load_definition_document
from .model_client import _report_language
from .playbook import Playbook
from .runner import _overlay

if TYPE_CHECKING:
    from .migrate import MigrationReport

_LOG = logging.getLogger(__name__)
_CARD_PATH = Path("desk") / "run_card.json"
_MIGRATION_MODULE = "src.desk.migrate"


class DeskRevisionConflict(ValueError):
    """Signal that the requested revision differs from the loaded definition."""


class DeskVariableError(ValueError):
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


def migrate_presets_best_effort() -> MigrationReport | None:
    """Try user preset migration and log any failures.

    Returns:
        The migration outcomes, if the migration could run.
    """
    try:
        module = import_module(_MIGRATION_MODULE)
        report = module.ensure_user_presets_migrated()
    except Exception:
        _LOG.warning("Desk user-preset migration failed", exc_info=True)
    else:
        failures = sum(preset.status == "failed" for preset in report.presets)
        if failures:
            _LOG.warning("Desk migration failed for %d user presets; see the migration report", failures)
        return report
    return None


def _validate_model_configuration() -> ProviderConfig:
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

    from .lead_budget import _BOUNDED_BACKENDS, _UNBOUNDED_PROVIDERS

    if snapshot.backend not in _BOUNDED_BACKENDS or snapshot.provider in _UNBOUNDED_PROVIDERS:
        raise DeskModelConfigurationError(
            "desk_model_provider_unsupported", "Select a provider that supports Desk's output-token limits in Settings.",
        )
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
    return snapshot


def _validate_launch_variables(definition: DeskDefinition, user_vars: dict[str, str]) -> None:
    """Report definition input errors with their field names."""
    if not isinstance(user_vars, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in user_vars.items()
    ):
        raise ValueError("Desk user_vars must map input names to strings.")
    declared = {spec.name for spec in definition.variables}
    undeclared = sorted(user_vars.keys() - declared)
    if undeclared:
        raise DeskVariableError("desk_undeclared_user_vars", "Desk user_vars contains undeclared inputs", undeclared)

    missing = []
    for spec in definition.variables:
        if spec.required:
            default = "" if spec.default is None else str(spec.default)
            if not user_vars.get(spec.name, default).strip():
                missing.append(spec.name)
    if missing:
        raise DeskVariableError("desk_missing_user_vars", "Desk user_vars is missing required inputs", missing)


def resolve_desk_definition(preset_id: str) -> str:
    """Resolve a Desk reference, including names from the old preset inventory.

    Args:
        preset_id: A preset name or a namespaced Desk definition ID.

    Returns:
        The namespaced definition ID.

    Raises:
        ValueError: If the reference is missing or the old preset could not be migrated.
    """
    if not isinstance(preset_id, str) or not preset_id.strip():
        raise ValueError("Provide a Desk preset or definition ID.")
    preset_id = preset_id.strip()
    if "/" in preset_id:
        return preset_id

    from src.swarm.presets import USER_PRESETS_DIR, resolve_preset_path

    migration = migrate_presets_best_effort()
    source = resolve_preset_path(preset_id)
    runtime_source = get_runtime_root() / "swarm" / "presets" / f"{preset_id}.yaml"
    if (source is not None and source.parent == USER_PRESETS_DIR) or runtime_source.is_file():
        source = source if source is not None and source.parent == USER_PRESETS_DIR else runtime_source
        for item in migration.presets if migration is not None else ():
            if item.source == source.name and item.definition_id and item.status in {"migrated", "skipped", "backup_missing"}:
                return item.definition_id
        raise ValueError("The user preset could not be migrated. Check the Desk migration report.")
    saved_id = f"user/{preset_id}"
    return saved_id if saved_id in list_definition_ids() else f"builtin/{preset_id}"


def prepare_desk_playbook(
    preset_id: str, user_vars: dict[str, str], *, revision: int | None = None,
    language: str | None = None, prompt: str | None = None,
    user_authored: bool = True, inferred: dict[str, str] | None = None,
) -> tuple[Playbook, DeskDefinition]:
    """Load and compile exactly one revision of a saved Desk definition.

    Args:
        preset_id: Preset name or definition ID.
        user_vars: Values for the definition inputs.
        revision: Optional revision last viewed by the caller.
        language: Report locale.
        prompt: Original request from a conversational entry point.
        user_authored: Whether the prompt can supply instrument identity.
        inferred: Extracted inputs, filtered against the exact revision being compiled.

    Returns:
        The compiled playbook and its validated definition.

    Raises:
        FileNotFoundError: If the definition does not exist.
        DeskRevisionConflict: If the requested revision is stale.
        ValueError: If the reference, definition, variables or locale is invalid.
    """
    from .playbook import compile_playbook

    reference = resolve_desk_definition(preset_id)
    try:
        document = load_definition_document(reference)
        definition, _ = _compile_document(document)
    except FileNotFoundError:
        raise
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        raise InvalidDeskDefinition(f"Invalid stored Desk definition: {reference}") from exc
    if revision is not None:
        if type(revision) is not int or revision < 1:
            raise ValueError("Desk revision must be a positive integer.")
        if definition.revision != revision:
            raise DeskRevisionConflict(
                f"Desk definition revision changed from {revision} to {definition.revision}. Refresh the plan and try again."
            )
    if inferred:
        declared = {spec.name for spec in definition.variables}
        user_vars = {**{k: v for k, v in inferred.items() if k in declared}, **user_vars}
    _validate_launch_variables(definition, user_vars)
    playbook = compile_playbook(
        document, user_vars, _report_language(language), user_request=(prompt or "") if user_authored else None,
    )
    if prompt:
        from src.tools.redaction import redact_text

        request = redact_text(prompt.strip())
        if request and request not in playbook.goal:
            playbook = replace(playbook, goal=f"{playbook.goal}\n\n{request}")
    return playbook, definition


def launch_desk(
    preset_id: str, user_vars: dict[str, str], *, revision: int | None = None,
    as_of: str | None = None, language: str | None = None, session_id: str | None = None,
    prompt: str | None = None, user_authored: bool = True, inferred: dict[str, str] | None = None,
    identity_snapshot: dict | None = None,
) -> tuple[str, Playbook]:
    """Compile and launch a Desk run for CLI, API, MCP and agent callers.

    Args:
        preset_id: Saved or built-in definition.
        user_vars: Explicit definition inputs.
        revision: Optional expected revision.
        as_of: Historical cutoff, refused without trusted replay.
        language: Report locale.
        session_id: Hosting session from the caller.
        prompt: Original conversational input, absent on direct launches.
        user_authored: Whether the host trusts the prompt for instrument identity.
        inferred: Candidate inputs extracted from the prompt.
        identity_snapshot: Turn ledger supplied by the host, never by tool arguments.

    Returns:
        Run ID and the exact compiled playbook used to launch it.

    Raises:
        ValueError: Invalid definition, configuration, inputs or cutoff.
        OSError: Run storage or definition access failed.
    """
    from .lead import RunBudget, start_desk_run as launch

    playbook, definition = prepare_desk_playbook(
        preset_id, user_vars, revision=revision, language=language, prompt=prompt,
        user_authored=user_authored, inferred=inferred,
    )
    if as_of is not None or definition.as_of is not None:
        raise ValueError("Historical Desk runs require a cutoff and matching frozen replay")
    bindings = {}
    if prompt is None:
        _validate_model_configuration()
    else:
        bindings["identity_snapshot"] = identity_snapshot
    profile = DEFAULT_BUDGET_PROFILE
    budget = RunBudget(replace(profile, run=_overlay(profile.run, definition.budget_override)))
    return launch(playbook, as_of=None, budget=budget, origin_session=session_id, **bindings), playbook


def start_desk_run(
    preset_id: str, user_vars: dict[str, str], *, revision: int | None = None,
    as_of: str | None = None, language: str | None = None, session_id: str | None = None,
) -> str:
    """Start research from a saved definition on the shared lead runtime.

    Args:
        preset_id: Preset name or definition ID.
        user_vars: Values for the definition inputs.
        revision: Optional revision last viewed by the caller.
        as_of: Optional historical cutoff. Historical launch requires trusted replay.
        language: Report locale.
        session_id: Hosting chat session, if any.

    Returns:
        The durable run ID.

    Raises:
        ValueError: If the inputs, revision, cutoff or provider cannot be used.
        OSError: If the definition or run storage cannot be accessed.
    """
    run_id, _ = launch_desk(
        preset_id, user_vars, revision=revision, as_of=as_of, language=language, session_id=session_id,
    )
    return run_id


def cancel_desk_run_in_store(store: SwarmStore, run_id: str) -> bool:
    """Request cancellation only for the lead Desk implementation.

    Args:
        store: Shared storage for the target Desk run.
        run_id: ID of the run to cancel.

    Returns:
        Whether the cancellation request was recorded.

    Raises:
        ValueError: If the shared store rejects the run ID or state lock.
    """
    directory = store.run_dir(run_id)
    if directory.is_symlink() or not (directory / "lead.json").is_file():
        return False
    store.recover_desk_run(run_id)
    return store.request_cancel(run_id)


def cancel_swarm_run(
    store: SwarmStore, run_id: str, *, raise_lock_errors: bool = False,
) -> bool:
    """Cancel a run through its owner or the shared cross-process marker.

    Args:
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
        if run is not None and run.kind == "desk":
            return cancel_desk_run_in_store(store, run_id)
        if not active:
            return False
        return cancel_indexed_run(run_id) or store.request_cancel(run_id)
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
