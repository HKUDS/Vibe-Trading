"""Single-agent control with the same research manual and frozen evidence."""

from dataclasses import asdict
from pathlib import Path
from tempfile import mkdtemp
from threading import Event
from time import monotonic

import yaml

from src.agent.tools import ToolRegistry
from src.config.accessor import get_env_config
from src.desk.contracts import Allocation
from src.desk.evidence_capture import EvidenceCapture, _CaptureTool, _ReadEvidenceTool, capture_registry
from src.desk.identity import _DeskRuntime, _run_identity
from src.desk.lead import _CONFIG, _EVIDENCE_GUIDE, _READ_GUIDE, _WORKSPACES, _ledger, _limit
from src.desk.lead_compute import ComputeTool, DeclarativeBacktestSchema
from src.desk.lead_budget import DeskModel, RunAccounting
from src.desk.model_client import _input_calibration
from src.desk.markdown import render_markdown, verify_markdown
from src.desk.nodes import COMPUTE_TOOL_NAME, _RESEARCH_MODULES
from src.kernel.contracts import PARTIAL_FINISH_REASONS
from src.product.resources.memory import WorkspaceMemory
from src.run_store.node import NodeStop
from src.tools.background_tools import BackgroundScope, get_background_manager
from src.tools.load_skill_tool import LoadSkillTool
from src.tools.redaction import redact_text

from .accounting import _desk_usage
from .live import _desk_limits, _desk_tool_surface, _observe_desk_usage
from .run_arms import ArmResult, UnsettledUsage
from .snapshot import _json, _read, _write


