"""Import a self-contained classic run into Desk without loading a legacy executor."""

from __future__ import annotations

import json
from collections import defaultdict
from graphlib import TopologicalSorter
from pathlib import Path
from uuid import uuid4

from src.run_store.models import TaskStatus
from src.run_store.task_store import validate_dag
from src.tools.path_utils import is_runtime_path
from src.tools.redaction import redact_text, redact_tool_result

from .definitions import _compile_document
from .handoffs import _relative, export_handoffs
from .migrate import _candidates, _graph, _match, _task_node_ids
from .playbook import compile_playbook


def archived_playbook(run):
    """Compile the frozen classic task roster with current supported role bindings.

    Args:
        run: Hydrated terminal classic archive with its original inputs.

    Returns:
        An in-memory playbook. No preset or user definition is written.

    Raises:
        ValueError: If the task list is incomplete, cyclic or unsafe.
    """
    agents = {agent.id: agent for agent in run.agents}
    if not agents or not run.tasks or len(agents) != len(run.agents):
        raise ValueError("Archive has no complete agent and task definitions")
    validate_dag(run.tasks)
    assigned = defaultdict(list)
    for task in run.tasks:
        if task.agent_id not in agents or any(
            not part or part in {".", ".."} or "/" in part or "\\" in part
            for part in (task.id, task.agent_id)
        ):
            raise ValueError("Invalid archived agent or task")
        assigned[task.agent_id].append(task)
    candidates = _candidates()
    matches = {key: _match(agent, assigned[key], candidates)[0] for key, agent in agents.items()}
    ref = f"user/archive-{uuid4().hex[:12]}"
    document = _graph(
        ref, "archive.yaml", [{"name": key, "value_type": "string"} for key in run.user_vars],
        run.tasks, matches, {key: agent.system_prompt for key, agent in agents.items()},
        _task_node_ids(t.id for t in run.tasks), agents,
    )
    document["display_name"] = run.preset_name
    graph, _ = _compile_document(document, _migration=(ref, "archive.yaml", 1))
    return compile_playbook(graph, run.user_vars, "en")


def _import_observations(worker, owner, thread):
    from .lead import _RESEARCH_MODULES

    if not thread.is_file():
        return
    calls = {}
    for line in thread.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        if item.get("type") == "assistant":
            for call in item.get("tool_calls") or ():
                calls[item.get("turn_id"), call["id"]] = call.get("function", {})
        elif item.get("type") == "tool_result" and item.get("status") == "ok":
            call = calls.pop((item.get("turn_id"), item.get("tool_call_id")), {})
            name = call.get("name")
            if name not in {*_RESEARCH_MODULES, "read_url", "get_research_reports", "web_search"}:
                continue
            args = call.get("arguments", {})
            if isinstance(args, str):
                args = json.loads(args)
            content = redact_tool_result(item.get("content", ""), preserve_format=True)
            worker.capture.capture(owner, name, args, content, observation=True, available_at=None)


def restore_classic(worker, run):
    """Publish historical answers as analysis, rechecking any retained execution proofs.

    Args:
        worker: New Desk run before model submission.
        run: Original hydrated archive.

    Raises:
        ValueError: For missing or unsafe recorded artifacts.
        OSError: If the archive cannot be read.
    """
    from .checkpoint import _copy, _local

    source = worker.store.run_dir(run.id)
    ids = _task_node_ids(t.id for t in run.tasks)
    tasks = {ids[t.id]: t for t in run.tasks}
    graph = {key: step.after for key, step in worker.steps.items()}
    for key in TopologicalSorter(graph).static_order():
        task = tasks[key]
        if task.status != TaskStatus.completed or not task.summary or not set(graph[key]) <= worker.reused:
            continue
        owner = uuid4().hex
        work = worker.directory / "nodes" / owner
        work.mkdir(parents=True)
        prefix = Path("artifacts") / task.agent_id / task.id
        for filename in task.artifacts:
            path = Path(filename)
            if not path.is_relative_to(prefix):
                continue
            relative = path.relative_to(prefix).as_posix()
            if is_runtime_path(relative) or relative in {"messages.json", "thread.jsonl", "state.json"}:
                continue
            relative = _relative(relative)
            _copy(_local(source, str(prefix / relative)), work / relative)
        thread = _local(source, f"nodes/{task.agent_id}/{task.id}/thread.jsonl")
        if thread.exists():
            _copy(thread, work / "thread.jsonl")
        capture = worker.capture
        capture.register_attempt(owner, None, 1)
        capture.grants[owner] = True
        _import_observations(worker, owner, work / "thread.jsonl")
        observed = list(capture.ids(owner))
        answer = capture.capture(owner, "delegate_reply", {"symbol": key}, redact_text(task.summary),
                                 observation=False, available_at=None)
        files = export_handoffs(work)
        row = {
            "step_id": key, "role_id": worker.steps[key].role_id, "attempt_id": owner,
            "generation": 1, "blind": False, "blind_group": None, "status": "complete",
            "answer_id": answer, "evidence_ids": observed, "artifacts": files,
            "input_attempts": {p: worker.attempts[p]["attempt_id"] for p in graph[key]},
            "reason": None, "reused_from": run.id, "token_budget": 0,
        }
        worker.generations[key] = 1
        worker.attempts[key] = row
        worker.reused.add(key)
        worker.emit("desk.step.started", {**row, "status": "running"}, task_id=key)
        worker.emit("desk.step.finished", row, task_id=key)
