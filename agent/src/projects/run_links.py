"""Run edges written by run producers rather than by a save (#2518).

Two producers link a run without the model naming it:

* a backtest whose ``config.json`` carries ``idea_id`` (``record_bench_once``
  in ``backtest_tool.py``);
* a Research Lab study whose source run is already linked, which is linked to
  the same entries (:func:`link_study`).
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def link_study(source: Path, study_root: Path, study_id: str) -> int:
    """Link a finished study to every entry its source run is linked to.

    Args:
        source: The study's source run directory.
        study_root: The study's own directory.
        study_id: The study id.

    Returns:
        How many edges were added.
    """
    from src.projects.runrefs import to_ref
    from src.projects.session import provenance
    from src.projects.shared import get_store

    store = get_store()
    made_by = provenance()
    source_ref = to_ref(source).to_dict()
    study_ref = to_ref(study_root).to_dict()
    added = 0
    for project_id in store.projects_for_run(source):
        for edge in store.edges(project_id, kind="run", include_stale=False):
            if edge.dst != source_ref:
                continue
            _, new = store.add_edge(project_id, kind="run", src=edge.src, dst=study_ref,
                                    attrs={"study_of": source_ref, "study_id": study_id}, **made_by)
            added += int(new)
    return added
