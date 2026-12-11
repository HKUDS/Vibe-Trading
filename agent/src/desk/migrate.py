"""Offline migration from classic Swarm YAML to Desk authoring definitions."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterable

import yaml
from pydantic import ValidationError

from src.config.paths import get_runtime_root
from src.desk.contracts import PortSpec, RoleRef
from src.desk.definitions import compile_definition, list_role_ids, load_role_card
from src.desk.nodes import COMPUTE_TOOL_NAME
from src.projects.files import locked, write_atomic
from src.swarm import presets
from src.swarm.models import SwarmAgentSpec, SwarmTask
from src.swarm.task_store import validate_dag

_DEFAULT_MATCH_THRESHOLD = 0.30
_MIGRATION_VERSION = 2
# Match the character set used by run_desk for node IDs on disk.
_UNSAFE_NODE_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_LEGACY_TASK_PREFIX = "task."
_SNAPSHOT = PortSpec(name="snapshot", schema="snapshot/v1")


@dataclass(frozen=True, slots=True)
class AgentMatch:
    """A legacy agent and the best scoring Desk role and mode.

    Args:
        agent_id: Identity in the source preset.
        role_id: Namespaced Desk role.
        mode: Named override, or None for the base card.
        score: Structural overlap on a scale of zero to one.
    """

    agent_id: str
    role_id: str
    mode: str | None
    score: float


@dataclass(frozen=True, slots=True)
class PresetMigration:
    """Migration outcome for one source file.

    Args:
        source: Source filename.
        status: Migrated, skipped, needs review, or failed.
        definition_id: Written or previously recorded Desk definition, if any.
        backup: Backup path, if the source was readable.
        matches: Best role and mode match for each agent.
        review: Findings that require manual confirmation.
        node_ids: Pairs of classic task IDs and their Desk node IDs.
        upgraded_from_version: Earlier migration version when a definition was rewritten.
    """

    source: str
    status: str
    definition_id: str | None = None
    backup: str | None = None
    matches: tuple[AgentMatch, ...] = ()
    review: tuple[str, ...] = ()
    node_ids: tuple[tuple[str, str], ...] = ()
    upgraded_from_version: int | None = None


@dataclass(frozen=True, slots=True)
class MigrationReport:
    """Results and report location for one migration invocation.

    Args:
        presets: File results in processing order.
        report_path: Destination of the Markdown report.
    """

    presets: tuple[PresetMigration, ...]
    report_path: Path


@dataclass(frozen=True, slots=True)
class _Candidate:
    role: RoleRef
    mode: str | None
    skills: frozenset[str]
    tools: frozenset[str]
    inputs: tuple[PortSpec, ...]
    outputs: tuple[PortSpec, ...]
    requires_compute: bool


def _mapping(raw: object, label: str) -> dict:
    if not isinstance(raw, dict) or any(not isinstance(key, str) for key in raw):
        raise ValueError(f"{label} must be a mapping with string keys")
    return raw


def _sequence(raw: object, label: str) -> list:
    if not isinstance(raw, list):
        raise ValueError(f"{label} must be a list")
    return raw


def _threshold(desk_dir: Path) -> float:
    path = desk_dir / "migration.yaml"
    if not path.exists():
        return _DEFAULT_MATCH_THRESHOLD
    config = _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), path.name)
    value = config.get("match_threshold", _DEFAULT_MATCH_THRESHOLD)
    if type(value) not in (int, float) or not isfinite(value) or not 0 < value <= 1:
        raise ValueError(f"{path.name}: match_threshold must be a number in (0, 1]")
    return value


def _candidates() -> tuple[_Candidate, ...]:
    candidates = []
    for role_id in sorted(list_role_ids()):
        if not role_id.startswith("builtin/"):
            continue
        card = load_role_card(role_id)
        ref = RoleRef(role_id=role_id, revision=card.revision)
        for mode in (None, *sorted(card.modes, key=lambda item: item.name)):
            fields = {
                field: getattr(card, field) if getattr(mode, field, None) is None else getattr(mode, field)
                for field in ("skills", "data_requirements", "input_ports", "output_fields", "requires_compute")
            }
            candidates.append(_Candidate(
                ref, mode.name if mode else None, frozenset(fields["skills"]),
                frozenset(need.tool_name for need in fields["data_requirements"] if need.tool_name),
                fields["input_ports"], fields["output_fields"], fields["requires_compute"],
            ))
    if not candidates:
        raise ValueError("No packaged Desk roles are available for migration")
    return tuple(candidates)


def _phrase(text: str) -> str:
    return " " + " ".join(re.findall(r"[^\W_]+", text.casefold())) + " "


def _match(agent: SwarmAgentSpec, tasks: list[SwarmTask], candidates: tuple[_Candidate, ...]) -> tuple[
    _Candidate, float, tuple[str, ...],
]:
    skills, tools = set(agent.skills), set(agent.tools)
    prompts = [_phrase(agent.system_prompt), *(_phrase(task.prompt_template) for task in tasks)]

    def score(candidate: _Candidate) -> float:
        # Score explicit skills/tools by Jaccard overlap and prompt phrases by
        # coverage of the candidate's named output ports. Each signal has equal weight.
        signals = [
            len(requested & offered) / len(requested | offered)
            for requested, offered in ((skills, candidate.skills), (tools, candidate.tools))
            if requested
        ]
        if candidate.outputs:
            hits = sum(any(_phrase(port.name) in prompt for prompt in prompts) for port in candidate.outputs)
            signals.append(hits / len(candidate.outputs))
        else:
            signals.append(0.0)
        return sum(signals) / len(signals)

    ranked = sorted(((score(item), item) for item in candidates), key=lambda item: item[0], reverse=True)
    best, winner = ranked[0]
    # A mode sharing all the same structured signals with its base does not
    # outrank it. Expose ties between modes and between roles for review.
    ties = tuple(
        item.role.role_id + (f" / {item.mode}" if item.mode else "")
        for value, item in ranked[1:] if best and value == best
    )
    return winner, best, ties


def _variables(raw: object, review: list[str]) -> list[dict]:
    variables = []
    for entry in _sequence(raw, "variables"):
        fields = {"name": entry} if isinstance(entry, str) else _mapping(entry, "variable")
        variables.append({
            "name": fields.get("name"), "value_type": "string",
            "required": fields.get("required", False),
        })
        omitted = fields.keys() - {"name", "required"}
        if omitted:
            review.append(f"Variable {fields.get('name')!r}: review source fields {', '.join(sorted(omitted))}.")
    return variables


def _step_instructions(system_prompt: str, task_prompt: str) -> str | None:
    if system_prompt.strip() and task_prompt.strip():
        return (
            f"### Original agent instructions\n{system_prompt}\n\n"
            f"### Original task instructions\n{task_prompt}"
        )
    if system_prompt.strip():
        return system_prompt
    if task_prompt.strip():
        return task_prompt
    return None


def _task_node_ids(task_ids: Iterable[str]) -> dict[str, str]:
    by_base = defaultdict(list)
    for task_id in sorted(task_ids):
        by_base["task-" + _UNSAFE_NODE_CHARS.sub("-", task_id).lower()].append(task_id)

    # Reserve natural names before assigning suffixes. Lowercase also prevents
    # collisions between artifact filenames on case-insensitive filesystems.
    used = set(by_base)
    mapping = {}
    for base, group in by_base.items():
        preferred = base.removeprefix("task-")
        if preferred in group:
            group.remove(preferred)
            group.insert(0, preferred)
        first, *collisions = group
        mapping[first] = base
        suffix = 2
        for task_id in collisions:
            while f"{base}-{suffix}" in used:
                suffix += 1
            node_id = f"{base}-{suffix}"
            mapping[task_id] = node_id
            used.add(node_id)
    return mapping


def _report_input(node_id: str, port: str) -> str:
    return f"{node_id}.{port}"


def _graph(
    definition_id: str, source_name: str, variables: list[dict], tasks: list[SwarmTask],
    choices: dict[str, _Candidate], original_prompts: dict[str, str], node_ids: dict[str, str],
) -> dict:
    nodes = [{"node_id": "collect", "kind": "collect", "outputs": [asdict(_SNAPSHOT)]}]
    edges = []
    report_inputs = []
    predecessors = {upstream for task in tasks for upstream in task.depends_on}

    for task in tasks:
        node_id = node_ids[task.id]
        choice = choices[task.agent_id]
        node = {
            "node_id": node_id, "kind": "role", "role_ref": asdict(choice.role), "mode": choice.mode,
        }
        instructions = _step_instructions(original_prompts.get(task.agent_id, ""), task.prompt_template)
        if instructions is not None:
            node["custom_instructions"] = instructions
        if task.tools is not None:
            node["data_requirement_tools"] = sorted(choice.tools.intersection(task.tools))
        nodes.append(node)
        parents = [node_ids[item] for item in task.depends_on] or ["collect"]
        edges.extend({"source": parent, "target": node_id} for parent in parents)
        if task.id not in predecessors:
            edges.append({"source": node_id, "target": "report"})
        for port in choice.inputs:
            if port.name == _SNAPSHOT.name and port.schema == _SNAPSHOT.schema:
                edges.append({
                    "source": "collect", "target": node_id,
                    "binding": {"output_port": _SNAPSHOT.name, "input_port": port.name},
                })
        for port in choice.outputs:
            # Keep every typed role output available to the fixed report endpoint.
            name = _report_input(node_id, port.name)
            report_inputs.append({"name": name, "schema": port.schema})
            edges.append({
                "source": node_id, "target": "report",
                "binding": {"output_port": port.name, "input_port": name, "required": False},
            })

    nodes.append({
        "node_id": "report", "kind": "report", "inputs": report_inputs,
        "outputs": [{"name": "report_md", "schema": "report_md/v1"}],
    })
    return {
        "definition_id": definition_id, "revision": 1, "migrated_from": source_name,
        "variables": variables, "nodes": nodes, "edges": edges,
    }


def _review_inputs(task: SwarmTask, review: list[str]) -> None:
    for alias, source in task.input_tasks().items():
        review.append(f"Task {task.id!r}: remap input_from {alias!r} from task {source!r} to typed ports.")
        binding = task.input_from[alias]
        if isinstance(binding, str):
            continue
        if binding.get("kinds"):
            review.append(f"Task {task.id!r} input {alias!r}: confirm evidence kinds {', '.join(binding['kinds'])}.")
        for selection in binding.get("files", []):
            review.append(
                f"Task {task.id!r} input {alias!r}: confirm selected file from {source!r}: "
                f"{json.dumps(selection, ensure_ascii=False, sort_keys=True)}."
            )


def _convert(
    data: bytes,
    definition_id: str,
    source_name: str,
    candidates: tuple[_Candidate, ...],
    threshold: float,
    matches: list[AgentMatch],
    review: list[str],
    node_ids: dict[str, str],
) -> dict | None:
    raw = _mapping(yaml.safe_load(data), "Swarm preset")
    agent_rows = _sequence(raw.get("agents", []), "agents")
    if not agent_rows:
        raise ValueError("No agents declared")

    agents = {}
    for item in agent_rows:
        fields = _mapping(item, "agent")
        agent = SwarmAgentSpec.model_validate({
            "id": fields.get("id"), "role": fields.get("role", ""),
            "system_prompt": fields.get("system_prompt", ""),
            "tools": fields.get("tools", []), "skills": fields.get("skills", []),
        })
        if not agent.id.strip() or agent.id in agents:
            raise ValueError(f"Empty or duplicate agent ID {agent.id!r}")
        agents[agent.id] = agent
        omitted = fields.keys() - {"id", "role", "system_prompt", "tools", "skills"}
        if omitted:
            review.append(f"Agent {agent.id!r}: review source settings {', '.join(sorted(omitted))}.")

    tasks = []
    by_agent = defaultdict(list)
    for item in _sequence(raw.get("tasks", []), "tasks"):
        fields = _mapping(item, "task")
        task = SwarmTask.model_validate({
            "id": fields.get("id"), "agent_id": fields.get("agent_id"),
            "prompt_template": fields.get("prompt_template", ""),
            "depends_on": fields.get("depends_on", []),
            "input_from": fields.get("input_from", {}), "tools": fields.get("tools"),
        })
        if not task.id.strip() or task.agent_id not in agents:
            raise ValueError(f"Invalid task ID or agent reference in task {task.id!r}")
        task.effective_tools(agents[task.agent_id])
        tasks.append(task)
        by_agent[task.agent_id].append(task)

    available_tools = set().union(*(item.tools for item in candidates))
    if any(item.requires_compute for item in candidates):
        available_tools.add(COMPUTE_TOOL_NAME)
    choices = {}
    original_prompts = {}
    for agent in agents.values():
        choice, score, ties = _match(agent, by_agent[agent.id], candidates)
        choices[agent.id] = choice
        matches.append(AgentMatch(agent.id, choice.role.role_id, choice.mode, score))
        if score < threshold:
            if agent.system_prompt.strip():
                original_prompts[agent.id] = agent.system_prompt
                detail = "The original system_prompt is kept as migrated custom instructions on its steps."
            else:
                detail = "The source has no non-empty system_prompt to preserve."
            review.append(f"Agent {agent.id!r} scored below {threshold:.3f}. {detail}")
        elif agent.system_prompt.strip():
            review.append(f"Agent {agent.id!r}: compare the selected card with the source system_prompt in the backup.")
        if ties:
            review.append(f"Agent {agent.id!r} also tied with {', '.join(ties)}.")
        unknown = set(agent.tools) - available_tools
        if unknown:
            review.append(f"Agent {agent.id!r}: tools not declared by any packaged Desk role: {', '.join(sorted(unknown))}.")
        card_tools = choice.tools | {COMPUTE_TOOL_NAME} if choice.requires_compute else choice.tools
        tool_changes = set(agent.tools) ^ card_tools
        if tool_changes:
            review.append(f"Agent {agent.id!r}: review changed card tool declarations: {', '.join(sorted(tool_changes))}.")
        if not by_agent[agent.id]:
            review.append(f"Agent {agent.id!r} has no task and cannot be represented as a step.")

    if not tasks:
        raise ValueError("No tasks declared")
    validate_dag(tasks)
    blocked = False
    for task in tasks:
        _review_inputs(task, review)
        if task.tools is None:
            continue
        choice = choices[task.agent_id]
        card_tools = choice.tools | {COMPUTE_TOOL_NAME} if choice.requires_compute else choice.tools
        extras = sorted(set(task.tools) - card_tools)
        if extras:
            review.append(f"Task {task.id!r}: tools outside the selected card were omitted: {', '.join(extras)}.")
        if choice.requires_compute and COMPUTE_TOOL_NAME not in task.tools:
            blocked = True
            review.append(
                f"Task {task.id!r}: STOP: the selected card requires {COMPUTE_TOOL_NAME}, "
                "which its legacy task whitelist excludes. Confirm another role or compute permission."
            )
    omitted = raw.keys() - {"agents", "tasks", "variables", "name"}
    if omitted:
        review.append(f"Review source preset fields {', '.join(sorted(omitted))}.")
    stem = definition_id.split("/", 1)[1]
    if raw.get("name", stem) != stem:
        review.append("The source name differs from its filename. The Desk ID follows Swarm filename lookup.")
    variables = _variables(raw.get("variables", []), review)
    if blocked:
        return None
    node_ids.update(_task_node_ids(task.id for task in tasks))
    document = _graph(definition_id, source_name, variables, tasks, choices, original_prompts, node_ids)
    compile_definition(document)
    return document


def _publish_file(path: Path, data: bytes, *, replace_existing: bool = False) -> None:
    """Publish a complete file from a private temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace_existing:
            temporary.replace(path)
        else:
            os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _backup(source: Path, directory: Path, data: bytes, digest: str) -> Path:
    path = directory / source.name
    try:
        _publish_file(path, data)
    except FileExistsError:
        if path.read_bytes() != data:
            path = directory / digest / source.name
            try:
                _publish_file(path, data)
            except FileExistsError:
                if path.read_bytes() != data:
                    raise ValueError(f"Existing backup does not match the source at {path}") from None
    return path


