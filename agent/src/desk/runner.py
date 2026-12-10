"""Run a compiled Desk graph using the shared Swarm storage and event protocol."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from concurrent.futures import Future, wait
from contextvars import Context, copy_context
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from hashlib import sha256
from math import inf
from threading import Event, Lock, Thread
from time import monotonic
from types import MappingProxyType
from typing import TYPE_CHECKING, TypeVar
from uuid import uuid4

from src.config.accessor import get_env_config
from src.kernel.contracts import LLMResponse
from src.product.usage import _normalize_llm_usage
from src.providers.llm import uses_responses_api
from src.providers.session_context import bind_llm_session_id, reset_llm_session_id
from src.swarm.models import (
    RunStatus, SwarmAgentSpec, SwarmEvent, SwarmRun, SwarmTask, TaskStatus,
    public_model_metadata, public_provider_metadata, public_reasoning_effort,
)
from src.swarm.node import UsageMeasure
from src.swarm.runtime import _RunUsage, register_active_run, unregister_active_run
from src.swarm.store import SwarmStore
from src.swarm.task_store import topological_layers

from .budget import BudgetPool
from .contracts import (
    DEFAULT_BUDGET_PROFILE,
    DEFAULT_DEBATE_ROUNDS,
    Allocation,
    ArtifactRef,
    BudgetProfile,
    Claim,
    DataRequirement,
    DebateOutcome,
    DebateSpeech,
    DeskDefinition,
    DeskNode,
    EvidenceKind,
    EvidenceProjection,
    EvidenceRecord,
    NodeGap,
    NodeKind,
    NodeResult,
    NodeStatus,
    RefetchRequest,
    RoleCard,
    RoleMode,
    UsageRecord,
    validate_definition,
)
from .debate import run_debate
from .definitions import load_role_card
from .ledger import FileEvidenceLedger, _atomic_write_json, _digest, _json_value, evidence_content_hash
from .model_client import ProviderModelClient
from .nodes import CitedText, ModelClient, ModelRequest, ModelResponse, build_prompt, model_tools, research_tools
from .refetch import DEFAULT_REFETCH_LIMITS, RefetchController, RefetchLimits

if TYPE_CHECKING:
    from src.agent.tools import ToolRegistry

InitialFetcher = Callable[
    [DataRequirement, Mapping[str, str], datetime, frozenset[str]], tuple[EvidenceRecord, ...] | None,
]
RefetchFetcher = Callable[[RefetchRequest, frozenset[str]], tuple[EvidenceRecord, ...]]
_T = TypeVar("_T")
_LOG = logging.getLogger(__name__)
_POLL_SECONDS = 0.1


class _Cancelled(Exception):
    pass


class _BudgetExhausted(Exception):
    pass


@dataclass(slots=True)
class _Step:
    outputs: dict[str, CitedText] = field(default_factory=dict)
    claims: tuple[Claim, ...] = ()
    gaps: list[NodeGap] = field(default_factory=list)
    snapshot_id: str | None = None
    debate: DebateOutcome | None = None
    budget_exhausted: bool = False


@dataclass(frozen=True, slots=True)
class _Speaker:
    complete: Callable[..., DebateSpeech]
    context: Context = field(default_factory=copy_context)

    def speak(self, **kwargs) -> DebateSpeech:
        return self.context.copy().run(self.complete, **kwargs)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mode(card: RoleCard | None, name: str | None) -> RoleMode | None:
    if card is None or name is None:
        return None
    for mode in card.modes:
        if mode.name == name:
            return mode
    raise ValueError(f"Unknown pinned mode {name!r} on {card.role_id}")


def _overlay(base: Allocation, override: Allocation | None) -> Allocation:
    if override is None:
        return base
    return replace(base, **{name: value for name, value in asdict(override).items() if value is not None})


def _claims(claims: tuple[Claim, ...], visible: set[str]) -> tuple[Claim, ...]:
    if len({claim.claim_id for claim in claims}) != len(claims):
        raise ValueError("duplicate claim ID")
    for claim in claims:
        if not claim.evidence_ids:
            raise ValueError("claim requires evidence")
        CitedText(text=claim.text, evidence_ids=claim.evidence_ids).checked(visible)
        CitedText(text=claim.reversal_condition, evidence_ids=claim.evidence_ids).checked(visible)
    return claims


def run_desk(
    definition: DeskDefinition,
    *,
    variables: Mapping[str, str],
    store: SwarmStore,
    registry: ToolRegistry,
    initial_fetch: InitialFetcher,
    refetch_fetch: RefetchFetcher,
    model_client: ModelClient,
    profile: BudgetProfile = DEFAULT_BUDGET_PROFILE,
    refetch_limits: RefetchLimits = DEFAULT_REFETCH_LIMITS,
    session_id: str | None = None,
    preset_name: str | None = None,
    preview: bool = True,
    background: bool = False,
    live_callback: Callable[[SwarmEvent], None] | None = None,
    record_usage: Callable[[dict], None] | None = None,
) -> SwarmRun:
    """Execute a Desk run and publish its streamed state to disk.

    Args:
        definition: Compiled graph and pinned role references.
        variables: Resolved string inputs for the template.
        store: Shared Swarm run storage.
        registry: Currently authorized local tools and deny policy.
        initial_fetch: Collect one union need from run inputs. None indicates
            that selecting the evidence requires a subsequent node result.
        refetch_fetch: Fetch evidence for an admitted late selector.
        model_client: Adapter that estimates and executes model submissions.
        profile: Run and node-class budget limits.
        refetch_limits: Limits on late collection requests and results.
        session_id: Optional owning session for indexed cancellation.
        preset_name: Name supplied to the compatibility entry point.
        preview: Preview marker pinned to this run when it starts.
        background: Return a pending snapshot after starting the coordinator thread.
        live_callback: Optional receiver for events after persistence.
        record_usage: Optional sink for provider usage charged to the parent turn.

    Returns:
        The persisted pending or terminal snapshot, depending on background.

    Raises:
        ValueError: If the definition, the pinned roles, inputs, or budget are invalid.
        OSError: If the run cannot be persisted.
    """
    execution = _Execution(
        validate_definition(definition), variables, store, registry, initial_fetch, refetch_fetch,
        model_client, profile, refetch_limits, session_id, preset_name, preview,
        live_callback, record_usage,
    )
    return execution.start(background=background)


class _Execution:
    def __init__(
        self, definition: DeskDefinition, variables: Mapping[str, str], store: SwarmStore,
        registry: ToolRegistry, initial_fetch: InitialFetcher, refetch_fetch: RefetchFetcher,
        model_client: ModelClient, profile: BudgetProfile, refetch_limits: RefetchLimits, session_id: str | None,
        preset_name: str | None, preview: bool, live_callback: Callable[[SwarmEvent], None] | None,
        record_usage: Callable[[dict], None] | None,
    ) -> None:
        self.definition = definition
        self.nodes = {node.node_id: node for node in definition.nodes}
        self.cards: dict[str, RoleCard | None] = {}
        pinned: dict[str, RoleCard] = {}
        for node in definition.nodes:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", node.node_id):
                raise ValueError(f"Invalid Desk node ID {node.node_id!r}")
            card = None
            if node.role_ref is not None:
                role_id = node.role_ref.role_id
                if role_id not in pinned:
                    pinned[role_id] = load_role_card(role_id)
                card = pinned[role_id]
                if card.revision != node.role_ref.revision:
                    raise ValueError(f"Role revision changed for {role_id}")
                _mode(card, node.mode)
                for seat in node.parameters.seats:
                    _mode(card, seat.mode)
            self.cards[node.node_id] = card
        resolved = dict(variables)
        for spec in definition.variables:
            if spec.name not in resolved and spec.default is not None:
                resolved[spec.name] = str(spec.default)
            if spec.required and not resolved.get(spec.name, "").strip():
                raise ValueError(f"Missing Desk input {spec.name!r}")
        self.variables = MappingProxyType(resolved)
        self.as_of = definition.as_of or datetime.now(timezone.utc)
        self.store = store
        self.registry = registry
        self.initial_fetch = initial_fetch
        self.refetch_fetch = refetch_fetch
        self.client = model_client
        self.profile = replace(profile, run=_overlay(profile.run, definition.budget_override))
        self.pool = BudgetPool(self.profile, node_kinds={key: node.kind for key, node in self.nodes.items()})
        self.admission = Lock()
        self.accounting_finalized = False
        self.preview = preview
        self.live_callback = live_callback
        self.cancelled = Event()
        self.collect = next(node for node in definition.nodes if node.kind is NodeKind.COLLECT)
        self.report = next(node for node in definition.nodes if node.kind is NodeKind.REPORT)
        self.results: dict[str, NodeResult] = {}
        self.deferred: dict[tuple[str, str | None], DataRequirement] = {}
        self.bindings = defaultdict(list)
        predecessors = defaultdict(list)
        for edge in definition.edges:
            if edge.binding is None:
                predecessors[edge.target].append(edge.source)
            else:
                self.bindings[edge.target].append(edge)

        tasks = []
        agents = []
        for node in definition.nodes:
            card = self.cards[node.node_id]
            tools = (
                sorted(self._research_domain(node.node_id)) if node.kind in (NodeKind.COLLECT, NodeKind.DEBATE)
                else sorted(model_tools(node, card, _mode(card, node.mode), registry))
            )
            agents.append(SwarmAgentSpec(
                id=node.node_id, role=card.name_en if card else node.kind.value,
                system_prompt="", tools=tools, max_retries=0,
            ))
            tasks.append(SwarmTask(
                id=node.node_id, agent_id=node.node_id, prompt_template="",
                depends_on=predecessors[node.node_id], tools=tools,
            ))
        self.state = SwarmRun(
            id=uuid4().hex, preset_name=preset_name or definition.definition_id, kind="desk", created_at=_now(),
            user_vars=resolved, tasks=tasks, agents=agents, session_id=session_id, prefetch_grounding=False,
        )
        if isinstance(self.client, ProviderModelClient):
            snapshot = self.client.snapshot
            self.state.provider = public_provider_metadata(snapshot.provider)
            self.state.model = public_model_metadata(snapshot.model)
            self.state.reasoning_effort = public_reasoning_effort(snapshot.options.langchain_reasoning_effort)
            self.state.use_responses_api = uses_responses_api(
                snapshot.provider, snapshot.options.langchain_use_responses_api,
                snapshot.options.vibe_trading_deepseek_adapter,
            )
        self.usage = _RunUsage(self.state, self.store, record_usage)
        self.tasks = {task.id: task for task in self.state.tasks}
        self.run_dir = store.run_dir(self.state.id)
        self.desk_dir = self.run_dir / "desk"
        self.node_dir = self.desk_dir / "nodes"
        self.ledger = FileEvidenceLedger(self.desk_dir, as_of=self.as_of, node_grants=dict.fromkeys(self.nodes, True))
        self.refetch = RefetchController(
            self.ledger, self._fetch_late, as_of=self.as_of, limits=refetch_limits, nodes=self.nodes,
            tool_domain=self._research_domain, report_node_id=self.report.node_id,
        )

    def _research_domain(self, node_id: str) -> frozenset[str]:
        return research_tools(self.nodes[node_id], self.registry)

    def _cancel(self) -> bool:
        self.cancelled.set()
        return True

    def _check_cancel(self) -> None:
        if self.cancelled.is_set() or self.store.cancel_requested(self.state.id):
            self.cancelled.set()
            raise _Cancelled

    def _event(self, kind: str, task_id: str | None = None, **data) -> None:
        event = SwarmEvent(type=kind, task_id=task_id, agent_id=task_id, timestamp=_now(), data=data)
        self.store.append_event(self.state.id, event)
        if self.live_callback is not None:
            try:
                self.live_callback(event)
            except Exception:
                _LOG.warning("Desk live event callback failed", exc_info=True)

    def _heartbeat(self, stop: Event, interval: float) -> None:
        while not stop.wait(interval):
            self._event("run_heartbeat")

    def start(self, *, background: bool) -> SwarmRun:
        self.store.create_run(self.state)
        try:
            self.node_dir.mkdir(parents=True)
            _atomic_write_json(self.desk_dir / "definition.json", asdict(replace(self.definition, as_of=self.as_of)))
            _atomic_write_json(self.desk_dir / "run_card.json", {"preview": self.preview})
            register_active_run(self.state.id, self.state.session_id or "", self._cancel)
            if background:
                pending = self.state.model_copy(deep=True)
                context = copy_context()
                Thread(target=context.run, args=(self._run,), name=f"desk-{pending.id}", daemon=True).start()
                return pending
        except Exception:
            unregister_active_run(self.state.id)
            self.state.status = RunStatus.failed
            self.state.completed_at = _now()
            self.usage.persist(final=True)
            raise
        return self._run()

    def _run(self) -> SwarmRun:
        session_token = bind_llm_session_id(self.state.session_id) if self.state.session_id is not None else None
        try:
            return self._execute()
        finally:
            if session_token is not None:
                reset_llm_session_id(session_token)

    def _execute(self) -> SwarmRun:
        stop_heartbeat = Event()
        heartbeat = None
        try:
            self.state.status = RunStatus.running
            self.usage.persist()
            self._event("run_started", preset=self.state.preset_name, kind_name=self.state.kind, preview=self.preview)
            interval = get_env_config().swarm.swarm_heartbeat_interval_s
            if interval > 0:
                heartbeat = Thread(
                    target=copy_context().run, args=(self._heartbeat, stop_heartbeat, interval), daemon=True,
                )
                heartbeat.start()
            for index, layer in enumerate(topological_layers(self.state.tasks)):
                self._check_cancel()
                self._event("layer_started", layer=index, tasks=layer)
                for node_id in layer:
                    self._check_cancel()
                    self._run_node(self.nodes[node_id])
            self.state.status = (
                RunStatus.completed if all(result.status is NodeStatus.COMPLETE for result in self.results.values())
                else RunStatus.failed
            )
        except _Cancelled:
            self.state.status = RunStatus.cancelled
            for task in self.state.tasks:
                if task.status in {TaskStatus.pending, TaskStatus.in_progress}:
                    task.status = TaskStatus.cancelled
                    task.completed_at = _now()
                    self._event("task_cancelled", task.id, status=task.status.value)
        except Exception:
            _LOG.exception("Desk execution failed for run %s", self.state.id)
            self.state.status = RunStatus.failed
            for task in self.state.tasks:
                if task.status in {TaskStatus.pending, TaskStatus.in_progress}:
                    task.status = TaskStatus.failed
                    task.completed_at = _now()
                    task.error = "Desk could not persist or continue execution"
                    self._event("task_failed", task.id, error=task.error)
            self._event("run_error", error="Desk could not persist or continue execution")
        finally:
            stop_heartbeat.set()
            if heartbeat is not None:
                heartbeat.join()
            unregister_active_run(self.state.id)
            self.refetch.stop_pending()

        with self.admission:
            self._write_accounting()
            self.accounting_finalized = True
        self.state.completed_at = _now()
        self.state.report_is_partial = self.state.status is not RunStatus.completed
        self._event(
            "run_completed", status=self.state.status.value, report_is_partial=self.state.report_is_partial,
            final_report=self.state.final_report,
        )
        self.usage.persist(final=True)
        return self.state

    def _write_accounting(self) -> None:
        accounting = self.pool.summary()
        _atomic_write_json(self.desk_dir / "budget.summary.json", {
            "total": asdict(accounting.total),
            "settlements": [asdict(usage) for usage in accounting.settlements],
            "overruns": {key: asdict(value) for key, value in accounting.overruns.items()},
        })

    def _run_node(self, node: DeskNode) -> None:
        task = self.tasks[node.node_id]
        task.status, task.started_at = TaskStatus.in_progress, _now()
        self.usage.persist()
        self._event("task_started", task.id)
        limit = self._limit(node)
        ends = monotonic() + limit.seconds if limit.seconds is not None else inf
        deadline = min(ends, self.pool.deadline if node.kind is NodeKind.REPORT else self.pool.research_deadline)
        try:
            if node.kind is NodeKind.COLLECT:
                step = self._collect(node, deadline)
            elif node.kind is NodeKind.REPORT:
                step = self._report(node, deadline)
            else:
                step = self._research(node, deadline)
        except _BudgetExhausted:
            step = _Step(gaps=[NodeGap(reason="Research budget exhausted")], budget_exhausted=True)
        except TimeoutError:
            step = _Step(gaps=[NodeGap(reason="Node reached its deadline")], budget_exhausted=True)
        except (LookupError, PermissionError, ValueError):
            _LOG.warning("Invalid Desk inputs or result for node %s", node.node_id, exc_info=True)
            step = _Step(gaps=[NodeGap(reason="Could not validate node inputs or output")])

        if node.kind is not NodeKind.REPORT or "report_md" not in step.outputs:
            self._check_cancel()
        result = self._save_step(node, step)
        self.results[node.node_id] = result
        delivered = node.kind is NodeKind.REPORT and "report_md" in step.outputs
        task.status = TaskStatus.completed if result.status is NodeStatus.COMPLETE or delivered else TaskStatus.failed
        if step.gaps:
            task.error = "; ".join(gap.reason for gap in step.gaps)
        task.completed_at = _now()
        task.worker_iterations = sum(usage.used.requests or 0 for usage in result.usage)
        task.artifacts = list(dict.fromkeys(ref.locator.split("#", 1)[0] for ref in result.artifacts))
        if delivered:
            task.summary = self.state.final_report = step.outputs["report_md"].text
        # The report and final task status are published with the terminal run snapshot.
        if node.kind is not NodeKind.REPORT:
            self.usage.persist()
        self._event(
            f"task_{task.status.value}", task.id, status=task.status.value, iterations=task.worker_iterations,
            **({"error": task.error} if task.error else {}),
        )

    def _limit(self, node: DeskNode) -> Allocation:
        base = {
            NodeKind.COLLECT: self.profile.collect_branch, NodeKind.ROLE: self.profile.role,
            NodeKind.CHAIR: self.profile.role, NodeKind.REVIEW: self.profile.review,
            NodeKind.DEBATE: self.profile.debate, NodeKind.REPORT: self.profile.report,
        }[node.kind]
        card = self.cards[node.node_id]
        return _overlay(_overlay(base, card.default_budget if card else None), node.budget_override)

    def _bounded(self, call: Callable[[], _T], deadline: float, *, undispatched: Callable[[], None] | None = None) -> _T:
        future: Future[_T] = Future()

        def invoke() -> None:
            if not future.set_running_or_notify_cancel():
                return
            try:
                try:
                    self._check_cancel()
                    if monotonic() >= deadline:
                        raise TimeoutError
                except (_Cancelled, TimeoutError):
                    if undispatched is not None:
                        undispatched()
                    raise
                future.set_result(call())
            except BaseException as exc:
                future.set_exception(exc)

        try:
            self._check_cancel()
            if monotonic() >= deadline:
                raise TimeoutError
            Thread(target=copy_context().run, args=(invoke,), daemon=True).start()
            while True:
                self._check_cancel()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                done, _ = wait((future,), timeout=min(remaining, _POLL_SECONDS))
                if done:
                    self._check_cancel()
                    if monotonic() >= deadline:
                        raise TimeoutError
                    return future.result()
        finally:
            if future.cancel() and undispatched is not None:
                undispatched()

    def _collect(self, node: DeskNode, deadline: float) -> _Step:
        step = _Step()
        records: dict[str, EvidenceRecord] = {}
        for need in node.data_requirements:
            tools = self._research_domain(node.node_id)
            if need.tool_name is not None and need.tool_name not in tools:
                if need.required:
                    step.gaps.append(NodeGap(reason=f"Collection tool disabled for {need.need_id}", need_id=need.need_id))
                continue
            try:
                offered = frozenset({need.tool_name}) if need.tool_name is not None else frozenset()
                batch = self._bounded(
                    lambda: self._fetch(node, lambda: self.initial_fetch(need, self.variables, self.as_of, offered)),
                    deadline,
                )
            except _Cancelled:
                raise
            except Exception:
                if need.required:
                    step.gaps.append(NodeGap(reason=f"Collection failed for {need.need_id}", need_id=need.need_id))
                continue
            if batch is None:
                if need.required:
                    self.deferred[(need.data_surface, need.tool_name)] = need
                continue

            consumers = {n.node_id for n in self.nodes.values() if n is not node and any(
                (item.data_surface, item.tool_name) == (need.data_surface, need.tool_name)
                for item in n.data_requirements
            )}
            found = False
            for record in batch:
                if evidence_content_hash(record) != record.content_hash:
                    raise ValueError("unsealed evidence from the collect fetcher")
                scoped = replace(record, visibility=record.visibility & self.nodes.keys())
                prior = records.get(record.evidence_id)
                if prior is not None:
                    if replace(prior, visibility=record.visibility, content_hash=record.content_hash) != record:
                        raise ValueError("conflicting initial evidence IDs")
                    scoped = replace(scoped, visibility=prior.visibility | scoped.visibility)
                records[record.evidence_id] = replace(scoped, content_hash=evidence_content_hash(scoped))
                found |= bool(
                    scoped.visibility & consumers
                    and scoped.kind is not EvidenceKind.FAILURE and scoped.available_at is not None
                    and scoped.available_at <= self.as_of and (scoped.observed_at is None or scoped.observed_at <= self.as_of)
                )
            if need.required and not found:
                step.gaps.append(NodeGap(reason=f"Evidence missing for {need.need_id}", need_id=need.need_id))
        self._check_cancel()
        snapshot = self.ledger.publish(tuple(records.values()), parent_snapshot_id=None)
        step.snapshot_id = snapshot.snapshot_id
        step.outputs["snapshot"] = CitedText(text="See the evidence projection pinned to this invocation.")
        return step

    def _fetch(self, node: DeskNode, call: Callable[[], _T]) -> _T:
        self._check_cancel()
        started = monotonic()
        key = uuid4().hex
        allocation = Allocation(tokens=0, requests=0)
        if self.pool.reserve(node.node_id, allocation, reservation_id=key) is None:
            raise _BudgetExhausted
        batch = None
        measured = False
        try:
            batch = call()
            measured = True
            return batch
        finally:
            self.pool.settle(UsageRecord(
                reservation_id=key, node_id=node.node_id,
                used=replace(allocation, seconds=monotonic() - started),
                io_requests=int(not measured or batch is not None),
            ))

    def _fetch_late(self, request: RefetchRequest, tools: frozenset[str]) -> tuple[EvidenceRecord, ...]:
        if not tools.issubset(self._research_domain(request.node_id)):
            raise PermissionError("Refetch tool domain was revoked")
        return self._fetch(self.collect, lambda: self.refetch_fetch(request, tools))

    def _inputs(
        self, node: DeskNode, projection: EvidenceProjection,
    ) -> tuple[dict[str, tuple[CitedText, ...]], list[NodeGap]]:
        bound = defaultdict(list)
        gaps = []
        visible = {record.evidence_id for record in projection.records}
        schemas = {port.name: port.schema for port in node.inputs}
        for edge in self.bindings[node.node_id]:
            binding = edge.binding
            result = self.results.get(edge.source)
            ref = next((ref for ref in result.artifacts if ref.port == binding.output_port), None) if result else None
            try:
                output = self._read_output(ref, schemas[binding.input_port]) if ref else None
            except (LookupError, OSError, TypeError, ValueError):
                gaps.append(NodeGap(
                    port=binding.input_port, reason=f"Invalid artifact {edge.source}.{binding.output_port}",
                ))
                continue
            if output is not None and visible.issuperset(output.evidence_ids):
                bound[binding.input_port].append(output)
            elif binding.required:
                gaps.append(NodeGap(
                    port=binding.input_port, reason=f"Missing authorized {edge.source}.{binding.output_port}",
                ))
        return {name: tuple(values) for name, values in bound.items()}, gaps

    def _read_output(self, ref: ArtifactRef, schema: str) -> CitedText:
        if ref.schema != schema or ref.revision != 1 or ref.snapshot_id is None:
            raise ValueError("Artifact schema or snapshot does not match the input")
        path = self.node_dir / f"{ref.node_id}.json"
        raw = json.loads(path.read_text(encoding="utf-8"))["outputs"][ref.port]
        if _digest(raw) != ref.content_hash:
            raise ValueError("Artifact hash mismatch")
        snapshot = self.ledger.get_snapshot(ref.snapshot_id)
        if not snapshot.evidence_ids.issuperset(raw["evidence_ids"]):
            raise ValueError("Artifact cites evidence missing from its snapshot")
        return CitedText(text=raw["text"], evidence_ids=tuple(raw["evidence_ids"]))

    def _request(
        self, node, projection, inputs, *, side=None, round_number=None, opponent_claims=(), gaps=(),
    ) -> ModelRequest:
        card = self.cards[node.node_id]
        seat = next((seat for seat in node.parameters.seats if seat.side is side), None)
        mode = _mode(card, seat.mode if seat and seat.mode is not None else node.mode)
        return ModelRequest(
            node=node, projection=projection, inputs=MappingProxyType(inputs.copy()),
            tools=model_tools(node, card, mode, self.registry), side=side, round_number=round_number,
            opponent_claims=opponent_claims,
            prompt=build_prompt(
                node, card, mode, variables=self.variables, projection=projection, inputs=inputs, side=side,
                round_number=round_number, opponent_claims=opponent_claims, gaps=tuple(gaps),
            ),
        )

    def _model(self, request: ModelRequest, deadline: float) -> ModelResponse:
        node = request.node
        limit = self._limit(node)
        turn = self.profile.debate_turn if request.side is not None else limit
        if turn.seconds is not None and request.side is not None:
            deadline = min(deadline, monotonic() + turn.seconds)
        turn_tokens = turn_requests = 0

        def reserve(estimate: Allocation) -> str:
            if estimate.tokens is None or estimate.requests != 1:
                raise ValueError("model estimate requires explicit tokens and exactly one request")
            with self.admission:
                self._check_cancel()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                if (estimate.seconds or 0) > remaining:
                    raise _BudgetExhausted
                summary = self.pool.summary().by_node.get(node.node_id)
                for name, charged in (("tokens", turn_tokens), ("requests", turn_requests)):
                    cap = getattr(turn, name)
                    requested = getattr(estimate, name)
                    if cap is not None and charged + requested > cap:
                        raise _BudgetExhausted
                    spent = sum((getattr(value, name) or 0) for value in (summary.pending, summary.actual)) if summary else 0
                    cap = getattr(limit, name)
                    if cap is not None and spent + requested > cap:
                        raise _BudgetExhausted
                key = uuid4().hex
                if self.pool.reserve(
                    node.node_id, estimate, reservation_id=key, for_report=node.kind is NodeKind.REPORT,
                ) is None:
                    raise _BudgetExhausted
                return key

        def settle(key: str, used: Allocation, raw: dict | None = None, usage: dict | None = None) -> None:
            nonlocal turn_tokens, turn_requests
            turn_tokens += used.tokens or 0
            turn_requests += used.requests or 0
            with self.admission:
                self.pool.settle(UsageRecord(
                    reservation_id=key, node_id=node.node_id, used=used,
                    token_source="provider" if usage is not None else None,
                ))
                if usage is not None and self.state.status is not RunStatus.cancelled:
                    if self.accounting_finalized:
                        self._write_accounting()
                    self.usage.record(node.node_id, UsageMeasure(
                        usage["input_tokens"], usage["output_tokens"], usage.get("cache_read_tokens", 0),
                        usage.get("cache_creation_tokens", 0), "provider",
                    ), raw)

        def submit(estimate: Allocation, call: Callable[[], LLMResponse]) -> LLMResponse:
            key = reserve(estimate)
            try:
                self._check_cancel()
                started = monotonic()
                if started >= deadline:
                    raise TimeoutError
            except (_Cancelled, TimeoutError):
                self.pool.release(key)
                raise
            try:
                response = call()
            except Exception as exc:
                account(key, started, getattr(exc, "usage_metadata", None))
                raise
            account(key, started, response.usage_metadata)
            return response

        def account(key: str, started: float, raw: dict | None) -> None:
            usage = _normalize_llm_usage(raw)
            if usage is None:
                return  # Unknown outcome remains charged at the reservation.
            settle(key, Allocation(
                tokens=usage["total_tokens"], requests=1, seconds=monotonic() - started,
            ), raw, usage)

        try:
            if isinstance(self.client, ProviderModelClient):
                # Keep room for prompt growth and the next call when a tool is used.
                cap = turn.tokens if turn.tokens is not None else DEFAULT_BUDGET_PROFILE.role.tokens
                max_output = max(1, cap // 4)
                return self._bounded(lambda: self.client.complete(
                    request, deadline=deadline, max_output=max_output, submit=submit, check_cancel=self._check_cancel,
                ), deadline)

            key = reserve(self.client.estimate(request))

            def complete() -> ModelResponse:
                started = monotonic()
                response = self.client.complete(request)
                settle(key, replace(response.used, seconds=monotonic() - started))
                return response

            return self._bounded(complete, deadline, undispatched=lambda: self.pool.release(key))
        except (_Cancelled, _BudgetExhausted, TimeoutError):
            raise
        except Exception as exc:
            _LOG.warning("Desk model adapter failed for %s (%s)", node.node_id, type(exc).__name__)
            raise ValueError("model adapter failed") from None

    def _projection(self, node: DeskNode) -> EvidenceProjection:
        return self.ledger.project(self.ledger.get_snapshot().snapshot_id, node_id=node.node_id)

    def _refetch(
        self, node: DeskNode, request: RefetchRequest, projection: EvidenceProjection, deadline: float,
    ) -> tuple[EvidenceProjection, NodeGap | None]:
        self._check_cancel()
        if request.node_id != node.node_id:
            return projection, NodeGap(reason="Refetch requester does not match the active node")
        if monotonic() >= deadline:
            return projection, NodeGap(reason="Refetch budget exhausted", need_id=request.need_id)
        ticket = self.refetch.submit(request)
        while ticket.status == "pending":
            try:
                self._check_cancel()
            except _Cancelled:
                self.refetch.stop_pending()
                raise
            remaining = deadline - monotonic()
            if remaining <= 0:
                self.refetch.stop_pending()
                return projection, NodeGap(reason="Refetch exceeded the research deadline", need_id=request.need_id)
            ticket = self.refetch.wait(ticket.ticket_id, min(_POLL_SECONDS, remaining))

        if ticket.status != "done" or ticket.snapshot_id is None:
            return projection, NodeGap(reason=ticket.reason or "Refetch failed", need_id=request.need_id)
        updated = self.ledger.project(ticket.snapshot_id, node_id=node.node_id)
        seen = {record.evidence_id for record in projection.records}
        if not any(record.evidence_id not in seen and record.kind is not EvidenceKind.FAILURE for record in updated.records):
            return projection, NodeGap(reason="Refetch returned no newly authorized evidence", need_id=request.need_id)
        for need in node.data_requirements:
            if need.need_id == request.need_id and need.port == request.port:
                self.deferred.pop((need.data_surface, need.tool_name), None)
        return updated, None

    def _research(self, node: DeskNode, deadline: float) -> _Step:
        projection = self._projection(node)
        inputs, gaps = self._inputs(node, projection)
        step = _Step(gaps=gaps, snapshot_id=projection.snapshot_id)
        if gaps:
            return step
        if node.kind is NodeKind.DEBATE:
            return self._debate(node, projection, inputs, deadline)

        response = self._model(self._request(node, projection, inputs), deadline)
        if response.refetch is not None:
            projection, gap = self._refetch(node, response.refetch, projection, deadline)
            if gap is not None:
                step.gaps.append(gap)
            else:
                step.snapshot_id = projection.snapshot_id
                response = self._model(self._request(node, projection, inputs), deadline)
                if response.refetch is not None:
                    step.gaps.append(NodeGap(reason="Refetch continuation already used", need_id=response.refetch.need_id))
                    return step
        visible = {record.evidence_id for record in projection.records}
        if set(response.outputs) - {port.name for port in node.outputs}:
            raise ValueError("Model returned an undeclared output port")
        step.outputs = {name: text.checked(visible) for name, text in response.outputs.items()}
        step.claims = _claims(response.claims, visible)
        return step

    def _debate(self, node: DeskNode, projection: EvidenceProjection, inputs: dict, deadline: float) -> _Step:
        gaps = []

        def speak(*, topic, side, round_number, projection, opponent_claims) -> DebateSpeech:
            request = self._request(
                node, projection, inputs, side=side, round_number=round_number, opponent_claims=opponent_claims,
            )
            speech = self._model(request, deadline).speech
            if speech is None:
                raise ValueError("Missing speech")
            visible = {record.evidence_id for record in projection.records}
            _claims(speech.claims, visible)
            for rebuttal in speech.rebuttals:
                CitedText(text=rebuttal.text, evidence_ids=rebuttal.evidence_ids).checked(visible)
            return speech

        def refetch(requests, pinned):
            for request in requests:
                latest, gap = self._refetch(node, request, pinned, deadline)
                if gap is None:
                    return latest
                gaps.append(gap)
            return None

        topic = self.variables.get("target") or self.variables.get("goal") or node.node_id
        speaker = _Speaker(speak)
        outcome = run_debate(
            topic, projection, speaker, speaker, reserve=lambda _side, _round: not self.cancelled.is_set(),
            refetch=refetch, rounds=node.parameters.rounds or DEFAULT_DEBATE_ROUNDS,
            # Each actual submission uses the bounded per-turn and run deadlines.
            turn_timeout=None,
        )
        self._check_cancel()
        claims = outcome.rounds[0].claims
        rebuttals = outcome.rounds[-1].rebuttals
        issues = outcome.unresolved
        openings = CitedText(
            text="\n".join(f"{claim.side}: {claim.text} Reversal: {claim.reversal_condition}" for claim in claims)
            or "No sealed openings.",
            evidence_ids=tuple(dict.fromkeys(evidence for claim in claims for evidence in claim.evidence_ids)),
        )
        responses = CitedText(
            text="\n".join(f"{reply.side} ({reply.stance}): {reply.text}" for reply in rebuttals)
            or "No sealed rebuttals.",
            evidence_ids=tuple(dict.fromkeys(evidence for reply in rebuttals for evidence in reply.evidence_ids)),
        )
        outputs = {
            "blind_openings": openings,
            "claim_ids": CitedText(text=", ".join(claim.claim_id for claim in claims) or "No claim IDs."),
            "rebuttals": responses,
            "concessions": CitedText(
                text="\n".join(reply.text for reply in rebuttals if reply.stance.value == "concede") or "No concessions.",
                evidence_ids=responses.evidence_ids,
            ),
            "unresolved_issues": CitedText(text="\n".join(issue.reason for issue in issues) or "No unresolved issues."),
        }
        gaps.extend(NodeGap(reason=issue.reason) for issue in issues)
        return _Step(
            outputs={port.name: outputs[port.name] for port in node.outputs if port.name in outputs},
            claims=claims, gaps=gaps, snapshot_id=outcome.rounds[-1].snapshot_id, debate=outcome,
        )

    def _report(self, node: DeskNode, deadline: float) -> _Step:
        projection = self._projection(node)
        inputs, missing = self._inputs(node, projection)
        gaps = [
            (result.node_id, gap) for result in self.results.values() for gap in result.gaps
        ] + [(node.node_id, gap) for gap in missing]
        gaps.extend(
            (self.collect.node_id, NodeGap(reason=f"Deferred evidence missing for {need.need_id}", need_id=need.need_id))
            for need in self.deferred.values()
        )
        sections = ["# Desk report"]
        synthesis = None
        try:
            response = self._model(
                self._request(node, projection, inputs, gaps=[gap for _, gap in gaps]), deadline,
            )
            synthesis = response.outputs["report_md"].checked({record.evidence_id for record in projection.records})
        except (_BudgetExhausted, TimeoutError):
            gaps.append((node.node_id, NodeGap(reason="Report synthesis budget exhausted")))
        except (KeyError, ValueError):
            gaps.append((node.node_id, NodeGap(reason="Report synthesis was unavailable")))
        if synthesis is not None:
            sections.append(synthesis.markdown())
        for port, values in inputs.items():
            sections.append(f"## {port}\n\n" + "\n\n".join(value.markdown() for value in values))
        if synthesis is None or not inputs:
            facts = []
            for record in projection.records:
                if record.kind is EvidenceKind.FAILURE:
                    continue
                value = json.dumps(record.value, default=_json_value, ensure_ascii=False)
                unit = f" {record.unit}" if record.unit else ""
                label = record.field or record.kind.value
                facts.append(CitedText(
                    text=f"{record.subject} · {label}: {value}{unit}", evidence_ids=(record.evidence_id,),
                ).markdown())
            if facts:
                sections.append("## Available evidence\n\n" + "\n".join(f"- {fact}" for fact in facts))
        if gaps:
            sections.insert(1, "**Status: incomplete**")
            sections.append("## Gaps\n\n" + "\n".join(f"- {name}: {gap.reason}" for name, gap in gaps))
        else:
            sections.insert(1, "**Status: complete**")
        markdown = "\n\n".join(sections) + "\n"
        self._check_cancel()
        staged = self.run_dir / f".report-{uuid4().hex}.tmp"
        try:
            staged.write_text(markdown, encoding="utf-8")
            self._check_cancel()
            staged.replace(self.run_dir / "report.md")
        finally:
            staged.unlink(missing_ok=True)
        return _Step(
            outputs={"report_md": CitedText(text=markdown)}, snapshot_id=projection.snapshot_id,
            gaps=[gap for name, gap in gaps if name == node.node_id or gap in missing]
            or ([NodeGap(reason="Upstream gaps are listed in the report")] if gaps else []),
        )

    def _save_step(self, node: DeskNode, step: _Step) -> NodeResult:
        locator = f"desk/nodes/{node.node_id}.json"
        ports = {port.name: port for port in node.outputs}
        refs = []
        for name, value in step.outputs.items():
            report = node.kind is NodeKind.REPORT
            snapshot = step.snapshot_id
            if step.debate and name in {"blind_openings", "claim_ids"}:
                snapshot = step.debate.rounds[0].snapshot_id
            refs.append(ArtifactRef(
                node_id=node.node_id, port=name, schema=ports[name].schema, revision=1, snapshot_id=snapshot,
                locator="report.md" if report else f"{locator}#/outputs/{name.replace('~', '~0').replace('/', '~1')}",
                content_hash=sha256(value.text.encode("utf-8")).hexdigest() if report else _digest(asdict(value)),
            ))
        if step.budget_exhausted:
            status = NodeStatus.BUDGET_EXHAUSTED
        elif step.gaps:
            status = NodeStatus.PARTIAL if step.outputs else NodeStatus.FAILED
        else:
            status = NodeStatus.COMPLETE
        result = NodeResult(
            node_id=node.node_id, status=status, claims=step.claims, artifacts=tuple(refs), gaps=tuple(step.gaps),
            usage=tuple(item for item in self.pool.summary().settlements if item.node_id == node.node_id),
        )
        _atomic_write_json(self.run_dir / locator, {
            "result": asdict(result), "outputs": {key: asdict(value) for key, value in step.outputs.items()},
            "debate": asdict(step.debate) if step.debate else None,
        })
        return result