def run_single(root, playbook, budget, frozen, snapshot, policy, meter, *,
               started, maximum, identity, rates, paired=False):
    """Run the complete research manual in one sandboxed agent.

    Args:
        root: Experiment's artifact directory.
        playbook: The same compiled research manual presented to D2.
        budget: Per-run allowance used by both new arms.
        frozen: Frozen handlers and schemas for the common evidence.
        snapshot: Pinned provider configuration.
        policy: Operator tool restrictions.
        meter: Persisted usage account for this job.
        started: Monotonic start of arm preparation.
        maximum: Admitted token reservation.
        identity: Provider, model and currency assigned to the batch.
        rates: Pinned provider token tariff.
        paired: Whether to match D2’s data tools, file scope and report reserve.

    Returns:
        Verified Markdown, final verdict and zero subagents.

    Raises:
        UnsettledUsage: If final provider usage is incomplete. Retains the report.
    """
    config = yaml.safe_load(_CONFIG.read_text(encoding="utf-8"))
    directory = Path(mkdtemp(prefix="a-", dir=root))
    reservation = meter.reserve(maximum, run_id=directory.name)
    work = directory / _WORKSPACES / "lead" if paired else directory / "workspace"
    work.mkdir(parents=True)
    grants = {"lead": True}
    capture = EvidenceCapture(_ledger(directory, frozen.as_of, grants), grants)
    lead_config, ceiling, report_reserve = _desk_limits(playbook.definition_id, paired)
    accounting = RunAccounting(budget, ceiling, report_tokens=report_reserve)
    accounting.persist_to(lambda usage: _write(directory / "lead-usage.json", usage))
    cancelled = Event()
    stop = NodeStop(cancelled, max(0, accounting.deadline - monotonic()))
    limit = Allocation(tokens=accounting.research_tokens, requests=budget.profile.run.requests)
    if not paired:
        limit = _limit(limit, Allocation(tokens=budget.profile.report.tokens))
    model_budget = config["model_budgets"].get(snapshot.provider, {}).get(snapshot.model, {})
    output = model_budget.get("report", {}).get("output_tokens", config["default_model_budgets"]["report"]["output_tokens"])

    report_instructions = (
        f"Write a final Markdown report in {playbook.language}, with sections "
        f"{', '.join(playbook.report_sections)}. Decision headings: "
        f"{', '.join(playbook.decision_sections) or 'none'}. {_EVIDENCE_GUIDE}"
    )
    model = DeskModel(
        policy, snapshot, accounting, "lead", limit, output, stop, lambda receipt: None,
        evidence_label=lambda call_id: capture.evidence_id_for_call("lead", call_id),
        present=lambda messages: capture.request_presentation("lead", messages),
        accept_presentation=lambda fields: capture.record_presentation("lead", fields),
        objective=playbook.goal,
        final_instructions=report_instructions,
        report_protocol=playbook.final_report_instruction,
        input_reservation_margin=model_budget.get("input_reservation_margin", 0),
        input_calibration=_input_calibration(config, snapshot),
    )
    if paired:
        base, _, names, skills = _desk_tool_surface(playbook, frozen.tools, policy)
    else:
        base = ToolRegistry(policy=policy)
        for tool in frozen.tools.values():
            base.register(tool)
        names = set(frozen.tools)
        skills = set()
    registry = capture_registry(
        base, work, names - {COMPUTE_TOOL_NAME, DeclarativeBacktestSchema.name, "read_evidence"}, owner="lead", capture=capture, frozen=frozen,
        observations=set(_RESEARCH_MODULES) if paired else names - {"search_symbol"},
        read_root=directory if paired else None,
        stopped=stop.is_set, tools_blocked=model.tools_blocked,
    )
    if paired and DeclarativeBacktestSchema.name in names:
        registry.register(ComputeTool(
            DeclarativeBacktestSchema(), work, owner="lead", capture=capture, registry=base,
            stopped=stop.is_set, tools_blocked=model.tools_blocked,
            backtest_limits=lead_config["declarative_backtest"],
        ))
    if COMPUTE_TOOL_NAME in names:
        registry.register(ComputeTool(
            base.get(COMPUTE_TOOL_NAME), work, owner="lead", capture=capture, registry=base,
            stopped=stop.is_set, tools_blocked=model.tools_blocked,
        ))
    if not policy.denies("read_evidence"):
        registry.register(_ReadEvidenceTool("lead", capture, lambda: stop.is_set() or model.tools_blocked()))
    if skills:
        registry.register(_CaptureTool(
            LoadSkillTool(allowed_skills=frozenset(skills)), work, owner="lead", capture=capture,
            frozen=None, observation=False, stopped=stop.is_set, tools_blocked=model.tools_blocked,
        ))
    evidence_instructions = (
        f"{_READ_GUIDE} Use read_file for run-local files referenced by tool results. "
        "If a result contains next_offset, follow its pagination before reporting a coverage gap."
        if paired else _READ_GUIDE
    )
    instructions = asdict(playbook)
    instructions.pop("identity_request")
    instructions.pop("goal")
    instructions.pop("final_report_instruction")
    system = (
        "You are a solo researcher. Work through all required steps yourself and use the available evidence tools. "
        "Follow the same recommended order and cover both sides of each debate. Explain evidence gaps. "
        f"{evidence_instructions}\n\nAs of: {frozen.as_of.isoformat()}.\n{report_instructions}\n\n"
        f"Playbook:\n{_json(instructions)}"
    )
    runtime = _DeskRuntime(
        registry=registry, llm=model, memory=WorkspaceMemory(run_dir=str(work)), local_thread_path=work / "thread.jsonl",
        system_prompt=system, max_iterations=get_env_config().agent_tuning.vibe_trading_agent_max_iterations,
        cancel_event=stop, background_manager=get_background_manager().for_scope(
            BackgroundScope(owner_id=f"desk-ab:{directory.name}"),
        ),
        run_identity=_run_identity(directory, playbook.identity_request),
    )
    ready = monotonic()
    try:
        result = runtime.run(playbook.goal)
    finally:
        accounting.close()
    cold_start, elapsed = ready - started, monotonic() - ready
    report = str(result.get("content") or "").strip()
    if not report or stop.is_set():
        outcome = ArmResult("", "failed", subagents=0, worker_attempts=0,
                         cold_start_seconds=cold_start, run_seconds=elapsed)
    else:
        checked = verify_markdown(
            redact_text(report), capture.records(), presented=capture.report_presentation(),
            decision_sections=playbook.decision_sections,
        )
        labels = {key: words["en"] for key, words in config["report_labels"].items()}
        status = "partial" if (
            model.used_report_reserve or model.finish_reason in PARTIAL_FINISH_REASONS
            or result.get("status") != "success" or result.get("degraded")
        ) else "complete"
        outcome = ArmResult(render_markdown(checked, labels=labels, chinese=False), status, checked.unverified_count,
                            0, 0, cold_start, elapsed, checked.proposed_count, checked.derived_count)
    _write(directory / "result.json", asdict(outcome))
    usage = _desk_usage(accounting.usage(), identity)
    complete, _ = _observe_desk_usage(
        meter, reservation, usage, rates, identity[2], run_id=directory.name, final=True,
    )
    if not complete:
        raise UnsettledUsage("Solo Desk run has incomplete final provider usage", result=outcome)
    return outcome


def _recover_single(live, receipt, reservation, meter):
    run_id = receipt["run_id"]
    if not run_id.startswith("a-") or Path(run_id).name != run_id:
        raise ValueError("Invalid solo Desk run ID")
    directory = live.root / run_id
    try:
        outcome = ArmResult(**_read(directory / "result.json"))
        prior = receipt.get("observed", {}).get("llm_usage")
        usage = _desk_usage(_read(directory / "lead-usage.json"), live.identity, prior)
    except (OSError, TypeError, ValueError, KeyError) as exc:
        raise UnsettledUsage(f"Solo Desk run {run_id} has no valid terminal artifacts") from exc
    complete, _ = _observe_desk_usage(
        meter, reservation, usage, live.rates, live.identity[2], run_id=run_id, final=True,
        settled="tokens" in receipt,
    )
    if not complete:
        raise UnsettledUsage(f"Solo Desk run {run_id} has incomplete final usage", result=outcome)
    return outcome
