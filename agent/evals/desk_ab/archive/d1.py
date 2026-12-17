"""Run D1 using the archived implementation in an isolated Python process."""

from __future__ import annotations

import fcntl
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from ..accounting import _request_counts
from ..run_arms import ArmResult, UnsettledUsage
from ..snapshot import _json, _read, _write

REVISION = "46d1e0808"
# Archived tools import backtest loaders. Without them the editable installation
# supplies today's loaders alongside the archived src package.
ARCHIVE_PATHS = ("agent/src", "agent/evals", "agent/backtest")
# The worker imports both src and evals from the archived worktree. Its meter
# writes locally; the parent has already reserved D1's full maximum.
_ARCHIVE_INIT = """
import json
import os
import runpy
import sys
from time import monotonic
from pathlib import Path
from types import MappingProxyType
sys.path.insert(0, str(Path.cwd() / "agent"))
from src.providers import settings

envelope = json.load(sys.stdin)
private = envelope["provider"]
private["options"] = settings.ModelOptions(**private["options"])
private["environment"] = MappingProxyType(private["environment"])
config = settings.ProviderConfig(**private)

def resolve_snapshot(*, model_name=None, environment=None):
    if model_name and model_name != config.model:
        raise ValueError("Archived client requested a different model from the experiment")
    return config

# Install before the archive imports aliases of resolve_config. The archive
# separately checks the public selection against its environment settings.
settings.resolve_config = resolve_snapshot
os.environ["LANGCHAIN_PROVIDER"] = config.provider
os.environ["LANGCHAIN_MODEL_NAME"] = config.model
if config.provider == "custom":
    from src.providers import custom_profiles
    from src.swarm import models

    custom_profiles.active_provider_credentials = lambda: {
        "base_url": config.base_url, "model": config.model, "api_key": config.api_key,
    }
    # The pinned archive predates approval of this fixed public label.
    models._PUBLIC_PROVIDERS = models._PUBLIC_PROVIDERS | {"custom"}

from evals.desk_ab.live import LiveExperiment
from evals.desk_ab.run_arms import UsageMeter
from evals.desk_ab.snapshot import _read, _write

binding = runpy.run_path(sys.argv[1])["provider_binding"]

def pinned_live(root, request):
    live = LiveExperiment(root, {"desk": request["maximum"]})
    expected = request["provider_snapshot"]
    if (binding(config) != expected or binding(live.config) != expected
            or live.identity != request["identity"] or live.rates != request["rates"]):
        raise ValueError("Archived provider or pricing differs from the experiment")
    return live
"""

_WORKER = _ARCHIVE_INIT + """
from evals.desk_ab import live as archive

events = {"provider": 0, "unknown": 0}

class ObservedAccount(archive._RunAccount):
    def record(self, raw, *, no_response=False):
        if not no_response:
            event = "provider" if archive._measured_usage(raw) is not None else "unknown"
            with self.lock:
                events[event] += 1
        super().record(raw, no_response=no_response)

archive._RunAccount = ObservedAccount
root = Path(sys.argv[2])
request = _read(root / "request.json")
state = {
    "identity": request["identity"], "status": "running",
    "usage": [], "wave_limits": {"1": request["maximum"]},
}
path = root / "usage.json"
live = pinned_live(root, request)
report = ""
started = monotonic()
try:
    report = live.run_arm("desk", request["snapshot"], request["prompt"], UsageMeter(path, state, "D1", 1),
                          actual_token_limit=request["maximum"])
finally:
    _write(root / "request-events.json", events)
    runs = live.store.list_runs()
    if len(runs) == 1:
        run = runs[0]
        card = live.store.run_dir(run.id) / "desk" / "run_card.json"
        quality = _read(card) if card.is_file() else {}
        attempts = [event.task_id for event in live.store.read_events(run.id) if event.type == "task_started"]
        _write(root / "result.json", {
            "report": report, "partial": run.report_is_partial, "subagents": len(set(attempts)),
            "worker_attempts": len(attempts), "run_seconds": monotonic() - started,
            "cold_start_seconds": started - envelope["launched_at"],
            "unverified_count": quality.get("unverified_segments"),
            "status": run.status.value,
        })
"""

