"""Local setup checks shared by the settings page, CLI and agent. No outbound probes."""

from __future__ import annotations

import time

TUSHARE_TOKEN_PLACEHOLDERS = {"", "your-tushare-token"}
GILDATA_TOKEN_PLACEHOLDERS = {"", "your-gildata-token"}


def local_oauth_configured() -> bool:
    """Inspect the local Codex login without triggering refresh or invalidation.

    Returns:
        Whether the saved login has a currently unexpired access token.
    """
    from src.providers import openai_codex as codex

    try:
        token = codex._build_codex_token_storage().load()
        return bool(
            token and token.access and token.refresh and token.account_id
            and codex._token_expiry_ms(token) > time.time() * 1000
        )
    except Exception:
        return False


def _model(*, oauth_check=None):
    from src.providers.selection import (
        configured_provider_name, credential_status, custom_provider_option, provider_option,
    )
    from src.providers.settings import resolve_config

    config = resolve_config()
    if not config.model or not config.provider:
        return "missing", "model_required"
    option = provider_option(configured_provider_name(config.environment), config.environment)
    if config.provider == "custom":
        option = custom_provider_option({"model": config.model, "base_url": config.base_url})
    if not option:
        return "unavailable", "provider_unknown"
    effort = (config.options.langchain_reasoning_effort or "").strip().lower()
    if effort and effort not in option.reasoning_efforts:
        return "incomplete", "model_required"
    if option.auth_type == "api_key" and config.base_url:
        from src.providers.adapters.reasoning import _validate_moonshot_reasoning_effort
        from src.providers.discovery import _validate_model_base_url
        from src.providers.registry import get_provider_capabilities

        try:
            _validate_model_base_url(config.base_url)
            _validate_moonshot_reasoning_effort(
                get_provider_capabilities(option.name, config.model), config.model,
                effort, config.base_url,
            )
        except ValueError:
            return "incomplete", "model_required"
    if option.auth_type == "oauth":
        from src.providers.discovery import _validate_model_base_url
        from src.providers.openai_codex import validate_codex_base_url

        try:
            validate_codex_base_url(_validate_model_base_url(config.base_url or option.default_base_url))
        except ValueError:
            return "incomplete", "model_required"
        # Settings stays passive. Readiness can supply the runtime login check.
        if not (oauth_check or local_oauth_configured)():
            return "unavailable", "login_not_checked"
    elif option.auth_type == "gh_cli":
        # A full SDK login check can contact the provider. Never launch it here.
        if not config.api_key:
            return "unavailable", "login_not_checked"
    elif option.auth_type != "api_key" or option.api_key_required:
        key = config.api_key or (config.auth_token if config.backend == "anthropic" else "")
        if not credential_status(option, key)[0]:
            return "missing", "credentials_required"
    return "configured", "local_configuration"


def _data():
    from backtest.loaders import registry
    from src.config.accessor import get_env_config
    from src.providers.selection import is_configured_secret
    from src.providers.settings import current_settings

    values = current_settings()
    for market in registry.FALLBACK_CHAINS:
        order = registry.parse_source_order(values.get(registry.source_order_env_var(market), ""))
        order = registry.normalize_saved_source_order(market, order)
        if order and not registry.is_valid_source_order(market, order):
            return "incomplete", "invalid_market_order"
    data = get_env_config().data
    if is_configured_secret(data.tushare_token, TUSHARE_TOKEN_PLACEHOLDERS) or is_configured_secret(
        data.gildata_token, GILDATA_TOKEN_PLACEHOLDERS
    ):
        return "configured", "optional_credentials_present"
    return "optional", "optional_credentials_absent"


def _missing_sdk_credentials(connection, profile):
    """Check fallback configuration without unlocking a vault or contacting a broker."""
    from src.trading.connections import credential_field_catalog
    from src.trading.service import _sdk_module

    if connection.vault_bound or profile.transport != "broker_sdk":
        return False
    required = [f["name"] for f in credential_field_catalog(profile.id) if f.get("required", True)]
    if not required:
        return False
    sdk = _sdk_module(profile.connector)
    config = sdk.build_config(profile.config, {})
    # Connector checks include alternatives such as a local TAP proxy.
    missing = getattr(sdk, "_missing_fields", None)
    if missing:
        return bool(missing(config))
    return any(not getattr(config, field, None) for field in required)


def _broker():
    from src.trading.connections import ConnectionStore, is_portfolio_connection_profile, requires_account_selection
    from src.trading.profiles import profile_by_id

    connections = ConnectionStore().list()
    if not connections:
        return "optional", "no_connections"
    if len({c.id for c in connections}) != len(connections):
        return "incomplete", "portfolio_reads_unavailable"
    for connection in connections:
        profile = profile_by_id(connection.profile_id)
        if connection.credentials_pending or not is_portfolio_connection_profile(profile):
            return "incomplete", "portfolio_reads_unavailable"
        if requires_account_selection(profile) and not connection.account_ref:
            return "incomplete", "select_account"
        if connection.credentials_partial or _missing_sdk_credentials(connection, profile):
            return "incomplete", "credentials_required"
    return "configured", "readonly_connection_saved"


def _notifications():
    from src.config.loader import load_agent_config
    from src.channels.delivery import DIRECT
    from src.channels.targets import list_delivery_targets
    from src.notifications import service

    channels = load_agent_config(strict=True).channels
    targets = [t for t in list_delivery_targets(channels=channels) if t.channel in DIRECT | {"feishu"}]
    if not targets:
        return "optional", "no_targets"
    sections = channels.model_dump(mode="json", by_alias=False)
    for target in targets:
        issue = service.route_issue(target, sections.get(target.channel, {}))
        if issue:
            return issue
    host = service.status()
    if host["errors"]:
        return "unavailable", "sender_errors"
    if not host["online"]:
        return "configured", "sender_not_observed"  # CLI cannot infer the state of another process.
    if not all(service.route_ready(t, sections.get(t.channel, {})) for t in targets):
        return "incomplete", "target_not_ready"
    if all(service.test_confirmed(t, sections.get(t.channel, {})) for t in targets):
        return "verified", "test_accepted"
    return "configured", "test_required"


def inspect_setup():
    """Check the effective configuration without disclosing private values.

    Returns:
        Per-capability facts with stable UI action names and a check time.
    """
    rows = []
    for name, check in (("model", _model), ("data", _data), ("broker", _broker), ("notifications", _notifications)):
        try:
            state, reason = check()
        except Exception:
            # Isolate optional SDK/configuration errors and never return their payloads.
            state, reason = "unavailable", "check_failed"
        rows.append(
            {"capability": name, "state": state, "reason_code": reason, "checked_at": time.time(), "action": name}
        )
    return {"checks": rows}
