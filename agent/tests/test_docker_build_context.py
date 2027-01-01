"""Exercise the production .dockerignore with a synthetic local build context."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_docker_context_excludes_runtime_data(tmp_path: Path) -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker CLI is not installed")
    if subprocess.run(["docker", "info"], capture_output=True).returncode:
        pytest.skip("Docker daemon is not available")

    context = tmp_path / "context"
    output = tmp_path / "output"
    included = {
        "agent/SKILL.md", "agent/src/plugin.py", "frontend/src/app.ts",
        "frontend/package-lock.json", "LICENSE", "README.md", "pyproject.toml",
        "requirements-lock.txt", "requirements-channels-lock.txt",
    }
    excluded = {
        "auth/token", "connections.json", "sessions.db-wal", "live/orders",
        "agent/uploads/report.csv", "agent/.env.local", "frontend/.env.production",
        "frontend/.env", "frontend/node_modules/pkg/index.js", "agent/tests/test_app.py",
    }
    for name in included | excluded:
        path = context / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")

    shutil.copyfile(Path(__file__).resolve().parents[2] / ".dockerignore", context / ".dockerignore")
    (context / "Dockerfile").write_text("FROM scratch\nCOPY . /\n")
    subprocess.run(
        ["docker", "buildx", "build", "--output", f"type=local,dest={output}", str(context)],
        check=True,
    )
    files = {p.relative_to(output).as_posix() for p in output.rglob("*") if p.is_file()}
    assert included <= files
    assert not excluded & files
