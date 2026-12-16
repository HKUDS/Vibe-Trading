"""Credential-free registry of user-owned trading connection instances."""

from __future__ import annotations

import json
import os
import re
import tempfile
from ipaddress import ip_address
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from src.config.paths import get_runtime_root
from src.trading.credentials import CredentialStore
from src.trading.local_plugins import discover_plugins
from src.trading.onboarding import onboarding_dict, onboarding_for_profile
from src.trading.profiles import list_profiles, profile_by_id
from src.trading.types import TradingProfile

CONFIG_FILENAME = "connections.json"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")
REQUIRED_READ_CAPABILITIES = frozenset({"account.read", "positions.read"})
_ACCOUNT_REF_MAX_LENGTH = 128


def is_readonly_connection_profile(profile: TradingProfile) -> bool:
    """Allow credential management for a verified read surface, even without valuation.

    Portfolio eligibility is stricter and remains controlled separately by
    is_portfolio_connection_profile. Discovery alone is not a usable read.
    """
    from src.trading.types import READ_CAPABILITIES

    return bool(profile.readonly) and bool(set(profile.capabilities).intersection(READ_CAPABILITIES))


def is_portfolio_connection_profile(profile: TradingProfile) -> bool:
    """Report whether a profile can back a read-only portfolio connection.

    A profile qualifies only when it is read-only and declares both
    ``account.read`` and ``positions.read``. A profile that advertises tool
    discovery alone cannot serve a holdings read, so it is not eligible even
    though it is read-only.

    Args:
        profile: Built-in or operator-installed trading profile.

    Returns:
        True when the profile can serve account and position reads.
    """
    return bool(profile.readonly) and REQUIRED_READ_CAPABILITIES.issubset(profile.capabilities)


def requires_account_selection(profile: TradingProfile) -> bool:
    """Report whether a profile's account-scoped reads must name one account.

    A remote MCP server such as Robinhood's serves every account behind one
    OAuth grant and takes the account on each read. A connection through such a
    profile reads nothing until an account is selected; it never falls back to
    a default or first account.

    Args:
        profile: Built-in or operator-installed trading profile.

    Returns:
        True when the profile declares ``account_selection: required``.
    """
    return profile.config.get("account_selection") == "required"


def validate_account_ref(value: object) -> str:
    """Return a stripped opaque account reference, or raise.

    Args:
        value: Untrusted account reference; ``None`` means no account.

    Returns:
        The stripped reference, empty when none was given.

    Raises:
        ValueError: If the reference is longer than 128 characters or carries
            a control character.
    """
    account_ref = str(value or "").strip()
    if len(account_ref) > _ACCOUNT_REF_MAX_LENGTH or any(ord(character) < 32 for character in account_ref):
        raise ValueError("account reference must be at most 128 printable characters")
    return account_ref


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _credential_reference(profile_id: str, connection_id: str) -> str:
    """Return the credential locator implied by a profile's transport.

    Args:
        profile_id: Profile backing the connection instance.
        connection_id: Identifier of the connection instance.

    Returns:
        An opaque reference naming where the credentials live. SDK profiles
        and local plugins use the OS vault; OAuth and local-session transports
        retain their own stores.

    Raises:
        ValueError: If the profile id is unknown.
    """
    profile = profile_by_id(profile_id)
    if profile.transport in {"broker_sdk", "local_plugin"}:
        return CredentialStore.reference(connection_id)
    if profile.transport == "remote_mcp":
        return f"oauth-cache://{profile.connector}"
    if profile.transport == "local_tws":
        return f"local-session://{profile.connector}"
    return f"connector-config://{profile.connector}"


@dataclass(frozen=True)
class TradingConnection:
    """One user-configured connection instance.

    Attributes:
        id: Lowercase identifier, unique within the registry.
        profile_id: Trading profile the connection reads through.
        label: Human-readable name shown in the UI.
        credential_ref: Opaque locator for the credentials; never a secret.
        created_at: ISO-8601 UTC creation timestamp.
        account_ref: Broker account the reads are scoped to, for a profile
            that requires one; empty until the user selects it.
    """

    id: str
    profile_id: str
    label: str
    credential_ref: str
    created_at: str
    account_ref: str = ""
    endpoint: dict[str, Any] | None = None
    binding_revision: str = ""

    @property
    def credentials_pending(self) -> bool:
        """Return whether a credential change has yet to be committed."""
        return self.binding_revision.startswith("pending-")

    @property
    def credentials_partial(self) -> bool:
        """Return whether required fields are missing from the saved credentials."""
        return self.binding_revision.startswith("partial-")

    @property
    def vault_bound(self) -> bool:
        """Return whether the metadata records a committed vault binding."""
        return self.binding_revision.startswith("vault-")

    def to_dict(self) -> dict[str, Any]:
        """Return the connection as a JSON-serializable mapping.

        Returns:
            A mapping of the metadata fields; it carries no secret values.
        """
        data = asdict(self)
        data.pop("binding_revision")
        return data


