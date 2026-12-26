"""Packaging, caching, and eligibility guards for local read-only connections."""

from __future__ import annotations

import builtins
import json
import os
import subprocess
import sys
import tomllib
import types
from pathlib import Path

import pytest

from src.trading import local_plugins
from src.trading.connections import (
    ConnectionStore,
    is_portfolio_connection_profile,
    readonly_profile_catalog,
)
from src.trading.credentials import CredentialStore
from src.trading.local_plugins import discover_plugins, load_adapter, parse_manifest
from src.trading.plugin_scaffold import install_connector, scaffold_connector, validate_connector
from src.trading.profiles import profile_by_id
from src.trading.types import TradingProfile

ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = ROOT / "agent"


class _MemoryCredentials:
    """In-memory stand-in for the OS credential vault."""

    def __init__(self):
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service_name: str, username: str):
        return self.values.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str):
        self.values[(service_name, username)] = password

    def delete_password(self, service_name: str, username: str):
        self.values.pop((service_name, username), None)


def _normalized_requirement_name(requirement: str) -> str:
    name = requirement.split(";", 1)[0]
    for marker in ("[", "<", ">", "="):
        name = name.split(marker, 1)[0]
    return name.strip().lower()


# ---------------------------------------------------------------------------
# keyring is an optional extra
# ---------------------------------------------------------------------------


def test_keyring_is_not_a_core_install_dependency() -> None:
    """An OS credential vault is only needed by users who install a plugin."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())

    core_dependencies = {
        _normalized_requirement_name(requirement)
        for requirement in pyproject["project"]["dependencies"]
    }
    requirements_txt = {
        _normalized_requirement_name(line)
        for line in (ROOT / "agent" / "requirements.txt").read_text().splitlines()
        if line and not line.startswith("#")
    }
    keyring_extra = {
        _normalized_requirement_name(requirement)
        for requirement in pyproject["project"]["optional-dependencies"]["keyring"]
    }

    assert "keyring" not in core_dependencies
    assert "keyring" not in requirements_txt
    assert "keyring" in keyring_extra


def test_credential_store_names_the_extra_when_keyring_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing optional vault must produce an actionable install hint."""
    real_import = builtins.__import__

    def blocking_import(name, *args, **kwargs):
        if name == "keyring" or name.startswith("keyring."):
            raise ModuleNotFoundError("No module named 'keyring'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocking_import)
    monkeypatch.delitem(sys.modules, "keyring", raising=False)

    with pytest.raises(RuntimeError, match=r'vibe-trading-ai\[keyring\]'):
        CredentialStore().save("main-account", {"api_key": "value"})


@pytest.mark.parametrize("profile_id", ["alpaca-live-sdk-readonly", "ibkr-paper-local"])
def test_delete_connection_without_keyring_installed(tmp_path, monkeypatch, profile_id):
    real_import = builtins.__import__

    def blocking_import(name, *args, **kwargs):
        if name == "keyring" or name.startswith("keyring."):
            raise ModuleNotFoundError("No module named 'keyring'", name="keyring")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocking_import)
    store = ConnectionStore(tmp_path / "connections.json")
    store.create("unused", profile_id, "Unused")
    if profile_id == "alpaca-live-sdk-readonly":
        with pytest.raises(RuntimeError, match="credential vault"):
            store.delete("unused")
        assert store.get("unused").id == "unused"
    else:
        store.delete("unused")
        assert store.list() == []


def test_delete_connection_without_a_keyring_backend(tmp_path, monkeypatch):
    class NoKeyringError(RuntimeError):
        pass

    def unavailable(*args):
        raise NoKeyringError("No recommended backend was available")

    keyring = types.ModuleType("keyring")
    errors = types.ModuleType("keyring.errors")
    errors.NoKeyringError = NoKeyringError
    keyring.delete_password = unavailable
    keyring.get_password = unavailable
    monkeypatch.setitem(sys.modules, "keyring", keyring)
    monkeypatch.setitem(sys.modules, "keyring.errors", errors)
    store = ConnectionStore(tmp_path / "connections.json")
    store.create("unused", "alpaca-live-sdk-readonly", "Unused")
    # Listing may cache the imported keyring module before deletion.
    store.public_list()
    with pytest.raises(RuntimeError, match="backend"):
        store.delete("unused")
    assert store.get("unused").id == "unused"


