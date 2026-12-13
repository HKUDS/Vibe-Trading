"""Offline paired benchmark. Set PYTHONPATH to the selected revision's agent directory."""

import json
import os
import resource
import runpy
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory


def _timed(fn):
    begin = time.perf_counter()
    result = fn()
    return result, round(1000 * (time.perf_counter() - begin), 3)


def _accounts():
    try:
        from src.paper.service import read, write, PaperAction
    except ModuleNotFoundError as exc:
        if exc.name != "src.paper":
            raise
        from src.tools.paper_trade.accounts import PaperAccounts

        old = PaperAccounts()

        def create(i):
            return old.create(label=f"case{i}", market="us", account_state={"cash": 100000, "positions": []})

        show = old.get
        listing = old.list
    else:

        def create(i):
            return write(
                PaperAction(
                    action="create", label=f"case{i}", base_currency="USD", cash=100000, request_id=str(i)
                )
            )

        def show(aid):
            return read("show", aid)

        def listing():
            return read("list")

    times = {"create": [], "show": [], "list": []}
    for i in range(31):
        obj, elapsed = _timed(lambda: create(i))
        if i:
            times["create"].append(elapsed)
        row, elapsed = _timed(lambda: show(obj["id"]))
        assert row["label"] == f"case{i}"
        assert float(row["cash"]["USD"] if "cash" in row else row["account_state"]["cash"]) == 100000
        if i:
            times["show"].append(elapsed)
    for _ in range(30):
        rows, elapsed = _timed(listing)
        assert len(rows) == 31
        times["list"].append(elapsed)
    again = create(30)
    return dict(
        times=times,
        retry_same_id=again["id"] == obj["id"],
        show_bytes=len(json.dumps(row)),
        list_bytes=len(json.dumps(rows)),
        db_bytes=sum(p.stat().st_size for p in Path(os.environ["VIBE_TRADING_HOME"]).rglob("*.db")),
    )


def _models():
    from src.personal.study import reconstruct
    from src.personal.validation import learn
    from src.personal.learner import evaluate

    world = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "agent/tests/test_personal_strategy.py")
    )["world"]
    results = []
    for seed in range(27, 35):
        for random in (False, True):
            inputs = world(random, seed)
            study, t1 = _timed(lambda: reconstruct(*inputs, 100000))
            report, t2 = _timed(lambda: learn(study))
            results.append(
                dict(
                    seed=seed,
                    positive=not random,
                    rows=len(inputs[0]),
                    build=t1,
                    learn=t2,
                    accepted=report["accepted"],
                    windows=report["quarters"],
                )
            )
    # Unique simulated fills are the matching resource. Each clustered pair has one fill.
    counts = []
    for n in range(1, 21):
        actual = [(10 * i + j, "X") for i in range(n) for j in (0, 2)]
        buckets = [(10 * i + 1, ["X", "Y", "Z"], ["X"]) for i in range(n)]
        counts.append(evaluate(actual, buckets)["matched"] == n)
    return dict(cases=results, cluster_correct=sum(counts))


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        os.environ["VIBE_TRADING_HOME"] = tmp
        data = _accounts() if sys.argv[1] == "accounts" else _models()
        data.update(rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, cpu=time.process_time())
        print(json.dumps(data))