class ConnectionStore:
    """Owner-only metadata store; secret values live in the OS credential vault.

    Args:
        path: Registry file path. Defaults to ``connections.json`` under the
            user runtime root.
        credential_store: Credential vault used for local plugin secrets.
            Defaults to the OS-backed store.
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        credential_store: CredentialStore | None = None,
    ) -> None:
        self.path = path or (get_runtime_root() / CONFIG_FILENAME)
        self.credentials = credential_store or CredentialStore()

    def list(self) -> list[TradingConnection]:
        """Read every stored connection.

        Returns:
            The validated connections, or an empty list when no registry file
            exists yet.

        Raises:
            ValueError: If the registry file is unreadable, is not valid JSON,
                or holds a row that fails validation.
        """
        if not self.path.exists():
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid local connection registry: {exc}") from exc
        rows = payload.get("connections", []) if isinstance(payload, dict) else []
        if not isinstance(rows, list):
            raise ValueError("invalid local connection registry: connections must be a list")
        return [self._parse(row) for row in rows]

    def get(self, connection_id: str) -> TradingConnection:
        """Look up one stored connection by id.

        Args:
            connection_id: Identifier to resolve; case and surrounding
                whitespace are normalized before matching.

        Returns:
            The matching connection.

        Raises:
            ValueError: If no stored connection has that id.
        """
        target = str(connection_id or "").strip().lower()
        for connection in self.list():
            if connection.id == target:
                return connection
        raise ValueError(f"unknown local connection: {target or '?'}")

    def _locked(self):
        from src.projects.files import locked

        return locked(self.path.with_suffix(self.path.suffix + ".lock"))

    def _replace(self, rows, connection):
        others = [row for row in rows if row.id != connection.id]
        self._write(sorted([*others, connection], key=lambda row: (row.created_at, row.id)))

    def save(self, connection: TradingConnection) -> TradingConnection:
        """Validate and persist a connection, replacing any row with its id.

        Args:
            connection: Connection to store.

        Returns:
            The validated connection as it was written.

        Raises:
            ValueError: If the connection fails validation, for example an
                invalid id, an ineligible profile, or an unusable label.
        """
        validated = self._parse(asdict(connection))
        with self._locked():
            rows = self.list()
            previous = next((row for row in rows if row.id == validated.id), None)
            if previous and (previous.binding_revision != validated.binding_revision
                             or previous.created_at != validated.created_at):
                raise ValueError("Connection changed. Reload before editing.")
            if previous and (previous.account_ref != validated.account_ref or previous.endpoint != validated.endpoint):
                # Retire old reports even if an address is later reused. Keep
                # the vault state independent of the generation identifier.
                prefix = previous.binding_revision.partition("-")[0] if "-" in previous.binding_revision else ""
                revision = (prefix + "-" if prefix else "") + uuid4().hex
                validated = replace(validated, binding_revision=revision)
            self._replace(rows, validated)
            return validated

    def create(self, connection_id: str, profile_id: str, label: str) -> TradingConnection:
        """Create a new connection instance.

        Args:
            connection_id: Identifier for the new connection.
            profile_id: Read-only profile the connection reads through.
            label: Human-readable name.

        Returns:
            The stored connection.

        Raises:
            ValueError: If the id is already used, or the connection fails
                validation.
        """
        normalized_id = str(connection_id or "").strip().lower()
        if any(row.id == normalized_id for row in self.list()):
            raise ValueError(f"local connection already exists: {normalized_id}")
        return self.save(
            TradingConnection(
                id=normalized_id,
                profile_id=profile_id,
                label=label,
                credential_ref=_credential_reference(profile_id, normalized_id),
                created_at=_now(),
            )
        )

    def ensure(self, connection_id: str, profile_id: str, label: str) -> TradingConnection:
        """Return an existing connection, creating it when absent.

        Args:
            connection_id: Identifier to resolve or create.
            profile_id: Read-only profile the connection must use.
            label: Human-readable name used only when creating.

        Returns:
            The existing or newly created connection.

        Raises:
            ValueError: If an existing connection with that id uses a
                different profile, or creation fails validation.
        """
        try:
            existing = self.get(connection_id)
        except ValueError:
            return self.create(connection_id, profile_id, label)
        if existing.profile_id != str(profile_id or "").strip().lower():
            raise ValueError(f"local connection {existing.id} already uses profile {existing.profile_id}")
        return existing

    def select_account(self, connection_id: str, account_ref: str) -> TradingConnection:
        """Scope a connection's reads to one broker account.

        The caller is responsible for checking the account against the broker's
        own account list first; this only validates and stores the reference.

        Args:
            connection_id: Connection to update.
            account_ref: Account reference, or empty to clear the selection.

        Returns:
            The stored connection.

        Raises:
            ValueError: If the connection is unknown, its profile takes no
                account, or the reference fails validation.
        """
        connection = self.get(connection_id)
        return self.save(replace(connection, account_ref=validate_account_ref(account_ref)))

    def save_credentials(self, connection: TradingConnection, values: dict[str, str]) -> None:
        """Retire the previous report scope before changing vault credentials.

        Args:
            connection: Connection shown when the credentials were requested.
            values: Connector fields supplied by its owner.

        Raises:
            RuntimeError: Vault unavailable or credentials could not be stored.
            ValueError: Unknown connection or stale credential update.
        """
        supplied = {name for name, value in values.items() if value.strip()}
        with self._locked():
            if self.get(connection.id) != connection:
                raise ValueError("Connection changed. Reload before saving credentials.")
            catalog = credential_field_catalog(connection.profile_id)
            if not set(values).issubset({field["name"] for field in catalog}):
                raise ValueError("credential payload contains fields not declared by the connector")
            required = {field["name"] for field in catalog if field.get("required", True)}
            if connection.credentials_pending and (not supplied or not required.issubset(supplied)):
                raise ValueError("Credential update interrupted. Re-enter all required fields together.")
            if not supplied:
                return
            rows = self.list()
            # Invalidate reports before the first non-atomic vault write. A failed
            # write leaves the connection pending until a complete retry.
            self._replace(rows, replace(connection, binding_revision="pending-" + uuid4().hex))
            self.credentials.save(connection.id, values)
            remaining = required - supplied
            status = self.credentials.status(connection.id, remaining) if remaining else {}
            complete = all(status.get(name) for name in remaining)
            prefix = "vault-" if complete else "partial-"
            self._replace(rows, replace(connection, binding_revision=prefix + uuid4().hex))

    def delete(self, connection_id: str) -> None:
        """Delete a connection and any secrets stored for it.

        Args:
            connection_id: Identifier of the connection to remove.

        Raises:
            ValueError: If no stored connection has that id.
        """
        with self._locked():
            connection = self.get(connection_id)
            fields = credential_fields(connection.profile_id)
            self.credentials.delete(connection.id, fields)
            self._write([row for row in self.list() if row.id != connection.id])

    def public_list(self) -> list[dict[str, Any]]:
        """Return UI-facing rows for every stored connection.

        Returns:
            One mapping per connection, enriched with its profile metadata and
            a per-field boolean credential status. Secret values are never
            included.

        Raises:
            ValueError: If the registry holds a row that fails validation.
        """
        result = []
        for connection in self.list():
            profile = profile_by_id(connection.profile_id)
            fields = credential_fields(profile.id)
            required_fields = tuple(
                str(field["name"]) for field in credential_field_catalog(profile.id) if field.get("required", True)
            )
            field_status = self.credentials.status(connection.id, fields) if fields else {}
            result.append(
                {
                    **connection.to_dict(),
                    "connector": profile.connector,
                    "environment": profile.environment,
                    "transport": profile.transport,
                    "readonly": profile.readonly,
                    "portfolio_eligible": is_portfolio_connection_profile(profile),
                    "capabilities": list(profile.capabilities),
                    "supports_reconnect": profile.transport == "remote_mcp",
                    "account_selection_required": requires_account_selection(profile),
                    "credential_fields": credential_field_catalog(profile.id),
                    "credential_status": field_status,
                    "credentials_configured": bool(required_fields)
                    and all(field_status.get(field, False) for field in required_fields),
                    "onboarding": onboarding_dict(profile),
                }
            )
        return result

    @staticmethod
    def _parse(raw: object) -> TradingConnection:
        """Validate one registry row.

        Args:
            raw: Decoded registry row.

        Returns:
            The validated connection.

        Raises:
            ValueError: If the row is not an object, carries an invalid id or
                label, names an unknown or ineligible profile, or claims a
                credential reference that does not match its transport.
        """
        if not isinstance(raw, dict):
            raise ValueError("each local connection must be an object")
        connection_id = str(raw.get("id") or "").strip().lower()
        if not _ID_RE.fullmatch(connection_id):
            raise ValueError(f"invalid local connection id: {connection_id or '?'}")
        profile_id = str(raw.get("profile_id") or "").strip().lower()
        profile = profile_by_id(profile_id)
        if not is_readonly_connection_profile(profile):
            raise ValueError(f"connection profile is not eligible for read-only connections: {profile_id}")
        label = str(raw.get("label") or profile.label).strip()
        if not label or len(label) > 80 or any(ord(character) < 32 for character in label):
            raise ValueError("connection label must contain 1 to 80 printable characters")
        expected_ref = _credential_reference(profile.id, connection_id)
        credential_ref = str(raw.get("credential_ref") or expected_ref)
        legacy_sdk_ref = f"connector-config://{profile.connector}"
        if profile.transport == "broker_sdk" and credential_ref == legacy_sdk_ref:
            credential_ref = expected_ref
        if credential_ref != expected_ref:
            raise ValueError("connection credential_ref does not match its local transport")
        revision = raw.get("binding_revision", "")
        if not isinstance(revision, str) or (revision and not re.fullmatch(r"(pending-|vault-|partial-)?[0-9a-f]{32}", revision)):
            raise ValueError("invalid connection binding revision")
        account_ref = validate_account_ref(raw.get("account_ref"))
        if account_ref and not requires_account_selection(profile):
            raise ValueError(f"connection profile does not take an account: {profile.id}")
        endpoint = raw.get("endpoint")
        if endpoint is not None:
            if (profile.connector, profile.transport) not in {("ibkr", "local_tws"), ("futu", "broker_sdk")}:
                raise ValueError("socket endpoint settings are only available for local IBKR and Futu connections")
            if not isinstance(endpoint, dict) or set(endpoint) != {"host", "port"}:
                raise ValueError("endpoint must contain host and port only")
            host, port = endpoint["host"], endpoint["port"]
            if (
                not isinstance(host, str)
                or not host.strip()
                or len(host.strip()) > 253
                or any(character.isspace() or ord(character) < 32 or character in "/\\@?#" for character in host.strip())
            ):
                raise ValueError("host must be a hostname or IP address without a scheme or path")
            host = host.strip()
            try:
                ip_address(host)
            except ValueError:
                if not all(
                    re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                    for label in host.removesuffix(".").split(".")
                ):
                    raise ValueError("host must be a hostname or IP address without a scheme or path")
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("port must be an integer from 1 to 65535")
            endpoint = {"host": host, "port": port}
        return TradingConnection(
            id=connection_id,
            profile_id=profile.id,
            label=label,
            credential_ref=credential_ref,
            created_at=str(raw.get("created_at") or _now()),
            binding_revision=revision,
            account_ref=account_ref,
            endpoint=endpoint,
        )

    def _write(self, connections: list[TradingConnection]) -> None:
        """Atomically rewrite the registry file with owner-only permissions.

        Args:
            connections: Full set of connections to persist.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            prefix=".connections-",
            suffix=".json",
            dir=self.path.parent,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "schema_version": 1,
                        "connections": [asdict(row) if row.binding_revision else row.to_dict() for row in connections],
                    },
                    handle,
                    ensure_ascii=False,
                    indent=2,
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def credential_field_catalog(profile_id: str) -> list[dict[str, Any]]:
    """Return the credential fields a profile declares.

    Args:
        profile_id: Profile to inspect.

    Returns:
        Field metadata declared by a local plugin or built-in SDK onboarding
        contract. OAuth and local-session transports return an empty list.

    Raises:
        ValueError: If the profile id is unknown, or names a local plugin that
            is not installed.
    """
    profile = profile_by_id(profile_id)
    return [field.to_dict() for field in onboarding_for_profile(profile).credential_fields]