def _read_state(path: Path) -> dict:
    if not path.exists():
        return {}
    raw = _mapping(json.loads(path.read_text(encoding="utf-8")), path.name)
    if raw.get("version") not in (1, _MIGRATION_VERSION):
        raise ValueError(f"{path.name}: unsupported migration state version")
    state = _mapping(raw.get("presets"), f"{path.name} presets")
    for entry in state.values():
        receipt = _mapping(entry, f"{path.name} receipt")
        result = _mapping(receipt.get("result"), f"{path.name} receipt result")
        if type(receipt.get("committed")) is not bool or not isinstance(receipt.get("output_hash"), str):
            raise ValueError(f"{path.name}: invalid migration receipt")
        version = receipt.get("migration_version", 1)
        if version not in (1, _MIGRATION_VERSION):
            raise ValueError(f"{path.name}: unsupported receipt migration version")
        if "previous_output_hash" in receipt and (
            version != _MIGRATION_VERSION or receipt["committed"] or not isinstance(receipt["previous_output_hash"], str)
        ):
            raise ValueError(f"{path.name}: invalid pending upgrade receipt")
        try:
            definition_id = RoleRef(role_id=result.get("definition_id"), revision=1).role_id
            if not definition_id.startswith("user/"):
                raise ValueError("Migration receipts must refer to user definitions")
            _saved_result(receipt)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{path.name}: invalid migration receipt result") from exc
    return state


