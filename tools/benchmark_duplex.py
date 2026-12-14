"""Measure foreground release and full delivery. Run with PYTHONPATH=agent python tools/benchmark_duplex.py."""

import json
import statistics
import tempfile
import threading
import time
from contextlib import nullcontext
from pathlib import Path

from src.kernel.tool_runner import wait_for_tool
from src.tools.background_tools import BackgroundScope, get_background_manager


def measure(root: Path, duplex: bool, samples: int = 50) -> dict:
    """Measure a fixed-duration worker with immediate steering.

    Args:
        root: Temporary manager storage.
        duplex: Transfer ownership on the first available handoff.
        samples: Number of sequential invocations.

    Returns:
        Foreground and end-to-end timings in milliseconds, including notification persistence.
    """
    done = threading.Event()
    bg = get_background_manager(root).for_scope(
        BackgroundScope(f"session:bench{duplex}"), on_completion=lambda *_: done.set()
    )
    calls = 0

    def invoke():
        nonlocal calls
        calls += 1
        time.sleep(0.2)
        return '{"value":42}'

    def transfer(results, deadline, elapsed):
        return bg.adopt("bench", results, deadline, elapsed, None, 4, threading.Event())

    foreground, total = [], []
    cpu = time.process_time()
    for i in range(samples):
        done.clear()
        start = time.perf_counter()
        output, _ = wait_for_tool(
            "bench",
            str(i),
            invoke,
            readonly=True,
            detachable=True,
            timeout=5,
            cancelled=lambda: False,
            heartbeat=lambda _: nullcontext(),
            set_emitter=lambda _: None,
            progress=lambda *_a, **_kw: None,
            post_result=None,
            handoff=transfer if duplex else None,
        )
        foreground.append((time.perf_counter() - start) * 1000)
        if duplex:
            assert json.loads(output)["background"] and done.wait(5)
            (notice,) = bg.drain_notifications()
            output = notice["result"]
        assert json.loads(output) == {"value": 42}
        total.append((time.perf_counter() - start) * 1000)
    assert calls == samples
    return dict(
        calls=calls,
        foreground_p50=statistics.median(foreground),
        foreground_p95=statistics.quantiles(foreground, n=20)[18],
        total_p50=statistics.median(total),
        cpu_ms=(time.process_time() - cpu) * 1000,
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        for enabled in (False, True):
            print("duplex", enabled, measure(Path(directory), enabled), flush=True)