@pytest.mark.parametrize("error_type", [RuntimeError, PermissionError])
def test_delete_connection_keeps_registry_when_vault_is_locked(tmp_path, error_type):
    class LockedCredentials(_MemoryCredentials):
        def delete_password(self, service_name, username):
            raise error_type("credential vault is locked")

    store = ConnectionStore(tmp_path / "connections.json", credential_store=CredentialStore(LockedCredentials()))
    store.create("protected", "alpaca-live-sdk-readonly", "Protected")
    with pytest.raises(RuntimeError, match="vault is locked"):
        store.delete("protected")
    assert store.get("protected").label == "Protected"


def test_delete_connection_removes_only_its_own_credentials(tmp_path):
    backend = _MemoryCredentials()
    credentials = CredentialStore(backend)
    store = ConnectionStore(tmp_path / "connections.json", credential_store=credentials)
    for connection_id in ["deleted", "retained"]:
        store.create(connection_id, "alpaca-live-sdk-readonly", connection_id)
        credentials.save(connection_id, {"api_key": "key", "secret_key": "secret"})
    store.delete("deleted")
    assert credentials.load("deleted", ["api_key", "secret_key"]) == {}
    assert credentials.load("retained", ["api_key", "secret_key"]) == {"api_key": "key", "secret_key": "secret"}
    assert [row.id for row in store.list()] == ["retained"]


