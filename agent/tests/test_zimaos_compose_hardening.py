"""Guard the ZimaOS compose template against LAN plaintext and root init drift.

`zimaos/docker-compose.yml` is a user-imported app template: nothing in the
Python test suite used to read it, so weakening the init service's isolation or
republishing 8899 on the LAN would pass every CI check. These tests read the
shipped YAML and README as data (offline, no Docker daemon required).
"""

from __future__ import annotations

from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE = _ROOT / "zimaos" / "docker-compose.yml"
_README = _ROOT / "zimaos" / "README.md"


def _compose() -> dict:
    parsed = yaml.safe_load(_COMPOSE.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict), "zimaos compose did not parse as a mapping"
    return parsed


def _init() -> dict:
    return _compose()["services"]["vibe-trading-init"]


def test_init_service_drops_all_default_capabilities() -> None:
    """The chown helper must keep only the capabilities needed to chown bind mounts.

    Docker only makes `cap_add` effective for UID 0 on this runtime, so a
    non-root `user:` here would break chowning root-owned AppData folders.
    Least privilege is enforced by cap_drop: ALL + a three-capability whitelist
    + no-new-privileges + read_only, not by changing the UID.
    """
    init = _init()
    assert (
        init.get("user") == "0:0"
    ), f"vibe-trading-init needs UID 0 for effective cap_add, got {init.get('user')!r}"
    assert init.get("cap_drop") == [
        "ALL"
    ], f"vibe-trading-init must drop all capabilities, got {init.get('cap_drop')!r}"
    assert (
        init.get("privileged") is not True
    ), "vibe-trading-init must not be privileged (privileged nullifies cap_drop)"
    caps = set(init.get("cap_add", []))
    assert caps == {
        "CHOWN",
        "FOWNER",
        "DAC_OVERRIDE",
    }, f"vibe-trading-init must grant exactly CHOWN/FOWNER/DAC_OVERRIDE, got {sorted(caps)}"
    assert "no-new-privileges:true" in init.get(
        "security_opt", []
    ), "vibe-trading-init must set no-new-privileges:true"
    assert (
        init.get("read_only") is True
    ), "vibe-trading-init must have a read-only rootfs"


def test_init_chown_does_not_dereference_symlinks() -> None:
    """A symlink in a mounted AppData directory must not redirect chown outside it."""
    command = [str(arg) for arg in _init().get("command", [])]
    assert "chown" in command, "init command no longer runs chown"
    idx = command.index("chown")
    assert (
        "-h" in command[idx + 1 : idx + 3]
        or "--no-dereference" in command[idx + 1 : idx + 3]
    ), f"chown must use -h (no-dereference), got {command[idx:idx + 4]!r}"


def test_services_use_immutable_pinned_images() -> None:
    """Tag-chasing pull policy defeats digest pinning and can split init and app."""
    services = _compose()["services"]
    for name in ("vibe-trading-init", "vibe-trading"):
        assert (
            services[name].get("pull_policy") == "missing"
        ), f"{name} must not pull a moving tag on every start"
    template = _COMPOSE.read_text(encoding="utf-8")
    readme = _README.read_text(encoding="utf-8")
    assert (
        "@sha256:" in template and "@sha256:" in readme
    ), "both the compose template and README must instruct digest-pinned VIBE_TRADING_IMAGE"


def test_api_port_is_loopback_only_and_readme_requires_tls_ingress() -> None:
    """API_AUTH_KEY must never be prompted for over plaintext LAN HTTP."""
    services = _compose()["services"]
    assert services["vibe-trading"].get("ports") == [
        "127.0.0.1:8899:8899"
    ], f"8899 must be bound to loopback, got {services['vibe-trading'].get('ports')!r}"
    readme = _README.read_text(encoding="utf-8")
    assert (
        "http://<zimaos-ip>:8899" not in readme
    ), "README still invites submitting API_AUTH_KEY to plaintext LAN HTTP"
    for term in (
        "Tailscale",
        "reverse proxy",
        "API_AUTH_KEY",
        "https://",
        "127.0.0.1:8899",
    ):
        assert term in readme, f"README TLS ingress guidance is missing {term!r}"
