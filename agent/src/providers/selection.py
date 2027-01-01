"""Choosing a provider, model and reasoning effort among the server's own."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

from src.providers.adapters.reasoning import _validate_moonshot_reasoning_effort
from src.providers.discovery import LLMProviderOption, _validate_model_base_url
from src.providers.registry import catalog_connection_name, get_provider_capabilities, provider_catalog, setup_choices
from src.providers.settings import (
    ModelOptions, ProviderConfig, _connection_fields, current_settings, legacy_connection_owner, resolve_config,
)

SESSION_CONFIG_KEY = "model_selection"
SELECTION_FIELDS = ("provider", "model", "reasoning_effort")
LLM_API_KEY_PLACEHOLDERS = frozenset({
    "", "sk-or-v1-your-key-here", "sk-or-...here", "sk-xxx", "xxx", "gsk_xxx",
    "sk-ant-xxx", "nvapi-xxx", "sk-kimi-xxx",
}) | frozenset(
    option["key_placeholder"] for option in setup_choices() if option.get("key_placeholder")
)
LLM_PROVIDERS = [LLMProviderOption(**item) for item in provider_catalog()]
LLM_PROVIDER_BY_NAME = {provider.name: provider for provider in LLM_PROVIDERS}


def configured_provider_name(values: Mapping[str, str]) -> str:
    """Resolve the catalog selection used for the current credentials.

    Args:
        values: Effective model settings, excluding template defaults when configured.

    Returns:
        The provider option name, preserving unrecognized labels for diagnostics.
    """
    if name := values.get("LANGCHAIN_PROVIDER", "").strip():
        name = name.lower().replace("_", "-")
        # A runtime variant can have different credential slots from its
        # catalog parent. Preserve it on round-trip, unlike a spelling alias.
        if get_provider_capabilities(name).name == name:
            return name
        return catalog_connection_name(name)
    caps, _, _ = _connection_fields("openai", values.get("LANGCHAIN_MODEL_NAME"), values)
    return caps.name


def provider_option(name: str, values: Mapping[str, str]) -> LLMProviderOption | None:
    """Expose a legacy runtime variant only when it is the active connection.

    Args:
        name: Requested provider identifier.
        values: Effective server configuration.

    Returns:
        The provider metadata with its actual runtime credential slots, if available.
    """
    if option := LLM_PROVIDER_BY_NAME.get(name):
        return option
    parent = LLM_PROVIDER_BY_NAME.get(catalog_connection_name(name))
    if not parent or configured_provider_name(values) != name:
        return None
    caps = get_provider_capabilities(name)
    return parent.model_copy(update={
        "name": name, "label": name, "base_url_env": caps.base_url_env,
        "api_key_env": caps.api_key_env, "default_base_url": caps.default_base_url,
    })


# Keep a session’s selected provider credentials isolated from the server default.
_GENERIC_SETTINGS = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE")


class ModelSelectionError(ValueError):
    """A provider, model or effort the server will not use."""


@dataclass(frozen=True)
class ModelSelection:
    """A provider/model choice with an optional explicit reasoning effort."""

    provider: str
    model: str
    reasoning_effort: str = ""

    def to_dict(self) -> dict[str, str]:
        """Return the persisted form.

        Returns:
            Provider, model, and reasoning effort fields for persistence.
        """
        return {
            "provider": self.provider,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
        }


def is_configured_secret(value: str, placeholders: set[str] | frozenset[str]) -> bool:
    """Check whether a secret value is configured.

    Args:
        value: Raw secret value. Whitespace and surrounding quote characters are stripped.
        placeholders: Example values that do not count as configured, compared case-insensitively.

    Returns:
        True if the normalized value is nonempty and absent from the placeholder set.
    """
    normalized = value.strip().strip('"').strip("'")
    if not normalized:
        return False
    return normalized.lower() not in {p.lower() for p in placeholders}


def custom_provider_option(active: Mapping[str, str]) -> LLMProviderOption:
    """Describe the active custom profile as a provider option.

    Args:
        active: Active profile mapping supplying model and base_url.

    Returns:
        The provider option used by the settings form and selection rules for custom.
    """
    return LLMProviderOption(
        name="custom",
        label="Custom (credential vault)",
        api_key_env=None,
        base_url_env="OPENAI_BASE_URL",
        default_model=active["model"],
        default_base_url=active["base_url"],
        auth_type="credential_vault",
        reasoning_efforts=[],
    )


def check_provider_choice(
    provider: str, model: str, reasoning_effort: str | None, *, settings: Mapping[str, str] | None = None
) -> tuple[LLMProviderOption, str, str]:
    """Apply the catalog's rules to a provider, model and effort.

    Args:
        provider: Provider name as written by the caller.
        model: Model ID as written by the caller.
        reasoning_effort: Effort level, or None or an empty string to leave it unset.
        settings: Connection settings for an active legacy variant.

    Returns:
        The provider option, the stripped model ID, and the normalized effort.

    Raises:
        ModelSelectionError: If the provider is unknown, no custom profile is active, the model is
            invalid for the selection, or the effort is unsupported.
        ValueError: If the active custom profile is missing or lacks an API key.
    """
    name = provider.strip().lower()
    model_name = model.strip()
    if name == "custom":
        from src.providers.custom_profiles import active_provider_credentials

        try:
            active = active_provider_credentials()
        except (RuntimeError, KeyError) as exc:
            raise ModelSelectionError(str(exc) or "No custom provider is active") from exc
        if model_name != active["model"]:
            raise ModelSelectionError(
                "Edit and test a custom provider in the provider manager before activating it"
            )
        option = custom_provider_option(active)
    else:
        option = provider_option(name, settings or {})
        if option is None:
            raise ModelSelectionError("Unsupported LLM provider")
    if not model_name:
        raise ModelSelectionError("Model name is required")
    effort = (reasoning_effort or "").strip().lower()
    if effort and effort not in option.reasoning_efforts:
        raise ModelSelectionError(
            f"Reasoning effort must be one of {', '.join(option.reasoning_efforts)}, "
            "or empty to leave it unset"
        )
    return option, model_name, effort


def credential_status(option: LLMProviderOption, api_key: str) -> tuple[bool, Optional[str]]:
    """Report whether a provider has usable credentials on this server.

    Args:
        option: Provider option whose authentication method determines the credential check.
        api_key: API key the server holds for this provider. Login-based providers check their own
            credentials.

    Returns:
        A configured flag and an optional login description.
    """
    if option.auth_type == "oauth":
        try:
            from src.providers.openai_codex import get_openai_codex_login_status

            return bool(get_openai_codex_login_status()), None
        except Exception:
            return False, None
    if option.auth_type in {"gh_cli", "claude_cli", "agy_cli"}:
        try:
            if option.auth_type == "gh_cli":
                from src.providers.copilot_auth import get_copilot_auth_status as login_status
            elif option.auth_type == "agy_cli":
                from src.providers.agy_cli import get_agy_cli_auth_status as login_status
            else:
                from src.providers.claude_cli import get_claude_cli_auth_status as login_status

            authenticated, auth_status = login_status()
        except Exception:
            return False, None
        return authenticated, auth_status if authenticated else None
    from src.providers.request_guards import _validate_authorization_credential

    try:
        _validate_authorization_credential(api_key, source="provider credential")
    except RuntimeError:
        return False, None
    return is_configured_secret(api_key, LLM_API_KEY_PLACEHOLDERS), None


def parse_model_selection(raw: Any) -> ModelSelection:
    """Check a selection's shape without consulting the server's settings.

    Args:
        raw: Caller-supplied or stored mapping containing provider, model, and optional
            reasoning_effort.

    Returns:
        The parsed selection, ready for catalog validation.

    Raises:
        ModelSelectionError: If the value is not a mapping, includes unknown fields, or has fields
            of the wrong type.
    """
    if not isinstance(raw, Mapping):
        raise ModelSelectionError("A model selection must be an object")
    extra = sorted(str(key) for key in raw if key not in SELECTION_FIELDS)
    if extra:
        raise ModelSelectionError(
            f"A model selection accepts only {', '.join(SELECTION_FIELDS)}; "
            f"{', '.join(extra)} cannot be set per session. Endpoints, keys and "
            "headers come from the server's provider settings."
        )
    provider, model = raw.get("provider"), raw.get("model")
    effort = raw.get("reasoning_effort")
    if not isinstance(provider, str) or not isinstance(model, str):
        raise ModelSelectionError("provider and model must be strings")
    if effort is not None and not isinstance(effort, str):
        raise ModelSelectionError("reasoning_effort must be a string")
    return ModelSelection(provider, model, effort or "")


def selection_settings(selection: ModelSelection, base: Mapping[str, str]) -> dict[str, str]:
    """Return the server's settings with a selection applied, as a private copy.

    Args:
        selection: Validated selection to apply.
        base: The server's current settings.

    Returns:
        A copy with the selected provider, model, and effort. A different non-custom provider
        inherits generic OpenAI settings only when it owns the corresponding fields.
    """
    values = dict(base)
    configured = configured_provider_name(base)
    values["LANGCHAIN_PROVIDER"] = selection.provider
    values["LANGCHAIN_MODEL_NAME"] = selection.model
    values["LANGCHAIN_REASONING_EFFORT"] = selection.reasoning_effort
    if selection.provider not in {configured, "custom"}:
        caps = get_provider_capabilities(selection.provider)
        own = {caps.api_key_env, caps.base_url_env}
        if caps.api_key_env == "OPENAI_API_KEY" and legacy_connection_owner(base):
            own.clear()
        if "OPENAI_BASE_URL" in own:
            own.add("OPENAI_API_BASE")
        for key in _GENERIC_SETTINGS:
            if key not in own:
                values.pop(key, None)
    return values


def validate_model_selection(
    raw: Any, *, settings: Mapping[str, str] | None = None
) -> tuple[ModelSelection, ProviderConfig]:
    """Validate a selection and resolve the connection it would use.

    Args:
        raw: Caller-written or stored selection.
        settings: Server settings, defaulting to the current ones.

    Returns:
        The normalized selection and its resolved, immutable provider configuration.

    Raises:
        ModelSelectionError: If shape, catalog, endpoint setup, configuration, or required
            credential checks fail.
    """
    written = parse_model_selection(raw)
    base = current_settings() if settings is None else settings
    option, model, effort = check_provider_choice(
        written.provider, written.model, written.reasoning_effort, settings=base
    )
    selection = ModelSelection(option.name, model, effort)
    keyless = option.auth_type == "api_key" and not option.api_key_required
    configured_provider = configured_provider_name(base)
    if keyless and option.name != configured_provider and not str(
        base.get(option.base_url_env, "") or ""
    ).strip():
        # Require explicit setup when a provider has no credential to prove it.
        raise ModelSelectionError(
            f"Provider {option.name} needs no key, so it can be selected only after "
            f"the server sets {option.base_url_env}"
        )
    values = selection_settings(selection, base)
    try:
        config = resolve_config(environment=values)
        if option.auth_type == "api_key" and config.base_url:
            _validate_model_base_url(config.base_url)
            _validate_moonshot_reasoning_effort(
                get_provider_capabilities(option.name, model), model, effort, config.base_url
            )
    except (RuntimeError, KeyError, ValueError) as exc:
        raise ModelSelectionError(f"Provider {option.name} is not usable: {exc}") from exc
    key = config.api_key or (config.auth_token if config.backend == "anthropic" else "")
    configured, _hint = credential_status(option, key)
    if not configured and (option.api_key_required or option.auth_type != "api_key"):
        raise ModelSelectionError(
            f"Provider {option.name} has no credentials configured on this server"
        )
    return selection, config


def configured_selection(settings: Mapping[str, str] | None = None) -> ModelSelection:
    """Read the configured server selection.

    Args:
        settings: Server settings, defaulting to the current ones.

    Returns:
        The provider, model, and effort inherited by sessions without an override.
    """
    values = current_settings() if settings is None else settings
    options = ModelOptions(**values)
    return ModelSelection(
        configured_provider_name(values),
        options.langchain_model_name.strip(),
        options.langchain_reasoning_effort.strip().lower(),
    )
