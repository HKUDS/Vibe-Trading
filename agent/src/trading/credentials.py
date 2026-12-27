"""OS-backed secret storage for local trading connection instances."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

SERVICE_NAME = "Vibe-Trading"
VAULT_FILENAME = "credential_vault.bin"
VAULT_KEY_FILENAME = "credential_vault.key"
VAULT_KEY_ENV = "VIBE_TRADING_VAULT_KEY"
_INSTALL_HINT = (
    "OS credential vault support is not installed. Install the optional extra: "
    'pip install "vibe-trading-ai[keyring]" (or pip install keyring).'
)


class KeyringNotInstalled(RuntimeError):
    """The optional keyring module is absent, distinct from a failed vault read."""


class CredentialBackend(Protocol):
    """Minimal subset of the ``keyring`` API used by :class:`CredentialStore`."""

    def get_password(self, service_name: str, username: str) -> str | None: ...
    def set_password(self, service_name: str, username: str, password: str) -> None: ...
    def delete_password(self, service_name: str, username: str) -> None: ...


def _write_owner_only(path: Path, data: bytes) -> None:
    """Atomically replace ``path`` with an owner-readable file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class FileCredentialBackend:
    """Encrypted file vault for hosts without a working OS keyring backend.

    Used in headless containers where ``keyring`` resolves to its fail backend.
    Secrets are stored in an authenticated Fernet token under the runtime root
    (persisted by the container's data volume). The encryption key comes from
    ``VIBE_TRADING_VAULT_KEY`` when set, otherwise from an owner-only key file
    created once beside the vault.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    @property
    def vault_path(self) -> Path:
        return self.directory / VAULT_FILENAME

    @property
    def key_path(self) -> Path:
        return self.directory / VAULT_KEY_FILENAME

    def _fernet(self):
        try:
            from cryptography.fernet import Fernet
        except ModuleNotFoundError as exc:  # pragma: no cover - core dependency
            raise RuntimeError("Credential encryption support is not installed.") from exc

        configured = os.environ.get(VAULT_KEY_ENV, "").strip()
        if configured:
            import base64
            import hashlib

            key = base64.urlsafe_b64encode(hashlib.sha256(configured.encode("utf-8")).digest())
            return Fernet(key)

        if self.key_path.exists():
            key = self.key_path.read_bytes().strip()
        else:
            import base64

            self.directory.mkdir(parents=True, exist_ok=True)
            key = base64.urlsafe_b64encode(os.urandom(32))
            try:
                fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                key = self.key_path.read_bytes().strip()
            else:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(key)
                    handle.flush()
                    os.fsync(handle.fileno())
                try:
                    os.chmod(self.key_path, 0o600)
                except OSError:
                    pass
        return Fernet(key)

    def _read(self) -> dict[str, dict[str, str]]:
        if not self.vault_path.exists():
            return {}
        try:
            raw = self._fernet().decrypt(self.vault_path.read_bytes())
            payload: Any = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise RuntimeError("Credential vault is unreadable.") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("Credential vault is unreadable.")
        result: dict[str, dict[str, str]] = {}
        for service, entries in payload.items():
            if not isinstance(service, str) or not isinstance(entries, dict):
                raise RuntimeError("Credential vault is unreadable.")
            result[service] = {
                str(username): str(secret)
                for username, secret in entries.items()
                if isinstance(username, str) and isinstance(secret, str)
            }
        return result

    def _write(self, payload: dict[str, dict[str, str]]) -> None:
        token = self._fernet().encrypt(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        _write_owner_only(self.vault_path, token)

    def get_password(self, service_name: str, username: str) -> str | None:
        return self._read().get(service_name, {}).get(username)

    def set_password(self, service_name: str, username: str, password: str) -> None:
        payload = self._read()
        payload.setdefault(service_name, {})[username] = password
        self._write(payload)

    def delete_password(self, service_name: str, username: str) -> None:
        payload = self._read()
        entries = payload.get(service_name, {})
        if username not in entries:
            raise KeyError("not found")
        del entries[username]
        if not entries:
            payload.pop(service_name, None)
        self._write(payload)


def keyring_backend_unavailable(keyring_module: object) -> bool:
    """Return whether ``keyring`` resolves only to its non-functional backend.

    ``keyring.backends.fail.Keyring`` (priority 0) is what Linux containers
    select when no Secret Service or key file backend is present. Fake modules
    used by tests that expose no ``get_keyring`` keep their legacy behavior.
    """
    get_keyring = getattr(keyring_module, "get_keyring", None)
    if not callable(get_keyring):
        return False
    try:
        backend = get_keyring()
    except Exception:
        return True
    if backend is None:
        return True
    backend_type = type(backend)
    if backend_type.__module__ in {
        "keyring.backends.fail",
        "keyring.backends.null",
        "keyring.backends.disabled",
    }:
        return True
    try:
        priority = getattr(backend, "priority", None)
        if priority is not None and float(priority) <= 0:
            return True
    except (TypeError, ValueError):
        pass
    return False


class CredentialStore:
    """Store secrets in Keychain/Credential Manager/Secret Service via keyring.

    The ``keyring`` package is an optional extra: it is imported the first time
    a secret is actually read or written, so importing this module — and every
    module that only needs connection metadata — stays dependency-free.

    When ``keyring`` is installed but its active backend is the non-functional
    fail backend (typical of headless Docker containers), an encrypted
    file-backed vault under the runtime root is used instead.

    Args:
        backend: Optional backend implementing the ``keyring`` password API.
            Tests pass an in-memory double; production leaves it unset so the
            real OS vault is imported lazily.
    """

    def __init__(self, backend: CredentialBackend | None = None) -> None:
        self._backend = backend

    @property
    def backend(self) -> CredentialBackend:
        """Return the credential backend, importing ``keyring`` on first use.

        Returns:
            The injected backend, otherwise the imported ``keyring`` module, or
            an encrypted file backend when keyring has no usable backend.

        Raises:
            RuntimeError: If ``keyring`` is not installed. The message names
                the optional extra that provides it.
        """
        if self._backend is None:
            try:
                import keyring
            except ModuleNotFoundError as exc:  # optional extra
                if exc.name == "keyring":
                    raise KeyringNotInstalled(_INSTALL_HINT) from exc
                raise RuntimeError(
                    "Repair the credential vault installation with the vibe-trading-ai[keyring] extra."
                ) from None

            if keyring_backend_unavailable(keyring):
                from src.config.paths import get_runtime_root

                self._backend = FileCredentialBackend(get_runtime_root())
            else:
                self._backend = keyring
        return self._backend

    @staticmethod
    def reference(connection_id: str) -> str:
        """Return the opaque vault reference stored beside a connection.

        Args:
            connection_id: Identifier of the local connection instance.

        Returns:
            A ``keyring://`` reference that names where the secret lives; it
            never contains the secret itself.
        """
        return f"keyring://vibe-trading/{connection_id}"

    @staticmethod
    def _username(connection_id: str, field: str) -> str:
        return f"connection:{connection_id}:{field}"

    def save(self, connection_id: str, values: Mapping[str, str]) -> None:
        """Persist non-empty values; blank fields leave an existing secret unchanged.

        Args:
            connection_id: Identifier of the local connection instance.
            values: Mapping of credential field name to secret value. Empty or
                whitespace-only values are skipped so a partial form submission
                cannot erase a stored secret.

        Raises:
            RuntimeError: If the ``keyring`` extra is not installed.
        """
        for field, raw_value in values.items():
            value = str(raw_value or "").strip()
            if value:
                backend = self.backend
                try:
                    backend.set_password(SERVICE_NAME, self._username(connection_id, field), value)
                except Exception:
                    raise RuntimeError(
                        "Credential save interrupted. Unlock the vault and re-enter all required fields."
                    ) from None

    def load(self, connection_id: str, fields: Iterable[str]) -> dict[str, str]:
        """Read the stored secrets for a connection.

        Args:
            connection_id: Identifier of the local connection instance.
            fields: Credential field names declared by the connector manifest.

        Returns:
            Mapping of field name to secret value, omitting fields that have
            no stored value.

        Raises:
            RuntimeError: If the ``keyring`` extra is not installed.
        """
        values: dict[str, str] = {}
        for field in fields:
            value = self.backend.get_password(
                SERVICE_NAME,
                self._username(connection_id, field),
            )
            if value:
                values[field] = value
        return values

    def status(self, connection_id: str, fields: Iterable[str]) -> dict[str, bool]:
        """Report which credential fields have a stored value.

        Args:
            connection_id: Identifier of the local connection instance.
            fields: Credential field names declared by the connector manifest.

        Returns:
            Mapping of field name to a boolean presence flag. A field whose
            backend lookup fails is reported as missing rather than raising, so
            a locked vault cannot break the connection listing.

        Raises:
            RuntimeError: If the ``keyring`` extra is not installed.
        """
        field_names = tuple(fields)
        try:
            backend = self.backend
        except RuntimeError:
            return {field: False for field in field_names}
        result = {}
        for field in field_names:
            try:
                result[field] = bool(
                    backend.get_password(
                        SERVICE_NAME,
                        self._username(connection_id, field),
                    )
                )
            except Exception:
                result[field] = False
        return result

    def delete(self, connection_id: str, fields: Iterable[str]) -> None:
        """Remove stored secrets; a missing vault cannot confirm their deletion.

        Args:
            connection_id: Identifier of the local connection instance.
            fields: Credential field names declared by the connector manifest.

        Raises:
            RuntimeError: If the vault is unavailable or cannot delete the secrets.
                A missing entry is treated as already deleted.
        """
        field_names = tuple(fields)
        if not field_names:
            return
        backend = self.backend
        for field in field_names:
            try:
                backend.delete_password(
                    SERVICE_NAME,
                    self._username(connection_id, field),
                )
            except Exception as exc:  # keyring backends differ on missing entries
                if "not found" not in str(exc).lower():
                    raise RuntimeError(str(exc)) from exc
