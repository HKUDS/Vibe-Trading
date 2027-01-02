"""The wiki deploy workflow must build without production credentials.

`wiki-deploy.yml` used to run `pip install -e .` and download a hardcoded
Wrangler version inside the same `wiki-production` job that holds the
Cloudflare API token and `deployments: write`. Any compromised dependency or
unverified binary therefore landed with production secrets in scope.

The fix splits the workflow into a secret-free `build` job that installs
hash-verified dependencies and uploads the generated site, and a minimal
`deploy` job that consumes that artifact and runs a lockfile-verified Wrangler.
These tests parse the workflow as data so a later regression fails offline.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW = _ROOT / ".github" / "workflows" / "wiki-deploy.yml"
_WIKI_PACKAGE = _ROOT / "tools" / "wiki" / "package.json"
_WIKI_LOCK = _ROOT / "tools" / "wiki" / "package-lock.json"


def _workflow() -> dict:
    parsed = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict), "workflow did not parse as a mapping"
    return parsed


def _triggers(parsed: dict) -> dict:
    # PyYAML parses a bare `on:` key as the boolean True.
    return parsed[True] if True in parsed else parsed["on"]


def _steps(job: dict) -> list[dict]:
    return job["steps"]


def _uses(job: dict, action: str) -> list[dict]:
    return [
        step for step in _steps(job) if str(step.get("uses", "")).startswith(action + "@")
    ]


def _run_scripts(job: dict) -> str:
    return "\n".join(str(step.get("run", "")) for step in _steps(job))


def _wrangler_steps(job: dict) -> list[dict]:
    return _uses(job, "cloudflare/wrangler-action")


def test_build_and_deploy_jobs_are_separated() -> None:
    jobs = _workflow()["jobs"]
    assert "build" in jobs and "deploy" in jobs, "expected separate build and deploy jobs"
    assert jobs["deploy"].get("needs") == "build", "deploy must consume build's artifact"
    assert jobs["deploy"].get("environment") == "wiki-production"
    assert "environment" not in jobs["build"], "build job must not enter the production environment"
    deploy_perms = jobs["deploy"].get("permissions", {})
    assert deploy_perms.get("deployments") == "write"
    assert "deployments" not in jobs["build"].get("permissions", {})


def test_build_job_has_no_production_secrets() -> None:
    jobs = _workflow()["jobs"]
    build_text = yaml.safe_dump(jobs["build"])
    assert not re.search(r"\$\{\{\s*secrets\.", build_text), (
        "build job must not reference secrets"
    )
    assert jobs["build"].get("permissions") == {"contents": "read"}


def test_every_checkout_disables_persisted_credentials() -> None:
    jobs = _workflow()["jobs"]
    checkouts = _uses(jobs["build"], "actions/checkout") + _uses(
        jobs["deploy"], "actions/checkout"
    )
    assert checkouts, "no checkout steps found"
    for step in checkouts:
        assert step.get("with", {}).get("persist-credentials") is False, (
            f"checkout persists GITHUB_TOKEN in .git/config: {step.get('name')}"
        )


def test_build_installs_hash_verified_dependencies() -> None:
    build = _workflow()["jobs"]["build"]
    script = _run_scripts(build)
    assert "--require-hashes -r requirements-lock.txt" in script, (
        "build must install from the hash-verified requirements lock"
    )
    for line in script.splitlines():
        if "pip install" in line and "--require-hashes" not in line:
            assert "--no-deps" in line, f"unhashed pip install in build: {line}"
    assert not _wrangler_steps(build), "production deploy belongs only in deploy job"


def test_deploy_never_runs_python_dependency_installation() -> None:
    deploy = _workflow()["jobs"]["deploy"]
    script = _run_scripts(deploy)
    assert "pip install" not in script, "deploy job must not install Python packages"
    assert _wrangler_steps(deploy), "deploy job no longer runs the Cloudflare deploy action"


def test_deploy_uses_lockfile_verified_wrangler() -> None:
    deploy = _workflow()["jobs"]["deploy"]
    wrangler = _wrangler_steps(deploy)[0]
    assert "wranglerVersion" not in wrangler.get("with", {}), (
        "an unpinned wranglerVersion downloads an unverified binary; use npm ci "
        "so cloudflare/wrangler-action picks up the lockfile-installed wrangler"
    )
    script = _run_scripts(deploy)
    assert "npm ci --prefix tools/wiki" in script, (
        "deploy must install wrangler from tools/wiki/package-lock.json"
    )
    assert "wiki/node_modules/.bin" in script, (
        "cloudflare/wrangler-action resolves wrangler via npx --no-install in "
        "workingDirectory: wiki, so the locked binary must be visible there"
    )
    pkg = json.loads(_WIKI_PACKAGE.read_text(encoding="utf-8"))
    lock = json.loads(_WIKI_LOCK.read_text(encoding="utf-8"))
    pinned = pkg["devDependencies"]["wrangler"]
    locked = lock["packages"]["node_modules/wrangler"]["version"]
    assert pinned == locked, f"wrangler package.json ({pinned}) != lock ({locked})"


def test_artifact_boundary_matches_both_jobs() -> None:
    jobs = _workflow()["jobs"]
    uploads = _uses(jobs["build"], "actions/upload-artifact")
    downloads = _uses(jobs["deploy"], "actions/download-artifact")
    assert len(uploads) == 1 and len(downloads) == 1
    up, down = uploads[0].get("with", {}), downloads[0].get("with", {})
    assert up.get("path") == "wiki" and down.get("path") == "wiki"
    assert up.get("name") and up["name"] == down["name"], (
        "build upload and deploy download must use the same artifact name"
    )


def test_every_action_is_pinned_to_a_sha() -> None:
    for name, job in _workflow()["jobs"].items():
        for step in _steps(job):
            uses = str(step.get("uses", ""))
            if not uses or uses.startswith("./"):
                continue
            assert "@" in uses, f"{name}: {uses} has no ref"
            ref = uses.split("@", 1)[1]
            assert re.fullmatch(r"[0-9a-f]{40}", ref), (
                f"{name}: {uses} is not pinned to a full commit SHA"
            )


def test_triggers_and_concurrency_are_preserved() -> None:
    parsed = _workflow()
    triggers = _triggers(parsed)
    assert triggers["push"]["branches"] == ["main"]
    assert set(triggers["push"]["paths"]) == {
        "wiki/**",
        "agent/src/factors/**",
        ".github/workflows/wiki-deploy.yml",
    }
    assert parsed["concurrency"] == {"group": "wiki-deploy", "cancel-in-progress": True}
