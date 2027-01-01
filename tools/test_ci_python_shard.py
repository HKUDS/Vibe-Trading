"""Checks for the CI partition and its required result gate."""

from types import SimpleNamespace

import pytest

from ci_python_shard import Results, pytest_collection_modifyitems, verify


def test_shards_partition_every_item(tmp_path):
    ids = [
        "agent/tests/test_ibkr_local.py::test_a",
        "agent/tests/test_execution_replay.py::test_b",
        "agent/tests/test_new.py::test_c[1]",
        "agent/tests/test_new.py::test_c[2]",
    ]
    groups = []
    for shard in (0, 1):
        config = SimpleNamespace(
            getoption={"ci_shard": shard, "ci_plan": tmp_path / str(shard)}.get,
            hook=SimpleNamespace(pytest_deselected=lambda items: None),
        )
        items = [SimpleNamespace(nodeid=n) for n in ids]
        pytest_collection_modifyitems(config, items)
        groups.append({item.nodeid for item in items})
    assert all(groups)
    assert groups[0].isdisjoint(groups[1])
    assert groups[0] | groups[1] == set(ids)
    assert any(set(ids[-2:]) <= group for group in groups)


def test_gate_rejects_mismatched_or_incomplete_shards():
    left = dict(shard=0, total=6, count=4, digest="a")
    right = dict(shard=1, total=6, count=2, digest="a")
    verify(left, right)
    for change in [{"shard": 0}, {"count": 1}, {"digest": "b"}, {"total": 7}]:
        with pytest.raises(ValueError):
            verify(left, {**right, **change})


def test_missing_reports_are_not_masked_by_retries(tmp_path):
    path = tmp_path / "plan"
    path.write_text('{"selected":["a","b"]}')
    session = SimpleNamespace(config=SimpleNamespace(getoption=lambda key: path))
    results = Results()
    for _ in range(2):
        results.pytest_runtest_logreport(SimpleNamespace(when="call", passed=True, nodeid="a"))
    with pytest.raises(RuntimeError, match="do not match"):
        results.pytest_sessionfinish(session, 0)
    results.pytest_runtest_logreport(SimpleNamespace(when="setup", skipped=True, nodeid="b"))
    results.pytest_sessionfinish(session, 0)
