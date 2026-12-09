"""An SDM-interface store over a throwaway project, for tests."""

from __future__ import annotations

from pathlib import Path

from src.projects import IdeaArtifacts, ProjectStore


def idea_store(root: Path) -> IdeaArtifacts:
    """Return :class:`IdeaArtifacts` whose new ideas land in one fresh project.

    Args:
        root: Folder for the project store.

    Returns:
        The adapter, with ``.store`` the underlying project store.
    """
    store = ProjectStore(root)
    project = store.create_project("test", "fixture project")
    return IdeaArtifacts(store, project_id=project.project_id)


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
