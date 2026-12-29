"""Only verified, generated cell IDs can be excluded from sensitive input scans."""

import pytest

from src.projects import materials
from src.projects.store import ProjectRefused, now_iso
from .test_review_workflows import create, material, save


def test_generated_cell_id_does_not_exempt_edit_text(store, project, monkeypatch):
    idea = create(store, project, "ONE.US")
    ref = material(store, idea, "Demand increased.")["revision"]
    args = dict(revisions=[ref], questions=[dict(question="Demand", terms=["Demand"])], as_of=now_iso())
    card = "4111111111111111"
    key = "a" * 24 + card + "e" * 24
    original = materials.digest
    monkeypatch.setattr(materials, "digest", lambda x: key if isinstance(x, list) and x[0] == ref else original(x))
    saved = save(store, idea, "evidence-grid", **args, edits={key: "verified manually"})
    assert saved["document"]["input"]["edits"] == {key: "verified manually"}
    with pytest.raises(ProjectRefused, match="card number"):
        save(store, idea, "evidence-grid", **args, edits={key: card})
    with pytest.raises(ValueError, match="refresh the grid"):
        save(store, idea, "evidence-grid", **args, edits={card: "wrong ID"})
