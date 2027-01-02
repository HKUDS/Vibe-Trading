"""CI workflows must not run with a broad token or install scripts unchecked.

Three defaults are easy to reintroduce by accident in a new workflow or job:

- a missing top-level ``permissions:`` block, which leaves ``GITHUB_TOKEN``
  with the repository default write scope instead of ``contents: read``
- ``actions/checkout`` persisting the token in ``.git/config``, where any
  later step (or a compromised dependency install) can read it back out
- ``npm ci`` running dependency install scripts, which the Dockerfile
  already avoids with ``--ignore-scripts``

These tests are offline and read the workflows as data, like
``test_docker_workflow_publish_guard.py``.
"""

from __future__ import annotations

from pathlib import Path

import yaml

_WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _workflows():
    for path in sorted(_WORKFLOWS.glob("*.yml")):
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict), f"{path.name} did not parse as a mapping"
        yield path.name, parsed


def _steps(parsed: dict):
    for job_name, job in (parsed.get("jobs") or {}).items():
        for step in job.get("steps") or []:
            yield job_name, step


def test_every_workflow_declares_read_only_top_level_permissions() -> None:
    for name, parsed in _workflows():
        assert parsed.get("permissions") == {"contents": "read"}, (
            f"{name}: top-level permissions must be contents: read; jobs that "
            "need more should grant it themselves"
        )


def test_every_checkout_disables_credential_persistence() -> None:
    for name, parsed in _workflows():
        for job_name, step in _steps(parsed):
            if not str(step.get("uses", "")).startswith("actions/checkout@"):
                continue
            with_block = step.get("with") or {}
            assert with_block.get("persist-credentials") is False, (
                f"{name} job {job_name!r}: checkout must set "
                "persist-credentials: false so the token is not left in "
                ".git/config for later steps"
            )


def test_npm_ci_never_runs_install_scripts() -> None:
    for name, parsed in _workflows():
        for job_name, step in _steps(parsed):
            run = step.get("run")
            if not isinstance(run, str):
                continue
            for line in run.splitlines():
                command = line.strip()
                if command == "npm ci" or command.startswith("npm ci "):
                    assert "--ignore-scripts" in command, (
                        f"{name} job {job_name!r}: {command!r} must pass "
                        "--ignore-scripts like the Dockerfile install does"
                    )


def test_wiki_jinja_install_is_pinned() -> None:
    for name, parsed in _workflows():
        for _job_name, step in _steps(parsed):
            run = step.get("run")
            if not isinstance(run, str) or "jinja2" not in run:
                continue
            for line in run.splitlines():
                if "jinja2" in line:
                    assert "jinja2==" in line, (
                        f"{name}: jinja2 install must be pinned "
                        f"(got {line.strip()!r}); requirements-lock.txt pins 3.1.6"
                    )
