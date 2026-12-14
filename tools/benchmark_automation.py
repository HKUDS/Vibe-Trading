"""Exercise real local ledgers and HTTP routes without using the user's runtime.

Run from the checkout with PYTHONPATH=agent python tools/benchmark_automation.py.
The idle measurement observes two heartbeat intervals. No symbols or LLM calls.
"""

import asyncio
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import statistics
import tempfile
import time


def _sample(fn):
    fn()
    samples = []
    for _ in range(50):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - start) * 1000)
    return dict(median_ms=statistics.median(samples), p95_ms=sorted(samples)[47])


def _run(root, size):
    os.environ["VIBE_TRADING_HOME"] = str(root)
    from fastapi.testclient import TestClient
    from api_server import app, require_auth
    from src.paper.ledger import Ledger
    from src.scheduling import automation as runtime

    path = root / "paper/paper.db"
    path.parent.mkdir(parents=True)
    start = datetime.now(UTC) - timedelta(days=7)
    with Ledger.open(path) as ledger:
        for i in range(size):
            key = ledger.create(str(i), "USD", 10000, start, request_id=str(i))
    worker = runtime.Worker("worker")
    worker._plan()
    begin = time.perf_counter()
    for _ in range(size // runtime.BATCH + 2):
        if worker._plan()["paper"] > time.time():
            break
        runtime._work(worker.owner, worker.mode, "paper")
    elapsed = time.perf_counter() - begin
    tasks = runtime.snapshot()["tasks"]
    assert len(tasks) == size
    assert all(t["details"]["status"] == "settled" and not t["details"]["calls"] for t in tasks)
    assert not runtime._claim("repeat", "worker", "paper", time.time())
    # In-process HTTP transport, no ASGI lifespan or production credentials.
    app.dependency_overrides[require_auth] = lambda: None
    client = TestClient(app)

    def read(suffix, count):
        response = client.get("/api/automations" + suffix)
        response.raise_for_status()
        assert len(response.json()["tasks"]) == count

    try:
        timings = dict(
            plan=_sample(worker._plan),
            page=_sample(lambda: read("", 25)),
            one=_sample(lambda: read("?key=paper:" + key, 1)),
        )
    finally:
        client.close()
        app.dependency_overrides.pop(require_auth)

    async def idle():
        worker.kernel.start()
        await asyncio.sleep(1)
        cpu = time.process_time()
        wall = time.perf_counter()
        await asyncio.sleep(2 * runtime.HEARTBEAT + 2)
        result = 100 * (time.process_time() - cpu) / (time.perf_counter() - wall)
        await worker.stop()
        return result

    print(json.dumps(dict(accounts=size, seconds=elapsed, idle_cpu_pct=asyncio.run(idle()), **timings)), flush=True)


if __name__ == "__main__":
    for n in (100, 1000):
        with tempfile.TemporaryDirectory() as directory:
            _run(Path(directory), n)