def _write_state(path: Path, state: dict) -> None:
    state_json = {"version": _MIGRATION_VERSION, "presets": state}
    write_atomic(path, json.dumps(state_json, indent=2, ensure_ascii=False) + "\n")


def _saved_result(receipt: dict) -> PresetMigration:
    result = receipt["result"]
    return PresetMigration(**{
        **result, "matches": tuple(AgentMatch(**match) for match in result["matches"]),
        "review": tuple(result["review"]),
        "node_ids": tuple((task_id, node_id) for task_id, node_id in result.get("node_ids", ())),
    })


def _rewrite_legacy_ids(document: dict) -> dict[str, str]:
    task_ids = [
        node["node_id"].removeprefix(_LEGACY_TASK_PREFIX)
        for node in document["nodes"] if node["node_id"].startswith(_LEGACY_TASK_PREFIX)
    ]
    node_ids = _task_node_ids(task_ids)
    renames = {_LEGACY_TASK_PREFIX + task_id: node_id for task_id, node_id in node_ids.items()}
    report_ports = {}
    for edge in document["edges"]:
        old_source = edge["source"]
        edge["source"] = renames.get(old_source, old_source)
        edge["target"] = renames.get(edge["target"], edge["target"])
        binding = edge.get("binding")
        if binding and edge["target"] == "report" and old_source in renames:
            new_port = _report_input(edge["source"], binding["output_port"])
            report_ports[binding["input_port"]] = new_port
            binding["input_port"] = new_port
    for node in document["nodes"]:
        node["node_id"] = renames.get(node["node_id"], node["node_id"])
        if node["node_id"] == "report":
            for port in node["inputs"]:
                port["name"] = report_ports.get(port["name"], port["name"])
    document["revision"] += 1
    return node_ids


