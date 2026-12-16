"""Run edges written by run producers rather than by a save (#2518).

Two producers link a run without the model naming it:

* a backtest whose ``config.json`` carries ``idea_id`` (``record_bench_once``
  in ``backtest_tool.py``);
* a Research Lab study whose source run is already linked, which is linked to
  the same entries (:func:`link_study`).
"""

from __future__ import annotations

from hashlib import sha256
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def link_study(source: Path, study_root: Path, study_id: str, *, state: dict | None = None) -> int:
    """Link a finished study to every entry its source run is linked to.

    Args:
        source: The study's source run directory.
        study_root: The study's own directory.
        study_id: The study id.
        state: Completed Lab submission, when available.

    Returns:
        How many edges were added.
    """
    from src.projects.runrefs import to_ref
    from src.projects.session import provenance
    from src.projects.shared import get_store

    store = get_store()
    projects = store.projects_for_run(source)
    if not projects:
        return 0
    made_by = provenance()
    source_ref = to_ref(source).to_dict()
    study_ref = to_ref(study_root).to_dict()
    attrs = {"study_of": source_ref, "study_id": study_id}
    if state is not None:
        from src.research_lab.provenance import check_source_card, study_inputs

        attrs["input_hashes"] = study_inputs(state, source)
        if "source_card_sha256" in attrs["input_hashes"]:
            check_source_card(source, attrs["input_hashes"]["source_card_sha256"])
    report = study_root / "report.json"
    if report.is_file() and not report.is_symlink():
        attrs["report_sha256"] = sha256(report.read_bytes()).hexdigest()
    if state is not None and ("report_sha256" not in attrs or
                              state.get("report_sha256", attrs["report_sha256"]) != attrs["report_sha256"]):
        raise ValueError("Study report missing or changed before project linking.")
    added = 0
    for project_id in projects:
        for edge in store.edges(project_id, kind="run", include_stale=False):
            if edge.dst != source_ref:
                continue
            pinned = edge.attrs.get("report_sha256")
            if pinned and state is not None and pinned != attrs["input_hashes"].get("source_card_sha256"):
                continue
            _, new = store.add_edge(project_id, kind="run", src=edge.src, dst=study_ref,
                                    attrs=attrs, **made_by)
            added += int(new)
    return added
