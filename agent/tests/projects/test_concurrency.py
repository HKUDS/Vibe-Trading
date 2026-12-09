"""Several processes writing to one project lose nothing and repeat no revision."""

from __future__ import annotations

import multiprocessing

from tests.projects._concurrency_worker import write

WORKERS = 4
ROUNDS = 8


def test_processes_append_one_serial_history(store, project, home):
    first, _ = store.save_note(project_id=project.project_id, subject="Shared", content="start", data_as_of="2026-12-01")
    ctx = multiprocessing.get_context("spawn")
    procs = [
        ctx.Process(target=write, args=(str(store.root), str(home), first.note_id, project.project_id, w, ROUNDS))
        for w in range(WORKERS)
    ]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=120)
        assert proc.exitcode == 0

    history = store.revisions(first.note_id)
    assert [r.revision_number for r in history] == list(range(1, WORKERS * ROUNDS + 2))
    assert [r.previous_revision_id for r in history[1:]] == [r.revision_id for r in history[:-1]]
    assert all(store.verify_revision(r) for r in history)
    assert len(store.list_ideas(project_id=project.project_id)) == WORKERS * ROUNDS
    assert len(store.edges(project.project_id, kind="goal")) == WORKERS * ROUNDS
