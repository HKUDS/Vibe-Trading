"""Run D1 using the archived implementation in an isolated Python process."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from tempfile import mkdtemp

from .run_arms import ArmResult
from .snapshot import _read, _write

REVISION = "46d1e0808"
# The worker imports both src and evals from the archived worktree. Its meter
# writes locally; the parent has already reserved D1's full maximum.
_WORKER = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "agent"))
from evals.desk_ab.live import LiveExperiment
from evals.desk_ab.run_arms import UsageMeter
from evals.desk_ab.snapshot import _read, _write

root = Path(sys.argv[1])
request = _read(root / "request.json")
state = {
    "identity": request["identity"], "status": "running",
    "usage": [], "wave_limits": {"1": request["maximum"]},
}
path = root / "usage.json"
live = LiveExperiment(root, {"desk": request["maximum"]})
if live.identity != request["identity"] or live.rates != request["rates"]:
    raise ValueError("Archived provider or pricing differs from the experiment")
report = ""
try:
    report = live.run_arm("desk", request["snapshot"], request["prompt"], UsageMeter(path, state, "D1", 1))
finally:
    runs = live.store.list_runs()
    if len(runs) == 1:
        run = runs[0]
        card = live.store.run_dir(run.id) / "desk" / "run_card.json"
        quality = _read(card) if card.is_file() else {}
        _write(root / "result.json", {
            "report": report, "partial": run.report_is_partial, "subagents": len(run.agents),
            "unverified_count": quality.get("unverified_segments"),
            "status": run.status.value,
        })
"""


def verify_d1_worktree(worktree: Path | None) -> Path:
    """Validate the detached source tree before admitting any archived run.

    Args:
        worktree: Path prepared by setup_d1_worktree.sh.

    Returns:
        Absolute path to the clean pinned worktree.

    Raises:
        ValueError: If the pinned worktree is missing, dirty or on another revision.
    """
    if worktree is None:
        raise ValueError("Select --d1-worktree prepared by setup_d1_worktree.sh")
    worktree = worktree.resolve()
    try:
        def git(*args):
            return subprocess.check_output(["git", "-C", str(worktree), *args], text=True).strip()

        if Path(git("rev-parse", "--show-toplevel")).resolve() == worktree and (
            git("rev-parse", "HEAD") == git("rev-parse", f"{REVISION}^{{commit}}")
            and git("rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
            and not git("status", "--porcelain")
        ):
            return worktree
    except subprocess.CalledProcessError as exc:
        raise ValueError("D1 worktree could not be verified") from exc
    raise ValueError(f"D1 requires a clean detached git worktree at {REVISION}")


def run_d1(live, snapshot: dict, prompt: str, meter) -> ArmResult:
    """Replay one case with the pinned DAG implementation and import its usage.

    Args:
        live: Current experiment and provider binding.
        snapshot: Verified shared frozen pack.
        prompt: Common historical question.
        meter: Parent's persistent experiment meter.

    Returns:
        The archived runner's report and measured outcome.

    Raises:
        ValueError: If the child cannot prove its settled usage or report status.
    """
    from .live import _charge

    worktree = verify_d1_worktree(live.d1_worktree)
    maximum = live.reservations["D1"]
    reservation = meter.reserve(maximum)
    root = Path(mkdtemp(prefix="d1-", dir=live.root))
    meter.bind_run(reservation, root.name)
    _write(root / "request.json", {
        "snapshot": snapshot, "prompt": prompt, "identity": live.identity,
        "rates": live.rates, "maximum": maximum,
    })
    # The process inherits the operator's provider settings, while imports and
    # run artifacts are isolated. No user worktree is created or changed here.
    with (root / "worker.log").open("w", encoding="utf-8") as log:
        process = subprocess.run(
            [sys.executable, "-I", "-c", _WORKER, str(root)], cwd=worktree, stdout=log, stderr=log, check=False,
        )
    if not (root / "usage.json").is_file():
        raise ValueError(f"D1 exited with {process.returncode} without accounting at {root.name}")
    receipts = _read(root / "usage.json")["usage"]
    if len(receipts) != 1 or "tokens" not in receipts[0]:
        if len(receipts) == 1 and (observation := receipts[0].get("observed")):
            meter.observe(reservation, observation["llm_usage"], paid=observation["paid"], currency=live.identity[2])
        raise ValueError(f"D1 did not settle its archive accounting at {root.name}")
    usage = receipts[0]["llm_usage"]
    meter.settle(reservation, usage, paid=str(_charge(usage, live.rates)), currency=live.identity[2])
    result = _read(root / "result.json")
    if process.returncode and (result["report"] or result["status"] not in {"failed", "cancelled"}):
        raise ValueError(f"D1 worker exited with {process.returncode}; see {root.name}/worker.log")
    outcome = "failed" if not result["report"] else "partial" if result["partial"] else "complete"
    return ArmResult(result["report"], outcome, result["unverified_count"], result["subagents"])