def credential_fields(profile_id: str) -> tuple[str, ...]:
    """Return the credential field names a profile declares.

    Args:
        profile_id: Profile to inspect.

    Returns:
        The declared field names, empty when the transport stores its own
        credentials.

    Raises:
        ValueError: If the profile id is unknown, or names a local plugin that
            is not installed.
    """
    return tuple(str(row["name"]) for row in credential_field_catalog(profile_id))


def readonly_profile_catalog() -> list[dict[str, Any]]:
    """Return profiles with a usable read surface and their portfolio eligibility.

    Returns:
        One row per eligible profile, sorted by connector, environment and
        label, followed by one ``invalid_plugin`` diagnostic row per installed
        plugin directory whose manifest failed validation.
    """
    plugins, errors = discover_plugins()
    plugin_ids = {plugin.profile.id for plugin in plugins}
    rows = []
    for profile in list_profiles():
        if not is_readonly_connection_profile(profile):
            continue
        rows.append(
            {
                "id": profile.id,
                "connector": profile.connector,
                "label": profile.label,
                "environment": profile.environment,
                "transport": profile.transport,
                "capabilities": list(profile.capabilities),
                "readonly": profile.readonly,
                "portfolio_eligible": is_portfolio_connection_profile(profile),
                "notes": profile.notes,
                "local_plugin": profile.id in plugin_ids,
                "credential_fields": credential_field_catalog(profile.id),
                "supports_reconnect": profile.transport == "remote_mcp",
                "account_selection_required": requires_account_selection(profile),
                "onboarding": onboarding_dict(profile),
            }
        )
    return sorted(rows, key=lambda row: (row["connector"], row["environment"], row["label"])) + [
        {"invalid_plugin": True, **error} for error in errors
    ]
