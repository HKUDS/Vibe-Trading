"""Regression tests for hash-pinned PEP 517 build isolation (#2613).

Release Docker and Windows desktop backend builds install runtime dependencies
with ``--require-hashes``. Without an explicit ``[build-system]`` table in
``pyproject.toml``, a hash-pinned ``requirements-build-lock.txt``, and
``--no-build-isolation --no-deps --no-index`` on the local project install,
pip spins up an isolated build environment and fetches unpinned, unhashed
``setuptools`` from PyPI.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PYPROJECT = _REPO_ROOT / "pyproject.toml"
_BUILD_LOCK = _REPO_ROOT / "requirements-build-lock.txt"
_DOCKERFILE = _REPO_ROOT / "Dockerfile"
_WINDOWS_SCRIPT = _REPO_ROOT / "desktop" / "electron" / "scripts" / "build-backend.ps1"
_DOCKER_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "docker-build.yml"

_HASH_RE = re.compile(r"--hash=sha256:[0-9a-f]{64}\b")
_REQ_NAME_RE = re.compile(r"^([A-Za-z0-9_.-]+)")


def _parse_locked_packages(lock_text: str) -> dict[str, list[str]]:
    """Return mapping of normalized package name -> list of sha256 hashes."""
    logical_lines: list[str] = []
    current = ""
    for raw_line in lock_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            current += " " + stripped[:-1].strip()
        else:
            logical_lines.append((current + " " + stripped).strip())
            current = ""
    if current.strip():
        logical_lines.append(current.strip())

    packages: dict[str, list[str]] = {}
    for entry in logical_lines:
        match = re.match(r"^([A-Za-z0-9_.-]+)==([^\s\\]+)", entry)
        assert match, f"Expected exact '==' pin in requirements-build-lock.txt: {entry!r}"
        pkg_name = match.group(1).lower().replace("_", "-")
        hashes = _HASH_RE.findall(entry)
        assert hashes, f"Missing valid sha256 hash pin for {pkg_name!r}: {entry!r}"
        packages[pkg_name] = hashes
    return packages


def test_pyproject_declares_pep517_build_system() -> None:
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    build_system = data.get("build-system")
    assert isinstance(build_system, dict), "pyproject.toml must declare [build-system]"
    assert build_system.get("build-backend") == "setuptools.build_meta"
    requires = build_system.get("requires")
    assert isinstance(requires, list) and requires, "[build-system].requires must be non-empty"
    names = {
        _REQ_NAME_RE.match(req.strip()).group(1).lower().replace("_", "-")
        for req in requires
        if _REQ_NAME_RE.match(req.strip())
    }
    assert "setuptools" in names


def test_requirements_build_lock_pins_all_build_system_requirements_with_hashes() -> None:
    assert _BUILD_LOCK.is_file(), "requirements-build-lock.txt must exist at repo root"
    locked = _parse_locked_packages(_BUILD_LOCK.read_text(encoding="utf-8"))
    assert locked, "requirements-build-lock.txt must pin at least one build package"

    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    for req in data["build-system"]["requires"]:
        match = _REQ_NAME_RE.match(req.strip())
        assert match, f"Unparseable build-system requirement: {req!r}"
        pkg = match.group(1).lower().replace("_", "-")
        assert pkg in locked, f"Build requirement {pkg!r} is missing from requirements-build-lock.txt"
        assert len(locked[pkg]) >= 1


def test_dockerfile_installs_hash_pinned_build_backend_without_isolation() -> None:
    text = _DOCKERFILE.read_text(encoding="utf-8")
    lock_install_idx = text.find("--require-hashes -r requirements-build-lock.txt")
    assert lock_install_idx != -1, "Dockerfile must install requirements-build-lock.txt with --require-hashes"

    editable_lines = [
        line.strip()
        for line in text.splitlines()
        if "pip install" in line and "-e ." in line
    ]
    assert editable_lines, "Dockerfile must install the local project"
    for line in editable_lines:
        assert "--no-build-isolation" in line, f"Missing --no-build-isolation in Dockerfile: {line}"
        assert "--no-deps" in line, f"Missing --no-deps in Dockerfile: {line}"
        assert "--no-index" in line, f"Missing --no-index in Dockerfile: {line}"
    assert text.find(editable_lines[0]) > lock_install_idx


def test_windows_backend_build_script_uses_hash_pinned_build_backend_without_isolation() -> None:
    text = _WINDOWS_SCRIPT.read_text(encoding="utf-8")
    assert "requirements-build-lock.txt" in text, (
        "build-backend.ps1 must reference requirements-build-lock.txt"
    )
    # Collapse PowerShell line continuations (` + newline) for reliable command matching.
    collapsed = re.sub(r"`\r?\n\s*", " ", text)
    pip_commands = [
        line.strip()
        for line in collapsed.splitlines()
        if "-m pip install" in line
    ]
    build_lock_cmds = [c for c in pip_commands if "$buildRequirementsLock" in c]
    assert build_lock_cmds, "build-backend.ps1 must install $buildRequirementsLock"
    assert any("--require-hashes" in c for c in build_lock_cmds)
    assert all("--target" not in c for c in build_lock_cmds), (
        "Build backend should be installed into $BuildPython, not shipped inside $sitePackages"
    )

    project_cmds = [c for c in pip_commands if "$repoRoot" in c]
    assert project_cmds, "build-backend.ps1 must install $repoRoot"
    for cmd in project_cmds:
        assert "--no-build-isolation" in cmd, f"Missing --no-build-isolation in build-backend.ps1: {cmd}"
        assert "--no-deps" in cmd, f"Missing --no-deps in build-backend.ps1: {cmd}"
        assert "--no-index" in cmd, f"Missing --no-index in build-backend.ps1: {cmd}"


def test_docker_workflow_watches_requirements_build_lock() -> None:
    parsed = yaml.safe_load(_DOCKER_WORKFLOW.read_text(encoding="utf-8"))
    triggers = parsed[True] if True in parsed else parsed["on"]
    for event in ("pull_request", "push"):
        assert "requirements-build-lock.txt" in triggers[event]["paths"]


def test_offline_editable_dry_run_succeeds_without_build_isolation() -> None:
    """When setuptools is present locally, offline --no-build-isolation dry-run succeeds."""
    if importlib.util.find_spec("setuptools") is None:
        pytest.skip("setuptools is not installed in this test environment")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-build-isolation",
            "--no-deps",
            "--no-index",
            "--dry-run",
            "-e",
            str(_REPO_ROOT),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"Offline --no-build-isolation editable dry-run failed:\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
