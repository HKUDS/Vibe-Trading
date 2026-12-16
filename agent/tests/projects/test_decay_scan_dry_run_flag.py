"""project_write scan reads a JSON-string dry_run flag by its value."""

import json

import pytest

from src.projects.sdm_models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchResult,
)
from src.config.accessor import get_env_config
from src.tools.path_utils import FileRoots
from src.tools.project_tool import ProjectWriteTool
from tests.projects.ideas_fixture import SdmView, idea_store


def _scan(store, **kwargs):
    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api), store=store.store)
    return json.loads(tool.execute(action="scan", **kwargs))


def _decaying_store(tmp_path, source="agent"):
    store = idea_store(tmp_path / "projects")
    if source != "agent":
        store = SdmView(store.store, source=source, project_id=store.project_id)
    aid = store.register_artifact(
        Artifact(
            id="",
            name="decay_factor",
            type=ArtifactType.FACTOR,
            universe="CSI300",
            status=ArtifactStatus.ACTIVE,
        )
    )
    for _ in range(5):
        store.record_bench(BenchResult(artifact_id=aid, ic_mean=0.08))
    for _ in range(5):
        store.record_bench(BenchResult(artifact_id=aid, ic_mean=0.04))
    for _ in range(2):
        # Use the actual scanner to seed two readings of this definition.
        assert _scan(store, dry_run=False)["transitions_applied"] == 0
    assert store.get_decay_history(aid)[0].consecutive_warnings == 2
    return store, aid


@pytest.mark.parametrize("flag", ["false", "False", "0", "no"])
def test_string_false_dry_run_applies_the_transition(tmp_path, flag):
    store, aid = _decaying_store(tmp_path)

    result = _scan(store, dry_run=flag)

    assert result["dry_run"] is False
    assert result["transitions_applied"] == 1
    assert store.get_artifact(aid).status == ArtifactStatus.MONITORING


def test_string_true_dry_run_changes_nothing(tmp_path):
    store, aid = _decaying_store(tmp_path)

    result = _scan(store, dry_run="true")

    assert result["dry_run"] is True
    assert result["transitions_applied"] == 0
    assert store.get_artifact(aid).status == ArtifactStatus.ACTIVE


@pytest.mark.parametrize("flag", ["treu", "maybe", "", [], 2])
def test_invalid_dry_run_does_not_write_a_transition(tmp_path, flag):
    store, aid = _decaying_store(tmp_path)
    result = _scan(store, dry_run=flag)
    assert result["status"] == "error"
    assert "dry_run" in result["error"]
    assert store.get_artifact(aid).status == ArtifactStatus.ACTIVE


def test_a_user_owned_idea_is_held_but_its_snapshot_is_recorded(tmp_path):
    store, aid = _decaying_store(tmp_path, source="user")
    before = len(store.get_decay_history(aid))

    result = _scan(store, dry_run=False)

    [entry] = [e for e in result["ideas"] if e["idea_id"] == aid]
    assert entry["held"] == "user-owned"
    assert result["transitions_applied"] == 0
    assert store.get_artifact(aid).status == ArtifactStatus.ACTIVE
    assert len(store.get_decay_history(aid)) == before + 1