def _upgrade_receipt(digest: str, target_dir: Path, state_path: Path, state: dict) -> PresetMigration | None:
    receipt = state[digest]
    old_hash = receipt.get("previous_output_hash")
    if receipt.get("migration_version", 1) == 1:
        old_hash = receipt["output_hash"]
    if old_hash is None:
        return None

    previous = _saved_result(receipt)
    stem = previous.definition_id.split("/", 1)[1]
    destination = target_dir / f"{stem}.yaml"
    try:
        # The editor uses the same lock when saving or deleting definitions.
        with locked(target_dir / ".definitions.lock"):
            if destination.is_symlink():
                raise ValueError("Existing definition is a symlink")
            if not destination.exists() and not receipt["committed"] and "previous_output_hash" not in receipt:
                return None  # The original migration never published its definition.
            data = destination.read_bytes()
            output_hash = sha256(data).hexdigest()
            if "previous_output_hash" not in receipt or output_hash != receipt["output_hash"]:
                if output_hash != old_hash:
                    raise ValueError("Existing definition differs from the recorded migration output")
                document = _mapping(yaml.safe_load(data), "Saved Desk definition")
                node_ids = _rewrite_legacy_ids(document)
                compile_definition(document)
                rendered = yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode("utf-8")
                success = replace(previous, node_ids=tuple(node_ids.items()), upgraded_from_version=1)
                receipt = {
                    "result": asdict(success), "output_hash": sha256(rendered).hexdigest(),
                    "migration_version": _MIGRATION_VERSION, "committed": False, "previous_output_hash": old_hash,
                }
                _write_state(state_path, {**state, digest: receipt})
                state[digest] = receipt
                _publish_file(destination, rendered, replace_existing=True)
            committed = {key: value for key, value in receipt.items() if key != "previous_output_hash"}
            committed["committed"] = True
            _write_state(state_path, {**state, digest: committed})
            state[digest] = committed
            return _saved_result(committed)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return replace(previous, status="needs review", upgraded_from_version=None, review=(
            *previous.review, f"Node ID upgrade for {previous.definition_id} could not finish: {exc}.",
        ))