_DISCLOSE_ROWS = """
from dataclasses import asdict
from evals.desk_ab.live import _desk_registries, _replay_tools, _research_tools
from src.desk.contracts import DEFAULT_BUDGET_PROFILE, NodeKind
from src.desk.definitions import load_definition, load_role_card
from src.desk.model_client import _actual_token_ceiling
from src.desk.nodes import COMPUTE_TOOLS, _RESEARCH_MODULES, model_tools
from src.desk.runner import _mode, _overlay

rows = {}
for snapshot in envelope["snapshots"]:
    case = snapshot["case"]
    definition = load_definition("builtin/" + case["preset"])
    if "replay_names" in snapshot:
        replay = {tool.name: tool for tool in _research_tools(policy) if tool.name in snapshot["replay_names"]}
    else:
        replay = _replay_tools(snapshot, policy)
    registry, model_registry = _desk_registries(replay, policy)
    profile = DEFAULT_BUDGET_PROFILE
    allocation = _overlay(profile.run, definition.budget_override)
    limit = _actual_token_ceiling(frozen=True)
    tools = {}
    roles = {}
    for node in definition.nodes:
        card = load_role_card(node.role_ref.role_id) if node.role_ref else None
        if card:
            roles[card.role_id] = card.revision
        if node.kind is NodeKind.COLLECT:
            tools[node.node_id] = sorted(
                name for name in {need.tool_name for need in node.data_requirements}
                if name in _RESEARCH_MODULES and name in replay and not model_registry.policy.denies(name)
            )
            continue
        for seat in node.parameters.seats or (None,):
            mode = _mode(card, (seat.mode if seat else None) or node.mode)
            name = node.node_id if seat is None else f"{node.node_id}/{seat.side.value}"
            selected = model_tools(node, card, mode, registry) & (replay.keys() | COMPUTE_TOOLS.keys())
            tools[name] = sorted(selected)
    rows[case["id"]] = {
        "tools": tools, "reservation_tokens": request["maximum"],
        "actual_token_ceiling": min(tokens for tokens in (limit, allocation.tokens) if tokens is not None),
        "run_allocation": asdict(allocation), "report_reserve_tokens": profile.report_reserve.tokens,
        "template_revision": definition.revision, "roles": roles,
    }
print(json.dumps(rows))
"""


_DISCLOSE = _ARCHIVE_INIT + """
request = envelope["binding"]
policy = pinned_live(Path(sys.argv[2]), request).policy
""" + _DISCLOSE_ROWS

_PLAN = """
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "agent"))
from src.config.accessor import get_env_config
from src.product.tool_policy import ToolPolicy

envelope = json.load(sys.stdin)
request = envelope["binding"]
policy = ToolPolicy.from_config(get_env_config())
""" + _DISCLOSE_ROWS


def plan_d1(worktree, cases, maximum):
    """Read the archived D1 scopes without resolving credentials or launching a run.

    Args:
        worktree: Optional clean detached checkout of the pinned archive.
        cases: Planned cases with the names of applicable frozen tools.
        maximum: Experiment token reservation for D1.

    Returns:
        Tool and budget disclosure keyed by case ID.

    Raises:
        ValueError: If the pinned archive cannot supply a disclosure.
    """
    def read_plan(directory):
        result = subprocess.run(
            [sys.executable, "-IB", "-c", _PLAN], cwd=directory, text=True, capture_output=True, check=False,
            input=_json({"binding": {"maximum": maximum}, "snapshots": cases}),
        )
        if result.returncode:
            raise ValueError("D1 archive could not disclose the planned tools and budget")
        return json.loads(result.stdout)

    if worktree is not None:
        return read_plan(verify_d1_worktree(worktree))
    packed = subprocess.run(
        ["git", "--no-lazy-fetch", "archive", REVISION, *ARCHIVE_PATHS],
        cwd=Path(__file__).resolve().parents[4], capture_output=True, check=False,
    )
    if packed.returncode:
        raise ValueError(f"D1 dry-run requires the local archive {REVISION}")
    with TemporaryDirectory(prefix="desk-ab-plan-") as directory:
        with tarfile.open(fileobj=io.BytesIO(packed.stdout)) as archive:
            archive.extractall(directory, filter="data")
        return read_plan(directory)


