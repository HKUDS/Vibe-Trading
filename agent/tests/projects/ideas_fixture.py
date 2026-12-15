"""An SDM-interface store over a throwaway project, for tests."""

from __future__ import annotations

from pathlib import Path

from src.projects import IdeaArtifacts, ProjectStore, ids
from src.projects.models import artifact_fields, idea_to_artifact


class SdmView(IdeaArtifacts):
    """The SDM read/write names the tests assert through, mapped onto the project store.

    Production code calls the project store directly; this view only renames,
    so every rule a test checks is the store's own.
    """

    def update_artifact(self, artifact):
        current = self.store.get_idea(artifact.id) if ids.kind_of(artifact.id) == "idea" else None
        if current is None or current.kind == "hypothesis":
            return None
        values = artifact_fields(artifact)
        values.pop("kind")
        values.pop("lifecycle")
        changes = {k: v for k, v in values.items() if getattr(current, k) != v}
        return idea_to_artifact(self.store.update_idea(current.idea_id, source=self.source, **changes))

    def record_bench_once(self, result):
        return self.store.record_bench(result, once=True)

    def get_bench_history(self, artifact_id, *, limit=50, bench_types=None):
        return self.store.benches(artifact_id, limit=limit, bench_types=bench_types)

    def has_bench_result(self, result):
        return self.store.has_bench_result(result)

    def record_decay_snapshot(self, snapshot):
        return self.store.record_decay(snapshot)

    def get_decay_history(self, artifact_id, *, limit=20):
        return self.store.decay_history(artifact_id, limit=limit)


def idea_store(root: Path) -> SdmView:
    """Return :class:`IdeaArtifacts` whose new ideas land in one fresh project.

    Args:
        root: Folder for the project store.

    Returns:
        The adapter, with ``.store`` the underlying project store.
    """
    store = ProjectStore(root)
    project = store.create_project("test", "fixture project")
    return SdmView(store, project_id=project.project_id)


class NoteStore:
    """A :class:`ProjectStore` that saves every note into one fixture project.

    ``save`` returns an object with ``.revision`` and ``.created`` so note
    tests read like the revision API they exercise.
    """

    def __init__(self, root: Path) -> None:
        """Open the store and its fixture project.

        Args:
            root: Folder for the project store.
        """
        self.store = ProjectStore(root)
        found = self.store.search("projects", query="notes fixture", limit=1)
        self.project_id = (found[0]["project_id"] if found
                           else self.store.create_project("notes fixture", "fixture").project_id)

    def save(self, **payload):
        """Save a note revision.

        Args:
            **payload: ``save_note`` arguments; ``project_id`` defaults to the fixture's.

        Returns:
            A namespace with ``revision`` and ``created``.
        """
        from types import SimpleNamespace

        if payload.get("note_id") is None:
            payload.setdefault("project_id", self.project_id)
        revision, created = self.store.save_note(**payload)
        return SimpleNamespace(revision=revision, created=created)

    def __getattr__(self, name: str):
        return getattr(self.store, name)
