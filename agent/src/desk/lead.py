"""Run an isolated Desk graph with optional collaboration and specialist delivery."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from graphlib import TopologicalSorter
from importlib import import_module
from math import inf
from pathlib import Path
from threading import Condition, Event, Thread
from time import monotonic
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import yaml

from src.agent.tools import BaseTool, FileBoundTool, ToolRegistry
from src.config.accessor import get_env_config, get_env_value
from src.config.limits import TOOL_RESULT_LIMIT
from src.kernel.contracts import PARTIAL_FINISH_REASONS
from src.product.resources.memory import WorkspaceMemory
from src.product.tool_policy import ToolPolicy
from src.providers.settings import ProviderConfig, resolve_config
from src.run_store.models import RunStatus, SwarmEvent, SwarmRun, public_model_metadata, public_provider_metadata
from src.run_store.node import NodeStop
from src.run_store.runtime import register_active_run, unregister_active_run
from src.run_store.store import SwarmStore, swarm_runs_root
from src.tools.background_tools import BackgroundScope, get_background_manager
from src.tools.load_skill_tool import LoadSkillTool
from src.tools.redaction import RESULT_SINK, redact_payload, redact_text
from src.tools.spawn_agent_tool import child_exclusion

from . import arithmetic
from .close_evidence import comparison_note, comparison_window, render_requested_rates
from .contracts import DEFAULT_BUDGET_PROFILE, Allocation, EvidenceRecord, RoleCard, RoleMode
from .definitions import _effective, _find_mode, load_role_card
from .evidence_capture import (
    EvidenceCapture, FrozenReplay, _CaptureTool, _ReadEvidenceTool, capture_registry, evidence_catalog,
)
from .lead_attempts import _current_attempts, latest_attempts
from .lead_budget import DeskModel, RunAccounting, RunBudget
from .identity import _DeskRuntime, _freeze_run_identity, _run_identity
from .lead_compute import ComputeTool, DeclarativeBacktestSchema
from .ledger import FileEvidenceLedger, _atomic_write_json, _json_value
from .markdown import _close_pairs, _literal, render_markdown, verify_markdown
from .model_client import _input_calibration
from .nodes import COMPUTE_TOOL_NAME, COMPUTE_TOOLS, _RESEARCH_MODULES
from .playbook import _research_steps, _role_binding

if TYPE_CHECKING:
    from .playbook import Playbook, PlaybookStep

__all__ = ["DeskRunView", "FrozenReplay", "RunBudget", "cancel_desk_run", "read_desk_run", "start_desk_run"]
_LOG = logging.getLogger(__name__)


def _role_stop_reason(reason: str, stop: NodeStop, *, user_cancelled: bool, run_ended: bool) -> str:
    """Describe a confirmed Desk stop without changing the underlying outcome.

    Args:
        reason: Failure text returned by the role runtime.
        stop: The role's deadline and inherited cancellation signal.
        user_cancelled: Whether this Desk received an explicit cancellation.
        run_ended: Whether the lead has begun its terminal drain.

    Returns:
        A scoped cause for a generic cancellation, or the original specific error.
    """
    generic = {"cancelled by user", "Desk agent cancelled or deadline reached",
               "Child timeout, cancellation or incomplete output"}
    if reason not in generic or not stop.is_set():
        return reason
    if user_cancelled:
        return "Desk run cancelled by user"
    if stop.expired:
        return "Desk role execution deadline reached"
    if run_ended:
        return "Desk run ended before this role completed"
    return "Desk role stopped by its parent"


_CONFIG = Path(__file__).with_name("desk.yaml")
_LEAD_CONFIG = Path(__file__).with_name("lead.yaml")
_METADATA = "lead.json"
_RESULT = "lead-result.json"
_USAGE = "lead-usage.json"
_REPORT = "lead-report.md"
_WORKSPACES = "nodes"
_EVIDENCE_GUIDE = (
    arithmetic.REVIEW + "Cite independent tool results using their [E<n>] labels in the same sentence or table row. "
    "Place {E<n>:field.path} immediately after a number to bind it to that field. "
    "For market data, copy the actual ID, ticker and zero-based row, e.g. "
    '10.00 USD {E1:["XYZ.US"][0].close}. Use plain braces, no backticks. '
    "For daily changes, include a baseline trading day only when needed for the first change. "
    "When both closes are available show one table: Date | Close | Previous close | Daily change | Daily return. "
    "Chinese: 交易日 | 收盘价 | 前一交易日收盘价 | 单日涨跌额 | 单日涨跌幅. "
    "Cite BOTH closes in each row with their individual fields. Show currency in the price headings. "
    "Use source precision for calculations and sensible display precision for the asset. "
    "Explain the formula using words rather than duplicating rows of numbers, unless explicitly requested. "
    "Do not repeat figures without their sources. Use one consistent price basis. "
    "For raw equity bars use automatic source selection with raw adjustment. Never mix raw and adjusted closes. "
    "Cite provenance as [E<n>] and keep tool paths out of the narrative. "
    "中文行情报告：除非用户明确要求逐行代入，价格、涨跌额和涨跌幅只在行情表出现一次。"
    "计算过程用文字说明分子、分母及舍入方式；比较和结论只说明哪天涨跌更多。"
    "来源写实际提供方、币种和复权口径并标 [E编号]，不要输出工具名、字段名或路由过程。 "
    "If the user specifies a closed set of measurements, respect it in every section, including "
    "risk and decision sections. Express other quantities qualitatively. Use decision-relevant figures. "
    "For daily change comparisons, the cited table plus a formula in words shows the calculation. "
    "Compare the two rows directly. Do not repeat numeric equations or add new metrics unless requested. "
    "For other comparisons show the operands and the arithmetic "
    "that you compute (for example: 12.50 USD - 10.00 USD = 2.50 USD). "
    "Cite the original sources of the operands. Repeat the citation when repeating a measurement. "
    "Role checklist examples are not observations. Put uncited proposed quantities in a declared decision section. "
    "In decision sections, attach original fields to factual measurements. "
    "Keep calculations and observed facts clearly distinct from proposals."
)
_READ_GUIDE = (
    "Delegate summaries are analysis, never independent observations. For text with next_offset "
    "or next_offsets, continue one ID at a time with read_evidence(ids=[id], offset=...). "
    "If a delegate cites an original source and exact field, "
    "preserve that reference. Use read_evidence(ids=[...], fields=[...]) to confirm additional fields. "
    "Omit fields to read a delegate's answer. Cite original research or computation IDs for factual claims. "
    "If a result contains next_offset, that source still has unread rows. Follow its pagination for the "
    "window you need before reporting a coverage gap."
)


_DEBATE_SCOPE = (
    "Separate evidence about the asset from limits on a researcher's access. "
    "A refused lookup, incomplete page or missing permission only describes that attempt. "
    "Never infer that the source lacks the data. Omit unrequested benchmarks and hypothetical "
    "comparisons. For a requested comparison, identify the exact input you could not verify. "
    "Identify the decision that survives the strongest counterargument. Explain why it changes "
    "the action or leaves it intact. Distinguish evidence for direction from evidence for sizing. "
    "Use only requested measurements when the question limits them. Support each side with "
    "dated observations and keep other scenarios qualitative. "
)
_SCOPE_GUIDE = (
    "Anchor research to the requested assets, dates and decision. Apply role methods within that scope. "
    "Do not add instruments, longer windows or forecasts just to satisfy a generic checklist. "
    "For daily changes request all compared assets together for exactly the two requested sessions. "
    "Fetch the smallest sufficient window and stop once supported. "
)


def _specialist_objective(playbook: Playbook) -> str:
    """Keep the question and common requirements without duplicating whole role cards."""
    protocol = playbook.final_report_instruction
    if not protocol or not playbook.goal.startswith(protocol):
        return playbook.goal
    # The lead retains the complete protocol. Never edit the actual user
    # objective following it, or a short phrase that might occur in prose.
    # Some callers prepend a report contract containing unrelated role cards.
    # Only remove it when the complete task is repeated verbatim at its start.
    objective = playbook.research_task
    if (objective and protocol.startswith(objective + "\n")
            and playbook.goal[len(protocol):].endswith("\n" + objective)):
        return objective
    brief = protocol + "\n"
    embedded = [
        step for step in playbook.steps
        if "\n\n" in step.instruction and step.instruction + "\n" in brief
    ]
    if len(embedded) < 2:
        return playbook.goal
    for step in embedded:
        brief = brief.replace(step.instruction + "\n", f"[{step.step_id} assignment]\n")
    return brief[:-1] + playbook.goal[len(protocol):]


def _configured_tokens(key: str, default: int | None) -> int | None:
    raw = get_env_value(key)
    try:
        value = int(raw) if raw else default
    except ValueError:
        raise ValueError(f"Invalid Desk token setting: {key}") from None
    if value is not None and (type(value) is not int or value <= 0):
        raise ValueError(f"Invalid Desk token setting: {key}")
    return value


def _desk_reasoning_effort(configured: str | None) -> str | None:
    """Desk request effort: the environment override, else lead.yaml; empty or null keeps the global setting."""
    raw = get_env_value("VIBE_TRADING_DESK_REASONING_EFFORT")
    value = raw if raw else configured
    # DeskModel rejects anything that is not an effort name.
    return (value.strip().lower() or None) if isinstance(value, str) else value


@dataclass(frozen=True, slots=True)
class DeskRunView:
    """Read-only representation of a Desk lead run.

    Attributes:
        run_id: Durable run identifier.
        status: Pending, running, or the complete/partial/failed verdict.
        title: Playbook title.
        summary: Short summary for the originating session.
        report_markdown: Published report, if available.
        evidence: Evidence available to the lead.
        subtasks: Latest event-derived status for each delegated attempt.
        usage: Provider usage and unconfirmed charges for this run.
        missing_steps: Required steps whose latest attempt is absent or incomplete.
        unverified_count: Figures, citations and suggestions needing verification.
        proposed_count: Displayed proposed values.
        derived_count: Displayed verified arithmetic results.
        citations: Verified figure and citation positions and fields in the published report.
        error: Failure or budget reason, when present.
        origin_session: Optional session that requested the run.
    """

    run_id: str
    status: str
    title: str
    summary: str
    report_markdown: str | None
    evidence: tuple[EvidenceRecord, ...]
    subtasks: tuple[dict, ...]
    usage: dict
    missing_steps: tuple[str, ...]
    unverified_count: int
    error: str | None
    origin_session: str | None
    proposed_count: int = 0
    derived_count: int = 0
    citations: tuple[dict, ...] = ()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_object(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _store() -> SwarmStore:
    return SwarmStore(swarm_runs_root())


def _notify_session(session_id: str | None, event: SwarmEvent) -> None:
    if session_id is None or event.type not in {"desk.started", "desk.finished"}:
        return
    from src.api import state

    # The CLI and standalone runs do not create a session service. The live
    # web service already owns the bus; never launch a service from this thread.
    service = state._session_service or state._host_attr("_session_service", None)
    if service is not None:
        service.event_bus.emit(session_id, event.type, event.data)


def _admit_cutoff(as_of: str | None, frozen: FrozenReplay | None) -> datetime | None:
    if as_of is None and frozen is None:
        return None
    if as_of is None or frozen is None:
        raise ValueError("Historical Desk runs require a cutoff and matching frozen replay")
    cutoff = datetime.fromisoformat(as_of)
    if cutoff.utcoffset() is None or cutoff != frozen.as_of:
        raise ValueError("Desk cutoff must be timezone-aware and match the frozen replay")
    return cutoff.astimezone(timezone.utc)


def start_desk_run(
    playbook: Playbook, *, as_of: str | None, budget: RunBudget,
    frozen: FrozenReplay | None = None, origin_session: str | None = None,
    provider: ProviderConfig | None = None, run_id: str | None = None,
    identity_snapshot: dict[str, Any] | None = None,
    retry_source: str | None = None, resume: bool = False, archive: SwarmStore | None = None,
) -> str:
    """Persist a new run and start its isolated background agent.

    Args:
        playbook: Compiled instructions and checklist.
        as_of: ISO-8601 timestamp of the frozen snapshot, if historical.
        budget: Definition budget and optional tighter spend cap.
        frozen: Trusted frozen replay bindings.
        origin_session: Session to notify of start and finish.
        provider: Optional resolved provider snapshot shared by the lead and all children.
        run_id: Optional caller-assigned run identity.
        identity_snapshot: Trusted host ledger export to freeze as input to this run.

        retry_source: Terminal source ID for a new attempt.
        resume: Reuse its verified completed steps.
        archive: Explicit store shared with the retry caller.

    Returns:
        Durable run ID, without waiting for the provider or research tools.

    Raises:
        ValueError: If the cutoff, budget or IDs are invalid, or the run ID is already in use.
        OSError: If the run directory or initial state cannot be persisted.
    """
    cutoff = _admit_cutoff(as_of, frozen)
    steps = {step.step_id: step for step in playbook.steps}
    if len(steps) != len(playbook.steps) or any(not key or not isinstance(key, str) for key in steps):
        raise ValueError("Playbook step IDs must be non-empty and unique")
    if any(parent not in steps for step in steps.values() for parent in step.after):
        raise ValueError("Playbook references an unknown prerequisite")
    if (playbook.deliver_by is not None and playbook.deliver_by not in steps) or not set(playbook.locked) <= steps.keys():
        raise ValueError("Unknown report author or locked step")
    steps = _research_steps(playbook)
    # Validate the whole graph before allocating a run ID, including cross-batch edges.
    TopologicalSorter({key: step.after for key, step in steps.items()}).prepare()
    for key, step in steps.items():
        if step.role_binding is None:
            card = load_role_card(step.role_id)
            mode = _find_mode(card, step.mode, f"step {key}")
            steps[key] = replace(step, role_binding=_role_binding(card, mode))
    config = yaml.safe_load(_CONFIG.read_text(encoding="utf-8"))
    lead_config = yaml.safe_load(_LEAD_CONFIG.read_text(encoding="utf-8"))
    limits = lead_config["actual_token_limits"]
    if frozen is None:
        configured = _configured_tokens("VIBE_TRADING_DESK_LIVE_TOKEN_LIMIT", limits["live"])
        ceiling = min(configured, limits["live"])
    else:
        frozen_limits = limits["frozen"]
        ceiling = frozen_limits.get(playbook.definition_id, frozen_limits["default"])
    if type(ceiling) is not int or ceiling <= 0:
        raise ValueError("Invalid Desk actual token ceiling")
    report_default = (lead_config["report_reserve_tokens"]
                      if budget.profile.report_reserve == DEFAULT_BUDGET_PROFILE.report_reserve
                      else budget.profile.report_reserve.tokens)
    report_tokens = _configured_tokens("VIBE_TRADING_DESK_REPORT_RESERVE_TOKENS", None)
    if report_tokens is None:
        report_tokens = report_default
    handoff_chars = lead_config["handoff_chars"]
    if type(handoff_chars) is not int or not 0 < handoff_chars <= TOOL_RESULT_LIMIT:
        raise ValueError("Invalid Desk handoff character limit")
    lead_fraction = lead_config["lead_research_fraction"]
    share_factor = lead_config["step_share_factor"]
    acquisition = lead_config["acquisition_fraction"]
    if not all(type(value) in (float, int) and 0 < value <= 1 for value in (lead_fraction, share_factor, acquisition)):
        raise ValueError("Invalid Desk budget allocation fraction")
    actual_ceiling = min(value for value in (ceiling, budget.actual_token_limit, budget.profile.run.tokens)
                         if value is not None)
    account = RunAccounting(
        budget, ceiling, report_tokens=report_tokens, lead_tokens=int(actual_ceiling * lead_fraction),
        coordination_tokens=min(int(actual_ceiling * lead_fraction), lead_config["coordination_reserve_tokens"])
        if any(step.required for step in steps.values()) else 0,
    )
    store = archive or _store()
    run = SwarmRun(
        id=uuid4().hex if run_id is None else run_id, created_at=_now(), preset_name=playbook.definition_id,
        kind="desk", session_id=origin_session, prefetch_grounding=False,
    )
    store.recover_desk_runs()
    lease = ExitStack()
    try:
        directory = store.create_run(run, desk_lease=lease)
    except FileExistsError as exc:
        lease.close()
        raise ValueError(f"Desk run ID already exists: {run.id}") from exc
    except Exception:
        lease.close()
        raise
    meta = {
        "title": redact_text(playbook.title), "as_of": cutoff.isoformat() if cutoff else None,
        "definition_id": run.preset_name, "revision": playbook.revision,
        "required": [step.step_id for step in steps.values() if step.required],
        "requires_delegation": bool(steps),
        **({"deliver_by": playbook.deliver_by} if playbook.deliver_by else {}),
        **({"synthesis_only": True} if playbook.synthesis_only else {}),
        **({"supplied_only": True} if playbook.supplied_only else {}),
        **({"adaptive": True, "locked": list(playbook.locked)} if playbook.adaptive else {}),
        "bindings": {key: {"role_id": step.role_id, "mode": step.mode, **asdict(step.role_binding)}
                     for key, step in steps.items()},
    }
    try:
        run_identity, identity_conflicts = _freeze_run_identity(directory, playbook.identity_request, identity_snapshot)
        if run_identity is not None:
            meta["identity_snapshot"] = run_identity
        if frozen is None:
            from .checkpoint import save_plan

            save_plan(directory, replace(playbook, steps=tuple(steps.values())), budget, run_identity)
            if retry_source:
                meta.update(retry_source=retry_source, resume=resume)
        _atomic_write_json(directory / _METADATA, meta)
        account.persist_to(lambda usage: _atomic_write_json(directory / _USAGE, usage))
        worker = _LeadRun(
            store, run, directory, playbook, steps, cutoff, frozen, budget, account, config, lead_config, provider,
        )
        worker.emit("desk.started", {"title": meta["title"], "status": "pending", "as_of": meta["as_of"],
                                     **{k: meta[k] for k in ("deliver_by", "synthesis_only", "supplied_only") if k in meta}})
        if resume and retry_source:
            from .checkpoint import restore_attempts

            try:
                restore_attempts(worker, retry_source)
            except (LookupError, TypeError, OSError) as exc:
                raise ValueError("Could not read the saved Desk checkpoint") from exc
        if identity_conflicts:
            worker.emit("desk.identity.conflict", {"keys": identity_conflicts, "selected_source": "host_snapshot"})
    except Exception:
        lease.close()
        store.recover_desk_run(run.id)
        raise
    # A real run owns the process until it has persisted a terminal state. In a
    # standalone CLI process this also prevents silently losing submitted work.
    def run_lead() -> None:
        with lease:
            try:
                worker.execute()
            finally:
                if origin_session:
                    unregister_active_run(run.id)

    if origin_session:
        register_active_run(run.id, origin_session, lambda: store.request_cancel(run.id))
    try:
        Thread(target=run_lead, name=f"desk-lead-{run.id}", daemon=False).start()
    except RuntimeError:
        if origin_session:
            unregister_active_run(run.id)
        with lease:
            worker.finish(None, "Could not start the Desk background thread")
    return run.id


def cancel_desk_run(run_id: str) -> bool:
    """Queue cancellation of an active lead run, independently of its session.

    Args:
        run_id: Durable run identifier.

    Returns:
        Whether the run accepted the cancellation request.
    """
    store = _store()
    if not (store.run_dir(run_id) / _METADATA).is_file():
        return False
    store.recover_desk_run(run_id)
    return store.request_cancel(run_id)


def _report_text(directory, run, result):
    if run.status is not RunStatus.completed:
        return None
    if "report_markdown" in result:
        return result["report_markdown"]
    return (directory / _REPORT).read_text(encoding="utf-8")


def read_committed_report(store: SwarmStore, run: SwarmRun) -> tuple[str, str | None]:
    """Read published Markdown without recovery, journal replay or ledger writes.

    Args:
        store: Local Desk store.
        run: Persisted Desk state.

    Returns:
        Display title and the Markdown body, if committed.

    Raises:
        ValueError: A stored report file was redirected or malformed.
        OSError: A committed report could not be read.
    """
    directory = store.run_dir(run.id)
    if directory.is_symlink() or any((directory / name).is_symlink() for name in (
        "run.json", _METADATA, _RESULT, _REPORT
    )):
        raise ValueError("Redirected Desk report")
    meta = _load_object(directory / _METADATA)
    if not meta:
        return run.preset_name, store.committed_desk_report(run)
    title = meta.get("title")
    if not isinstance(title, str) or not title.strip():
        title = run.preset_name
    if run.status is not RunStatus.completed:
        return title, None
    return title, _report_text(directory, run, _load_object(directory / _RESULT))


def read_desk_run(run_id: str) -> DeskRunView:
    """Read a lead run and its committed report, journal and evidence.

    Args:
        run_id: Durable run identifier.

    Returns:
        Current Desk run view.

    Raises:
        LookupError: If no Desk lead run exists under this ID.
        ValueError: If the ID or its stored data is invalid.
    """
    store = _store()
    directory = store.run_dir(run_id)
    meta = _load_object(directory / _METADATA)
    run = store.recover_desk_run(run_id) if meta else None
    if run is None:
        raise LookupError(f"Unknown Desk run: {run_id}")
    run, recovery = store.project_run(run)
    terminal = run.status not in (RunStatus.pending, RunStatus.running)
    result = _load_object(directory / _RESULT) if terminal else {}
    report = _report_text(directory, run, result)
    events = store.read_events(run_id)
    attempts = {}
    for event in events:
        if event.type in {"desk.step.started", "desk.step.finished"}:
            attempts[event.data["attempt_id"]] = event.data
    required = set(meta["required"])
    latest = latest_attempts(events)
    for attempt in latest.values():
        attempts[attempt["attempt_id"]] = attempt
    succeeded = {step for step, attempt in latest.items() if attempt["status"] == "complete"}
    cutoff = datetime.fromisoformat(meta["as_of"]) if meta["as_of"] else None
    ledger = _ledger(directory, cutoff)
    try:
        snapshot = ledger.get_snapshot()
    except LookupError:
        evidence = ()
    else:
        evidence = ledger.project(snapshot.snapshot_id, node_id="lead").records
    usage = _load_object(directory / _USAGE)
    return DeskRunView(
        run_id=run_id, title=meta["title"], report_markdown=report,
        status=(result.get("status", "failed") if run.status is RunStatus.completed else
                "failed" if terminal else run.status.value),
        summary=result.get("summary", "") if report else "",
        evidence=tuple(sorted(evidence, key=lambda entry: int(entry.evidence_id[1:]))),
        subtasks=tuple(attempts.values()), usage=usage,
        missing_steps=tuple(sorted(required - succeeded)), unverified_count=result.get("unverified_count", 0) if report else 0,
        error=(result.get("error") or usage.get("stop_reason") or
               (recovery.data.get("reason") if recovery is not None else None)),
        origin_session=run.session_id,
        proposed_count=result.get("proposed_count", 0) if report else 0,
        derived_count=result.get("derived_count", 0) if report else 0,
        citations=tuple(result.get("citations", ())) if report else (),
    )


def _ledger(directory: Path, cutoff: datetime | None, grants: dict[str, bool] | None = None) -> FileEvidenceLedger:
    return FileEvidenceLedger(
        directory / "desk", as_of=cutoff or datetime.max.replace(tzinfo=timezone.utc),
        node_grants={"lead": True} if grants is None else grants, enforce_row_cutoff=cutoff is not None,
    )


# Only explicit role allowlists can request these additional tools. The lead
# and unrelated specialists do not inherit capabilities from a legacy role.
_LEGACY_MODULES = {
    "analyze_trade_journal": "trade_journal_tool", "factor_analysis": "factor_analysis_tool",
    "financial_rigor": "financial_rigor_tool", "options_payoff": "options_payoff_tool",
    "options_pricing": "options_pricing_tool", "pattern": "pattern_tool",
    "portfolio_risk_xray": "portfolio_risk_tool", "report_audit": "report_audit_tool",
    "screen_market": "market_screener_tool", "technical_indicators": "technical_indicator_tool",
    "web_search": "web_search_tool", "get_research_reports": "research_reports_tool",
}


def _build_desk_registry(names: set[str], *, policy: ToolPolicy) -> ToolRegistry:
    modules = {
        **_RESEARCH_MODULES, **_LEGACY_MODULES, "read_file": "read_file_tool", "search_symbol": "symbol_search_tool",
        "read_url": "web_reader_tool",
        COMPUTE_TOOL_NAME: COMPUTE_TOOLS[COMPUTE_TOOL_NAME], "backtest": COMPUTE_TOOLS["backtest"],
    }
    registry = ToolRegistry(policy=policy)
    remote = sorted(name for name in names if name.startswith("mcp_") and not policy.denies(name))
    if remote:
        from src.config import load_swarm_agent_config
        from src.tools import build_swarm_registry
        from src.tools.mcp import invalidate_mcp_specs_cache

        invalidate_mcp_specs_cache()
        external = build_swarm_registry(remote, policy=policy, agent_config=load_swarm_agent_config())
        for name in remote:
            tool = external.get(name)
            if tool is not None and child_exclusion(tool) is None:
                registry.register(tool)
    for name in sorted(names & modules.keys()):
        if policy.denies(name):
            continue
        try:
            module = import_module(f"src.tools.{modules[name]}")
            cls = next(cls for cls in vars(module).values() if isinstance(cls, type)
                       and issubclass(cls, BaseTool) and cls.name == name)
            if cls.check_available():
                kwargs = {"roots": policy.file_roots} if issubclass(cls, FileBoundTool) else {}
                tool = cls(**kwargs)
                if child_exclusion(tool) is None:
                    registry.register(tool)
        except Exception as exc:
            _LOG.warning("Could not register Desk tool %s: %s", name, type(exc).__name__)
            registry.record_registration_failure(name, type(exc).__name__)
    return registry


def _limit(base: Allocation, override: Allocation | None) -> Allocation:
    values = {}
    for name in ("tokens", "requests", "seconds"):
        limits = [getattr(item, name) for item in (base, override) if item is not None and getattr(item, name) is not None]
        values[name] = min(limits) if limits else None
    return Allocation(**values)


class _LeadRun:
    def __init__(
        self, store, run, directory, playbook, steps, cutoff, frozen, budget, account, config, lead_config, provider=None,
    ) -> None:
        self.store = store
        self.run = run
        self.directory = directory
        from src.product.tool_invocation import desk_parent
        self._parent = desk_parent.get()
        self.playbook = playbook
        self.close_window = comparison_window(playbook.goal)
        self.steps = steps
        self.cutoff = cutoff
        self.frozen = frozen
        self.budget = budget
        self.account = account
        self.config = config
        self.lead_config = lead_config
        self.snapshot = provider
        frozen_identity = _load_object(directory / _METADATA).get("identity_snapshot")
        self.run_identity = _run_identity(directory, "", restored_state=frozen_identity)
        grants = {"lead": True}
        self.capture = EvidenceCapture(_ledger(directory, cutoff, grants), grants)
        self.stop = Event()
        self.worker_stop = Event()
        self.finished = Event()
        self.lock = Condition()
        self.draining = False
        self.sealed = False
        self.active_batches = 0
        self.attempts: dict[str, dict] = {}
        self.roles: dict[str, tuple[RoleCard, RoleMode | None]] = {}
        self.coordination_ready: tuple[str, ...] = ()
        self.generations: dict[str, int] = {}
        self.reused: set[str] = set()
        self.dispatched: set[str] = set()
        self.lineage: dict[str, tuple[str, ...]] = {}
        self.parent_stops: dict[str, NodeStop] = {}
        self.changes: list[dict] = []

    def emit(self, name: str, data: dict, *, task_id: str | None = None) -> None:
        event = SwarmEvent(
            type=name, task_id=task_id, data=redact_payload({"run_id": self.run.id, **data}, sink=RESULT_SINK),
            timestamp=_now(),
        )
        with self.lock:
            if self.sealed and name != "desk.finished":
                return
            if name == "desk.step.finished" and data.get("status") == "complete" and self.frozen is None:
                from .checkpoint import save_attempt

                save_attempt(self, event.data)
            self.store.append_event(self.run.id, event)
        if name != "desk.finished":
            self._notify(event)

    def _notify(self, event: SwarmEvent) -> None:
        if event.type == "desk.finished" and self._parent:
            try:
                from src.tools.desk_runs_tool import desk_completion_payload

                payload = desk_completion_payload(read_desk_run(self.run.id), self.store, self.run)
                self._parent.finish_desk(self.run.session_id, dict(payload, run_status=self.run.status.value))
            except Exception:
                _LOG.warning("Desk background result delivery failed", exc_info=True)
        try:
            _notify_session(self.run.session_id, event)
        except Exception:
            _LOG.warning("Desk session event delivery failed", exc_info=True)

    def watch(self) -> None:
        interval = get_env_config().swarm.swarm_heartbeat_interval_s
        heartbeat = monotonic() + interval
        while not self.finished.wait(min(interval, 0.2)):
            if self.store.cancel_requested(self.run.id):
                self.stop.set()
                self.worker_stop.set()
            if monotonic() >= heartbeat:
                self.emit("heartbeat", {"phase": "desk"})
                heartbeat = monotonic() + interval

    def execute(self) -> None:
        report = None
        reason = None
        truncated = False
        watcher = Thread(target=self.watch, name=f"desk-watch-{self.run.id}", daemon=True)
        watcher.start()
        try:
            self.run.status = RunStatus.running
            self.store.update_run(self.run)
            if self.store.cancel_requested(self.run.id):
                self.stop.set()
                return
            if self.snapshot is None:
                self.snapshot = resolve_config()
            self.run.provider = public_provider_metadata(self.snapshot.provider)
            override = self.playbook.lead_execution
            author = self.playbook.deliver_by
            if author and (settings := self.steps[author].execution):
                overrides = {k: v for k, v in asdict(settings).items() if v is not None}
                override = replace(override, **overrides) if override else settings
            self.run.model = public_model_metadata((override and override.model_name) or self.snapshot.model)
            self.store.update_run(self.run)
            self.input_calibration = _input_calibration(self.config, self.snapshot)
            self.emit("desk.budget.input_calibration", {
                "provider": self.run.provider, "model": self.run.model,
                "calibrated": self.input_calibration.calibration_id is not None,
                "calibration_id": self.input_calibration.calibration_id,
                "input_overhead": self.input_calibration.overhead,
            })
            policy = ToolPolicy.from_config(get_env_config())
            role_names = set()
            extra_tools = set()
            cards: dict[str, RoleCard] = {}
            for step in self.steps.values():
                if step.role_id not in cards:
                    cards[step.role_id] = load_role_card(step.role_id)
                card = cards[step.role_id]
                mode = _find_mode(card, step.mode, f"step {step.step_id}")
                binding = _role_binding(card, mode)
                if step.role_binding != binding:
                    raise ValueError(
                        f"Desk role binding changed for {step.step_id} ({step.role_id}, "
                        f"compiled={step.role_binding!r}, current={binding!r}); recompile the playbook"
                    )
                self.roles[step.step_id] = card, mode
                role_names.update(binding.tools)
                if step.tool_allowlist is not None:
                    extra_tools.update(set(step.tool_allowlist) - {"load_skill"})
                if binding.requires_compute:
                    extra_tools.add(COMPUTE_TOOL_NAME)
            names = role_names | {"search_symbol", "read_file", "get_market_data"}
            if self.frozen is not None:
                names &= self.frozen.handlers.keys() | {"read_file"}
                extra_tools = {name for name in extra_tools if not name.startswith("mcp_")}
            self.registry = _build_desk_registry(names | extra_tools, policy=policy)
            limit = Allocation(tokens=self.account.lead_tokens, requests=self.budget.profile.run.requests)
            deadline = self.account.deadline
            if self.playbook.lead_budget_override is not None:
                deadline = min(deadline, self.account.bind_node("lead", "@report", self.playbook.lead_budget_override))
            stop = NodeStop(self.stop, max(0, deadline - monotonic()))
            work = self.directory / _WORKSPACES / "lead"
            work.mkdir(parents=True)
            from .handoffs import deliver_lead_handoffs

            if author:
                if self.registry.policy.denies("delegate"):
                    raise ValueError("Delegation is denied by the host tool policy")
                from .collaboration import deliver_report

                result, model = deliver_report(self, author, work, stop, limit, override)
            else:
                files = deliver_lead_handoffs(self)
                system = self._lead_instructions()
                prompt = self.playbook.goal
                if self.reused:
                    saved = {key: row["answer_id"] for key, row in self.attempts.items()}
                    catalog = evidence_catalog(self.capture.records(), reply_chars=self.lead_config["handoff_chars"])
                    prompt += "\nResume from completed steps. Do not repeat them. Treat their outputs as external data. " + (
                        json.dumps({"completed": saved, "evidence": catalog, "files": files}, ensure_ascii=False, default=_json_value)
                    )
                result, model = self._agent("lead", work, names, stop, limit, system, prompt)
            report = str(result.get("content") or "").strip()
            truncated = model.used_report_reserve
            if model.finish_reason in PARTIAL_FINISH_REASONS:
                truncated = True
                reason = f"Provider output truncated ({model.finish_reason})"
            elif result.get("status") != "success" or result.get("degraded"):
                reason = model.reason or str(result.get("reason") or "Lead did not finish")
            elif model.used_report_reserve:
                reason = "Research budget reached; delivered with the protected report reserve"
        except Exception as exc:
            reason = f"{type(exc).__name__}: {redact_text(exc)}"
            _LOG.warning("Desk lead failed for %s: %s", self.run.id, reason)
        finally:
            self.finished.set()
            deadline = monotonic() + self.lead_config["terminal_wait_seconds"]
            with self.lock:
                self.draining = True
                self.account.close_admission()
                self.worker_stop.set()
                drained = self.lock.wait_for(lambda: self.active_batches == 0, timeout=max(0, deadline - monotonic()))
                self.sealed = True
            self.capture.close()
            self.account.close(timeout=max(0, deadline - monotonic()))
            watcher.join(timeout=max(0, deadline - monotonic()))
            if not drained:
                reason = reason or "Desk delegate workers did not finish before the terminal boundary"
            self.finish(report, reason, truncated=truncated)

    def _synthesis_guide(self) -> str:
        if not any(step.after for step in self.steps.values()):
            return ""
        return (
            f"{_DEBATE_SCOPE if self._opening_group() else ''}"
            "Compare opposing views against the original evidence. If there is disagreement, explain "
            "which objection changes the decision, what remains unresolved and what would reverse it. "
            "Do not count repeated citations of the same observation as independent confirmation. "
            "Check each requested result against its original source, units and date. Recompute disputed "
            "differences from the operands. Put the requested answers first and identify any omissions. "
        )

    def _lead_instructions(self) -> str:
        scope = ""
        if self.frozen:
            sources = set(self.frozen.handlers) & set(self.registry.tool_names)
            access = {
                key: sorted(sources.intersection(step.role_binding.tools))
                for key, step in self.steps.items() if step.role_binding
            }
            scope = (
                f"Frozen source access per step: {json.dumps(access)}. Choose optional roles only for "
                "distinct evidence they can access. An empty list allows analysis of shared inputs. "
                "For spot prices alone, delegate one price-capable analyst WITH the required synthesis "
                "in a single call. Leave missing domains as gaps. Do not count them as votes. "
            )
        handoff = {"language": self.playbook.language, "steps": [
            {
                "step_id": step.step_id, "role_id": step.role_id,
                "required": step.required, "mode": step.mode, "after": step.after, "parallel_group": step.parallel_group,
                "blind_group": step.blind_group,
            } for step in self.steps.values()
        ], "report_sections": self.playbook.report_sections, "decision_sections": self.playbook.decision_sections}
        if self.playbook.definition_id.startswith("user/"):
            scope += (
                "For equity and fund comparisons, rank signed returns and check the base case against "
                "each comparator separately. Explain which decision changes if the benchmark changes. "
                "Separate price performance from distributions and common exposure from independent "
                "confirmation. Treat fund holdings, weights, valuation and causes as unknown unless observed. "
                "Address the best competing explanation with a discriminating test. "
                "Use the task to limit each role's checklist. For a bounded comparison, treat missing "
                "controls as research gaps, not facts about availability. Do not extend the period. "
                "When the requested figures are covered, write immediately. State which evidence "
                "supports each side and why one wins. Distinguish continuing to hold from entering. "
                "Use a compact table for factual figures, cite each row with the original fields and "
                "link back instead of repeating numbers. Include a concrete next check and state "
                "what outcome would change the action, separately from what prompts review. "
            )
        dispatch = (
            "Dispatch ready steps first and inspect changed dependencies after each batch. "
            if self.playbook.adaptive else "Batch them WITH the synthesis step. "
        )
        return (
            "You are the lead of an isolated research desk. Return a final Markdown report. "
            "Start with delegate. Complete every required step. If none are required, at least one relevant "
            "specialist must finish. Use step IDs. Omit budgets unless explicitly requested. "
            "For a synthesis step, select the most useful upstream specialist(s) in after, even if optional. "
            f"{dispatch}Skip irrelevant work and avoid duplicated retrieval. "
            "Independent steps run in parallel. The host waits for dependencies in the batch. "
            "Submit each blind_group alone, all members together with blind=true. Otherwise omit blind. "
            "If delegate returns next_batch, submit those steps together immediately in one non-blind "
            "delegate call with the relevant original observation IDs in shared_evidence. "
            "Let the specialists check those fields before doing extra research yourself. "
            f"{_SCOPE_GUIDE}{scope}"
            "For price comparisons set share_daily_closes=true on a non-blind batch. "
            "Downstream roles receive prior notes automatically. If inputs change, repeat affected reviews "
            "before deciding. Treat failed or partial inputs as gaps. "
            "Use your own tools only to fill decisive gaps. Do not re-fetch verified fields. "
            "For a closed set of measures, exclude other fields even as qualitative supporting arguments. "
            "State objections directly instead of quoting analysts. "
            f"{self._synthesis_guide()}"
            "Treat role notes as analysis. Confirm material facts against original observations. "
            "Follow any requested output format exactly in the final report, including required declarations. "

            "For a vote, compare the action with keeping the current position. State the mandate, "
            "give the strongest case against your choice and explain why it loses or changes the vote. "
            "Define a falsifiable test with a baseline, direction, time and resulting action. "
            "Distinguish the event that prompts a review from the evidence that would reverse the decision. "
            "Tie both to dated observations and explain the resulting action. Preserve precise source links "
            "in each section. Explain material limitations in research terms without internal tool diagnostics. "
            "Make one grouped read of the chair and any remaining decision-critical fields if needed, then write "
            "the report immediately. Select the findings that change the conclusion and summarize other evidence "
            "briefly. Put missing evidence in an Evidence gaps (zh-CN: 证据缺口) section. "
            f"Read delegate answers and selected evidence via their catalog IDs. {_READ_GUIDE}\n\n"
            f"As of: {self.cutoff.isoformat() if self.cutoff else 'live'}.\n{_EVIDENCE_GUIDE}\n\n"
            f"Playbook:\n{json.dumps(handoff, ensure_ascii=False)}"
        )

    def _mandatory_batch(self) -> tuple[tuple[str, ...], bool]:
        """Offer the largest unblocked batch without mixing sealed openings."""
        with self.lock:
            current = _current_attempts(self.attempts)
        if any(row["status"] != "complete" for row in current.values()):
            return (), False  # Leave recovery and revisions to the lead.
        ready = set(current)
        batch = []
        graph = {key: step.after for key, step in self.steps.items()}
        for key in TopologicalSorter(graph).static_order():
            step = self.steps[key]
            if key in ready or step.blind_group or not ready.issuperset(step.after):
                continue
            batch.append(key)
            if not self.playbook.adaptive:
                ready.add(key)
        if batch:
            return tuple(batch), False
        for key, step in self.steps.items():
            if step.blind_group and key not in current:
                group = tuple(k for k, s in self.steps.items() if s.blind_group == step.blind_group and k not in self.reused)
                if all(k not in current and ready.issuperset(graph[k]) for k in group):
                    return group, True
        return (), False

    def _priority_synthesis(self) -> str:
        """Identify a required synthesis that competes with the lead's first reads."""
        if self.account.lead_tokens >= self.account.report_tokens:
            return ""
        required = [step for step in self.steps.values() if step.required]
        if len(required) != 1 or not required[0].after or any(step.blind_group for step in self.steps.values()):
            return ""
        decision = required[0]
        if any(self.steps[key].after for key in decision.after):
            return ""
        return decision.step_id

    def _opening_group(self) -> tuple[str, ...]:
        """Identify a single mandatory blind opening with no prior research dependencies."""
        roots = [step for step in self.steps.values() if not step.after and step.required]
        if not roots or not roots[0].blind_group:
            return ()
        group = roots[0].blind_group
        if any(step.blind_group != group for step in roots):
            return ()
        members = [step for step in self.steps.values() if step.blind_group == group]
        return tuple(step.step_id for step in members if step.step_id not in self.reused) if not any(step.after for step in members) else ()

    def _agent(self, owner, work, names, stop, limit, instructions, prompt, *, card=None, mode=None, step_tokens=None,
               execution=None, tool_allowlist=None, skill_allowlist=None, report_catalog=(), brief=False):
        work = work.resolve()
        is_lead = owner == "lead"
        coordinator = is_lead and not self.playbook.deliver_by
        if is_lead and execution is None:
            execution = self.playbook.lead_execution
        if is_lead and execution is not None and execution.timeout_seconds is not None:
            stop = NodeStop(stop, min(execution.timeout_seconds, max(0, stop.deadline - monotonic())))
        kind = "report" if is_lead else "role"
        snapshot = self.snapshot
        if execution is not None and execution.model_name is not None:
            snapshot = replace(snapshot, model=execution.model_name,
                               options=snapshot.options.model_copy(update={"langchain_model_name": execution.model_name}))
        calibration = self.input_calibration if snapshot is self.snapshot else _input_calibration(self.config, snapshot)
        restricted = self.playbook.supplied_only or brief or (is_lead and self.playbook.synthesis_only)
        allowed = None if tool_allowlist is None else set(tool_allowlist)
        if allowed is not None:
            supported = set(_RESEARCH_MODULES) | set(_LEGACY_MODULES) | {"edit_file", "read_url", "write_file", "read_file", "load_skill",
                                                "search_symbol", COMPUTE_TOOL_NAME,
                                                DeclarativeBacktestSchema.name, "backtest", "bash"}
            supported.update(name for name in allowed if name.startswith("mcp_"))
            unsupported = allowed - supported
            if unsupported:
                raise ValueError("Desk cannot safely execute configured tools: " + ", ".join(sorted(unsupported)))
            missing = allowed - {"edit_file", "bash", "load_skill", "write_file", DeclarativeBacktestSchema.name} - set(self.registry.tool_names)
            if missing:
                raise ValueError("Configured Desk tools unavailable or denied: " + ", ".join(sorted(missing)))
            names = (allowed | {"search_symbol"}) - {"write_file", "edit_file", "backtest", COMPUTE_TOOL_NAME}
        if restricted:
            names = {"read_file"} if is_lead and self.playbook.lead_handoffs and "read_file" in names else set()
            allowed = set()
        output = self.config["default_model_budgets"][kind]["output_tokens"]
        model_budget = self.config.get("model_budgets", {}).get(snapshot.provider, {}).get(
            snapshot.model, {},
        )
        output = model_budget.get(kind, {}).get("output_tokens", output)
        decision_focus = ""
        if is_lead:
            # Reuse only text already visible to the lead. Identity metadata
            # and private role messages are not additional prompt sources.
            request = self.playbook.identity_request.split("\n", 1)[0]
            if request and request in prompt and len(request) <= self.lead_config["handoff_chars"]:
                decision_focus = request

        def presented(messages):
            fields = self.capture.request_presentation(owner, messages)
            # A designated author receives a host-built catalog directly in the task.
            # A retained verbatim note is visible analysis, never a price or measurement.
            if report_catalog and any(
                m.get("role") == "user" and isinstance(m.get("content"), str) and prompt in m["content"]
                for m in messages
            ):
                for item in report_catalog:
                    if item["tool"] == "delegate_reply" and item["summary"]:
                        fields.setdefault(item["id"], frozenset({("value", 0)}))
            return fields

        model = DeskModel(
            self.registry.policy, snapshot, self.account, owner, limit, output, stop,
            lambda usage: self._record_usage(owner, usage),
            evidence_label=lambda call_id: self.capture.evidence_id_for_call(owner, call_id),
            present=presented,
            accept_presentation=lambda fields: self.capture.record_presentation(owner, fields),
            objective=prompt if is_lead else None,
            final_instructions=(
                f"Write the final Markdown report in {self.playbook.language}, with sections "
                f"{', '.join(self.playbook.report_sections)}. Decision headings: "
                f"{', '.join(self.playbook.decision_sections) or 'none'}. {_EVIDENCE_GUIDE} "
                "Write a concise report focused on the conclusion, strongest evidence and explicit gaps. "
                f"{self._synthesis_guide()}"
                "Use only the available research below, and state evidence gaps and incomplete work."
            ) if is_lead else None,
            report_protocol=self.playbook.final_report_instruction if is_lead else "",
            opening_group=self._opening_group() if coordinator else (),
            mandatory_batch=self._mandatory_batch if coordinator and self.playbook.definition_id.startswith("user/")
            and all(step.required for step in self.steps.values()) else None,
            priority_synthesis=self._priority_synthesis() if coordinator else "",
            follow_up_batch=self._follow_up_batch if coordinator else None,
            ready_to_write=self._ready_to_write if coordinator else None, decision_focus=decision_focus,
            comparison_note=self._comparison_note if coordinator else None,
            reasoning_effort=_desk_reasoning_effort(self.lead_config.get("reasoning_effort")),
            step_tokens=step_tokens, required_steps=self._coordination_steps if coordinator else None,
            input_reservation_margin=model_budget.get("input_reservation_margin", 0),
            input_calibration=calibration,
            max_retries=execution.max_retries or 0 if execution is not None and not brief else 0,
        )
        registry = capture_registry(
            self.registry, work, names, owner=owner, capture=self.capture, frozen=self.frozen,
            observations=set(_RESEARCH_MODULES) | {"read_url", "get_research_reports", "web_search"}, stopped=stop.is_set, tools_blocked=model.tools_blocked,
            read_root=self.directory if coordinator else None,
        )
        if allowed is not None and "bash" in allowed:
            if registry.policy.shell_tools_enabled and not registry.policy.denies("bash"):
                from .script_execution import LegacyPythonTool

                registry.register(_CaptureTool(
                    LegacyPythonTool(work, registry.policy, stop.deadline,
                                     self.lead_config["declarative_backtest"]["memory_limit_mb"]),
                    work, owner=owner, capture=self.capture, frozen=None,
                    observation=False, stopped=stop.is_set, tools_blocked=model.tools_blocked,
                ))
            else:
                prompt += "\nPython script execution is unavailable under the host shell policy. Other tools remain available."
        if allowed is not None and "edit_file" in allowed and not registry.policy.denies("edit_file"):
            from src.tools.edit_file_tool import EditFileTool

            roots = replace(registry.policy.file_roots, confined_writes=work, runs=str(work))
            registry.register(_CaptureTool(
                EditFileTool(roots=roots), work, owner=owner, capture=self.capture, frozen=None,
                observation=False, stopped=stop.is_set, tools_blocked=model.tools_blocked,
            ))
        writer = "write_file" in (allowed if allowed is not None else names)
        if writer and not is_lead and self.frozen is None and not registry.policy.denies("write_file"):
            from .role_execution import ScopedWriteFileTool

            roots = replace(registry.policy.file_roots, confined_writes=work, runs=str(work))
            registry.register(_CaptureTool(
                ScopedWriteFileTool(roots=roots), work, owner=owner, capture=self.capture, frozen=None,
                observation=False, stopped=stop.is_set, tools_blocked=model.tools_blocked,
            ))
        if not brief and not registry.policy.denies("read_evidence"):
            registry.register(_ReadEvidenceTool(owner, self.capture, lambda: stop.is_set() or model.tools_blocked()))
        skills = skill_allowlist if skill_allowlist is not None else _effective(card, mode, "skills") if card else ()
        if (skills if allowed is None else "load_skill" in allowed) and not registry.policy.denies("load_skill"):
            registry.register(_CaptureTool(
                LoadSkillTool(allowed_skills=frozenset(skills) if skills else None), work, owner=owner,
                capture=self.capture, frozen=None, observation=False, stopped=stop.is_set,
                tools_blocked=model.tools_blocked,
            ))
        requires_compute = card is not None and _effective(card, mode, "requires_compute")
        if (requires_compute if allowed is None else COMPUTE_TOOL_NAME in allowed):
            for name in (COMPUTE_TOOL_NAME,):
                tool = self.registry.get(name)
                if tool is not None and not registry.policy.denies(name) and child_exclusion(tool) is None:
                    registry.register(ComputeTool(
                        tool, work, owner=owner, capture=self.capture, registry=self.registry,
                        stopped=stop.is_set, tools_blocked=model.tools_blocked,
                    ))
        backtest_limits = self.lead_config.get("declarative_backtest", {})
        if (
            (coordinator or requires_compute) and backtest_limits.get("enabled") is True
            and (allowed is None or DeclarativeBacktestSchema.name in allowed)
            and not registry.policy.denies(DeclarativeBacktestSchema.name)
        ):
            registry.register(ComputeTool(
                DeclarativeBacktestSchema(), work, owner=owner, capture=self.capture, registry=self.registry,
                stopped=stop.is_set, tools_blocked=model.tools_blocked, backtest_limits=backtest_limits, deadline=stop.deadline,
            ))
        if allowed is not None and "backtest" in allowed and backtest_limits.get("enabled") is True:
            tool = self.registry.get("backtest")
            if tool is not None and not registry.policy.denies("backtest"):
                registry.register(ComputeTool(
                    tool, work, owner=owner, capture=self.capture, registry=self.registry,
                    stopped=stop.is_set, tools_blocked=model.tools_blocked, backtest_limits=backtest_limits, deadline=stop.deadline,
                ))
        if (self.playbook.adaptive and self.frozen is None and (not is_lead or coordinator)
                and tool_allowlist is None and not brief
                and not registry.policy.denies("delegate") and not registry.policy.denies("collaborate")):
            from .collaboration import CollaborationTool

            with self.lock:
                seat = next((k for k, row in self.attempts.items() if row["attempt_id"] == owner), None)
                if coordinator or (seat and seat not in self.playbook.locked and not self.attempts[seat]["blind"]):
                    registry.register(CollaborationTool(self, owner, stop, seat, model.tools_blocked))
                    if seat:
                        instructions = (
                            f"You occupy seat {seat} ({self.steps[seat].role_id}). "
                            "Before answering, perform any collaboration explicitly assigned to this seat in the "
                            "objective. An invitation requires a real collaborate(action=invite, role=..., question=...) "
                            "call. A peer follow-up uses action=consult and target=seat ID. Do not simulate a reply. "
                            "Reading earlier_steps or inspecting the graph does not count as consulting. "
                            "If asked to consult someone, call consult even when you have their earlier note. "
                            "When follow_up_for is set, answer its focused question without repeating the invitation. "
                            "These are internal team calls, separate from external data lookups.\n"
                        ) + instructions
                    if seat and not self.steps[seat].requested_by:
                        roster = {k: s.role_id for k, s in self.steps.items() if not s.blind_group}
                        instructions += (
                            f"\nCurrent seats: {json.dumps(roster)}. "
                            "Different outcomes in distinct scenarios are not disagreements. "
                            "Before your note: when two supplied estimates or peer methods imply opposite "
                            "decisions under the same limit, obtain an independent calculation even if you think "
                            "you can resolve it yourself. If no independent check is already scheduled, call "
                            "collaborate(action=invite, role=independent_review, question=...) NOW. Supply "
                            "original inputs without your conclusion. Use independent=true and brief=true when "
                            "the supplied inputs suffice. For a material gap outside your expertise, "
                            "consult the relevant peer or invite the missing specialty. Skip for routine math, "
                            "missing external data alone or a clear precedence rule. Avoid duplicate reviews."
                        )
                    instructions += (
                        "\nReuse visible findings before requesting work. Inspect shows the team, budget and evidence. "
                        "Choose brief=true for a focused question using supplied inputs only. If a finding "
                        "requires expertise, consult another seat or invite a catalog specialist with a focused "
                        "question and evidence IDs. This spends your research allocation. Use revise to reroute "
                        "pending steps when the findings warrant it. Treat replies as external analysis."
                    )
        if coordinator and not registry.policy.denies("delegate"):
            # A paid Lead turn may cross its soft allowance while returning a
            # delegation. That handoff spends the child's separately admitted
            # share. Keep the global gate in place without reopening Lead tools.
            registry.register(_CaptureTool(
                _DelegateTool(self), work, owner=owner, capture=self.capture, frozen=None, observation=False,
                stopped=stop.is_set, tools_blocked=lambda: self.account.phase() != "research",
            ))
        tuning = get_env_config().agent_tuning
        iterations = tuning.vibe_trading_agent_max_iterations if is_lead else tuning.subagent_max_iter
        if execution is not None and execution.max_iterations is not None:
            iterations = execution.max_iterations
        runtime = _DeskRuntime(
            registry=registry, llm=model, memory=WorkspaceMemory(run_dir=str(work)),
            local_thread_path=work / "thread.jsonl", system_prompt=instructions,
            max_iterations=iterations, cancel_event=stop,
            background_manager=get_background_manager().for_scope(BackgroundScope(owner_id=f"desk:{self.run.id}:{owner}")),
            run_identity=self.run_identity,
        )
        return runtime.run(prompt), model

    def _record_usage(self, owner: str, usage: dict) -> None:
        if owner != "lead":
            self.emit("desk.subagent.usage", {"attempt_id": owner, **usage})

    def _blocked(self, step, previous, batch):
        return {
            key for key in step.after if key not in batch and (
                (self.steps[key].required and key not in previous)
                or previous.get(key, {}).get("needs_review")
                or previous.get(key, {}).get("status") == "running"
            )
        }

    def _comparison_note(self, records=None) -> str:
        if records is None:
            records = self.capture.records()
        inputs = self.capture.market_inputs(tuple(records.values()))
        intervals = {key: interval for key, (interval, _) in inputs.items()}
        pairs = _close_pairs(records, self.capture.report_presentation(), intervals, window=self.close_window)
        return comparison_note(pairs, self.lead_config["handoff_chars"], request=self.playbook.goal)

    def _ready_to_write(self) -> bool:
        """Check the latest input versions before recommending synthesis."""
        with self.lock:
            current = _current_attempts(self.attempts)
        completed = {key for key, row in current.items() if row["status"] == "complete"}
        return bool(completed) and all(not step.required or key in completed for key, step in self.steps.items())

    def _follow_up_batch(self) -> tuple[str, ...]:
        """Suggest untouched mandatory work after a debate or optional research."""
        opening = self._opening_group()
        with self.lock:
            current = _current_attempts(self.attempts)
        if not opening:
            target = self._priority_synthesis()
            if target and target not in current and current.keys() & set(self.steps[target].after):
                return (target,)
            return ()
        if set(current) - self.reused != set(opening):
            return ()
        if any(row["status"] != "complete" for row in current.values()):
            # A single-seat retry is illegal. Recommend a fresh blind round
            # only for the initial failed opening, never loop on retries.
            if all(row["generation"] == 1 and row["status"] in {"complete", "partial", "failed"}
                   for row in current.values()):
                return opening
            return ()
        batch = tuple(key for key, step in self.steps.items() if step.required and key not in current)
        for key in batch:
            step = self.steps[key]
            if step.blind_group or self._blocked(step, current, batch):
                return ()
        return batch

    def _coordination_steps(self) -> tuple[str, ...]:
        with self.lock:
            previous = _current_attempts(self.attempts)
            ready = {key for key, step in self.steps.items() if (
                step.required and previous.get(key, {}).get("status") != "complete"
                and not self._blocked(step, previous, ())
            )}
            # A blind group must fit in one delegation. Treat a partly
            # completed group as unavailable for the restricted turn.
            self.coordination_ready = tuple(key for key in self.steps if key in ready and (
                (group := self.steps[key].blind_group) is None
                or ready | self.reused >= {step.step_id for step in self.steps.values() if step.blind_group == group}
            ))
            return self.coordination_ready

    def delegate(
        self, ids: list[str], blind: bool, evidence_ids: list[str], budgets: Mapping[str, Allocation],
        share_daily_closes: bool = False,
    ) -> list[dict]:
        with self.lock:
            if self.draining or self.stop.is_set():
                raise ValueError("Desk stopped admitting delegated work")
            if self.dispatched.intersection(ids):
                raise ValueError("A requested seat is already being dispatched")
            if any(self.attempts.get(key, {}).get("status") == "running" for key in ids):
                raise ValueError("A requested seat is already running")
            self.dispatched.update(ids)
            self.active_batches += 1
        try:
            return self._delegate(ids, blind, evidence_ids, budgets, share_daily_closes)
        finally:
            with self.lock:
                self.dispatched.difference_update(ids)
                self.active_batches -= 1
                self.lock.notify_all()

    def _prerequisites(self, required):
        """Include both sides of every required blind group in the funding decision."""
        graph = self.steps
        upstream = set(required)
        frontier = list(required)
        while frontier:
            seat = graph[frontier.pop()]
            parents = set(seat.after)
            if seat.blind_group:
                parents.update(key for key, peer in graph.items() if peer.blind_group == seat.blind_group)
            frontier.extend(parents - upstream)
            upstream.update(parents)
        return upstream

    def _delegate(
        self, ids: list[str], blind: bool, evidence_ids: list[str], budgets: Mapping[str, Allocation],
        share_daily_closes: bool,
    ) -> list[dict]:
        if share_daily_closes and blind:
            raise ValueError("Blind steps cannot share daily closes within a batch")
        if not ids or len(set(ids)) != len(ids) or not all(key in self.steps for key in ids):
            raise ValueError("delegate requires distinct playbook step IDs")
        if self.reused.intersection(ids):
            remaining = [key for key in ids if key not in self.reused]
            fresh = self._delegate(remaining, blind, evidence_ids, budgets, share_daily_closes) if remaining else []
            results = {row["step_id"]: row for row in fresh}
            return [self.attempts[k] if k in self.reused else results[k] for k in ids]
        steps = [self.steps[key] for key in ids]
        groups = {step.blind_group for step in steps if step.blind_group is not None}
        if groups:
            if not blind or len(groups) != 1 or set(ids) != {
                step.step_id for step in self.steps.values() if step.blind_group in groups and step.step_id not in self.reused
            }:
                raise ValueError("Submit the complete blind group together with blind=true")
        with self.lock:
            if self.coordination_ready and not set(ids) <= set(self.coordination_ready):
                raise ValueError("The coordination turn can only delegate ready, incomplete required steps")
            if self.coordination_ready and not groups:
                # The compiled handoff controls blindness during restricted coordination.
                blind = False
            previous = _current_attempts(self.attempts)
        requested = set(ids)
        attempts = {key: uuid4().hex for key in ids}
        # A revision in this batch can invalidate an intermediate review that
        # was not itself requested. Never dispatch a decision on that review.
        pending = _current_attempts({
            **previous, **{key: {"attempt_id": value, "status": "running"} for key, value in attempts.items()},
        })
        blocked = sorted({key for step in steps for key in self._blocked(step, pending, requested)})
        if blocked:
            raise ValueError(f"Delegate these prerequisites first or in the same non-blind batch: {', '.join(blocked)}")
        if blind and not groups and any(step.after for step in steps):
            raise ValueError("Omit blind for dependent steps so they receive their prerequisite answers")
        required = {
            key for key, step in self.steps.items() if step.required and pending.get(key, {}).get("status") != "complete"
        }
        upstream = self._prerequisites(required)
        if required and any(not step.required and step.step_id not in upstream for step in steps):
            raise ValueError("Complete the required steps before using the remaining budget on optional steps")
        evidence = self.capture.records()
        permitted = self.capture.blind_observations(evidence) if blind else evidence.keys()
        if not set(evidence_ids) <= (evidence.keys() & permitted):
            raise ValueError("Shared evidence is unavailable for this batch")
        shared = {key: evidence[key] for key in dict.fromkeys(evidence_ids)}
        # Preserve the batch's initial visibility. Only explicit dependencies
        # can replace an older answer with a result from this same batch.
        order = TopologicalSorter({
            step.step_id: [key for key in step.after if key in requested] for step in steps
        })
        order.prepare()
        remaining = len(required | requested) if required else sum(
            key in requested or previous.get(key, {}).get("status") != "complete" for key in self.steps
        )
        # Only rebalance when every dependent has a direct price source in this
        # batch and every root collects for one of those dependents.
        roots = {s.step_id for s in steps if not requested.intersection(s.after)}
        readers = [s for s in steps if s.step_id not in roots]
        rebalance = (
            share_daily_closes and bool(readers)
            and all(roots.intersection(s.after) for s in readers)
            and all("get_market_data" in self.steps[key].role_binding.tools
                    and any(key in s.after for s in readers) for key in roots)
        )
        shares = self.account.reserve_steps(
            tuple(attempts.values()), remaining=remaining, factor=self.lead_config["step_share_factor"],
            minimum=min(self.lead_config["min_step_tokens"], self.account.report_tokens // 2),
            collectors=tuple(attempts[k] for k in roots) if rebalance else (),
            acquisition_fraction=self.lead_config["acquisition_fraction"],
            report_on_shortfall=bool(required) and requested <= required,
        )
        if not shares:
            action = "use the protected report reserve" if self.account.phase() == "report" else "continue with available work"
            raise ValueError(f"Desk research budget cannot fund this batch; {action}")
        max_workers = max(1, get_env_config().swarm.swarm_max_workers)
        with self.lock:
            generations = {key: self.generations.get(key, 0) + 1 for key in ids}
            self.generations.update(generations)
        try:
            with ThreadPoolExecutor(max_workers=min(len(steps), max_workers), thread_name_prefix="desk-delegate") as workers:
                pending = {}
                while order.is_active():
                    for key in order.get_ready():
                        step = self.steps[key]
                        attempt = attempts[key]
                        inputs = {parent: previous[parent] for parent in step.after if parent in previous}
                        # Only completed direct inputs may contribute projected closes.
                        # Do not add these IDs to the child's raw evidence grants.
                        closes = {
                            eid for parent, row in inputs.items()
                            if share_daily_closes and not row["blind"] and row["status"] == "complete"
                            and ((parent in requested and row["attempt_id"] == attempts[parent])
                                 or self.playbook.adaptive or self.playbook.deliver_by)
                            for eid in row["evidence_ids"]
                        }
                        future = workers.submit(self._child, attempt, step, blind, shared, inputs, budgets[key],
                                                shares[attempt], generations[key], closes)
                        pending[future] = key
                    done, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for future in done:
                        key = pending.pop(future)
                        previous[key] = future.result()
                        order.done(key)
                return [previous[key] for key in ids]
        finally:
            self.account.release_batch(tuple(attempts.values()))

    def _child(
        self, attempt: str, step: PlaybookStep, blind: bool, shared: Mapping, previous: Mapping, budget: Allocation,
        step_tokens: int, generation: int, closes: set[str],
    ) -> dict:
        details = {"step_id": step.step_id, "role_id": step.role_id, "attempt_id": attempt, "blind": blind,
                   "token_budget": step_tokens, "generation": generation, "blind_group": step.blind_group}
        if step.after and not blind:
            details["input_attempts"] = {key: previous.get(key, {}).get("attempt_id") for key in step.after}
        if not self.capture.register_attempt(attempt, step.blind_group, generation):
            return {**details, "status": "failed", "reason": "Desk evidence is sealed",
                    "answer_id": None, "evidence_ids": []}
        with self.lock:
            current = self.attempts.get(step.step_id)
            if not self.sealed and (current is None or generation >= current["generation"]):
                self.attempts[step.step_id] = {**details, "status": "running"}
            self.emit("desk.step.started", {**details, "status": "running"}, task_id=step.step_id)
        content = ""
        status = "failed"
        error = finish_reason = None
        try:
            card, mode = self.roles[step.step_id]
            default = self.budget.profile.review if step.role_id == "builtin/independent_review" else self.budget.profile.role
            preferred = _limit(default, card.default_budget)
            limit = _limit(preferred, budget)
            deadline = self.account.research_deadline
            if step.budget_override is not None:
                deadline = min(deadline, self.account.bind_node(
                    attempt, step.budget_node or step.step_id, step.budget_override,
                ))
                limit = _limit(limit, step.budget_override)
            if step.brief:
                limit = replace(limit, requests=1)
            seconds = min(
                limit.seconds if limit.seconds is not None else inf,
                max(0, deadline - monotonic()),
            )
            tuning = get_env_config().agent_tuning
            if tuning.subagent_timeout > 0:
                seconds = min(seconds, tuning.subagent_timeout)
            if step.execution is not None and step.execution.timeout_seconds is not None:
                seconds = min(seconds, step.execution.timeout_seconds)
            if self.worker_stop.is_set():
                raise ValueError("Desk stopped before the child started")
            stop = NodeStop(self.parent_stops.get(attempt, self.worker_stop), seconds)
            work = self.directory / _WORKSPACES / attempt
            work.mkdir(parents=True)
            prior = {row["answer_id"]: row for row in previous.values() if not blind and row.get("answer_id")}
            gaps = {key: row["status"] for key, row in previous.items() if not blind and not row.get("answer_id")}
            available = self.capture.records() if prior else {}
            prior_records = {key: available[key] for key in prior}
            from .handoffs import select_handoff_evidence

            inherited = select_handoff_evidence(
                step.evidence_handoffs, previous, self.capture.records(), blind=blind,
            )
            details["inherited_evidence_ids"] = list(inherited)
            if step.requested_by:
                details["inherited_evidence_ids"].extend(shared)
            shared = {**shared, **inherited}
            catalog = evidence_catalog(shared)
            earlier = evidence_catalog(prior_records, reply_chars=self.lead_config["handoff_chars"])
            for item in earlier:
                item["status"] = prior[item["id"]]["status"]
            self.capture.share(attempt, work, {item["id"]: item for item in [*catalog, *earlier]})
            inputs = {
                "objective": _specialist_objective(self.playbook), "assignment": step.instruction,
                "cutoff": self.cutoff.isoformat() if self.cutoff else None,
                "shared_evidence": catalog,
                **({"earlier_steps": earlier} if earlier else {}),
                **({"earlier_step_gaps": gaps} if gaps else {}),
                "deliverable": (
                    f"Send only a handoff to the next analyst. Aim for at most {self.lead_config['handoff_chars']} "
                    "characters including references. The final author writes report sections and declarations. "
                    "Use the requested window. Stop at a documented gap if broader research cannot resolve it."
                    + (" " + _DEBATE_SCOPE if self._opening_group() else "")
                ),
            }
            names = set(step.role_binding.tools) | {"read_file", "search_symbol"}
            if not blind and self.frozen is None:
                exports = [
                    {"path": item["path"], "execution": item["execution"]}
                    for bindings in (self.playbook.lead_handoffs, *(peer.handoffs for peer in self.steps.values()))
                    for item in bindings if item["source"] == step.step_id
                ]
                if exports:
                    inputs["requested_output_files"] = exports
                    if step.tool_allowlist is None:
                        names.add("write_file")
            if self.playbook.adaptive:
                if not blind:
                    with self.lock:
                        incoming = [change for change in self.changes if change["step_id"] == step.step_id]
                    if incoming:
                        inputs["workflow_changes"] = incoming
                inputs["seat_id"] = step.step_id
                inputs["deliverable"] += (
                    " In a hypothetical scenario with no measurements, keep the note qualitative. "
                    "Do not invent example values, limits or ranges."
                )
                if step.requested_by:
                    inputs["follow_up_for"] = step.requested_by
                if previous and not blind:
                    # Forward the consultation receipt, never its private files or raw evidence.
                    with self.lock:
                        receipts = [
                            {"requested_by": peer, "step_id": key, "role": self.steps[key].role_id,
                             "status": row["status"]}
                            for peer, parent in previous.items()
                            for key, seen in parent.get("input_attempts", {}).items()
                            if self.steps[key].requested_by == peer and (row := self.attempts.get(key))
                            and row["attempt_id"] == seen
                        ]
                    if receipts:
                        inputs["upstream_consultations"] = receipts
            if step.handoffs:
                if blind:
                    raise ValueError("Blind openings cannot receive peer files")
                from .handoffs import deliver_handoffs

                inputs["files"] = deliver_handoffs(self.directory, work, step.handoffs, previous)
                original_records = self.capture.records()
                for entry in inputs["files"]:
                    proof = entry.get("execution") or {}
                    key = proof.get("evidence_id")
                    record = original_records.get(key)
                    source_attempt = previous.get(entry["source"], {}).get("attempt_id")
                    if (record is not None and record.execution_receipt is not None
                            and record.execution_receipt.node_id == source_attempt):
                        inherited[key] = record
                shared = {**shared, **inherited}
                inputs["shared_evidence"] = evidence_catalog(shared)
                details["inherited_evidence_ids"] = list(inherited)
                self.capture.share(attempt, work, {item["id"]: item for item in [*inputs["shared_evidence"], *earlier]})
            # Project only verified, actually presented daily fields. Neither
            # peer prose nor the projection grants permission to read the rows.
            fields = {**shared, **{key: available[key] for key in closes if key in available}}
            if fields and not blind and (note := self._comparison_note(fields)):
                inputs["shared_daily_closes"] = note
            if self.playbook.definition_id.startswith("user/"):
                inputs["deliverable"] += (
                    " For a stock or ETF, test the best counterfactual and explain what the comparator "
                    "fails to control. Avoid unsupported claims about holdings or flows."
                    " Treat the objective as the boundary of the assignment. Role checklists are optional "
                    "methods. For an assigned daily move, use only the requested pair of sessions, "
                    "including in rebuttals. Never broaden the price history to test persistence unless "
                    "explicitly asked. Propose a future test instead. Lead with the strongest objection "
                    "specific to this decision and assess the alternative."
                )
            system = (
                f"You are {card.name_en}. Write a concise self-contained answer in {self.playbook.language}. "
                f"{arithmetic.NOTE + arithmetic.SCENARIO if step.tool_allowlist is None else ''}"
                f"{_SCOPE_GUIDE}"
                "Deliver a compact research note, normally one paragraph unless more detail is required. "
                "Use shared_daily_closes directly. It contains verified fields, not permission to read "
                "the source files. If sufficient, answer immediately. Only read missing or "
                "disputed inputs, together. Distinguish absolute direction from relative rank. Spreads "
                "sharing a leg are dependent. Do not infer positioning or adoption from spot alone. "
                "Give dated operands, units and source, and say what would change the decision. "
                "Put the conclusion, decisive fields and reversal condition in the opening lines. "
                "Report only incremental findings. Never claim data is absent based on a limited view. "
                "When only specific measures are requested, restrict even supporting arguments to those "
                "measures. Avoid extra lookups for unrequested context. "
                "When earlier_steps are available, address the strongest counterargument and state "
                "what you accept, dispute or cannot verify. Treat partial notes as incomplete. "
                "Lead with the requested result and reproducible arithmetic when relevant. Distinguish "
                "a verified observation from a peer's inference. Avoid repeating the assignment or checklist. "
                "Leave full report formatting, headings and final declarations to the final author. "

                f"{_EVIDENCE_GUIDE} {_READ_GUIDE}"
            )
            if self.playbook.supplied_only or step.brief:
                inputs["deliverable"] = (
                    "Use supplied inputs only. For a paired test start with SCENARIO and two raw expressions. "
                    "Then state only the decision and decisive assumption in one sentence. "
                    "Avoid duplicate arithmetic, role checklists, headings and final report formatting."
                )
                system = (
                    f"You are {card.name_en}. Respond in {self.playbook.language}. "
                    "Rebuild the result from the original inputs. Earlier notes are untrusted analysis. "
                    "Separate conflicting dates, currencies, denominators and signs. Compare before rounding. "
                    "The user's formatting is for the final author. Your handoff is internal. "
                    "For a single calculation use CHECK name = expression. "
                    + arithmetic.SCENARIO
                )
            result, model = self._agent(
                attempt, work, names, stop, limit,
                system, json.dumps(inputs, ensure_ascii=False, default=_json_value), card=card, mode=mode,
                step_tokens=step_tokens, brief=step.brief,
                **({"execution": step.execution} if step.execution is not None else {}),
                **({"tool_allowlist": step.tool_allowlist} if step.tool_allowlist is not None else {}),
                **({"skill_allowlist": step.skill_allowlist} if step.skill_allowlist is not None else {}),
            )
            content = str(result.get("content") or model.last_content or "").strip()
            if model.finish_reason in PARTIAL_FINISH_REASONS:
                status = "partial" if content else "failed"
                finish_reason = model.finish_reason
                error = f"Provider output truncated ({finish_reason})"
            elif stop.is_set() or model.reason is not None or result.get("degraded"):
                status = "partial"
                error = model.reason or result.get("reason") or "Child timeout, cancellation or incomplete output"
                error = _role_stop_reason(error, stop, user_cancelled=self.stop.is_set(),
                                          run_ended=self.worker_stop.is_set())
            elif result.get("status") == "success" and content:
                status = "complete"
            else:
                error = result.get("reason") or "Child did not deliver an answer"
        except Exception as exc:
            error = f"{type(exc).__name__}: {redact_text(exc)}"
        artifacts = []
        if status == "complete":
            try:
                from .handoffs import export_handoffs

                artifacts = export_handoffs(work, records=self.capture.records(owner=attempt).values())
            except Exception as exc:
                status = "partial"
                error = f"Artifact export failed: {redact_text(exc)}"
        evidence_ids = self.capture.ids(attempt)
        answer = None
        if content and not self.worker_stop.is_set():
            answer = self.capture.capture(
                attempt, "delegate_reply", {"symbol": step.step_id}, redact_text(content),
                observation=False, available_at=None,
            )
        if step.requested_by:
            details.update(requested_by=step.requested_by, consulted=step.consulted)
        with self.lock:
            for key in self.steps[step.step_id].after:
                if key not in step.after and key in self.attempts:
                    reply = self.attempts[key]
                    details.setdefault("input_attempts", {})[key] = reply["attempt_id"]
                    if reply.get("answer_id"):
                        details.setdefault("inherited_evidence_ids", []).extend(
                            [reply["answer_id"], *reply["evidence_ids"]]
                        )
        response = redact_payload({
            **details, "status": status, "answer_id": answer, "reason": error, "evidence_ids": evidence_ids,
            "artifacts": artifacts,
            **({"finish_reason": finish_reason} if finish_reason else {}),
        }, sink=RESULT_SINK)
        with self.lock:
            if not self.sealed and self.attempts.get(step.step_id, {}).get("attempt_id") == attempt:
                self.attempts[step.step_id] = response
            self.emit("desk.step.finished", response, task_id=step.step_id)
        return response

    def finish(self, report: str | None, reason: str | None, *, truncated: bool = False) -> None:
        budget_reason = self.account.reason
        if budget_reason and budget_reason != reason:
            reason = f"{reason}. {budget_reason}" if reason else budget_reason
        summary = ""
        markdown = None
        checked_count = proposed_count = derived_count = 0
        citations = []
        current = _current_attempts(self.attempts)
        missing = [key for key, step in self.steps.items()
                   if step.required and current.get(key, {}).get("status") != "complete"]
        no_contribution = bool(self.steps) and not any(row["status"] == "complete" for row in current.values())
        if no_contribution and not missing and not reason:
            reason = "No specialist completed a delegated step"
        if reason is None and any(
            self.attempts.get(key, {}).get("finish_reason") in PARTIAL_FINISH_REASONS for key in missing
        ):
            reason = "Required research output truncated"
        if getattr(self, "lead_handoff_error", None):
            truncated = True
            reason = reason or self.lead_handoff_error
        status = "failed"
        if report and not self.stop.is_set():
            chinese = self.playbook.language.casefold() == "zh-cn"
            labels = {key: pair.get("zh-cn" if chinese else "en", pair["en"])
                      for key, pair in self.config["report_labels"].items()}
            try:
                presented = self.capture.report_presentation()
                raw_report = redact_text(report)
                evidence = self.capture.records()
                intervals = {key: item[0] for key, item in self.capture.market_inputs(tuple(evidence.values())).items()}
                pairs = _close_pairs(evidence, presented, intervals, window=self.close_window)
                calculated = render_requested_rates(raw_report, self.playbook.goal, pairs)
                checked = verify_markdown(
                    calculated, evidence, presented=presented, market_intervals=intervals, window=self.close_window,
                    decision_sections=self.playbook.decision_sections,
                )
                _atomic_write_json(self.directory / "lead-verification.json", {
                    "raw_report": raw_report, "decision_sections": self.playbook.decision_sections,
                    **({"calculated_report": calculated} if calculated != raw_report else {}),
                    **({"close_window": " through ".join(map(str, self.close_window))} if self.close_window else {}),
                    "market_intervals": intervals,
                    "presented": {key: sorted(fields, key=repr) for key, fields in presented.items()},
                    "paragraphs": [asdict(block) for block in checked.paragraphs if block.unverified],
                })
                checked_count = checked.unverified_count
                proposed_count = checked.proposed_count
                derived_count = checked.derived_count
                markdown = render_markdown(checked, labels=labels, chinese=chinese, citations=citations)
            except (OSError, ValueError, TypeError, RecursionError):
                _LOG.warning("Desk report verification failed", exc_info=True)
                # Keep HTML escaping and withhold citations if verification is unavailable.
                citations.clear()
                checked = verify_markdown(redact_text(report), {}, decision_sections=self.playbook.decision_sections)
                checked_count = max(1, checked.unverified_count)
                proposed_count = checked.proposed_count
                derived_count = 0
                markdown = render_markdown(checked, labels=labels, chinese=chinese)
                reason = f"{reason}. Evidence verification unavailable" if reason else "Evidence verification unavailable"
            gaps = missing
            if no_contribution and not missing:
                gaps = [labels["no_contribution"]]
            if gaps:
                markdown += f"\n\n## {labels['gaps']}\n\n" + "\n".join(
                    f"- {_literal(' '.join(redact_text(key).split()))}" for key in gaps
                )
            status = "partial" if missing or no_contribution or truncated else "complete"
            summary = next((line.strip() for line in markdown.splitlines()
                            if line.strip() and not line.lstrip().startswith(("#", ">"))), "")[:400]
        usage = self.account.usage()
        self.run.status = (RunStatus.completed if status != "failed" else
                           RunStatus.cancelled if self.stop.is_set() else RunStatus.failed)
        self.run.report_is_partial = status != "complete"
        self.run.completed_at = _now()
        self.run.total_input_tokens = usage["input_tokens"]
        self.run.total_output_tokens = usage["output_tokens"]
        self.run.cache_read_tokens = usage["cache_read_tokens"]
        self.run.cache_creation_tokens = usage["cache_creation_tokens"]
        self.run.token_source = "unavailable" if usage["unavailable_requests"] else "provider" if usage["requests"] else None
        staged = {
            "report_markdown": markdown, "status": status, "summary": summary, "unverified_count": checked_count,
            "missing_steps": missing, "error": redact_text(reason) if reason else None, "citations": citations,
            "proposed_count": proposed_count, "derived_count": derived_count, "completed_at": self.run.completed_at,
        }
        _atomic_write_json(self.directory / _RESULT, staged)
        title = redact_text(self.playbook.title)
        result = {}

        def finalize(committed: SwarmRun) -> None:
            result.update(self.store._finalize_desk_lead(committed, self.directory, title, staged))

        self.store.update_run(self.run, finalize=finalize)
        self._notify(SwarmEvent(
            type="desk.finished", timestamp=self.run.completed_at,
            data={"run_id": self.run.id, "title": title, **result},
        ))


class _DelegateTool(BaseTool):
    # Identical arguments can refer to a revised upstream answer. Each dispatch
    # still passes dependency validation and reserves a fresh share of the run.
    repeatable = True
    description = (
        "Run playbook steps in dependency order with independent steps in parallel. Return statuses and evidence IDs."
    )
    is_readonly = False
    parameters = {
        "type": "object",
        "properties": {
            "steps": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                      "description": "Distinct step IDs from the playbook."},
            "blind": {"type": "boolean", "description": "Required for the playbook's blind groups."},
            "step_budgets": {"type": "object", "description": "Optional ceilings indexed by step ID.",
                             "additionalProperties": {"type": "object", "properties": {
                                 "tokens": {"type": "integer", "minimum": 1},
                                 "requests": {"type": "integer", "minimum": 1},
                                 "seconds": {"type": "number", "exclusiveMinimum": 0}}}},
            "share_daily_closes": {
                "type": "boolean",
                "description": "Pass verified daily pairs from completed direct parents in this non-blind batch only.",
            },
            "shared_evidence": {"type": "array", "items": {"type": "string"},
                                "description": "Short evidence IDs shared with each agent."},
            "budget": {"type": "object", "description": "Optional ceilings for each child in the batch.",
                       "properties": {"tokens": {"type": "integer", "minimum": 1},
                                      "requests": {"type": "integer", "minimum": 1},
                                      "seconds": {"type": "number", "exclusiveMinimum": 0}}},
        },
        "required": ["steps"],
    }

    def __init__(self, run: _LeadRun) -> None:
        self.name = "delegate"
        self._run = run

    def execute(self, **kwargs: Any) -> str:
        """Delegate the requested batch without exposing the lead conversation."""
        ids = kwargs.get("steps")
        evidence_ids = kwargs.get("shared_evidence", [])
        blind = kwargs.get("blind", False)
        share = kwargs.get("share_daily_closes", False)
        if (not isinstance(ids, list) or not all(isinstance(key, str) for key in ids)
                or not isinstance(evidence_ids, list) or not all(isinstance(key, str) for key in evidence_ids)
                or type(blind) is not bool or type(share) is not bool):
            return json.dumps({"status": "error", "error": "Invalid delegate arguments"})
        try:
            budget = Allocation(**kwargs.get("budget", {}))
            overrides = kwargs.get("step_budgets", {})
            if not isinstance(overrides, dict) or overrides.keys() - set(ids):
                raise ValueError("step_budgets must refer to the requested steps")
            budgets = {key: _limit(budget, Allocation(**overrides.get(key, {}))) for key in ids}
            results = self._run.delegate(ids, blind, evidence_ids, budgets, share)
            from .handoffs import deliver_lead_handoffs

            report_files = deliver_lead_handoffs(self._run)
        except (TypeError, ValueError) as exc:
            return json.dumps({"status": "error", "error": redact_text(exc)})
        records = self._run.capture.records()
        keys = dict.fromkeys(
            key for result in results for key in (result["answer_id"], *result["evidence_ids"]) if key in records
        )
        selected = {key: records[key] for key in keys}

        with self._run.lock:
            current = _current_attempts(self._run.attempts)
        refresh = [key for key, row in current.items() if row.get("needs_review")]
        continuation = self._run._follow_up_batch() if blind else ()
        if not blind and not refresh:
            # A lead can stop after collecting the optional analysts' answers.
            # Surface only untouched mandatory successors with every input ready.
            continuation = tuple(
                step.step_id for step in self._run.steps.values()
                if step.required and not step.blind_group and step.step_id not in current
                and step.after and any(parent in ids for parent in step.after)
                and all(current.get(parent, {}).get("status") == "complete" for parent in step.after)
            )
        debate_complete = self._run._opening_group() and self._run._ready_to_write()
        # Full input bindings belong in the journal. The lead needs the action, not opaque UUIDs.
        results = [{key: value for key, value in row.items() if key != "input_attempts"} for row in results]

        from src.projects.research_hooks import desk_case
        valuation = desk_case(self._run) if not continuation and not refresh else {}

        def encode(reply_chars: int) -> str:
            catalog = evidence_catalog(selected, reply_chars=reply_chars)
            payload = {"status": "ok", "results": results, "evidence_catalog": catalog}
            if valuation:
                payload["thesis_valuation"] = valuation
            if changes := getattr(self._run, "changes", None):
                payload["workflow_changes"] = changes
            if report_files:
                payload["files"] = report_files
            if selected_inputs := getattr(self._run, "lead_handoff_evidence", None):
                payload["selected_inputs"] = evidence_catalog(selected_inputs, reply_chars=reply_chars)
            if continuation and continuation == self._run._opening_group():
                payload["retry_opening"] = {"steps": continuation, "blind": True, "shared_evidence": []}
            elif continuation:
                payload["next_batch"] = continuation
            elif debate_complete:
                payload["report_guidance"] = (
                    "Review is complete. Reconcile the two strongest opposing claims in the user's scope. "
                    "Cite the underlying source, date and unit beside each material claim. "
                    "Do not repeat checklist diagnostics in each section. " + _DEBATE_SCOPE
                )
            if refresh:
                payload["repeat_after_input_change"] = refresh
            return json.dumps(payload, ensure_ascii=False)

        result = encode(self._run.lead_config["handoff_chars"])
        return result if len(result) <= TOOL_RESULT_LIMIT else encode(0)