def _request(live, maximum=None):
    return {
        "identity": live.identity, "rates": live.rates, "maximum": maximum or live.reservations["D1"],
        "provider_snapshot": live.binding["provider_snapshot"],
    }


def _private_provider(config):
    return {
        "provider": config.provider, "model": config.model, "backend": config.backend,
        "base_url": config.base_url, "options": config.options.model_dump(),
        "api_key": config.api_key, "auth_token": config.auth_token, "environment": dict(config.environment),
    }


def disclose_d1(live, snapshots) -> dict:
    """Read the pinned archive's actual tool and budget configuration offline.

    Args:
        live: Parent experiment and pinned provider configuration.
        snapshots: Frozen input envelopes for the registered cases.

    Returns:
        Per-case tool scopes, effective limits and revisions from the archive.

    Raises:
        ValueError: If the archive does not match or cannot disclose its configuration.
    """
    worktree = verify_d1_worktree(live.d1_worktree)
    process = subprocess.run(
        [sys.executable, "-IB", "-c", _DISCLOSE, str(Path(__file__).parent.parent / "binding.py"), str(live.root)],
        cwd=worktree, input=_json({"provider": _private_provider(live.config), "binding": _request(live),
                                 "snapshots": snapshots}),
        text=True, capture_output=True, check=False,
    )
    if process.returncode:
        raise ValueError("D1 archive provider or tool/budget preflight failed")
    return json.loads(process.stdout)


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
    from time import monotonic

    worktree = verify_d1_worktree(live.d1_worktree)
    maximum = meter.ceiling or live.reservations["D1"]
    root = Path(mkdtemp(prefix="d1-", dir=live.root))
    _write(root / "request.json", {
        "snapshot": snapshot, "prompt": prompt, **_request(live, maximum),
    })
    with (root / "worker.lock").open("a") as lock, (root / "worker.log").open("w", encoding="utf-8") as log:
        fcntl.flock(lock, fcntl.LOCK_EX)
        reservation = meter.reserve(maximum, run_id=root.name)
        process = subprocess.run(
            [sys.executable, "-IB", "-c", _WORKER, str(Path(__file__).parent.parent / "binding.py"), str(root)],
            cwd=worktree, stdout=log, stderr=log, check=False, text=True,
            pass_fds=(lock.fileno(),),
            input=_json({"provider": _private_provider(live.config), "launched_at": monotonic()}),
        )
        _write(root / "worker-exit.json", process.returncode)
        return _reconcile_d1(live, root, reservation, meter, maximum=maximum, settled=False)