def _one_file(
    source: Path, target_dir: Path, backups: Path, state_path: Path, state: dict,
    candidates: tuple[_Candidate, ...], threshold: float,
) -> PresetMigration:
    result = PresetMigration(source.name, "failed")
    matches: list[AgentMatch] = []
    review: list[str] = []
    try:
        data = source.read_bytes()
        digest = sha256(data).hexdigest()
        receipt = state.get(digest)
        if receipt is not None:
            upgraded = _upgrade_receipt(digest, target_dir, state_path, state)
            if upgraded is not None:
                return replace(upgraded, source=source.name)
            previous = _saved_result(receipt)
            if receipt["committed"]:
                return replace(previous, source=source.name, status="skipped")
            # Recover a definition published just before the receipt was committed.
            pending_id = previous.definition_id.split("/", 1)[1]
            published = target_dir / f"{pending_id}.yaml"
            if published.is_file() and sha256(published.read_bytes()).hexdigest() == receipt["output_hash"]:
                receipt["committed"] = True
                _write_state(state_path, state)
                return replace(previous, source=source.name, status="skipped")

        backup = _backup(source, backups, data, digest)
        result = replace(result, backup=str(backup))
        definition_id = RoleRef(role_id=f"user/{source.stem}", revision=1).role_id
        destination = target_dir / f"{source.stem}.yaml"
        node_ids: dict[str, str] = {}
        document = _convert(data, definition_id, source.name, candidates, threshold, matches, review, node_ids)
        if destination.exists() or destination.is_symlink():
            raise ValueError(f"Duplicate definition ID {definition_id!r}. Review the existing definition before reimporting.")
        if document is None:
            return replace(result, status="needs review", matches=tuple(matches), review=tuple(review))

        rendered = yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode("utf-8")
        success = replace(
            result, status="migrated", definition_id=definition_id, matches=tuple(matches), review=tuple(review),
            node_ids=tuple(node_ids.items()),
        )
        state[digest] = {
            "result": asdict(success), "output_hash": sha256(rendered).hexdigest(),
            "migration_version": _MIGRATION_VERSION, "committed": False,
        }
        _write_state(state_path, state)
        try:
            _publish_file(destination, rendered)
        except FileExistsError:
            del state[digest]
            _write_state(state_path, state)
            raise ValueError(f"Duplicate definition ID {definition_id!r} during publication.") from None
        state[digest]["committed"] = True
        _write_state(state_path, state)
        return success
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        review.append(f"Invalid YAML{line}.")
    except ValidationError as exc:
        # Pydantic errors can contain raw legacy prompts. Report only field diagnostics.
        review.extend(
            f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
            for error in exc.errors(include_input=False, include_context=False)
        )
    except (OSError, ValueError) as exc:
        review.append(str(exc))
    return replace(result, matches=tuple(matches), review=tuple(review))


