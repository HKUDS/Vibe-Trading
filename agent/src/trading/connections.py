"""Credential-free registry of user-owned trading connection instances."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections import Counter
from functools import cached_property
from ipaddress import ip_address
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from src.config.paths import get_runtime_root
from src.research_lab.provenance import evidence_json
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

    A profile needs isolated account reads, read-only access and both
    ``account.read`` and ``positions.read``. A profile that advertises tool
    discovery alone cannot serve a holdings read. Margin limits and a net
    position book alone cannot establish total account equity.

    Args:
        profile: Built-in or operator-installed trading profile.

    Returns:
        True when the profile can serve account and position reads.
    """
    return (
        bool(profile.readonly)
        and not profile.paper_reads_unverified
        and not profile.margin_limits_only
        and REQUIRED_READ_CAPABILITIES.issubset(profile.capabilities)
    )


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
        binding_revision: Opaque generation changed by account, endpoint or vault edits.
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
        """Return whether a vault change is unfinished."""
        return self.binding_revision.startswith("pending-")

    @property
    def credentials_partial(self) -> bool:
        """Return whether the stored credentials still lack required fields."""
        return self.binding_revision.startswith("partial-")

    @property
    def vault_bound(self) -> bool:
        """Return whether the application has saved credentials for this connection."""
        return self.binding_revision.startswith("vault-")

    @cached_property
    def fallback_settings_digest(self) -> str:
        """Pin the credential route on first use of this registry observation.

        Returns:
            An opaque revision for local settings, OAuth or TAP. Vault entries
            ignore file edits but must still reject a switch to TAP.
        """
        from hashlib import sha256
        from src.trading.verification import settings_file_scope

        if self.credentials_pending:
            return ""
        scope = settings_file_scope(self.profile_id, vault=self.vault_bound)
        if not scope or scope[-1] is None:
            return ""
        return sha256(json.dumps(scope).encode()).hexdigest()

    @property
    def binding_key(self) -> str:
        """Identify the selected connection without copying account details.

        Returns:
            Opaque fingerprint for comparing local observations.
        """
        from hashlib import sha256

        fields = (self.id, self.profile_id, self.created_at, self.account_ref, self.endpoint)
        if self.binding_revision:
            fields += (self.binding_revision,)
        if self.fallback_settings_digest:
            fields += (self.fallback_settings_digest,)
        return sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        """Return the connection as a JSON-serializable mapping.

        Returns:
            A mapping of the metadata fields; it carries no secret values.
        """
        data = asdict(self)
        data.pop("binding_revision")
        return data


