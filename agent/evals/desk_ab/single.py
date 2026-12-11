"""Single-agent control with the same research manual and frozen evidence."""

from dataclasses import asdict
from pathlib import Path
from tempfile import mkdtemp
from threading import Event
from time import monotonic

import yaml

from src.agent.runtime import AgentRuntime
from src.agent.tools import ToolRegistry
from src.config.accessor import get_env_config
from src.desk.contracts import Allocation
from src.desk.evidence_capture import EvidenceCapture, _ReadEvidenceTool, capture_registry
from src.desk.lead import _CONFIG, _EVIDENCE_GUIDE, _READ_GUIDE, _WORKSPACES, _ledger, _limit
from src.desk.lead_compute import ComputeTool
from src.desk.lead_budget import DeskModel, RunAccounting
from src.desk.markdown import render_markdown, verify_markdown
from src.desk.nodes import COMPUTE_TOOL_NAME, _RESEARCH_MODULES
from src.product.identity.ledger import agent_authored_request
from src.product.resources.memory import WorkspaceMemory
from src.providers.response import usage_metadata
from src.swarm.node import NodeStop
from src.tools.background_tools import BackgroundScope, get_background_manager
from src.tools.redaction import redact_text

from .live import _desk_limits, _desk_tool_surface
from .run_arms import ArmResult
from .snapshot import _json


def run_single(root, playbook, budget, frozen, snapshot, policy, account, *, started, paired=False):
    """Run the complete research manual in one sandboxed agent.

    Args:
        root: Experiment's artifact directory.
        playbook: The same compiled research manual presented to D2.
        budget: Per-run allowance used by both new arms.
        frozen: Frozen handlers and schemas for the common evidence.
        snapshot: Pinned provider configuration.
        policy: Operator tool restrictions.
        account: Parent's persisted usage account.
        started: Monotonic start of arm preparation.
        paired: Whether to match D2’s data tools, file scope and report reserve.

    Returns:
        Verified Markdown, final verdict and zero subagents.
    """
    config = yaml.safe_load(_CONFIG.read_text(encoding="utf-8"))
    directory = Path(mkdtemp(prefix="a-", dir=root))
    account.meter.bind_run(account.reservation, directory.name)
    work = directory / _WORKSPACES / "lead" if paired else directory / "workspace"
    work.mkdir(parents=True)
    grants = {"lead": True}
    capture = EvidenceCapture(_ledger(directory, frozen.as_of, grants), grants)
    _, ceiling, report_reserve = _desk_limits(playbook.definition_id, paired)
    accounting = RunAccounting(budget, ceiling, report_tokens=report_reserve)
    cancelled = Event()
    account.bind_cancel(cancelled.set)
    stop = NodeStop(cancelled, max(0, accounting.deadline - monotonic()))
    limit = Allocation(tokens=accounting.research_tokens, requests=budget.profile.run.requests)
    if not paired:
        limit = _limit(limit, Allocation(tokens=budget.profile.report.tokens))
    output = config["model_budgets"].get(snapshot.provider, {}).get(snapshot.model, {}).get(
        "report", {},
    ).get("output_tokens", config["default_model_budgets"]["report"]["output_tokens"])

    def record(usage):
        source = usage["token_source"]
        if source == "provider":
            account.record(usage_metadata(
                usage["input_tokens"], usage["output_tokens"],
                input_details={
                    "cache_read": usage.get("cache_read_tokens", 0),
                    "cache_creation": usage.get("cache_creation_tokens", 0),
                },
            ))
        elif source == "no_response":
            account.record(None, no_response=True)
        else:
            account.record(None)

    report_instructions = (
        f"Write a final Markdown report in {playbook.language}, with sections "
        f"{', '.join(playbook.report_sections)}. Decision headings: "
        f"{', '.join(playbook.decision_sections) or 'none'}. {_EVIDENCE_GUIDE}"
    )
    model = DeskModel(
        policy, snapshot, accounting, "lead", limit, output, stop, record,
        evidence_label=lambda call_id: capture.evidence_id_for_call("lead", call_id),
        present=lambda messages: capture.request_presentation("lead", messages),
        accept_presentation=lambda fields: capture.record_presentation("lead", fields),
        final_instructions=report_instructions,
    )
    if paired:
        base, _, names = _desk_tool_surface(playbook, frozen.tools, policy)
    else:
        base = ToolRegistry(policy=policy)
        for tool in frozen.tools.values():
            base.register(tool)
        names = set(frozen.tools)
    registry = capture_registry(
        base, work, names - {COMPUTE_TOOL_NAME}, owner="lead", capture=capture, frozen=frozen,
        observations=set(_RESEARCH_MODULES) if paired else names - {"search_symbol"},
        read_root=directory if paired else None,
        stopped=stop.is_set, tools_blocked=model.tools_blocked,
    )
    if COMPUTE_TOOL_NAME in names:
        registry.register(ComputeTool(
            base.get(COMPUTE_TOOL_NAME), work, owner="lead", capture=capture, registry=base,
            stopped=stop.is_set, tools_blocked=model.tools_blocked,
        ))
    if not paired and not policy.denies("read_evidence"):
        registry.register(_ReadEvidenceTool("lead", capture, lambda: stop.is_set() or model.tools_blocked()))
    evidence_instructions = (
        "Use evidence returned by your own tools. Use read_file for run-local files referenced by tool results. "
        "If a result contains next_offset, follow its pagination before reporting a coverage gap."
        if paired else _READ_GUIDE
    )
    system = (
        "You are a solo researcher. Work through all required steps yourself and use the available evidence tools. "
        "Follow the same recommended order and cover both sides of each debate. Explain evidence gaps. "
        f"{evidence_instructions}\n\nAs of: {frozen.as_of.isoformat()}.\n{report_instructions}\n\n"
        f"Playbook:\n{_json(asdict(playbook))}"
    )
    runtime = AgentRuntime(
        registry=registry, llm=model, memory=WorkspaceMemory(run_dir=str(work)), local_thread_path=work / "thread.jsonl",
        system_prompt=system, max_iterations=get_env_config().agent_tuning.vibe_trading_agent_max_iterations,
        cancel_event=stop, background_manager=get_background_manager().for_scope(
            BackgroundScope(owner_id=f"desk-ab:{directory.name}"),
        ),
    )
    ready = monotonic()
    try:
        with agent_authored_request():
            result = runtime.run(playbook.goal)
    finally:
        accounting.close()
    cold_start, elapsed = ready - started, monotonic() - ready
    usage = accounting.usage()
    account.finish(expected=usage["total_tokens"], incomplete=bool(usage["unavailable_requests"]),
                   allow_empty=usage["requests"] == 0)
    report = str(result.get("content") or "").strip()
    if not report or stop.is_set():
        return ArmResult("", "failed", subagents=0, worker_attempts=0,
                         cold_start_seconds=cold_start, run_seconds=elapsed)
    checked = verify_markdown(
        redact_text(report), capture.records(), presented=capture.report_presentation(),
        decision_sections=playbook.decision_sections,
    )
    labels = {key: words["en"] for key, words in config["report_labels"].items()}
    outcome = "partial" if (
        model.used_report_reserve or result.get("status") != "success" or result.get("degraded")
    ) else "complete"
    return ArmResult(render_markdown(checked, labels=labels, chinese=False), outcome, checked.unverified_count,
                     0, 0, cold_start, elapsed, checked.proposed_count, checked.derived_count)