def _markdown(results: tuple[PresetMigration, ...], threshold: float) -> str:
    lines = ["# Desk migration report", "", f"Minimum role match score: {threshold:.3f}", ""]
    if not results:
        lines.append("No Swarm YAML presets found.")
    for result in results:
        lines += [f"## {result.source}", "", f"- Result: {result.status}"]
        if result.definition_id:
            lines.append(f"- Definition: {result.definition_id}")
        if result.backup:
            lines.append(f"- Backup: {result.backup}")
        if result.upgraded_from_version is not None:
            lines.append(f"- Node IDs upgraded from migration version {result.upgraded_from_version}.")
        for match in result.matches:
            mode = f" / {match.mode}" if match.mode else " / base"
            lines.append(f"- Agent {match.agent_id}: {match.role_id}{mode} ({match.score:.3f})")
        lines.extend(f"- Manual confirmation: {item}" for item in result.review)
        if result.node_ids:
            lines.extend(["", "| Classic task ID | Desk node ID |", "| --- | --- |"])
            for task_id, node_id in result.node_ids:
                label = escape(json.dumps(task_id, ensure_ascii=False)).replace("|", "&#124;")
                lines.append(f"| <code>{label}</code> | `{node_id}` |")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _migrate(
    sources: Iterable[Path], target_dir: Path, backup_dir: Path, *, upgrade_unseen: bool = False,
) -> MigrationReport:
    desk_dir = target_dir.parent
    report_path = desk_dir / "migration_report.md"
    state_path = desk_dir / "migration_state.json"
    backups = backup_dir / f".migrated_backup_{datetime.now(timezone.utc).date().isoformat()}"
    with locked(desk_dir / ".migration.lock"):
        threshold = _threshold(desk_dir)
        state = _read_state(state_path)
        paths = tuple(sources)
        candidates = _candidates() if paths else ()
        results = [_one_file(path, target_dir, backups, state_path, state, candidates, threshold) for path in paths]
        if upgrade_unseen:
            reported = {result.definition_id for result in results}
            for digest, receipt in state.items():
                if receipt["result"]["definition_id"] not in reported:
                    upgraded = _upgrade_receipt(digest, target_dir, state_path, state)
                    if upgraded is not None:
                        results.append(upgraded)
                        reported.add(upgraded.definition_id)
        if results or not report_path.is_file():
            write_atomic(report_path, _markdown(tuple(results), threshold))
    return MigrationReport(tuple(results), report_path)