def test_connection_modules_import_without_keyring_installed() -> None:
    """Connection metadata must stay importable on a base install.

    Runs in a child process because re-importing these modules in the test
    process would leave two copies of every profile class behind.
    """
    code = (
        "import sys;"
        "sys.meta_path.insert(0, type('Block', (), {"
        "'find_module': staticmethod(lambda name, path=None: None),"
        "'find_spec': staticmethod("
        "lambda name, path=None, target=None: "
        "(_ for _ in ()).throw(ModuleNotFoundError(name)) "
        "if name.split('.')[0] == 'keyring' else None)})());"
        "import src.trading.connections, src.trading.profiles, "
        "src.api.connection_routes;"
        "print('imported')"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(AGENT_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        cwd=str(AGENT_DIR),
        env=env,
        timeout=600,
    )

    assert result.returncode == 0, (
        "the connection modules import keyring eagerly, so a base install "
        f"cannot even list connections: {result.stderr.decode()[-2000:]}"
    )
    assert "imported" in result.stdout.decode()


# ---------------------------------------------------------------------------
# Manifest discovery cache
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_plugin_cache(monkeypatch: pytest.MonkeyPatch):
    """Keep cached discovery results from leaking between tests."""
    monkeypatch.setattr(local_plugins, "_CACHE", {})


def _count_manifest_parses(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls = [0]
    real_parse = local_plugins.parse_manifest

    def counting_parse(path: Path):
        calls[0] += 1
        return real_parse(path)

    monkeypatch.setattr(local_plugins, "parse_manifest", counting_parse)
    return calls


def test_discovery_reuses_parsed_manifests_until_one_changes(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Profile lookups re-run discovery, so unchanged manifests must not re-parse."""
    scaffold_connector("cached-broker", tmp_path)
    calls = _count_manifest_parses(monkeypatch)

    first, _ = discover_plugins(tmp_path)
    second, _ = discover_plugins(tmp_path)

    assert calls[0] == 1
    assert [plugin.profile.id for plugin in second] == [
        plugin.profile.id for plugin in first
    ]

    manifest = tmp_path / "cached-broker" / "connector.json"
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["profile"]["label"] = "Cached Broker renamed by the operator"
    manifest.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    refreshed, _ = discover_plugins(tmp_path)

    assert calls[0] == 2
    assert refreshed[0].profile.label == "Cached Broker renamed by the operator"


def test_discovery_cache_is_keyed_on_the_plugin_root(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A test or operator that repoints the runtime root must see its own plugins."""
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    scaffold_connector("first-broker", first_root)
    scaffold_connector("second-broker", second_root)

    monkeypatch.setattr(local_plugins, "get_runtime_root", lambda: tmp_path / "first")
    monkeypatch.setattr(local_plugins, "plugin_root", lambda: first_root)
    assert [plugin.profile.connector for plugin in discover_plugins()[0]] == [
        "first-broker"
    ]

    monkeypatch.setattr(local_plugins, "plugin_root", lambda: second_root)
    assert [plugin.profile.connector for plugin in discover_plugins()[0]] == [
        "second-broker"
    ]


def test_discovery_of_a_new_plugin_invalidates_the_cached_result(tmp_path) -> None:
    """Installing a connector changes the manifest set, so discovery refreshes."""
    scaffold_connector("early-broker", tmp_path)
    assert [plugin.profile.connector for plugin in discover_plugins(tmp_path)[0]] == [
        "early-broker"
    ]

    scaffold_connector("later-broker", tmp_path)

    assert sorted(
        plugin.profile.connector for plugin in discover_plugins(tmp_path)[0]
    ) == ["early-broker", "later-broker"]


# ---------------------------------------------------------------------------
# Connection profile eligibility
# ---------------------------------------------------------------------------


def test_discovery_only_profile_cannot_back_a_portfolio_connection(
    tmp_path, monkeypatch
) -> None:
    """A tool-discovery profile cannot serve account or position reads."""
    profile = TradingProfile(
        id="discovery-only-test",
        connector="test",
        label="Discovery only",
        environment="live",
        transport="remote_mcp",
        capabilities=("mcp.read.discovery",),
        readonly=True,
        config={"server": "test"},
    )
    monkeypatch.setattr("src.trading.connections.profile_by_id", lambda _: profile)
    assert profile.readonly is True
    assert profile.capabilities == ("mcp.read.discovery",)
    assert is_portfolio_connection_profile(profile) is False

    store = ConnectionStore(
        tmp_path / "connections.json",
        credential_store=CredentialStore(_MemoryCredentials()),
    )
    with pytest.raises(ValueError, match="not eligible"):
        store.create("ibkr-main", profile.id, "IBKR main")

    assert profile.id not in {row.get("id") for row in readonly_profile_catalog()}


def test_readonly_broker_sdk_profile_backs_a_portfolio_connection(tmp_path) -> None:
    """A read-only SDK profile that exposes both reads stays eligible."""
    profile = profile_by_id("binance-live-sdk-readonly")
    assert is_portfolio_connection_profile(profile) is True

    store = ConnectionStore(
        tmp_path / "connections.json",
        credential_store=CredentialStore(_MemoryCredentials()),
    )
    connection = store.create("main-binance", profile.id, "Main Binance")

    assert connection.profile_id == "binance-live-sdk-readonly"
    assert profile.id in {row.get("id") for row in readonly_profile_catalog()}


def test_legacy_sdk_vault_lookup_failure_cannot_switch_accounts(tmp_path, monkeypatch):
    from src.trading import connections, service

    backend = types.SimpleNamespace()
    store = ConnectionStore(tmp_path / "connections.json", credential_store=CredentialStore(backend))
    monkeypatch.setattr(connections, "ConnectionStore", lambda: store)
    connection = store.create("desk", "binance-live-sdk-readonly", "Desk")
    profile = profile_by_id(connection.profile_id)
    module = types.SimpleNamespace(build_config=lambda *_: "different-account")

    def locked(*args):
        raise RuntimeError("private backend detail")

    backend.get_password = locked
    with pytest.raises(ValueError, match="Unlock") as exc:
        service._sdk_config(profile, module, {"connection_id": connection.id})
    assert "private backend detail" not in str(exc.value)
    backend.get_password = lambda *_: None
    assert service._sdk_config(profile, module, {"connection_id": connection.id}) == "different-account"
    store.credentials = CredentialStore()
    monkeypatch.setitem(sys.modules, "keyring", None)
    assert service._sdk_config(profile, module, {"connection_id": connection.id}) == "different-account"


# ---------------------------------------------------------------------------
# Links out of a connector directory
# ---------------------------------------------------------------------------


def _symlink_or_skip(link: Path, target: Path) -> None:
    """Create a symlink, or skip where the host refuses to (Windows without Developer Mode)."""
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"symlinks unavailable on this platform: {exc}")


def _link_directory(link: Path, target: Path) -> None:
    """Link a directory with a junction on Windows (no privilege needed), else a symlink."""
    if sys.platform != "win32":
        link.symlink_to(target, target_is_directory=True)
        return
    if not hasattr(Path, "is_junction"):
        pytest.skip("junction detection needs Python 3.12+")
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


def _pretend_symlink(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Report files called ``name`` as symlinks, so hosts without symlinks run the check."""
    real_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == name or real_is_symlink(self))


@pytest.fixture()
def plugin_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point connector installs at a temporary runtime root."""
    monkeypatch.setattr(local_plugins, "get_runtime_root", lambda: tmp_path / "runtime")
    return tmp_path / "runtime" / "connectors"


@pytest.fixture()
def outside(tmp_path: Path) -> Path:
    """Return a directory outside the connector, holding a private file."""
    directory = tmp_path / "outside"
    directory.mkdir()
    (directory / "private.py").write_text("SECRET = 1\n", encoding="utf-8")
    return directory


@pytest.mark.parametrize("parent", [".", "package"])
def test_install_rejects_a_linked_directory(tmp_path, plugin_root, outside, parent) -> None:
    source = scaffold_connector("linked-broker", tmp_path)
    (source / parent).mkdir(exist_ok=True)
    _link_directory(source / parent / "vendor", outside)

    with pytest.raises(ValueError, match="must not contain symlinks: .*vendor"):
        validate_connector(source)
    with pytest.raises(ValueError, match="must not contain symlinks: .*vendor"):
        install_connector(source)
    assert not plugin_root.exists()


def test_install_rejects_a_symlinked_file(tmp_path, plugin_root, outside) -> None:
    source = scaffold_connector("linked-broker", tmp_path)
    _symlink_or_skip(source / "helper.py", outside / "private.py")

    with pytest.raises(ValueError, match="must not contain symlinks: helper.py"):
        install_connector(source)
    assert not plugin_root.exists()


def test_install_accepts_a_link_to_the_connector_directory(tmp_path, plugin_root) -> None:
    source = scaffold_connector("clean-broker", tmp_path / "source")
    _link_directory(tmp_path / "alias", source)

    installed = install_connector(tmp_path / "alias")

    assert installed == plugin_root / "clean-broker"
    assert (installed / "adapter.py").is_file()


@pytest.mark.parametrize(("name", "kind"), [("connector.json", "manifest"), ("adapter.py", "entrypoint")])
def test_manifest_rejects_symlinked_connector_files(tmp_path, name, kind) -> None:
    source = scaffold_connector("linked-broker", tmp_path / "connectors")
    original = (source / name).rename(tmp_path / name)
    _symlink_or_skip(source / name, original)

    with pytest.raises(ValueError, match=f"connector {kind} must not be a symlink"):
        parse_manifest(source / "connector.json")


@pytest.mark.parametrize(("name", "kind"), [("connector.json", "manifest"), ("adapter.py", "entrypoint")])
def test_discovery_reports_connector_files_seen_as_symlinks(tmp_path, monkeypatch, name, kind) -> None:
    scaffold_connector("linked-broker", tmp_path)
    _pretend_symlink(monkeypatch, name)

    plugins, errors = discover_plugins(tmp_path)

    assert plugins == []
    assert f"connector {kind} must not be a symlink" in errors[0]["error"]


def test_load_adapter_rejects_an_entrypoint_linked_after_discovery(tmp_path, monkeypatch) -> None:
    scaffold_connector("swapped-broker", tmp_path)
    [plugin], _ = discover_plugins(tmp_path)
    _pretend_symlink(monkeypatch, "adapter.py")

    with pytest.raises(RuntimeError, match="connector entrypoint must not be a symlink"):
        load_adapter(plugin)
