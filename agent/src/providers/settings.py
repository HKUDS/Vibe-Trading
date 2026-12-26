"""Provider settings: private persistence and immutable per-client snapshots."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import Mapping

from pydantic import ConfigDict, Field, model_validator

from src.config.accessor import get_env_value, reset_env_config
from src.config.dotenv import _atomic_write_secret, _read_env_values, _write_env_values, render_env
from src.config.env_schema import LLMConfig, _numeric_type
from src.providers.registry import (
    ProviderCapabilities, get_provider_capabilities, provider_catalog, removed_provider_error,
)

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

logger = logging.getLogger(__name__)
CONFIG_LOCK = RLock()
AGENT_DIR = Path(__file__).resolve().parents[2]
_ENV_CANDIDATES = [Path.home() / ".vibe-trading" / ".env", AGENT_DIR / ".env", Path.cwd() / ".env"]
_ENV_LABELS = ("~/.vibe-trading/.env", "<AGENT_DIR>/.env", "<CWD>/.env")
_dotenv_loaded = False


class ModelOptions(LLMConfig):
    """Reuse the existing schema and defaults without reading ambient state."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore", frozen=True)
    anthropic_api_key: str = Field(alias="ANTHROPIC_API_KEY", default="", repr=False)

    @model_validator(mode="before")
    @classmethod
    def _load_from_env(cls, data):
        values = dict(data)
        for name, info in cls.model_fields.items():
            key = info.alias if info.alias in values else name
            numeric = _numeric_type(info.annotation)
            if key in values and numeric and isinstance(values[key], str):
                try:
                    values[key] = numeric(values[key])
                except ValueError:
                    values.pop(key)
        return values


@dataclass(frozen=True)
class ProviderConfig:
    """One resolved connection and generation snapshot; secrets never enter repr."""

    provider: str
    model: str
    backend: str
    base_url: str = field(repr=False)
    options: ModelOptions = field(repr=False)
    api_key: str = field(repr=False, default="")
    auth_token: str = field(repr=False, default="")
    environment: Mapping[str, str] = field(repr=False, default_factory=dict)


def current_settings() -> dict[str, str]:
    """Copy the process's current connection settings, `.env` included.

    Returns:
        A private copy of the process environment after dotenv loading, usable as a provider
        configuration snapshot.
    """
    with CONFIG_LOCK:
        _ensure_dotenv()
        return dict(os.environ)


def resolve_config(*, model_name: str | None = None, environment: Mapping[str, str] | None = None) -> ProviderConfig:
    """Resolve once from supplied settings and, for custom providers, the vault.

    Args:
        model_name: Optional model override.
        environment: Complete connection settings, or None for current settings.

    Returns:
        An immutable provider configuration with resolved connection fields for one client.
    """
    with CONFIG_LOCK:
        values = current_settings() if environment is None else dict(environment)
        options = ModelOptions(**values)
        provider = options.langchain_provider.strip().lower()
        model = model_name or options.langchain_model_name.strip()
        creds = get_llm_credentials(provider, model, environment=values)
        if provider == "custom":
            model = model_name or creds["model"]
        backend = get_provider_capabilities(provider).backend
        if backend == "anthropic":
            creds = {
                "api_key": values.get("ANTHROPIC_API_KEY", ""),
                "base_url": values.get("ANTHROPIC_BASE_URL")
                or values.get("ANTHROPIC_API_URL")
                or "https://api.anthropic.com",
            }
        if backend in {"openai_codex", "claude_cli", "agy_cli"}:
            creds["api_key"] = ""
        if backend == "openai_codex":
            creds["base_url"] = options.openai_codex_base_url
        return ProviderConfig(
            provider,
            model,
            backend,
            creds["base_url"],
            options,
            creds["api_key"],
            values.get("ANTHROPIC_AUTH_TOKEN", ""),
            MappingProxyType(values),
        )


def _redact_env_source(loaded: Path | None) -> str:
    """Map a resolved `.env` candidate to a stable, leak-free label."""
    if loaded is None:
        return "none (no .env file found)"
    for label, candidate in zip(_ENV_LABELS, _ENV_CANDIDATES):
        if loaded == candidate:
            return label
    return "<.env>"


def _load_env_file(path: Path) -> None:
    """Load a single .env file into os.environ without clobbering real vars."""
    if load_dotenv is not None:
        load_dotenv(dotenv_path=path, override=False)
    else:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key and key not in os.environ:
                os.environ[key] = value.strip().strip('"').strip("'")


def _ensure_dotenv() -> None:
    """Load `.env` from the first found candidate path."""
    global _dotenv_loaded
    if _dotenv_loaded:
        return
    loaded = None
    for candidate in _ENV_CANDIDATES:
        if candidate.exists():
            _load_env_file(candidate)
            loaded = candidate
            break
    if loaded is not None:
        reset_env_config()
    _dotenv_loaded = True
    logger.info("dotenv resolved from %s", _redact_env_source(loaded))