def migrate_user_presets(source_dir: Path, target_dir: Path) -> MigrationReport:
    """Migrate a directory's Swarm YAML files and upgrade saved definitions.

    Args:
        source_dir: Classic user presets directory. Originals remain in place.
        target_dir: Desk definitions directory. The report and state live beside it.

    Returns:
        Per-file outcomes and the path to the written Markdown report.

    Raises:
        OSError: If the batch cannot access its configuration, lock, state or report.
        ValueError: If the migration configuration, state or role catalog is invalid.
        yaml.YAMLError: If the migration configuration YAML is malformed.
    """
    source_dir = Path(source_dir)
    sources = sorted(path for path in source_dir.glob("*.yaml") if path.is_file())
    return _migrate(sources, Path(target_dir), source_dir, upgrade_unseen=True)


def ensure_user_presets_migrated() -> MigrationReport:
    """Migrate current presets and upgrade definitions from earlier migrations.

    Returns:
        The report for the scan. Resolve per-preset failures from its entries.

    Raises:
        OSError: If the batch cannot access its configuration, lock, state or report.
        ValueError: If the migration configuration, state or role catalog is invalid.
        yaml.YAMLError: If the migration configuration YAML is malformed.
    """
    root = get_runtime_root()
    runtime_presets = root / "swarm" / "presets"
    sources: dict[Path, Path] = {}
    for directory in (presets.USER_PRESETS_DIR, runtime_presets):
        for path in sorted(directory.glob("*.yaml")):
            if path.is_file():
                sources.setdefault(path.resolve(), path)
    return _migrate(sources.values(), root / "desk" / "definitions", runtime_presets, upgrade_unseen=True)


def import_user_preset(source: Path) -> MigrationReport:
    """Migrate a single user-specified Swarm YAML file into the active runtime root.

    Args:
        source: Explicit path to the classic preset to import.

    Returns:
        A one-entry migration report using the same backups and receipts as a batch.

    Raises:
        OSError: If the batch cannot access its configuration, lock, state or report.
        ValueError: If the file extension, configuration, state or role catalog is invalid.
        yaml.YAMLError: If the migration configuration YAML is malformed.
    """
    source = Path(source).expanduser()
    if source.suffix != ".yaml":
        raise ValueError("Desk import expects a .yaml Swarm preset")
    root = get_runtime_root()
    return _migrate((source,), root / "desk" / "definitions", root / "swarm" / "presets")
