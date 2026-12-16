"""Incremental report metadata with real local files and no service imports."""

import hashlib
import json

import pytest


@pytest.fixture
def runs(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    return tmp_path / "runs"


def _run(root, name, data="total_return,sharpe\n0,0\n"):
    path = root / name
    (path / "artifacts").mkdir(parents=True)
    (path / "artifacts/metrics.csv").write_text(data)
    (path / "artifacts/equity.csv").write_text("timestamp,equity\n2025-01-02,100\n")
    return path


def _write_backtest(path):
    _run(path.parent, path.name, "total_return,sharpe\n0.1,1.25\n")
    data = (path / "artifacts/metrics.csv").read_bytes()
    (path / "run_card.json").write_text(json.dumps({
        "artifacts": [{"path": "artifacts/metrics.csv", "sha256": hashlib.sha256(data).hexdigest()}]
    }))


def test_one_shot_cli_uses_same_rows_without_building_an_index(runs, monkeypatch, capsys):
    import argparse
    from cli.commands import reports
    from src.reports import catalog

    _write_backtest(runs / "example")
    _run(runs, "unrelated")
    monkeypatch.setattr(catalog, "get_runs_dir", lambda: runs)
    expected = catalog.catalog(source="backtest", search="example")
    assert expected["total"] == 1 and not expected["errors"]
    monkeypatch.setattr(catalog._INDEX, "rows", lambda *_: pytest.fail("One-shot CLI built the index"))
    parser = argparse.ArgumentParser()
    reports.register(parser.add_subparsers(dest="command"))
    assert reports.execute(parser.parse_args(["reports", "--source", "backtest", "--search", "example"])) == 0
    assert json.loads(capsys.readouterr().out) == expected


def test_large_catalog_reuses_metadata_and_only_reloads_changed_runs(runs, monkeypatch):
    from pathlib import Path
    from src.reports import catalog

    for number in range(120):
        path = runs / f"run_{number:04d}"
        _write_backtest(path)
        (path / "req.json").write_text(json.dumps({"prompt": f"Strategy {number}"}))
    first = catalog.catalog(root=runs, source="backtest", limit=3)
    reads, original = [], Path.read_bytes

    def read(path):
        reads.append(path)
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    assert catalog.catalog(root=runs, source="backtest", limit=3) == first
    page_ids = {row["run_id"] for row in first["items"]}
    assert reads and all(path.parent.name in page_ids for path in reads)
    reads.clear()
    changed = runs / "run_0000"
    (changed / "req.json").write_text('{"prompt":"Renamed strategy"}')
    result = catalog.catalog(root=runs, source="backtest", search="Renamed")
    assert result["total"] == 1 and result["items"][0]["run_id"] == changed.name
    assert reads and all(path.parent == changed for path in reads)
    assert catalog.catalog(root=runs, source="backtest", search="Strategy 0")["total"] == 0


def test_index_tracks_filters_variants_deletion_and_same_path_replacement(runs, tmp_path):
    from src.reports import catalog

    path = _run(runs, "stable")
    (path / "req.json").write_text('{"prompt":"Original","context":{"codes":["AAPL.US"]}}')
    (path / "state.json").write_text('{"status":"success"}')
    original = catalog.catalog(source="backtest", root=runs)
    old = original["items"][0]
    original["items"][0]["codes"].append("MUTATED")
    assert catalog.catalog(source="backtest", root=runs)["items"][0]["codes"] == ["AAPL.US"]
    variant = _run(runs, "stable/alt", "total_return,sharpe\n0.7,2\n")
    (variant / "run_card.json").write_text('{"generated_at":"2026-01-01T00:00:00Z"}')
    (path / "state.json").write_text('{"status":"failed"}')
    result = catalog.catalog(source="backtest", root=runs, order="return_desc")
    assert [row["variant"] for row in result["items"]] == ["alt", ""]
    assert result["statuses"] == ["failed", "unknown"]
    assert catalog.catalog(source="backtest", root=runs, status="completed")["total"] == 0
    assert catalog.catalog(source="backtest", root=runs, until=1_767_225_600)["total"] == 0
    variant.rename(tmp_path / "removed")
    assert catalog.catalog(source="backtest", root=runs)["total"] == 1
    path.rename(tmp_path / "old-parent")
    assert catalog.catalog(source="backtest", root=runs)["total"] == 0
    runs.rename(tmp_path / "old-root")
    replacement = _run(runs, "stable", "total_return,sharpe\n0.9,4\n")
    (replacement / "req.json").write_text('{"prompt":"Replacement"}')
    new, = catalog.catalog(source="backtest", root=runs)["items"]
    assert new["prompt"] == "Replacement" and new["total_return"] == 0.9
    assert new["version"] != old["version"]
    with pytest.raises(catalog.Changed):
        catalog.export("backtest", "stable", old["version"], "metrics", root=runs)


@pytest.mark.parametrize("relative", ["req.json", "artifacts", "artifacts/metrics.csv"])
def test_warm_index_never_preserves_redirected_metadata_or_evidence(runs, tmp_path, relative):
    from src.reports import catalog

    parent = _run(runs, "redirect")
    assert catalog.catalog(source="backtest", root=runs)["total"] == 1
    path = parent / relative
    if not path.exists():
        path.write_text("{}")
    target = tmp_path / "outside"
    path.rename(target)
    path.symlink_to(target, target_is_directory=target.is_dir())
    page = catalog.catalog(source="backtest", root=runs)
    assert page["total"] == 0 and page["errors"] == ["backtest"]


def test_index_retries_a_concurrent_write_and_does_not_share_mutable_rows(runs, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from src.reports import catalog

    path = _run(runs, "race")
    (path / "state.json").write_text('{"status":"success"}')
    read_parent = catalog._backtest_parent
    calls = []

    def change_during_load(*args):
        result = list(read_parent(*args))
        calls.append(1)
        if len(calls) == 1:
            (path / "state.json").write_text('{"status":"failed"}')
        return result

    monkeypatch.setattr(catalog, "_backtest_parent", change_during_load)
    with ThreadPoolExecutor(max_workers=4) as pool:
        pages = list(pool.map(lambda _: catalog.catalog(source="backtest", root=runs), range(4)))
    assert len(calls) == 2
    assert all(page == pages[0] for page in pages)
    assert pages[0]["items"][0]["status"] == "failed"
    assert pages[0]["errors"] == []


def test_replaced_manifest_during_discovery_tracks_the_new_inputs(runs, monkeypatch):
    from pathlib import Path
    from src.reports.index import MetadataIndex

    report = runs / "changed-manifest"
    _write_backtest(report)
    manifest = report / "run_card.json"
    evidence = report / "inputs" / "model.json"
    evidence.parent.mkdir()
    evidence.write_bytes(b"first")
    card = json.loads(manifest.read_bytes())
    card["artifacts"].append({
        "path": "inputs/model.json", "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
    })
    original = Path.read_bytes
    swapped = False

    def replace_after_read(path):
        nonlocal swapped
        raw = original(path)
        if path == manifest and not swapped:
            swapped = True
            manifest.write_text(json.dumps(card))
        return raw

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    index = MetadataIndex()

    def rows():
        return index.rows(runs, [report], lambda *_: [evidence.read_bytes()], set())

    assert rows() == [b"first"]
    assert swapped
    evidence.write_bytes(b"second")
    assert rows() == [b"second"]


def test_index_rechecks_external_archive_aliases(runs, tmp_path):
    from src.reports import catalog

    parent = _run(runs, "turn")
    child = _run(runs, "turn/variant")
    for path in (parent, child):
        (path / "run_card.json").write_text('{"backtest":{"codes":["AAPL.US"]}}')
    alias = tmp_path / "external-alias"
    alias.symlink_to(child, target_is_directory=True)
    (parent / ".archived_backtest.json").write_text(json.dumps({"source_run_dir": str(alias)}))
    assert catalog.catalog(source="backtest", root=runs)["total"] == 1
    alias.unlink()
    alias.symlink_to(tmp_path, target_is_directory=True)
    assert catalog.catalog(source="backtest", root=runs)["total"] == 2


def test_index_scans_only_report_inputs_and_uses_two_cold_snapshots(runs, monkeypatch):
    import os
    from pathlib import Path
    from src.reports import catalog, index

    report = _run(runs, "published")
    chat = runs / "chat"
    blocked = [chat / ".git", chat / "workspace", report / "logs", report / "unrelated"]
    for directory in blocked:
        (directory / "arbitrary/deep/tree").mkdir(parents=True)
    scanned, snapshots = [], []
    scandir, snapshot = os.scandir, index._snapshot

    def scan(path):
        path = Path(path)
        assert not any(path == directory or path.is_relative_to(directory) for directory in blocked)
        scanned.append(path)
        return scandir(path)

    def capture(parent, *args):
        snapshots.append(parent)
        return snapshot(parent, *args)

    monkeypatch.setattr(os, "scandir", scan)
    monkeypatch.setattr(index, "_snapshot", capture)
    assert catalog.catalog(source="backtest", root=runs)["total"] == 1
    assert snapshots.count(report) == 2
    assert catalog.catalog(source="backtest", root=runs)["total"] == 1
    assert snapshots.count(report) == 3
    assert scanned


@pytest.mark.parametrize("relative", ["req.json", "artifacts/metrics.csv"])
def test_index_retries_transient_metadata_reads_without_file_changes(runs, monkeypatch, relative):
    from pathlib import Path
    from src.reports import catalog

    report = _run(runs, "retry")
    (report / "req.json").write_text('{"prompt":"Original question"}')
    target = report / relative
    original = Path.open
    failed = []

    def open_file(path, *args, **kwargs):
        if path == target and not failed:
            failed.append(path)
            raise OSError("Transient read failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    first = catalog.catalog(source="backtest", root=runs)
    assert first["total"] == 0 and first["errors"] == ["backtest"]
    second = catalog.catalog(source="backtest", root=runs)
    assert second["total"] == 1 and second["errors"] == []
    assert second["items"][0]["prompt"] == "Original question"


def test_index_tracks_manifest_dependencies_outside_artifact_tree(runs):
    import hashlib
    import os
    from src.reports import catalog

    report = runs / "declared-input"
    _write_backtest(report)
    evidence = report / "inputs/nested/evidence.json"
    evidence.parent.mkdir(parents=True)
    evidence.write_bytes(b"original")
    card = json.loads((report / "run_card.json").read_bytes())
    card["artifacts"].append({"path": "inputs/nested/evidence.json",
                              "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest()})
    (report / "run_card.json").write_text(json.dumps(card))
    assert catalog.catalog(source="backtest", root=runs)["total"] == 1
    before = evidence.stat()
    evidence.write_bytes(b"modified")
    os.utime(evidence, ns=(before.st_atime_ns, before.st_mtime_ns))
    damaged = catalog.catalog(source="backtest", root=runs)
    assert damaged["total"] == 0 and damaged["errors"] == ["backtest"]
    evidence.write_bytes(b"original")
    repaired = catalog.catalog(source="backtest", root=runs)
    assert repaired["total"] == 1 and repaired["errors"] == []