class DuplicateConnectionId(ValueError):
    """A local account lookup has multiple possible bindings."""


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
            payload = evidence_json(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            raise ValueError(f"invalid local connection registry: {exc}") from exc
        rows = payload.get("connections") if isinstance(payload, dict) else None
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
            ValueError: If the id is missing or ambiguous.
        """
        target = str(connection_id or "").strip().lower()
        connection = self._lookup(self.list(), target)
        if connection is None:
            raise ValueError(f"unknown local connection: {target or '?'}")
        return connection

    @staticmethod
    def _lookup(rows: list[TradingConnection], target: str) -> TradingConnection | None:
        matches = [row for row in rows if row.id == target]
        if len(matches) > 1:
            raise DuplicateConnectionId(f"Resolve duplicate connection ID {target} in connections.json before retrying.")
        return matches[0] if matches else None

    def _locked(self):
        from src.projects.files import locked

        return locked(self.path.with_suffix(".json.lock"))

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
            previous = self._lookup(rows, validated.id)
            if previous:
                if previous.binding_revision != validated.binding_revision or previous.created_at != validated.created_at:
                    raise ValueError("Connection changed. Reload before editing.")
                if previous.binding_key != validated.binding_key:
                    if previous.credentials_pending:
                        raise ValueError("Finish saving credentials before changing the connection.")
                    prefix = "vault-" if previous.vault_bound else "partial-" if previous.credentials_partial else ""
                    validated = replace(validated, binding_revision=prefix + uuid4().hex)
            self._replace(rows, validated)
            return validated

    def _replace(self, rows, updated):
        others = [row for row in rows if row.id != updated.id]
        self._write(sorted([*others, updated], key=lambda row: (row.created_at, row.id)))

    def save_credentials(self, connection: TradingConnection, values: dict[str, str]) -> None:
        """Invalidate evidence before changing a connection's vault entries.

        Args:
            connection: The connection shown when the credentials were requested.
            values: Declared fields. Blanks retain existing vault entries.

        Raises:
            ValueError: Invalid fields or a changed connection.
            RuntimeError: The vault rejected a write.
        """
        if not set(values).issubset(credential_fields(connection.profile_id)):
            raise ValueError("credential payload contains fields not declared by the connector")
        supplied = {name for name, value in values.items() if str(value or "").strip()}
        with self._locked():
            current = self.get(connection.id)
            if connection.binding_key != current.binding_key:
                raise ValueError("Connection changed. Reload before saving credentials.")
            required = {f["name"] for f in credential_field_catalog(current.profile_id) if f.get("required", True)}
            if current.credentials_pending:
                if not supplied or not required.issubset(supplied):
                    raise ValueError("Credential update incomplete. Re-enter all required fields together and save again.")
            if not supplied:
                return
            rows = self.list()
            # An interrupted multi-field update must not give an old snapshot
            # or a read of partially replaced credentials a valid identity.
            pending = replace(current, binding_revision="pending-" + uuid4().hex)
            self._replace(rows, pending)
            self.credentials.save(current.id, values)
            remaining = required - supplied
            status = self.credentials.status(current.id, remaining) if remaining else {}
            prefix = "vault-" if all(status.get(key) for key in remaining) else "partial-"
            self._replace(rows, replace(current, binding_revision=prefix + uuid4().hex))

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
        with self._locked():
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
        existing = self._lookup(self.list(), str(connection_id or "").strip().lower())
        if existing is None:
            return self.create(connection_id, profile_id, label)
        if existing.profile_id != str(profile_id or "").strip().lower():
            raise ValueError(f"local connection {existing.id} already uses profile {existing.profile_id}")
        return existing

    def select_account(
        self, connection_id: str, account_ref: str, *, expected_binding: str | None = None,
    ) -> TradingConnection:
        """Scope a connection's reads to one broker account.

        The caller is responsible for checking the account against the broker's
        own account list first; this only validates and stores the reference.

        Args:
            connection_id: Connection to update.
            account_ref: Account reference, or empty to clear the selection.
            expected_binding: Connection identity used to fetch the account list.

        Returns:
            The stored connection.

        Raises:
            ValueError: If the connection is unknown, its profile takes no
                account, or the reference fails validation.
        """
        with self._locked():
            connection = self.get(connection_id)
            if expected_binding is not None and connection.binding_key != expected_binding:
                raise ValueError("Connection changed. Reload the account list before selecting.")
            return self.save(replace(connection, account_ref=validate_account_ref(account_ref)))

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
            if fields:
                self._replace(self.list(), replace(connection, binding_revision="pending-" + uuid4().hex))
            self.credentials.delete(connection.id, fields)
            self._write([row for row in self.list() if row.id != connection.id])

    def public_list(self) -> list[dict[str, Any]]:
        """Return UI-facing rows for unambiguous connections.

        Returns:
            One mapping per connection, enriched with its profile metadata and
            a per-field boolean credential status. Secret values are never
            included.

        Raises:
            ValueError: If the registry holds a row that fails validation.
        """
        return self.public_catalog()[0]

    def public_catalog(self) -> tuple[list[dict[str, Any]], list[str]]:
        """Separate duplicate IDs before looking up credential status.

        Returns:
            Selectable rows and conflicting IDs from the same registry read.

        Raises:
            ValueError: If the registry cannot be parsed.
        """
        rows = self.list()
        counts = Counter(row.id for row in rows)
        result = []
        for connection in rows:
            if counts[connection.id] != 1:
                continue
            profile = profile_by_id(connection.profile_id)
            fields = credential_fields(profile.id)
            required_fields = tuple(
                str(field["name"]) for field in credential_field_catalog(profile.id) if field.get("required", True)
            )
            if connection.credentials_pending:
                field_status = dict.fromkeys(fields, False)
            else:
                field_status = self.credentials.status(connection.id, fields) if fields else {}
            result.append(
                {
                    **connection.to_dict(),
                    "connector": profile.connector,
                    "environment": profile.environment,
                    "transport": profile.transport,
                    "readonly": profile.readonly,
                    "paper_reads_unverified": profile.paper_reads_unverified,
                    "margin_limits_only": profile.margin_limits_only,
                    "portfolio_eligible": is_portfolio_connection_profile(profile),
                    "capabilities": list(profile.capabilities),
                    "supports_reconnect": profile.transport == "remote_mcp",
                    "account_selection_required": requires_account_selection(profile),
                    "credential_fields": credential_field_catalog(profile.id),
                    "credential_status": field_status,
                    "credentials_configured": not connection.credentials_pending
                    and bool(required_fields)
                    and all(field_status.get(field, False) for field in required_fields),
                    "onboarding": onboarding_dict(profile),
                }
            )
        return result, sorted(key for key, count in counts.items() if count > 1)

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
        if account_ref and profile.connector == "futu" and profile.transport == "broker_sdk":
            if not re.fullmatch(r"[1-9][0-9]{0,19}", account_ref) or int(account_ref) >= 2**64:
                raise ValueError("Select a valid OpenD account ID.")
        elif account_ref and profile.connector == "ibkr" and profile.transport == "local_tws":
            pattern = r"DU[0-9]+" if profile.environment == "paper" else r"U[0-9]+"
            if not re.fullmatch(pattern, account_ref):
                raise ValueError("Select a managed IBKR account matching this environment.")
        elif account_ref and not requires_account_selection(profile):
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
            account_ref=account_ref,
            endpoint=endpoint,
            binding_revision=revision,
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
                "paper_reads_unverified": profile.paper_reads_unverified,
                "margin_limits_only": profile.margin_limits_only,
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
