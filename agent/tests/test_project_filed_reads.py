"""A damaged revision must not block the verified review linked from Reports."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import project_routes, report_routes
from src.projects import shared
from src.projects.scheduled import file_briefing
from src.scheduled_research.models import ScheduledResearchJob


@pytest.fixture
def filings(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    app = FastAPI()
    project_routes.register_project_routes(app, lambda: None, lambda: None)
    report_routes.register(app, lambda: None, lambda: tmp_path / "runs")
    store = shared.get_store()
    pid = store.create_project("Weekly", "Question").project_id
    job = ScheduledResearchJob(id="weekly", prompt="check", schedule="60000", project_id=pid)
    first = file_briefing(job, "one", "Original answer", 1_765_000_000_000)
    job.project_note_id = first.note_id
    second = file_briefing(job, "two", "Later answer", 1_765_100_000_000)
    try:
        yield TestClient(app), store, first, second
    finally:
        shared.reset()


def test_open_filed_report_after_newer_revision_was_truncated(filings):
    client, store, first, second = filings
    folder = store.root / first.project_id / "notes" / first.note_id
    (folder / "r0002.md").write_text("---\nsubject: ")
    page = client.get("/api/reports?source=review").json()
    assert page["errors"] == ["review"]
    row, = page["items"]
    assert row["project_revision"] == first.filed_reference
    assert client.get("/api/projects/" + row["project_id"]).status_code == 422
    base = "/api/projects/notes/"
    url = base + row["project_revision"]
    detail = client.get(url).json()
    assert detail["note"]["content"] == first.content
    assert detail["revision_history_incomplete"] is True
    assert [r["project_revision"] for r in detail["revisions"]] == [first.filed_reference]
    assert first.content in client.get(url + "/export").json()["export"]["content"]
    assert client.get(base + second.filed_reference).status_code == 422
    assert client.get(base + first.note_id).status_code == 422
    with pytest.raises(ValueError):
        store.save_note(note_id=first.note_id, content="Third", data_as_of="2026-12-01")
    assert not (folder / "r0003.md").exists()
    assert (folder / "r0002.md").read_text() == "---\nsubject: "
    (folder / "r0001.md").write_text((folder / "r0001.md").read_text() + "Changed")
    assert client.get(url).status_code == client.get(url + "/export").status_code == 422


def test_duplicate_filing_still_refused_with_broken_neighbor(filings):
    client, store, first, _ = filings
    folder = store.root / first.project_id / "notes" / first.note_id
    (folder / "r0002.md").write_text("broken")
    (folder / "r0003.md").write_bytes((folder / "r0001.md").read_bytes())
    assert client.get("/api/projects/notes/" + first.filed_reference).status_code == 404


@pytest.mark.parametrize("damage", ["body", "missing", "redirect", "wrong_slot", "lineage", "duplicate_project"])
def test_comparisons_and_exports_require_an_intact_series(filings, tmp_path, capsys, damage):
    import json
    import shutil

    from cli.commands import project
    from cli.commands.parser import build_parser
    from src.tools.project_tool import ProjectTool

    client, store, first, second = filings
    folder = store.root / first.project_id / "notes" / first.note_id
    earlier = folder / "r0001.md"
    later = folder / "r0002.md"
    base = "/api/projects/notes/"
    series = base + first.note_id
    comparison = client.get(series + "/compare").json()["comparison"]
    original = earlier.read_bytes()
    if damage == "body":
        earlier.write_text(earlier.read_text().replace(first.content, "Unfiled replacement"))
    elif damage == "missing":
        earlier.rename(tmp_path / "missing.md")
    elif damage == "redirect":
        earlier.symlink_to(earlier.rename(tmp_path / "outside.md"))
    elif damage == "wrong_slot":
        earlier.rename(folder / "r0011.md")
    elif damage == "lineage":
        later.write_text(later.read_text().replace(first.revision_id, first.note_id + "_r9"))
    else:
        other = store.create_project("Other", "Another question")
        shutil.copytree(folder, store.root / other.project_id / "notes" / first.note_id)
    if damage == "lineage":
        catalog = client.get("/api/reports?source=review").json()
        assert catalog["errors"] == ["review"]
        assert [item["project_revision"] for item in catalog["items"]] == [first.filed_reference]
    for suffix in ("", "/compare", "/compare?format=markdown", "/export?format=json"):
        response = client.get(series + suffix)
        assert response.status_code == 422
        assert "Unfiled replacement" not in response.text
    result = json.loads(ProjectTool(store=store).execute(action="compare", id=first.note_id))
    assert result["status"] == "error" and "comparison" not in result
    args = build_parser().parse_args(["project", "export", first.note_id, "--format", "json"])
    capsys.readouterr()
    assert project.dispatch(args) != 0
    assert not capsys.readouterr().out
    with pytest.raises(ValueError):
        store.save_note(note_id=first.note_id, content="Third", data_as_of="2026-12-01")
    assert not (folder / "r0003.md").exists()
    if damage == "duplicate_project":
        assert client.get(base + second.filed_reference).status_code == 422
    else:
        intact = first if damage == "lineage" else second
        pinned = client.get(base + intact.filed_reference).json()
        assert pinned["revision_history_incomplete"] and pinned["note"]["content"] == intact.content
        assert client.get(base + intact.filed_reference + "/export").is_success

    if damage == "body":
        earlier.write_bytes(original)
        assert client.get(series + "/compare").json()["comparison"] == comparison
        assert client.get(series + "/export").is_success
        assert "revision_history_incomplete" not in client.get(base + second.filed_reference).json()


@pytest.mark.parametrize("side", ["from", "to"])
def test_compare_pins_both_selected_revisions_even_after_valid_replacement(filings, side, capsys):
    import json
    from cli.commands.parser import build_parser
    from cli.commands.project import dispatch
    from src.tools.project_tool import ProjectTool

    client, store, first, second = filings
    uri = f"/api/projects/notes/{first.note_id}"
    args = dict(from_revision=1, to_revision=2, from_identity=first.identity_hash, to_identity=second.identity_hash)
    url = uri + "/compare"
    original = client.get(url, params=args).json()["comparison"]
    folder = store.root / first.project_id / "notes" / first.note_id
    # Simulate a restore of a different intact revision at the same number.
    from dataclasses import replace
    from src.projects.store import note_hashes, _provenance_of

    selected = first if side == "from" else second
    changed = replace(selected, content="Replacement")
    hashes = note_hashes(first.note_id, changed.content, _provenance_of(changed))
    (folder / f"r{selected.revision_number:04d}.md").rename(folder / "original")
    store._write_revision(replace(changed, content_hash=hashes[0], provenance_hash=hashes[1], identity_hash=hashes[2]))
    assert "Replacement" in str(client.get(url).json()["comparison"])
    for fmt in ({}, {"format": "json"}, {"format": "markdown"}):
        result = client.get(url, params={**args, **fmt})
        assert result.status_code == 422 and "Replacement" not in result.text
        reply = json.loads(ProjectTool(store=store).execute(action="compare", id=first.note_id, **args, **fmt))
        assert reply["status"] == "error" and "Replacement" not in str(reply)
    command = ["project", "compare", first.note_id, "--from-identity", first.identity_hash,
               "--to-identity", second.identity_hash]
    capsys.readouterr()
    assert dispatch(build_parser().parse_args(command)) != 0
    assert not capsys.readouterr().out
    assert original[side]["identity_hash"] == args[side + "_identity"]


def test_reports_can_open_an_intact_review_during_index_recovery(filings):
    client, store, first, second = filings
    root = store.root
    path = root / first.project_id / "notes" / first.note_id / "r0002.md"
    original = path.read_text()
    path.write_text(original.replace("review_links: ", "review_links: []\nreview_links: "))
    shared.reset()
    # Simulate a process interrupted after clearing the index during rebuild.
    (root / "index.rebuilding").touch()
    page = client.get("/api/reports?source=review").json()
    assert page["errors"] == ["review"]
    row, = page["items"]
    assert row["project_revision"] == first.filed_reference
    base = "/api/projects/notes/"
    response = client.get(base + row["project_revision"])
    assert response.status_code == 200, response.text
    assert response.json()["revision_history_incomplete"] is True
    assert client.get(base + second.filed_reference).status_code == 422
    assert (root / "index.rebuilding").exists()
    path.write_text(original)
    restored = shared.get_store()
    assert restored.search("notes")[0]["note_id"] == second.note_id
    assert not (root / "index.rebuilding").exists()
    assert client.get(base + second.filed_reference).json()["note"]["content"] == second.content
    assert len(client.get("/api/reports?source=review").json()["items"]) == 2