def _sync_provider_env() -> None:
    """Legacy initialization hook; no longer rewrites another provider's keys."""
    with CONFIG_LOCK:
        _ensure_dotenv()
        reset_env_config()


_GENERIC_CONNECTION = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE")


def legacy_connection_owner(values: Mapping[str, str]) -> ProviderCapabilities | None:
    """Identify a named provider using only a legacy generic connection.

    Args:
        values: Effective provider settings.

    Returns:
        The current owner, or None for native OpenAI or a dedicated connection.
    """
    caps = get_provider_capabilities(values.get("LANGCHAIN_PROVIDER"))
    if (
        caps.backend not in {"deepseek", "openai_compatible"}
        or caps.api_key_env in (None, "OPENAI_API_KEY")
        or caps.api_key_env in values or caps.base_url_env in values
        or not any(values.get(k) for k in _GENERIC_CONNECTION)
    ):
        return None
    return caps


def _connection_fields(provider, model, env):
    """Select connection fields once for the runtime and redacted diagnostics."""
    # A gateway may serve models named after another provider. An explicit
    # OpenAI connection takes precedence over legacy model-name inference.
    explicit = (provider or "").strip().lower() == "openai" and (
        bool(env.get("LANGCHAIN_PROVIDER")) or any(env.get(key) for key in _GENERIC_CONNECTION)
    )
    caps = get_provider_capabilities(provider, None if explicit else model)
    key_env, base_env = caps.api_key_env, caps.base_url_env

    # Legacy installations can configure a connection solely via OPENAI_*.
    # Once a named connection owns either setting, never splice in another
    # connection's key or endpoint. Keyless local adapters must stay keyless.
    generic = key_env == "OPENAI_API_KEY" or (key_env is not None and key_env not in env and base_env not in env)
    if generic and caps.backend in {"openai_compatible", "deepseek"}:
        key_env = "OPENAI_API_KEY"
    return caps, key_env, generic