def _recover_d1(live, receipt, reservation, meter):
    run_id = receipt["run_id"]
    if not run_id.startswith("d1-") or Path(run_id).name != run_id:
        raise ValueError("Invalid archived D1 run ID")
    root = live.root / run_id
    if not root.is_dir():
        raise UnsettledUsage(f"Missing archived D1 run {run_id}")
    with (root / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise UnsettledUsage(f"Archived D1 worker is still active at {run_id}") from exc
        return _reconcile_d1(live, root, reservation, meter, maximum=receipt["reserved"], settled="tokens" in receipt)


def _pending_report_usage(root, usage, events, identity):
    """Reconcile a terminal archive report with pending synthesis reservations."""
    run_file, = (root / "runs").glob("*/run.json")
    run = _read(run_file)
    budget = _read(run_file.parent / "desk" / "budget.summary.json")
    actual = budget["total"]["actual"]
    pending = budget["total"]["pending"]
    tickets = budget["pending_reservations"]
    pending_ids = {
        row["reservation_id"] for row in budget["model_submissions"] if row["status"] == "pending"
    }
    if (run["status"] not in {"completed", "failed", "cancelled"} or not run["completed_at"]
            or [run["provider"], run["model"]] != identity[:2]
            or (run["total_input_tokens"], run["total_output_tokens"]) !=
            (usage["input_tokens"], usage["output_tokens"])
            or (actual["tokens"], actual["requests"]) != (usage["total_tokens"], events["provider"])
            or events["unknown"] or not tickets or len(tickets) != len(pending_ids)
            or pending_ids != {ticket["reservation_id"] for ticket in tickets}
            or any(ticket["node_id"] != "report" or ticket["status"] != "unknown"
                   or ticket["allocation"]["requests"] != 1 or type(ticket["allocation"]["tokens"]) is not int
                   or ticket["allocation"]["tokens"] <= 0 for ticket in tickets)):
        raise ValueError("Archived D1 report reservations cannot be reconciled")
    estimated = sum(ticket["allocation"]["tokens"] for ticket in tickets)
    if (estimated, len(tickets)) != (pending["tokens"], pending["requests"]):
        raise ValueError("Archived D1 pending totals differ from the report reservations")
    counts = _request_counts(events["provider"], len(tickets))
    reconciled = {
        **usage, "estimated_tokens": estimated, "token_source": "estimated",
        "total_tokens": usage["total_tokens"] + estimated, "request_counts": counts,
        "unknown_reservation_ids": sorted(pending_ids),
    }
    return reconciled, (run_file.parent / "report.md").read_text(encoding="utf-8")


def _reconcile_d1(live, root, reservation, meter, *, maximum, settled):
    from ..live import _charge

    if not all((root / name).is_file() for name in ("usage.json", "request-events.json")):
        raise ValueError(f"D1 exited without accounting at {root.name}")
    request = _read(root / "request.json")
    if any(request.get(key) != value for key, value in _request(live, maximum).items()):
        raise ValueError(f"D1 archive binding differs at {root.name}")
    archive = _read(root / "usage.json")
    receipt, = archive["usage"]
    if archive["identity"] != live.identity or receipt["reserved"] != maximum:
        raise ValueError(f"D1 archive reservation differs at {root.name}")
    events = _read(root / "request-events.json")
    counts = _request_counts(events["provider"], events["unknown"])
    if "tokens" in receipt:
        usage = {**receipt["llm_usage"], "request_counts": counts}
        result = _read(root / "result.json")
        report = result["report"]
        exit_path = root / "worker-exit.json"
        if exit_path.is_file() and _read(exit_path) and (report or result["status"] not in {"failed", "cancelled"}):
            raise ValueError(f"D1 worker failed; see {root.name}/worker.log")
    else:
        observation = receipt.get("observed", {})
        known = {**observation.get("llm_usage", {"total_tokens": 0}), "request_counts": counts}
        if not settled:
            meter.observe(reservation, known, paid=observation.get("paid"),
                          currency=live.identity[2], usage_unknown=True)
        try:
            usage, archived_report = _pending_report_usage(root, known, events, live.identity)
            result = _read(root / "result.json")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"D1 did not settle its archive accounting at {root.name}") from exc
        report = result["report"] or archived_report
    outcome = "failed" if not report.strip() else "partial" if result["partial"] else "complete"
    measured = ArmResult(report, outcome, result["unverified_count"], result["subagents"],
                         result["worker_attempts"], result["cold_start_seconds"], result["run_seconds"])
    if not settled:
        meter.settle(reservation, usage, paid=str(_charge(usage, live.rates)), currency=live.identity[2])
    return measured
