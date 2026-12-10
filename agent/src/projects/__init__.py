"""Research projects: one folder per research topic.

Replaces the hypotheses registry, the SDM strategy store, research artifacts
and the strategy-discovery store with one file store (#2518). See
``store.py`` for the layout and rules, ``artifacts.py`` for the SDM interface
over strategy and factor ideas, and ``importer.py`` for the one-time import
of the old stores.
"""

from src.projects.artifacts import IdeaArtifacts
from src.projects.importer import Importer, ImportReport, LegacySources, discover_sources, evidence_db_path
from src.projects.models import Edge, Idea, NoteRevision, Project
from src.projects.runrefs import RunRef
from src.projects.store import ProjectRefused, ProjectStore

__all__ = [
    "Edge",
    "Idea",
    "IdeaArtifacts",
    "ImportReport",
    "Importer",
    "LegacySources",
    "NoteRevision",
    "Project",
    "ProjectRefused",
    "ProjectStore",
    "RunRef",
    "discover_sources",
    "evidence_db_path",
]