def get_llm_credentials(
    provider: str | None,
    model: str | None,
    *, environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Resolve legacy-compatible credentials without changing process settings.

    Args:
        provider: Configured provider name.
        model: Configured model name, also used for legacy model-based inference.
        environment: Captured settings, or None for the current environment and login.

    Returns:
        Provider, API key, endpoint, and model. Custom profiles use the active vault record. Other
        providers use their applicable environment settings and defaults.

    Raises:
        ValueError: If the provider name was removed from the catalog.
    """
    env = os.environ if environment is None else environment
    normalized_provider = (provider or "").strip().lower().replace("_", "-")
    removed = removed_provider_error(normalized_provider)
    if removed is not None:
        raise ValueError(removed)
    if normalized_provider == "custom":
        from src.providers.custom_profiles import active_provider_credentials

        active = active_provider_credentials()
        return {"provider": "custom", **active}

    caps, key_env, generic = _connection_fields(provider, model, env)
    base_env = caps.base_url_env
    if key_env is None:
        api_key = "ollama" if caps.name == "ollama" else ""
    else:
        api_key = env.get(key_env, "")

    if caps.name == "copilot":
        from src.providers.copilot_auth import TOKEN_ENV_NAMES, is_supported_token, _gh_cli_token
        api_key = _gh_cli_token() if environment is None else next(
            (env[name].strip() for name in TOKEN_ENV_NAMES if is_supported_token(env.get(name, "").strip())),
            "",
        )

    base_url = (
        env.get(base_env, "")
        or (generic and (env.get("OPENAI_BASE_URL", "") or env.get("OPENAI_API_BASE", "")))
        or caps.default_base_url
    )
    if caps.name == "ollama":
        base_url = base_url.strip().rstrip("/")
        if base_url and not base_url.endswith("/v1"):
            base_url = f"{base_url}/v1"

    return {
        "provider": (provider or "").strip().lower(),
        "api_key": api_key,
        "base_url": base_url,
        "model": model or "",
    }


def secret_names() -> set[str]:
    """List settings assigned to desktop credential storage.

    Returns:
        The API key environment names from the provider catalog and the market data token names.
    """
    return {"ANTHROPIC_AUTH_TOKEN", "TUSHARE_TOKEN", "GILDATA_TOKEN"} | {p["api_key_env"] for p in provider_catalog() if p.get("api_key_env")}


@dataclass(frozen=True)
class SettingsStore:
    """Canonical dotenv settings; paths can be supplied by an embedding host."""

    path: Path = field(default_factory=lambda: Path.home() / ".vibe-trading" / ".env")
    legacy: Path = AGENT_DIR / ".env"
    example: Path = AGENT_DIR / ".env.example"

    def _source_path(self) -> Path | None:
        """Follow runtime precedence without adding a CWD to an embedded store."""
        candidates = (self.path, self.legacy)
        if candidates == tuple(_ENV_CANDIDATES[:2]):
            candidates = tuple(_ENV_CANDIDATES)
        return next((path for path in candidates if path.exists()), None)

    def _source_values(self, source: Path) -> dict[str, str]:
        """Keep unrelated project secrets out of a first save from the CWD."""
        values = _read_env_values(source)
        if source in (self.path, self.legacy):
            return values
        from src.config.env_schema import DataConfig

        names = {
            "LANGCHAIN_PROVIDER", "LANGCHAIN_MODEL_NAME", "LANGCHAIN_TEMPERATURE",
            "LANGCHAIN_REASONING_EFFORT", "TIMEOUT_SECONDS", "MAX_RETRIES",
            "TUSHARE_TOKEN", "GILDATA_TOKEN", "VIBE_TRADING_GILDATA_FEATURES",
        }
        names.update(info.alias for name, info in DataConfig.model_fields.items() if name.startswith("market_data_order_"))
        # A shared project may have keys for several unrelated services. Retain
        # only the connection selected in this file, never a process override.
        if values.get("LANGCHAIN_PROVIDER") or values.get("LANGCHAIN_MODEL_NAME"):
            caps, key, generic = _connection_fields(
                values.get("LANGCHAIN_PROVIDER") or "openai", values.get("LANGCHAIN_MODEL_NAME"), values
            )
            if caps.name != "custom":
                names.add(caps.base_url_env)
                if key:
                    names.add(key)
                if generic and key == "OPENAI_API_KEY":
                    names.update(_GENERIC_CONNECTION)
                if caps.backend == "anthropic":
                    names.update(("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_URL"))
        return {name: value for name, value in values.items() if name in names}

    def read(self) -> dict[str, str]:
        """Read settings from the first available configuration file.

        Returns:
            A settings mapping from the canonical, legacy, CWD, or example file. In desktop secure mode,
            secret entries reflect the process environment.
        """
        source = self._source_path()
        values = self._source_values(source) if source else _read_env_values(self.example)
        if get_env_value("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS") == "1":
            for key in secret_names():
                if get_env_value(key):
                    values[key] = get_env_value(key)
                elif key in values:
                    # Empty assignments explicitly disable legacy fallback.
                    values[key] = ""
        return values

    def _separate_legacy(self, updates):
        """Keep the old pair with its owner on a switch, without persisting process secrets."""
        if "LANGCHAIN_PROVIDER" not in updates:
            return {}
        saved = self.read() if self._source_path() else {}
        active = {**saved, **os.environ}
        old = legacy_connection_owner(active)
        if not old:
            return {}
        staying = get_provider_capabilities(updates["LANGCHAIN_PROVIDER"]).name == old.name
        if staying and old.base_url_env not in updates and old.api_key_env not in updates:
            return {}
        runtime = {}
        if active.get("OPENAI_API_KEY") and get_env_value("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS") == "1":
            raise ValueError("Restart Desktop to migrate the current provider's legacy credential before switching")
        if not staying:
            if "OPENAI_API_KEY" in saved:
                updates[old.api_key_env] = saved["OPENAI_API_KEY"]
            if saved.get("OPENAI_BASE_URL") or saved.get("OPENAI_API_BASE"):
                updates[old.base_url_env] = saved.get("OPENAI_BASE_URL") or saved["OPENAI_API_BASE"]
            creds = get_llm_credentials(old.name, None, environment=active)
            runtime = {old.base_url_env: creds["base_url"], old.api_key_env: creds["api_key"]}
        for name in _GENERIC_CONNECTION:
            if name in active:
                updates.setdefault(name, "")
        return runtime

    def persist(self, updates: Mapping[str, str], *, apply: bool = False, replace: bool = False) -> dict[str, str]:
        """Upsert settings, or replace them for an explicitly confirmed CLI reset.

        Args:
            updates: Settings to write. This mapping is also used for the optional process update.
            apply: Whether to apply the requested updates to the process after writing.
            replace: Whether to replace the canonical file instead of updating its settings.

        Returns:
            The effective settings read back after persistence.
        """
        with CONFIG_LOCK:
            updates = dict(updates)
            runtime = self._separate_legacy(updates) if apply and not replace else {}
            merged = dict(updates)
            source = None if replace else self._source_path()
            if source and source != self.path:
                merged = {**self._source_values(source), **merged}
            if get_env_value("VIBE_TRADING_DESKTOP_SECURE_CREDENTIALS") == "1":
                merged.update({key: "" for key in secret_names()})
            if replace:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                _atomic_write_secret(self.path, render_env(merged), allow_in_place=False)
            else:
                _write_env_values(self.path, merged)
            if apply:
                self.apply({**updates, **runtime})
            return self.read()

    def apply(self, updates: Mapping[str, str]) -> None:
        """Apply settings to the process for future client construction.

        Args:
            updates: Settings to set. An empty value clears the corresponding environment variable.
        """
        with CONFIG_LOCK:
            for key, value in updates.items():
                if value:
                    os.environ[key] = str(value)
                else:
                    os.environ.pop(key, None)
            reset_env_config()
