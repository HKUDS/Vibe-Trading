"""Run an isolated Desk playbook through a lead agent and one level of delegates."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from math import inf
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import yaml

from src.agent.runtime import AgentRuntime
from src.agent.tools import BaseTool
from src.config.accessor import get_env_config, get_env_value
from src.product.identity.ledger import agent_authored_request
from src.product.resources.memory import WorkspaceMemory
from src.product.tool_policy import ToolPolicy
from src.providers.settings import resolve_config
from src.swarm.models import RunStatus, SwarmEvent, SwarmRun
from src.swarm.node import NodeStop
from src.swarm.store import SwarmStore, swarm_runs_root
from src.tools import build_swarm_registry
from src.tools.background_tools import BackgroundScope, get_background_manager
from src.tools.load_skill_tool import LoadSkillTool
from src.tools.redaction import RESULT_SINK, redact_payload, redact_text
from src.tools.spawn_agent_tool import child_exclusion

from .contracts import DEFAULT_BUDGET_PROFILE, Allocation, EvidenceKind, EvidenceRecord, RoleCard, RoleMode
from .definitions import _effective, _find_mode, load_role_card
from .evidence_capture import (
    EvidenceCapture, FrozenReplay, _CaptureTool, _ReadEvidenceTool, capture_registry, evidence_catalog,
)
from .lead_budget import DeskModel, RunAccounting, RunBudget
from .lead_compute import ComputeTool
from .ledger import FileEvidenceLedger, _atomic_write_json, _json_value
from .markdown import _literal, render_markdown, verify_markdown
from .nodes import COMPUTE_TOOLS, _RESEARCH_MODULES

if TYPE_CHECKING:
    from .playbook import Playbook, PlaybookStep

__all__ = ["DeskRunView", "FrozenReplay", "RunBudget", "cancel_desk_run", "read_desk_run", "start_desk_run"]
_LOG = logging.getLogger(__name__)
_CONFIG = Path(__file__).with_name("desk.yaml")
_LEAD_CONFIG = Path(__file__).with_name("lead.yaml")
_METADATA = "lead.json"
_RESULT = "lead-result.json"
_USAGE = "lead-usage.json"
_REPORT = "lead-report.md"
_WORKSPACES = "nodes"
_EVIDENCE_GUIDE = (
    "Cite independent tool results using their [E<n>] labels in the same paragraph. "
    "Place {E<n>:field.path} immediately after a number to bind it to that field. "
    "Never create a citation label. State unavailable data as a gap. Report backtest statistics only with a receipt. "
    "Keep decision values in '## Suggested values' (zh-CN: '## 建议值'). "
    "Use one line per value, e.g. '- position: 5 % NAV', '- target: 100 USD', "
    "'- stop: 90 USD', '- score: 7 /10', or '- probability: 40 %'."
)
_READ_GUIDE = (
    "Catalog entries are references. Use read_evidence(ids=[...], fields=[...]) to retrieve the underlying "
    "records before citing numeric values. Omit fields to read a delegate's answer. "
    "Cite original research or computation IDs for factual claims."
)


def _configured_tokens(key: str, default: int | None) -> int | None:
    raw = get_env_value(key)
    try:
        value = int(raw) if raw else default
    except ValueError:
        raise ValueError(f"Invalid Desk token setting: {key}") from None
    if value is not None and (type(value) is not int or value <= 0):
        raise ValueError(f"Invalid Desk token setting: {key}")
    return value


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
        missing_steps: Required steps without a successful attempt.
        unverified_count: Figures, citations and suggestions needing verification.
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
) -> str:
    """Persist a new run and start its isolated background agent.

    Args:
        playbook: Compiled instructions and checklist.
        as_of: ISO-8601 timestamp of the frozen snapshot, if historical.
        budget: Definition budget and optional tighter spend cap.
        frozen: Trusted frozen replay bindings.
        origin_session: Session to notify of start and finish.

    Returns:
        Durable run ID, without waiting for the provider or research tools.

    Raises:
        ValueError: If the cutoff, budget or playbook step identities are invalid.
        OSError: If the run directory or initial state cannot be persisted.
    """
    cutoff = _admit_cutoff(as_of, frozen)
    steps = {step.step_id: step for step in playbook.steps}
    if len(steps) != len(playbook.steps) or any(not key or not isinstance(key, str) for key in steps):
        raise ValueError("Playbook step IDs must be non-empty and unique")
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
    lead_fraction = lead_config["lead_research_fraction"]
    share_factor = lead_config["step_share_factor"]
    if not all(type(value) in (float, int) and 0 < value <= 1 for value in (lead_fraction, share_factor)):
        raise ValueError("Invalid Desk budget allocation fraction")
    actual_ceiling = min(value for value in (ceiling, budget.actual_token_limit, budget.profile.run.tokens)
                         if value is not None)
    account = RunAccounting(budget, ceiling, report_tokens=report_tokens,
                            lead_tokens=int(actual_ceiling * lead_fraction))
    store = _store()
    run = SwarmRun(
        id=uuid4().hex, created_at=_now(), preset_name=playbook.definition_id,
        kind="desk", session_id=origin_session, prefetch_grounding=False,
    )
    directory = store.create_run(run)
    meta = {
        "title": redact_text(playbook.title), "as_of": cutoff.isoformat() if cutoff else None,
        "definition_id": run.preset_name, "revision": playbook.revision,
        "required": [step.step_id for step in steps.values() if step.required],
    }
    try:
        _atomic_write_json(directory / _METADATA, meta)
        _atomic_write_json(directory / _USAGE, account.usage())
        worker = _LeadRun(store, run, directory, playbook, steps, cutoff, frozen, budget, account, config, lead_config)
        worker.emit("desk.started", {"title": meta["title"], "status": "pending", "as_of": meta["as_of"]})
    except (OSError, ValueError):
        run.status = RunStatus.failed
        run.report_is_partial = True
        run.completed_at = _now()
        store.update_run(run)
        raise
    # A real run owns the process until it has persisted a terminal state. In a
    # standalone CLI process this also prevents silently losing submitted work.
    try:
        Thread(target=worker.execute, name=f"desk-lead-{run.id}", daemon=False).start()
    except RuntimeError:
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
    return store.request_cancel(run_id)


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
    run = store.load_run(run_id) if meta else None
    if run is None:
        raise LookupError(f"Unknown Desk run: {run_id}")
    run, recovery = store.project_run(run)
    terminal = run.status not in (RunStatus.pending, RunStatus.running)
    result = _load_object(directory / _RESULT) if terminal else {}
    report = (directory / _REPORT).read_text(encoding="utf-8") if run.status is RunStatus.completed else None
    attempts = {}
    for event in store.read_events(run_id):
        if event.type in {"desk.step.started", "desk.step.finished"}:
            attempts[event.data["attempt_id"]] = event.data
    required = set(meta["required"])
    succeeded = {attempt["step_id"] for attempt in attempts.values() if attempt["status"] == "complete"}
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
    )


def _ledger(directory: Path, cutoff: datetime | None, grants: dict[str, bool] | None = None) -> FileEvidenceLedger:
    return FileEvidenceLedger(
        directory / "desk", as_of=cutoff or datetime.max.replace(tzinfo=timezone.utc),
        node_grants={"lead": True} if grants is None else grants, enforce_row_cutoff=cutoff is not None,
    )


def _role_tools(card: RoleCard, mode: RoleMode | None) -> set[str]:
    needs = _effective(card, mode, "data_requirements")
    return {need.tool_name for need in needs if need.tool_name} & _RESEARCH_MODULES.keys()


def _limit(base: Allocation, override: Allocation | None) -> Allocation:
    values = {}
    for name in ("tokens", "requests", "seconds"):
        limits = [getattr(item, name) for item in (base, override) if item is not None and getattr(item, name) is not None]
        values[name] = min(limits) if limits else None
    return Allocation(**values)


class _LeadRun:
    def __init__(
        self, store, run, directory, playbook, steps, cutoff, frozen, budget, account, config, lead_config,
    ) -> None:
        self.store = store
        self.run = run
        self.directory = directory
        self.playbook = playbook
        self.steps = steps
        self.cutoff = cutoff
        self.frozen = frozen
        self.budget = budget
        self.account = account
        self.config = config
        self.lead_config = lead_config
        grants = {"lead": True}
        self.capture = EvidenceCapture(_ledger(directory, cutoff, grants), grants)
        self.stop = Event()
        self.finished = Event()
        self.lock = Lock()
        self.attempts: dict[str, dict] = {}
        self.roles: dict[str, tuple[RoleCard, RoleMode | None]] = {}
        self.role_errors: dict[str, str] = {}

    def emit(self, name: str, data: dict, *, task_id: str | None = None) -> None:
        event = SwarmEvent(
            type=name, task_id=task_id, data=redact_payload({"run_id": self.run.id, **data}, sink=RESULT_SINK),
            timestamp=_now(),
        )
        try:
            _notify_session(self.run.session_id, event)
        except Exception:
            _LOG.warning("Desk session event delivery failed", exc_info=True)
        self.store.append_event(self.run.id, event)

    def watch(self) -> None:
        interval = get_env_config().swarm.swarm_heartbeat_interval_s
        heartbeat = monotonic() + interval
        while not self.finished.wait(min(interval, 0.2)):
            if self.store.cancel_requested(self.run.id):
                self.stop.set()
            if monotonic() >= heartbeat:
                self.emit("heartbeat", {"phase": "desk"})
                heartbeat = monotonic() + interval

    def execute(self) -> None:
        report = None
        reason = None
        watcher = Thread(target=self.watch, name=f"desk-watch-{self.run.id}", daemon=True)
        watcher.start()
        try:
            self.run.status = RunStatus.running
            self.store.update_run(self.run)
            if self.store.cancel_requested(self.run.id):
                self.stop.set()
                return
            self.snapshot = resolve_config()
            self.run.provider = self.snapshot.provider
            self.run.model = self.snapshot.model
            policy = ToolPolicy.from_config(get_env_config())
            role_names = set()
            extra_tools = set()
            cards: dict[str, RoleCard] = {}
            for step in self.steps.values():
                try:
                    if step.role_id not in cards:
                        cards[step.role_id] = load_role_card(step.role_id)
                    card = cards[step.role_id]
                    mode = _find_mode(card, step.mode, f"step {step.step_id}")
                except (ValueError, OSError) as exc:
                    self.role_errors[step.step_id] = redact_text(exc)
                    continue
                self.roles[step.step_id] = card, mode
                role_names |= _role_tools(card, mode)
                if _effective(card, mode, "requires_compute"):
                    extra_tools.update(COMPUTE_TOOLS)
            names = role_names | {"search_symbol", "read_file", "get_market_data"}
            if self.frozen is not None:
                names &= self.frozen.handlers.keys() | {"read_file"}
            self.registry = build_swarm_registry(sorted(names | extra_tools), policy=policy, include_shell_tools=False)
            limit = Allocation(tokens=self.account.lead_tokens, requests=self.budget.profile.run.requests)
            stop = NodeStop(self.stop, max(0, self.account.deadline - monotonic()))
            work = self.directory / _WORKSPACES / "lead"
            work.mkdir(parents=True)
            system = self._lead_instructions()
            result, model = self._agent("lead", work, names, stop, limit, system, self.playbook.goal)
            report = str(result.get("content") or "").strip()
            if result.get("status") != "success" or result.get("degraded"):
                reason = model.reason or str(result.get("reason") or "Lead did not finish")
            elif model.used_report_reserve:
                reason = "Research budget reached; delivered with the protected report reserve"
        except Exception as exc:
            reason = f"{type(exc).__name__}: {redact_text(exc)}"
            _LOG.warning("Desk lead failed for %s: %s", self.run.id, reason)
        finally:
            self.account.close()
            self.finished.set()
            watcher.join()
            self.finish(report, reason)

    def _lead_instructions(self) -> str:
        handoff = {"objective": self.playbook.goal, "language": self.playbook.language, "steps": [
            {
                "step_id": step.step_id, "role_id": step.role_id,
                "required": step.required, "mode": step.mode, "after": step.after, "parallel_group": step.parallel_group,
                "blind_group": step.blind_group,
            } for step in self.steps.values()
        ], "report_sections": self.playbook.report_sections}
        return (
            "You are the lead of an isolated research desk. Return a final Markdown report. "
            "Start by assigning the required steps through delegate using their step IDs. "
            "Use delegate to complete all required steps; work you do yourself is limited to synthesis "
            "and filling gaps after receiving child results. An empty shared_evidence list is valid: "
            "delegate the opening assignments immediately so each child can retrieve its own evidence. "
            "Run compatible steps in one batch and follow the prerequisite order. "
            "Do not request optional steps until required steps are complete. Steps with the same blind_group must be "
            "submitted together with blind=true. Follow the returned task statuses. "
            "If there are no required steps, delegate relevant optional steps before doing your own research. "
            "Use the catalogs to dispatch the next required steps before collecting more data yourself, "
            "even when earlier answers are partial. Forward only relevant E IDs. "
            "Once required steps finish, read the chair's answer and selected sources in as few rounds as possible. "
            "Avoid excessive repeated lookups. Put missing evidence in an Evidence gaps (zh-CN: 证据缺口) section. "
            f"Read delegate answers and selected evidence via their catalog IDs. {_READ_GUIDE}\n\n"
            f"As of: {self.cutoff.isoformat() if self.cutoff else 'live'}.\n{_EVIDENCE_GUIDE}\n\n"
            f"Playbook:\n{json.dumps(handoff, ensure_ascii=False)}"
        )

    def _agent(self, owner, work, names, stop, limit, instructions, prompt, *, card=None, mode=None, step_tokens=None):
        is_lead = owner == "lead"
        kind = "report" if is_lead else "role"
        output = self.config["default_model_budgets"][kind]["output_tokens"]
        output = self.config.get("model_budgets", {}).get(self.snapshot.provider, {}).get(
            self.snapshot.model, {},
        ).get(kind, {}).get("output_tokens", output)
        model = DeskModel(
            self.registry.policy, self.snapshot, self.account, owner, limit, output, stop,
            lambda usage: self._record_usage(owner, usage),
            evidence_label=lambda call_id: self.capture.evidence_id_for_call(owner, call_id),
            present=lambda messages: self.capture.record_presentation(owner, messages),
            final_instructions=(
                f"Write the final Markdown report in {self.playbook.language}, with sections "
                f"{', '.join(self.playbook.report_sections)}. {_EVIDENCE_GUIDE} "
                "Use only the available research below, and explicitly state evidence gaps and incomplete work."
            ) if is_lead else None,
            step_tokens=step_tokens,
        )
        registry = capture_registry(
            self.registry, work, names, owner=owner, capture=self.capture, frozen=self.frozen,
            observations=set(_RESEARCH_MODULES), stopped=stop.is_set, tools_blocked=model.tools_blocked,
            read_root=self.directory if is_lead else None,
        )
        if not registry.policy.denies("read_evidence"):
            registry.register(_ReadEvidenceTool(owner, self.capture, lambda: stop.is_set() or model.tools_blocked()))
        skills = _effective(card, mode, "skills") if card else ()
        if skills and not registry.policy.denies("load_skill"):
            registry.register(_CaptureTool(
                LoadSkillTool(allowed_skills=frozenset(skills)), work, owner=owner,
                capture=self.capture, frozen=None, observation=False, stopped=stop.is_set,
                tools_blocked=model.tools_blocked,
            ))
        if card and _effective(card, mode, "requires_compute"):
            for name in COMPUTE_TOOLS:
                tool = self.registry.get(name)
                if tool is not None and not registry.policy.denies(name) and child_exclusion(tool) is None:
                    registry.register(ComputeTool(
                        tool, work, owner=owner, capture=self.capture, registry=self.registry,
                        stopped=stop.is_set, tools_blocked=model.tools_blocked,
                    ))
        if is_lead:
            # A paid Lead turn may cross its soft allowance while returning a
            # delegation. That handoff spends the child's separately admitted
            # share. Keep the global gate in place without reopening Lead tools.
            registry.register(_CaptureTool(
                _DelegateTool(self), work, owner=owner, capture=self.capture, frozen=None, observation=False,
                stopped=stop.is_set, tools_blocked=lambda: self.account.phase() != "research",
            ))
        tuning = get_env_config().agent_tuning
        iterations = tuning.vibe_trading_agent_max_iterations if is_lead else tuning.subagent_max_iter
        runtime = AgentRuntime(
            registry=registry, llm=model, memory=WorkspaceMemory(run_dir=str(work)),
            local_thread_path=work / "thread.jsonl", system_prompt=instructions,
            max_iterations=iterations, cancel_event=stop,
            background_manager=get_background_manager().for_scope(BackgroundScope(owner_id=f"desk:{self.run.id}:{owner}")),
        )
        with agent_authored_request():
            result = runtime.run(prompt)
        return result, model

    def _record_usage(self, owner: str, usage: dict) -> None:
        with self.lock:
            _atomic_write_json(self.directory / _USAGE, self.account.usage())
            if owner != "lead":
                self.emit("desk.subagent.usage", {"attempt_id": owner, **usage})

    def delegate(self, ids: list[str], blind: bool, evidence_ids: list[str], budgets: Mapping[str, Allocation]) -> list[dict]:
        if not ids or len(set(ids)) != len(ids) or not all(key in self.steps for key in ids):
            raise ValueError("delegate requires distinct playbook step IDs")
        steps = [self.steps[key] for key in ids]
        groups = {step.blind_group for step in steps if step.blind_group is not None}
        if groups:
            if not blind or len(groups) != 1 or set(ids) != {
                step.step_id for step in self.steps.values() if step.blind_group in groups
            }:
                raise ValueError("Submit the complete blind group together with blind=true")
        with self.lock:
            previous = dict(self.attempts)
        required = {
            key for key, step in self.steps.items() if step.required and previous.get(key, {}).get("status") != "complete"
        }
        if required and any(not step.required for step in steps):
            raise ValueError("Complete the required steps before using the remaining budget on optional steps")
        evidence = self.capture.records()
        permitted = {
            key for key in self.capture.ids("lead") if key in evidence and evidence[key].kind is EvidenceKind.OBSERVATION
        } if blind else evidence.keys()
        if not set(evidence_ids) <= (evidence.keys() & permitted):
            raise ValueError("Shared evidence is unavailable for this batch")
        shared = {key: evidence[key] for key in dict.fromkeys(evidence_ids)}
        # Both the previous results and the shared evidence are snapshotted
        # before any child starts, so a fast peer cannot leak into an opening.
        attempts = tuple(uuid4().hex for _ in steps)
        remaining = len(required | set(ids)) if required else sum(
            key in ids or previous.get(key, {}).get("status") != "complete" for key in self.steps
        )
        shares = self.account.reserve_steps(
            attempts, remaining=remaining, factor=self.lead_config["step_share_factor"],
            minimum=min(self.lead_config["min_step_tokens"], self.account.report_tokens // 2),
            report_on_shortfall=bool(required),
        )
        if not shares:
            action = "use the protected report reserve" if self.account.phase() == "report" else "continue with available work"
            raise ValueError(f"Desk research budget cannot fund this batch; {action}")
        max_workers = max(1, get_env_config().swarm.swarm_max_workers)
        try:
            with ThreadPoolExecutor(max_workers=min(len(steps), max_workers), thread_name_prefix="desk-delegate") as workers:
                futures = [workers.submit(self._child, attempt, step, blind, shared, previous, budgets[step.step_id],
                                          shares[attempt])
                           for step, attempt in zip(steps, attempts)]
                return [future.result() for future in futures]
        finally:
            self.account.release_batch(attempts)

    def _child(
        self, attempt: str, step: PlaybookStep, blind: bool, shared: Mapping, previous: Mapping, budget: Allocation,
        step_tokens: int,
    ) -> dict:
        details = {"step_id": step.step_id, "role_id": step.role_id, "attempt_id": attempt, "blind": blind,
                   "token_budget": step_tokens}
        self.emit("desk.step.started", {**details, "status": "running"}, task_id=step.step_id)
        content = ""
        status = "failed"
        error = None
        try:
            if step.step_id in self.role_errors:
                raise ValueError(self.role_errors[step.step_id])
            card, mode = self.roles[step.step_id]
            default = self.budget.profile.review if step.role_id == "builtin/independent_review" else self.budget.profile.role
            preferred = _limit(default, card.default_budget)
            limit = _limit(preferred, budget)
            seconds = min(
                limit.seconds if limit.seconds is not None else inf,
                max(0, self.account.research_deadline - monotonic()),
            )
            tuning = get_env_config().agent_tuning
            if tuning.subagent_timeout > 0:
                seconds = min(seconds, tuning.subagent_timeout)
            stop = NodeStop(self.stop, seconds)
            work = self.directory / _WORKSPACES / attempt
            work.mkdir(parents=True)
            prior = {key: previous[key]["answer_id"] for key in step.after
                     if not blind and key in previous and previous[key]["answer_id"]}
            available = self.capture.records() if prior else {}
            prior_records = {key: available[key] for key in prior.values()}
            catalog = evidence_catalog(shared)
            earlier = evidence_catalog(prior_records)
            self.capture.share(attempt, work, {item["id"]: item for item in [*catalog, *earlier]})
            inputs = {
                "objective": self.playbook.goal, "assignment": step.instruction,
                "cutoff": self.cutoff.isoformat() if self.cutoff else None,
                "shared_evidence": catalog,
                **({"earlier_steps": earlier} if earlier else {}),
            }
            system = (
                f"You are {card.name_en}. Write a concise self-contained answer in {self.playbook.language}. "
                "Prioritize the decisive evidence for this assignment and leave time to answer. "
                f"{_EVIDENCE_GUIDE} {_READ_GUIDE}"
            )
            result, model = self._agent(
                attempt, work, _role_tools(card, mode) | {"read_file", "search_symbol"}, stop, limit,
                system, json.dumps(inputs, ensure_ascii=False, default=_json_value), card=card, mode=mode,
                step_tokens=step_tokens,
            )
            content = str(result.get("content") or model.last_content or "").strip()
            if stop.is_set() or model.reason is not None or result.get("degraded"):
                status = "partial"
                error = model.reason or result.get("reason") or "Child timeout, cancellation or incomplete output"
            elif result.get("status") == "success" and content:
                status = "complete"
            else:
                error = result.get("reason") or "Child did not deliver an answer"
        except Exception as exc:
            error = f"{type(exc).__name__}: {redact_text(exc)}"
        evidence_ids = self.capture.ids(attempt)
        answer = None
        if content:
            answer = self.capture.capture(
                attempt, "delegate_reply", {"symbol": step.step_id}, redact_text(content),
                observation=False, available_at=None,
            )
        response = redact_payload({
            **details, "status": status, "answer_id": answer, "reason": error, "evidence_ids": evidence_ids,
        }, sink=RESULT_SINK)
        with self.lock:
            current = self.attempts.get(step.step_id)
            if current is None or current["status"] != "complete" or status == "complete":
                self.attempts[step.step_id] = response
        self.emit("desk.step.finished", response, task_id=step.step_id)
        return response

    def finish(self, report: str | None, reason: str | None) -> None:
        reason = self.account.reason or reason
        summary = ""
        checked_count = 0
        missing = [key for key, step in self.steps.items() if step.required and (
            key not in self.attempts or self.attempts[key]["status"] != "complete"
        )]
        status = "failed"
        if report and not self.stop.is_set():
            chinese = self.playbook.language.casefold() == "zh-cn"
            labels = {key: pair.get("zh-cn" if chinese else "en", pair["en"])
                      for key, pair in self.config["report_labels"].items()}
            has_gaps = False
            try:
                checked = verify_markdown(
                    redact_text(report), self.capture.records(), presented=self.capture.presentations.get("lead", {}),
                )
                checked_count = checked.unverified_count
                has_gaps = checked.has_gaps
                markdown = render_markdown(checked, labels=labels, chinese=chinese)
            except (OSError, ValueError, TypeError, RecursionError):
                _LOG.warning("Desk report verification failed", exc_info=True)
                # A verification failure must not silently publish model HTML or
                # count an unchecked report as complete.
                checked_count = 1
                markdown = render_markdown(verify_markdown(redact_text(report), {}), labels=labels, chinese=chinese)
                reason = "Evidence verification unavailable"
            if missing:
                markdown += f"\n\n## {labels['gaps']}\n\n" + "\n".join(
                    f"- {_literal(' '.join(redact_text(key).split()))}" for key in missing
                )
            unresolved = any(item["status"] != "complete" for item in self.attempts.values())
            status = "partial" if (
                missing or checked_count or has_gaps or unresolved or reason or self.account.reason
            ) else "complete"
            # The report body is committed by the Store's cancelled/completed
            # verdict. The old finalize callback expects a DAG report node.
            self.store._atomic_write(self.directory / _REPORT, markdown)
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
        result = {
            "status": status, "summary": summary, "unverified_count": checked_count,
            "missing_steps": missing, "error": redact_text(reason) if reason else None,
        }
        _atomic_write_json(self.directory / _RESULT, result)
        self.store.update_run(self.run)
        if self.run.status is not RunStatus.completed:
            (self.directory / _REPORT).unlink(missing_ok=True)
            result.update(status="failed", summary="", unverified_count=0)
            if self.run.status is RunStatus.cancelled:
                result["error"] = "Desk run cancelled"
            _atomic_write_json(self.directory / _RESULT, result)
        self.emit("desk.finished", {"title": redact_text(self.playbook.title), **result})


class _DelegateTool(BaseTool):
    description = "Run a parallel batch of playbook steps and return statuses and evidence catalog references."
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
        if (not isinstance(ids, list) or not all(isinstance(key, str) for key in ids)
                or not isinstance(evidence_ids, list) or not all(isinstance(key, str) for key in evidence_ids)
                or type(blind) is not bool):
            return json.dumps({"status": "error", "error": "Invalid delegate arguments"})
        try:
            budget = Allocation(**kwargs.get("budget", {}))
            overrides = kwargs.get("step_budgets", {})
            if not isinstance(overrides, dict) or overrides.keys() - set(ids):
                raise ValueError("step_budgets must refer to the requested steps")
            budgets = {key: _limit(budget, Allocation(**overrides.get(key, {}))) for key in ids}
            results = self._run.delegate(ids, blind, evidence_ids, budgets)
        except (TypeError, ValueError) as exc:
            return json.dumps({"status": "error", "error": redact_text(exc)})
        records = self._run.capture.records()
        keys = dict.fromkeys(
            key for result in results for key in (result["answer_id"], *result["evidence_ids"]) if key in records
        )
        catalog = evidence_catalog({key: records[key] for key in keys})
        return json.dumps({"status": "ok", "results": results, "evidence_catalog": catalog},
                          ensure_ascii=False, separators=(",", ":"))
