"""The reports library opens exactly the scheduled revision that was filed."""

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from cli.commands import reports
from cli.commands.parser import build_parser
from src.api.report_routes import register
from src.projects import shared
from src.projects.scheduled import save_briefing
from src.scheduled_research.models import ScheduledResearchJob
from src.tools.project_tool import ProjectTool
from src.tools.scheduled_research_tool import ScheduledResearchTool


@pytest.fixture
def filed(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    store = shared.get_store()
    pid = store.create_project("Returns", "Question").project_id
    job = ScheduledResearchJob(id="job", title="Weekly research", prompt="review", schedule="60000", project_id=pid)
    note = save_briefing(job, "one", "First report", 1_765_000_000_000)
    assert note
    job.project_note_id = note
    assert save_briefing(job, "two", "Second report", 1_765_000_001_000) == note
    store.save_note(content="Private draft", note_id=note, data_as_of="2026-01-01")
    app = FastAPI()
    register(app, lambda: None, lambda: tmp_path / "runs")
    yield TestClient(app), store, store.revisions(note)
    shared.reset()


def test_review_list_and_export_use_original_revision(filed, tmp_path, capsys):
    client, store, (first, second, _) = filed
    page = client.get("/api/reports?source=review&search=weekly").json()
    assert page["errors"] == [] and page["total"] == 2
    assert "Private draft" not in str(page) and "First report" not in str(page)
    row = next(item for item in page["items"] if item["version"] == first.identity_hash)
    assert row["project_revision"] == first.filed_reference
    assert row["project_id"] == first.project_id
    data = json.loads(ScheduledResearchTool().execute(action="reports", report_source="review"))
    assert "Weekly research" not in str(data)
    assert {r["project_revision"] for r in data["items"]} == {first.filed_reference, second.filed_reference}
    detail = json.loads(ProjectTool(store=store).execute(action="get", id=row["project_revision"]))
    assert detail["note"]["content"] == first.content
    parser = build_parser()
    args = ["reports", "--source", "review"]
    capsys.readouterr()
    assert reports.execute(parser.parse_args(args)) == 0
    assert json.loads(capsys.readouterr().out) == page
    file = tmp_path / "review.md"
    assert reports.execute(parser.parse_args(args + ["--id", row["run_id"], "--part", "markdown",
                           "--version", row["version"], "--output", str(file)])) == 0
    assert file.read_bytes() == first.content.encode()


@pytest.mark.parametrize("issue", ["content", "symlink", "archive"])
def test_review_export_checks_archive_and_file_again(filed, tmp_path, issue):
    client, store, (first, second, _) = filed
    row = next(r for r in client.get("/api/reports?source=review").json()["items"] if r["version"] == first.identity_hash)
    url = "/api/reports/review/" + row["run_id"] + "/export"
    params = dict(version=row["version"], part="markdown")
    assert client.get(url, params=params).content == first.content.encode()
    assert client.get(url, params={**params, "version": second.identity_hash}).status_code == 409
    path = store.root / first.project_id / "notes" / first.note_id / "r0001.md"
    if issue == "content":
        path.write_text(path.read_text() + "changed")
    elif issue == "symlink":
        target = tmp_path / "outside"
        path.rename(target)
        path.symlink_to(target)
    else:
        store.update_project(first.project_id, status="archived")
    assert client.get(url, params=params).status_code == 409
    page = client.get("/api/reports?source=review").json()
    assert page["total"] == (0 if issue == "archive" else 1)
    assert page["errors"] == ([] if issue == "archive" else ["review"])


def test_agent_can_page_back_to_the_first_filing(filed):
    _, store, (first, second, _) = filed
    job = ScheduledResearchJob(id="again", title="Additional", prompt="review", schedule="60000",
                               project_id=first.project_id, project_note_id=first.note_id)
    for i in range(10):
        assert save_briefing(job, f"another-{i}", f"Weekly {i}", 1_766_000_000_000 + i) == first.note_id
    tool = ScheduledResearchTool()
    page = json.loads(tool.execute(action="reports", report_source="review"))
    assert page["next_offset"] == 10 and page["total"] == 12
    older = json.loads(tool.execute(action="reports", report_source="review", report_offset=page["next_offset"]))
    assert older["next_offset"] is None
    assert {r["project_revision"] for r in older["items"]} == {first.filed_reference, second.filed_reference}
    with pytest.raises(ValueError):
        tool.execute(action="reports", report_offset=-1)


def test_compare_cli_selects_filed_revisions_and_rejects_missing(filed, capsys):
    from cli.commands.project import dispatch

    _, store, (first, second, _) = filed
    parser = build_parser()
    args = ["project", "compare", first.note_id, "--from-revision", "1", "--to-revision", "2"]
    capsys.readouterr()
    assert dispatch(parser.parse_args(args)) == 0
    output = json.loads(capsys.readouterr().out)["comparison"]
    assert output == store.compare_revisions(first.note_id, first.revision_id, second.revision_id)
    assert "Private draft" not in str(output)
    assert dispatch(parser.parse_args(args + ["--format", "markdown"])) == 0
    assert "+Second report" in capsys.readouterr().out
    assert dispatch(parser.parse_args(args[:-1] + ["999"])) != 0
    assert not capsys.readouterr().out
