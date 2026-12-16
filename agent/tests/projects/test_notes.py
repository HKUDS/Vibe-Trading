"""Note revision contracts, ported from the research-artifact store tests.

A note keeps every rule research artifacts had: immutable numbered revisions,
idempotent identical saves, preserved subject and universe, a changed revision
that does not inherit verification, deterministic exports that cannot be
broken by the content they carry, and three hashes that recompute.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.projects import ProjectRefused


def _save(store, project, **overrides):
    payload = {
        "project_id": project.project_id,
        "subject": "NVDA fundamental review",
        "universe": "NVDA",
        "content": "Original conclusion with traceable evidence.",
        "data_as_of": "2026-10-20",
        "evidence": [{"source_uri": "https://example.com/filing", "content_hash": "abc"}],
        "verification_status": "verified",
        "goal_id": "goal_nvda",
        "session_id": "session-a",
        "run_id": "run-a",
    }
    payload.update(overrides)
    if "note_id" in overrides:
        payload.pop("project_id")
    return store.save_note(**payload)


def test_save_and_reload_across_instances(store, project):
    from src.projects import ProjectStore

    revision, created = _save(store, project)
    reloaded = ProjectStore(store.root)
    found = reloaded.index.search("notes", filters={"subject": "NVDA fundamental review", "run_id": "run-a"})

    assert created is True
    assert [row["note_id"] for row in found] == [revision.note_id]
    assert reloaded.get_revision(revision.revision_id).content == revision.content
    assert reloaded.get_revision(revision.revision_id).evidence[0]["source_uri"] == "https://example.com/filing"
    reloaded.close()


def test_identical_content_and_provenance_are_idempotent(store, project):
    first, _ = _save(store, project)
    repeated, created = _save(store, project)

    assert created is False
    assert repeated.revision_id == first.revision_id
    assert len(store.revisions(first.note_id)) == 1


def test_changed_data_as_of_and_evidence_create_linked_revisions(store, project):
    first, _ = _save(store, project)
    second, created = _save(store, project, note_id=first.note_id, data_as_of="2026-10-27")
    third, _ = _save(store, project, note_id=first.note_id, data_as_of="2026-10-27",
                     evidence=[{"source_uri": "https://example.com/new-filing"}])

    assert created is True
    assert second.revision_number == 2
    assert second.previous_revision_id == first.revision_id
    assert third.previous_revision_id == second.revision_id
    history = store.revisions(first.note_id)
    assert [r.revision_id for r in history] == [first.revision_id, second.revision_id, third.revision_id]
    assert history[0].data_as_of == "2026-10-20"
    assert (store.project_dir(project.project_id) / "notes" / first.note_id / "r0003.md").exists()


def test_missing_evidence_and_verification_status_remain_visible(store, project):
    revision, _ = _save(store, project, evidence=[], verification_status="unverified")
    result = revision.to_dict()
    assert result["evidence_missing"] is True
    assert result["verification_status"] == "unverified"


def test_search_returns_the_latest_revision_and_link_filters(store, project):
    first, _ = _save(store, project)
    latest, _ = _save(store, project, note_id=first.note_id, content="Updated conclusion.",
                      data_as_of="2026-10-27", run_id="run-b")
    _save(store, project, subject="MSFT sector review", universe="MSFT", content="Different conclusion.",
          goal_id="goal_msft", session_id="session-b", run_id="run-c")

    assert store.index.search("notes", query="Original conclusion") == []
    assert [r["latest_revision"] for r in store.index.search("notes", query="Updated conclusion")] == [2]
    assert [r["note_id"] for r in store.index.search("notes", filters={"goal_id": "goal_nvda"})] == [latest.note_id]
    assert len(store.list_notes(project.project_id)) == 2


def test_revision_requires_an_existing_note_and_keeps_its_subject(store, project):
    with pytest.raises(KeyError):
        store.save_note(note_id="note_000000000000", content="x", data_as_of="2026-10-20")
    first, _ = _save(store, project)
    with pytest.raises(ValueError, match="preserve the note subject"):
        _save(store, project, note_id=first.note_id, subject="Different subject")
    with pytest.raises(ValueError, match="content is required"):
        _save(store, project, content="   ")


def test_a_changed_revision_does_not_inherit_verification(store, project):
    first, _ = _save(store, project)
    changed, _ = store.save_note(note_id=first.note_id, content="New conclusion", data_as_of="2026-10-27")
    assert changed.verification_status == "unverified"
    assert store.get_revision(first.revision_id).verification_status == "verified"


def test_idempotency_never_returns_another_note(store, project):
    first, _ = _save(store, project, content="A")
    other, _ = _save(store, project, content="B")
    changed, created = _save(store, project, note_id=first.note_id, content="B")
    assert created
    assert changed.note_id == first.note_id
    assert changed.revision_id != other.revision_id


def test_concurrent_revisions_form_one_serial_chain(store, project):
    first, _ = _save(store, project)
    start = threading.Barrier(4)

    def revise(index):
        start.wait(timeout=5)
        return _save(store, project, note_id=first.note_id, content=f"Concurrent revision {index}")[0]

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(revise, range(4)))
    assert sorted(r.revision_number for r in results) == [2, 3, 4, 5]
    history = store.revisions(first.note_id)
    assert [r.previous_revision_id for r in history[1:]] == [r.revision_id for r in history[:-1]]


def test_hashes_recompute_from_the_stored_revision(store, project):
    first, _ = _save(store, project)
    second, _ = _save(store, project, note_id=first.note_id, content="Second.")
    assert store.verify_revision(first) and store.verify_revision(second)
    tampered = second.__class__(**{**second.__dict__, "content": "Edited on disk."})
    assert not store.verify_revision(tampered)


def test_json_export_is_deterministic_and_keeps_the_whole_note(store, project):
    first, _ = _save(store, project)
    second, _ = _save(store, project, note_id=first.note_id, content="Updated conclusion.", data_as_of="2026-10-27",
                      evidence=[{"source_uri": "https://example.com/new-filing"}], verification_status="unverified")

    exported = store.export_note(first.note_id, "json")
    assert exported.to_dict() == store.export_note(first.note_id, "json").to_dict()
    assert exported.filename == f"{first.note_id}.json"
    document = json.loads(exported.content)
    assert document["note_id"] == first.note_id
    assert document["revision_count"] == 2
    assert [r["revision_id"] for r in document["revisions"]] == [first.revision_id, second.revision_id]
    assert document["revisions"][0]["evidence"][0]["content_hash"] == "abc"
    assert "exported_at" not in document


def test_export_takes_a_revision_range(store, project):
    first, _ = _save(store, project)
    for n in range(2, 5):
        _save(store, project, note_id=first.note_id, content=f"Revision {n}.")
    document = json.loads(store.export_note(first.note_id, "json", from_revision=2, to_revision=3).content)
    assert [r["revision_number"] for r in document["revisions"]] == [2, 3]
    with pytest.raises(KeyError):
        store.export_note(first.note_id, "json", from_revision=9)


def test_markdown_export_keeps_verification_and_evidence_visible(store, project):
    first, _ = _save(store, project)
    _save(store, project, note_id=first.note_id, content="Updated conclusion.", data_as_of="2026-10-27",
          verification_status="unverified")
    exported = store.export_note(first.note_id, "markdown")

    assert exported.media_type == "text/markdown; charset=utf-8"
    assert "# NVDA fundamental review" in exported.content
    assert "## Revision 1" in exported.content and "## Revision 2" in exported.content
    assert "https://example.com/filing" in exported.content
    assert "Verification status: verified" in exported.content
    assert "Verification status: unverified" in exported.content
    assert exported.content.endswith("\n")

    fenced_note, _ = _save(store, project, subject="Evidence fence review", evidence=[{"note": "literal ```json fence"}])
    fenced = store.export_note(fenced_note.note_id, "markdown").content
    assert "````json\n" in fenced and "\n````\n" in fenced


@pytest.mark.parametrize(
    "content",
    ["text\n```python\na=1", "Research note\n<!--", "Research note\n<pre>", "Research note\n<script>",
     "Research note\n<![CDATA[", "<pre>visible</pre>\n```html\n<div>code</div>\n```"],
)
def test_markdown_export_isolates_what_the_content_opens(store, project, content):
    mistune = pytest.importorskip("mistune")
    first, _ = _save(store, project, content=content)
    _save(store, project, note_id=first.note_id, content="Later revision.", data_as_of="2026-10-28")
    rendered = mistune.html(store.export_note(first.note_id, "markdown").content)

    assert rendered.count("<h3>Evidence</h3>") == 2
    assert "<h2>Revision 2</h2>" in rendered
    assert json.loads(store.export_note(first.note_id, "json").content)["revisions"][0]["content"] == content


@pytest.mark.parametrize("field", ["universe", "data_as_of", "verification_status", "completeness", "goal_id", "session_id", "run_id"])
def test_metadata_cannot_open_fences_or_markup(store, project, field):
    mistune = pytest.importorskip("mistune")
    value = f"{field}\n```text\n<script>alert(1)</script> [link](javascript:alert(1))"
    revision, _ = _save(store, project, **{field: value})
    rendered = mistune.html(store.export_note(revision.note_id, "markdown").content)

    assert "<h2>Revision 1</h2>" in rendered
    assert rendered.count("<h3>Evidence</h3>") == 1
    assert "<script>" not in rendered and "<a " not in rendered
    assert json.loads(store.export_note(revision.note_id, "json").content)["revisions"][0][field] == value.strip()


def test_export_rejects_a_missing_note_and_an_unknown_format(store, project):
    with pytest.raises(KeyError):
        store.export_note("note_000000000000", "json")
    revision, _ = _save(store, project)
    with pytest.raises(ValueError, match="format"):
        store.export_note(revision.note_id, "xml")


def test_nonfinite_evidence_is_rejected_before_anything_is_written(store, project):
    with pytest.raises(ValueError):
        _save(store, project, evidence=[{"value": float("nan")}])
    assert store.list_notes(project.project_id) == []


def test_compare_reports_content_and_evidence_changes(store, project):
    first, _ = _save(store, project)
    second, _ = _save(store, project, note_id=first.note_id, content="Revised.",
                      evidence=[{"source_uri": "https://example.com/other"}])
    comparison = store.compare_revisions(first.note_id, first.revision_id, second.revision_id)
    assert comparison["content"]["changed"] is True
    assert comparison["evidence"]["added"] == [{"source_uri": "https://example.com/other"}]
    with pytest.raises(KeyError):
        store.compare_revisions("note_000000000000", first.revision_id, second.revision_id)


def test_financial_facts_notes_are_validated(store, project):
    with pytest.raises(ValueError):
        _save(store, project, content='{"not": "facts"}', schema="financial-facts/v1")
    with pytest.raises(ValueError, match="unknown note schema"):
        _save(store, project, schema="other/v1")


def test_secrets_are_refused(store, project):
    with pytest.raises(ProjectRefused, match="credential"):
        _save(store, project, content="token sk-ant-api03-" + "A" * 40)
    with pytest.raises(ProjectRefused, match="card number"):
        _save(store, project, evidence=[{"text": "paid with 4111 1111 1111 1111"}])


def test_a_user_written_note_is_not_revised_by_the_agent(store, project):
    first, _ = _save(store, project, source="user")
    with pytest.raises(ProjectRefused, match="written by the user"):
        _save(store, project, note_id=first.note_id, content="Agent rewrite.")
    revised, created = _save(store, project, note_id=first.note_id, content="User rewrite.", source="user")
    assert created and revised.source == "user"


def test_an_over_long_note_is_refused_not_cut(store, project, monkeypatch):
    from src.projects import files

    monkeypatch.setitem(files.settings()["limits"], "note_chars", 20)
    with pytest.raises(ProjectRefused, match="limit is 20"):
        _save(store, project, content="x" * 21)


def test_a_multi_word_query_matches_terms_in_any_order(store) -> None:
    # Live eval 2026-12-10: "dividend rate cut" missed "Dividend stocks in rate cuts".
    pid = store.create_project(name="P", source="user").project_id
    store.save_note(source="agent", project_id=pid, subject="Dividend stocks in rate cuts",
                    content="High-dividend A-shares beat CSI300 by 4% after the 2024 PBoC cuts.", data_as_of="2026-12-01")
    assert len(store.index.search("notes", query="dividend rate cut")) == 1
    assert len(store.index.search("notes", query="pboc  dividend")) == 1
    assert store.index.search("notes", query="dividend bitcoin") == [], "every term must occur"
    assert store.index.search("notes", query="100%") == [], "a LIKE wildcard in a term is literal"


def test_investigation_needs_its_own_link_and_intact_revision(home, store, project):
    from dataclasses import replace
    from hashlib import sha256

    from src.projects.lifecycle import investigation_check

    run = home / "runs" / "control"
    run.mkdir(parents=True)
    (run / "run_card.json").write_bytes(b"{}")
    digest = sha256(b"{}").hexdigest()
    revision, _ = _save(store, project, source="user", verification_status="unverified",
                        evidence=[{"kind": "investigation", "ticket_id": "1" * 32,
                                   "receipt_sha256": "a" * 64, "variants": [
                                       {"run_id": "control", "report_sha256": digest},
                                       {"run_id": "control"},
                                   ]}])
    edge = dict(kind="run", dst={"root": "runs", "path": run.name}, attrs={"report_sha256": digest})
    store.add_edge(project.project_id, src=project.project_id, **edge)
    first = investigation_check(store, revision)
    assert first["receipt"] == "unavailable"
    assert [r["status"] for r in first["reports"]] == ["unavailable", "no_baseline"]
    store.add_edge(project.project_id, src=revision.note_id, **edge)
    current = investigation_check(store, revision)
    assert current["reports"][0]["status"] == "matches" and current["reports"][0]["checked_files"] == 0
    assert current["reports"][1]["status"] == "no_baseline"
    assert investigation_check(store, replace(revision, content="Changed")) == {
        "receipt": "invalid_revision", "reports": [],
    }


@pytest.mark.parametrize("damage", ["header", "nested", "body"])
def test_filed_review_rejects_ambiguous_project_metadata(store, project, damage):
    links = [{"kind": "run", "edge_id": "test", "report_sha256": "a" * 64, "available_at_filing": True}]
    first, _ = _save(store, project, review_links=links)
    second, _ = _save(store, project, note_id=first.note_id, review_links=links, session_id="new-session")
    path = store.project_dir(project.project_id) / "notes" / first.note_id / "r0002.md"
    raw = path.read_text()
    if damage == "header":
        changed = raw.replace("review_links: ", "review_links: []\nreview_links: ")
    elif damage == "nested":
        changed = raw.replace('"available_at_filing": true', '"available_at_filing": false, "available_at_filing": true')
    else:
        changed = raw.replace("---\n", '---\ncontent: "Another conclusion"\n', 1)
    assert changed != raw
    path.write_text(changed)
    with pytest.raises(ValueError, match="Filed review changed"):
        store.filed_revision(second.filed_reference)
    assert store.filed_revision(first.filed_reference) == (first, None)
    with pytest.raises(ValueError, match="changed note history"):
        store.export_note(first.note_id)
    path.write_text(raw)
    assert store.filed_revision(second.filed_reference) == (second, [first, second])


@pytest.mark.parametrize("file", ["idea", "links", "launch"])
def test_ambiguous_hypothesis_or_launch_cannot_select_last_value(store, project, file):
    from src.projects.runrefs import RunRef

    pid = project.project_id
    idea = store.create_idea(pid, kind="strategy", title="Costs", universe="US")
    ref = RunRef("runs", "costs")
    pin = {"launch_sha256": "a" * 64, "report_sha256": "b" * 64}
    store.run_launch(idea, ref, save=pin)
    store.add_edge(pid, kind="run", src=idea.idea_id, dst=ref.to_dict(), attrs=pin)
    folder = store.project_dir(pid)
    if file == "idea":
        path = folder / "ideas" / (idea.idea_id + ".md")
        before, after = "title: ", 'title: "Different"\ntitle: '
    else:
        path = next((folder / "ideas").glob("*.launches/*.json")) if file == "launch" else folder / "links.jsonl"
        before, after = '"report_sha256":', '"report_sha256": "different", "report_sha256":'
    raw = path.read_text()
    assert before in raw
    path.write_text(raw.replace(before, after))
    with pytest.raises(ValueError, match="Duplicate"):
        if file == "idea":
            store.get_idea(idea.idea_id)
        elif file == "links":
            store.edges(pid)
        else:
            store.run_launch(idea, ref)


def test_rebuild_after_interrupted_review_preserves_pinned_access_and_retries(store, project):
    from src.projects.store import ProjectStore

    first, _ = _save(store, project, review_links=[])
    second, _ = _save(store, project, note_id=first.note_id, session_id="next", review_links=[])
    path = store.project_dir(project.project_id) / "notes" / first.note_id / "r0002.md"
    original = path.read_text()
    path.write_text(original.replace("review_links: ", "review_links: []\nreview_links: "))
    marker = store.root / "index.stale"
    marker.touch()
    reopened = ProjectStore(store.root)
    try:
        assert marker.exists()
        assert reopened.filed_revision(first.filed_reference) == (first, None)
        with pytest.raises(ValueError, match="changed note history"):
            reopened.search("notes")
        assert marker.exists()
        path.write_text(original)
        assert reopened.search("notes")[0]["note_id"] == second.note_id
        assert not marker.exists()
        assert reopened.filed_revision(second.filed_reference)[0] == second
    finally:
        reopened.close()
