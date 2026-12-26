"""Split a full pytest collection by file and verify both halves in GitHub CI."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys


def shard_for(path: str) -> int:
    """Return the same half on all workers, independent of Python hash randomization."""
    return hashlib.sha256(path.encode()).digest()[-1] % 2


def pytest_addoption(parser):
    """Enable sharding only when pytest explicitly loads this plugin."""
    parser.addoption("--ci-shard", type=int, choices=(0, 1), required=True)
    parser.addoption("--ci-plan", type=Path, required=True)


def pytest_collection_modifyitems(config, items):
    """Collect normally, then give every module to exactly one runner."""
    shard = config.getoption("ci_shard")
    selected, other = [], []
    for item in items:
        path = item.nodeid.split("::", 1)[0]
        (selected if shard_for(path) == shard else other).append(item)
    # xdist verifies that all its workers collected identical selected IDs.
    if getattr(config, "workerinput", {}).get("workerid", "gw0") == "gw0":
        ids = sorted(item.nodeid for item in items)
        config.getoption("ci_plan").write_text(
            json.dumps(
                {
                    "shard": shard,
                    "total": len(ids),
                    "digest": hashlib.sha256(json.dumps(ids).encode()).hexdigest(),
                    "selected": [item.nodeid for item in selected],
                }
            )
        )
    items[:] = selected
    config.hook.pytest_deselected(items=other)


def pytest_configure(config):
    """Check actual test reports on the controller, including setup skips."""
    if not hasattr(config, "workerinput"):
        config.pluginmanager.register(Results())


class Results:
    """Check the final outcome of each selected node independently of retries."""

    def __init__(self):
        self.finished = set()

    def pytest_runtest_logreport(self, report):
        if (report.when == "call" and report.passed) or (
            report.skipped and report.when in ("setup", "call")
        ):
            self.finished.add(report.nodeid)

    def pytest_sessionfinish(self, session, exitstatus):
        if exitstatus:
            return
        path = session.config.getoption("ci_plan")
        plan = json.loads(path.read_text())
        expected = set(plan.pop("selected"))
        if not expected or self.finished != expected:
            raise RuntimeError(f"Test reports do not match the shard: {sorted(expected ^ self.finished)[:5]}")
        plan["count"] = len(self.finished)
        path.write_text(json.dumps(plan))


def verify(left: dict, right: dict):
    """Require identical full collections and complete, complementary results."""
    if (left["shard"], right["shard"]) != (0, 1) or left["digest"] != right["digest"]:
        raise ValueError("Python shards do not cover the same test collection")
    if (
        not 0 < left["count"] < left["total"]
        or left["count"] + right["count"] != left["total"]
        or left["total"] != right["total"]
    ):
        raise ValueError(f"Incomplete Python test results: {left}, {right}")
    print(f"Verified {left['count']} + {right['count']} = {left['total']} tests across both shards.")


if __name__ == "__main__":
    outputs = json.loads(os.environ["SHARD_RESULTS"])
    prefix = "py" + sys.argv[1].replace(".", "")
    verify(*(json.loads(outputs[f"{prefix}_{n}"]) for n in (0, 1)))
