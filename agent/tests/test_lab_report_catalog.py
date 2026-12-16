"""Completed Lab reports remain addressable without recovering jobs or running studies."""

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from cli.commands import reports
from cli.commands.parser import build_parser
from src.api.report_routes import register
from src.reports import catalog
from src.research_lab import service
from src.tools.scheduled_research_tool import ScheduledResearchTool


@pytest.fixture
def archive(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setattr(service, "get_runs_dir", lambda: root)
    monkeypatch.setattr(catalog, "get_runs_dir", lambda: root)
    app = FastAPI()
    register(app, lambda: None, lambda: root)
    state = service.run("factor_audit", {"alpha_ids": ["alpha101_001"]})
    assert state["status"] == "completed", state.get("error")
    return TestClient(app), state, service.job_root(state["id"])


def test_research_catalog_pins_across_surfaces(archive, tmp_path, capsys):
    client, state, path = archive
    args = ["reports", "--source", "research"]
    pin = state["report_sha256"]
    key = state["id"]
    raw = (path / "report.json").read_bytes()
    response = client.get("/api/reports?source=research&search=factor_audit")
    assert response.status_code == 200
    page = response.json()
    row, = page["items"]
    assert row["run_id"] == key and row["version"] == row["report_sha256"] == pin
    assert row["study_action"] == "factor_audit" and not page["errors"]
    assert "alpha101_001" not in response.text
    assert catalog.catalog(source="research", offset=1)["items"] == []
    parser = build_parser()
    capsys.readouterr()
    assert reports.execute(parser.parse_args(args)) == 0
    assert json.loads(capsys.readouterr().out) == page
    agent = json.loads(ScheduledResearchTool().execute(action="reports", report_source="research"))
    assert agent["items"][0]["version"] == pin and agent["items"][0]["run_id"] == key
    output = tmp_path / "study.json"
    export = parser.parse_args(args + ["--id", key, "--version", pin, "--part", "analysis", "--output", str(output)])
    assert reports.execute(export) == 0 and output.read_bytes() == raw
    url = f"/api/reports/research/{key}/export"
    params = {"part": "analysis", "version": pin}
    assert client.get(url, params=params).content == raw
    assert client.get(url, params={**params, "version": "0"*64}).status_code == 409
    assert client.get(url, params={**params, "part": "metrics"}).status_code == 404
    (path / "report.json").write_bytes(raw + b" ")
    assert client.get(url, params=params).status_code == 409
    stale = client.get("/api/reports?source=research").json()
    assert stale["items"] == [] and stale["errors"] == ["research"]


@pytest.mark.parametrize("issue", ["pending", "failed", "redirect", "request", "identifier"])
def test_catalog_never_recovers_jobs_or_exposes_unbound_studies(archive, issue, tmp_path):
    client, state, path = archive
    if issue in ("pending", "failed"):
        state.update(status=issue, owner_pid=-1)
    elif issue == "request":
        state["request"]["alpha_ids"] = ["changed"]
    elif issue == "redirect":
        target = tmp_path / "outside"
        (path / "report.json").rename(target)
        (path / "report.json").symlink_to(target)
    else:
        state["id"] = "a" * 32
    service._write(path / "study.json", state)
    original = (path / "study.json").read_bytes()
    page = client.get("/api/reports?source=research").json()
    assert page["items"] == []
    assert page["errors"] == ([] if issue in ("pending", "failed") else ["research"])
    assert (path / "study.json").read_bytes() == original


def test_legacy_digest_is_observed_without_rewriting_the_job(archive):
    client, state, path = archive
    pin = state.pop("report_sha256")
    service._write(path / "study.json", state)
    row, = client.get("/api/reports?source=research").json()["items"]
    assert row["report_hash_origin"] == "read_time"
    assert row["version"] == pin
    assert "report_sha256" not in json.loads((path / "study.json").read_bytes())
    url = f"/api/reports/research/{state['id']}/export"
    params = {"version": pin, "part": "analysis"}
    assert client.get(url, params=params).status_code == 200
    report = path / "report.json"
    report.write_bytes(report.read_bytes() + b" ")
    assert client.get(url, params=params).status_code == 409


@pytest.mark.parametrize("replace", ["recomputed", "removed", "action"])
def test_report_binds_original_submission_even_if_job_metadata_is_replaced(archive, replace):
    from src.research_lab.provenance import request_hash
    from src.tools.research_lab_tool import ResearchLabTool

    client, state, path = archive
    key, digest = state["id"], state["report_sha256"]
    original = (path / "report.json").read_bytes()
    if replace == "action":
        state["action"] = "execution"
    else:
        # The audit deduplicates IDs, so this has identical factor evidence.
        state["request"]["alpha_ids"].append("alpha101_001")
    if replace == "removed":
        state.pop("input_hashes")
    else:
        state["input_hashes"]["request_sha256"] = request_hash(state)
    service._write(path / "study.json", state)
    with pytest.raises(ValueError, match="parameters changed"):
        service.review_job(key, digest)
    page = client.get("/api/reports?source=research").json()
    assert not page["items"] and page["errors"] == ["research"]
    request = {"job_id": key, "report_sha256": digest}
    assert json.loads(ResearchLabTool().execute(action="show", request=request))["status"] == "error"
    assert (path / "report.json").read_bytes() == original


@pytest.mark.parametrize("issue", ["lost_report", "boolean_count", "float_count", "broken_link"])
def test_lab_and_projects_reject_inconsistent_archive(archive, issue, monkeypatch, capsys):
    from src.research_lab import cli
    from src.api.research_lab_routes import register_research_lab_routes
    from src.projects import lifecycle
    from src.tools.path_utils import FileRoots
    from src.tools.research_lab_tool import ResearchLabTool
    from src.config.accessor import get_env_config

    client, state, path = archive
    key = state["id"]
    monkeypatch.setattr(lifecycle, "get_runs_dir", lambda: path.parent)
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(path.parent))
    roots = FileRoots.from_config(get_env_config().api)
    _, attrs = lifecycle.study_evidence(key, roots)
    assert attrs["report_sha256"] == state["report_sha256"]
    app = FastAPI()
    register_research_lab_routes(app, lambda: None, lambda: None)
    lab = TestClient(app)
    url = f"/api/research-lab/jobs/{key}"
    assert lab.get(url + "/report").status_code == 200
    assert state["result"]["count"] == 1
    if issue in {"lost_report", "broken_link"}:
        state.pop("report_sha256")
        report = path / "report.json"
        report.unlink()
        if issue == "broken_link":
            report.symlink_to(path / "missing")
    else:
        state["result"]["count"] = True if issue == "boolean_count" else 1.0
    service._write(path / "study.json", state)
    original = (path / "study.json").read_bytes()
    capsys.readouterr()
    assert cli.dispatch(build_parser().parse_args(["research-lab", "show", key])) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"
    assert lab.get(url).status_code == 404
    assert lab.get(url + "/report").status_code == 404
    with pytest.raises(ValueError):
        lifecycle.study_evidence(key, roots)
    assert client.get("/api/reports?source=research").json()["items"] == []
    assert json.loads(ResearchLabTool().execute(action="show", request={"job_id": key}))["status"] == "error"
    assert (path / "study.json").read_bytes() == original
