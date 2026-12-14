"""Offline migration from classic Swarm YAML to Desk authoring definitions."""

from __future__ import annotations

import json
import os
import re
import stat
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterable
from unicodedata import normalize

import yaml
from pydantic import ValidationError

from src.config.paths import get_runtime_root
from src.desk.contracts import PortSpec, RoleRef
from src.desk.definitions import (
    _atomic_text_at, _check_directory, _directory_handle, _read_bytes_at, _regular_bytes, _split_ref, compile_definition,
    list_role_ids, load_role_card, valid_definition_name,
)
from src.desk.nodes import COMPUTE_TOOL_NAME
from src.projects.files import locked, write_atomic
from src.swarm import presets
from src.run_store.models import SwarmAgentSpec, SwarmTask
from src.run_store.task_store import validate_dag

_DEFAULT_MATCH_THRESHOLD = 0.30
_DEFAULT_MAX_YAML_BYTES = 1_048_576
_MAX_YAML_DEPTH = 64
_MAX_YAML_NODES = 100_000
_MIGRATION_VERSION = 3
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
        backup_missing: Whether a recorded backup is missing or is no longer a regular file.
    """

    source: str
    status: str
    definition_id: str | None = None
    backup: str | None = None
    matches: tuple[AgentMatch, ...] = ()
    review: tuple[str, ...] = ()
    node_ids: tuple[tuple[str, str], ...] = ()
    upgraded_from_version: int | None = None
    backup_missing: bool = False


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


def _source_label(filename: str) -> str:
    # Keep the raw filename in the receipt and a single line in the definition.
    return filename if filename.isprintable() else filename.encode("unicode_escape").decode("ascii")


def _settings(desk_dir: Path) -> tuple[float, int]:
    path = desk_dir / "migration.yaml"
    if not path.exists():
        return _DEFAULT_MATCH_THRESHOLD, _DEFAULT_MAX_YAML_BYTES
    config = _mapping(_bounded_yaml(_source_bytes(path, _DEFAULT_MAX_YAML_BYTES)), path.name)
    value = config.get("match_threshold", _DEFAULT_MATCH_THRESHOLD)
    byte_limit = config.get("max_yaml_bytes", _DEFAULT_MAX_YAML_BYTES)
    if type(value) not in (int, float) or not isfinite(value) or not 0 < value <= 1:
        raise ValueError(f"{path.name}: match_threshold must be a number in (0, 1]")
    if type(byte_limit) is not int or byte_limit <= 0:
        raise ValueError(f"{path.name}: max_yaml_bytes must be a positive integer")
    return value, byte_limit


def _read_bounded_source(source: Path, limit: int | None, directory: int | None) -> bytes:
    def signature(info: os.stat_result) -> tuple:
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    name = source if directory is None else source.name
    before = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("The source must be a regular file (symbolic links are excluded).")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if signature(before) != signature(opened):
            raise ValueError("Source changed while opening; retry after saving has finished.")
        if limit is not None and opened.st_size > limit:
            raise ValueError(f"Source exceeds max_yaml_bytes ({limit}); no backup was written.")
        data = stream.read() if limit is None else stream.read(limit + 1)
        if limit is not None and len(data) > limit:
            raise ValueError(f"Source exceeds max_yaml_bytes ({limit}); no backup was written.")
        after = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if signature(opened) != signature(os.fstat(stream.fileno())) or signature(opened) != signature(after):
            raise ValueError("Source changed while reading; retry after saving has finished.")
    return data


def _source_bytes(source: Path, limit: int | None) -> bytes:
    if os.open not in os.supports_dir_fd:
        if source.parent.is_symlink():
            raise ValueError("The source directory must not be a symbolic link.")
        return _read_bounded_source(source, limit, None)
    directory = os.open(source.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        return _read_bounded_source(source, limit, directory)
    finally:
        os.close(directory)


class _PresetLoader(yaml.SafeLoader):
    _depth = 0

    def compose_node(self, parent, index):
        if self._depth >= _MAX_YAML_DEPTH:
            raise ValueError(f"YAML nesting exceeds {_MAX_YAML_DEPTH} levels.")
        self._depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1


def _bounded_yaml(data: bytes) -> object:
    # Charge repeated anchors by expanded size before SafeLoader constructs
    # objects or flattens merge keys. Shared, acyclic anchors still work.
    sizes: dict[yaml.Node, tuple[int, int]] = {}
    visiting: set[yaml.Node] = set()

    def measure(node: yaml.Node) -> tuple[int, int]:
        if node in visiting:
            raise ValueError("Recursive YAML aliases are not supported.")
        if node in sizes:
            return sizes[node]
        visiting.add(node)
        size = depth = 1
        children = ()
        if isinstance(node, yaml.MappingNode):
            children = (child for pair in node.value for child in pair)
        elif isinstance(node, yaml.SequenceNode):
            children = node.value
        for child in children:
            child_size, child_depth = measure(child)
            size += child_size
            depth = max(depth, child_depth + 1)
            if size > _MAX_YAML_NODES or depth > _MAX_YAML_DEPTH:
                raise ValueError("Expanded YAML exceeds the nesting or structure limit.")
        visiting.remove(node)
        sizes[node] = size, depth
        return sizes[node]

    loader = _PresetLoader(data)
    try:
        node = loader.get_single_node()
        if node is None:
            return None
        measure(node)
        return loader.construct_document(node)
    finally:
        loader.dispose()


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
            **({"default": fields["default"]} if "default" in fields else {}),
        })
        omitted = fields.keys() - {"name", "required", "default"}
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
    agents: dict[str, SwarmAgentSpec],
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
        aliases = []
        for alias, source in task.input_tasks().items():
            selection = task.input_from[alias]
            detail = selection if isinstance(selection, dict) else {"task": source}
            aliases.append(f"Input alias {alias!r} refers to upstream step {node_ids[source]!r}: "
                           + json.dumps(detail, ensure_ascii=False, sort_keys=True))
        if aliases:
            instructions = "\n\n".join(part for part in (instructions, "\n".join(aliases)) if part)
        if instructions is not None:
            node["custom_instructions"] = instructions
        agent = agents[task.agent_id]
        node["execution"] = {key: getattr(agent, key) for key in
                             ("model_name", "max_iterations", "timeout_seconds", "max_retries")
                             if getattr(agent, key) is not None}
        node["tool_allowlist"] = task.effective_tools(agent)
        node["skill_allowlist"] = list(agent.skills)
        node["data_requirement_tools"] = sorted(choice.tools.intersection(node["tool_allowlist"]))
        handoffs = []
        evidence_handoffs = []
        for alias, upstream in task.input_tasks().items():
            selection = task.input_from[alias]
            producer = node_ids[upstream]
            kinds = ["observation", "calculation", "analysis"] if isinstance(selection, str) else selection.get("kinds", [])
            if kinds:
                evidence_handoffs.append({"source": producer, "kinds": list(kinds)})
            if isinstance(selection, str) or "analysis" in selection.get("kinds", []):
                handoffs.append({"source": producer, "path": "*", "copy_to": "upstream/" + producer,
                                 "execution": False})
            for item in [] if isinstance(selection, str) else selection.get("files", []):
                item = {"path": item} if isinstance(item, str) else item
                handoffs.append({"source": producer, "path": item["path"],
                                 "copy_to": item.get("copy_to", "upstream/" + producer + "/" + item["path"]),
                                 "execution": item.get("execution", False)})
        if handoffs:
            node["handoffs"] = handoffs
        if evidence_handoffs:
            node["evidence_handoffs"] = evidence_handoffs
        nodes.append(node)
        parents = [node_ids[item] for item in dict.fromkeys([*task.depends_on, *task.blocked_by,
                                                          *task.input_tasks().values()])] or ["collect"]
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
        review.append(f"Task {task.id!r}: preserved input_from {alias!r} from task {source!r}.")
        binding = task.input_from[alias]
        if isinstance(binding, str):
            continue
        if binding.get("kinds"):
            review.append(f"Task {task.id!r} input {alias!r}: confirm evidence kinds {', '.join(binding['kinds'])}.")
        for selection in binding.get("files", []):
            review.append(
                f"Task {task.id!r} input {alias!r}: preserved selected file from {source!r}: "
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
    raw = _mapping(_bounded_yaml(data), "Swarm preset")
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
            **{key: fields[key] for key in ("model_name", "max_iterations", "timeout_seconds", "max_retries")
               if key in fields},
        })
        if not agent.id.strip() or agent.id in agents:
            raise ValueError(f"Empty or duplicate agent ID {agent.id!r}")
        agents[agent.id] = agent
        omitted = fields.keys() - {"id", "role", "system_prompt", "tools", "skills",
                                   "model_name", "max_iterations", "timeout_seconds", "max_retries"}
        if omitted:
            review.append(f"Agent {agent.id!r}: review source settings {', '.join(sorted(omitted))}.")

    tasks = []
    by_agent = defaultdict(list)
    for item in _sequence(raw.get("tasks", []), "tasks"):
        fields = _mapping(item, "task")
        task = SwarmTask.model_validate({
            "id": fields.get("id"), "agent_id": fields.get("agent_id"),
            "prompt_template": fields.get("prompt_template", ""),
            "depends_on": fields.get("depends_on", []), "blocked_by": fields.get("blocked_by", []),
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
    original_prompts = {agent.id: agent.system_prompt for agent in agents.values() if agent.system_prompt.strip()}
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
            review.append(f"Agent {agent.id!r}: original system_prompt retained as step instructions.")
        if ties:
            review.append(f"Agent {agent.id!r} also tied with {', '.join(ties)}.")
        unknown = set(agent.tools) - available_tools
        if unknown:
            review.append(f"Agent {agent.id!r}: retained explicit tools beyond packaged role cards: {', '.join(sorted(unknown))}.")
        card_tools = choice.tools | {COMPUTE_TOOL_NAME} if choice.requires_compute else choice.tools
        tool_changes = set(agent.tools) ^ card_tools
        if tool_changes:
            review.append(f"Agent {agent.id!r}: original tool whitelist retained: {', '.join(sorted(agent.tools))}.")
        if not by_agent[agent.id]:
            review.append(f"Agent {agent.id!r} has no task and cannot be represented as a step.")

    if not tasks:
        raise ValueError("No tasks declared")
    validate_dag(tasks)
    for task in tasks:
        _review_inputs(task, review)
        if task.tools is None:
            continue
        choice = choices[task.agent_id]
        card_tools = choice.tools | {COMPUTE_TOOL_NAME} if choice.requires_compute else choice.tools
        extras = sorted(set(task.tools) - card_tools)
        if extras:
            review.append(f"Task {task.id!r}: retained task tools beyond the selected card: {', '.join(extras)}.")
    omitted = raw.keys() - {"agents", "tasks", "variables", "name"}
    if omitted:
        review.append(f"Review source preset fields {', '.join(sorted(omitted))}.")
    stem = Path(source_name).stem
    if raw.get("name", stem) != stem:
        review.append("The source name differs from its filename. The Desk ID follows Swarm filename lookup.")
    variables = _variables(raw.get("variables", []), review)
    node_ids.update(_task_node_ids(task.id for task in tasks))
    document = _graph(definition_id, _source_label(source_name), variables, tasks, choices, original_prompts, node_ids, agents)
    document["display_name"] = stem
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
    if directory.is_symlink():
        raise ValueError("The backup directory must not be a symbolic link.")
    path = directory / source.name
    try:
        _publish_file(path, data)
    except FileExistsError:
        if path.is_symlink():
            raise ValueError("Existing backup must be a regular file.")
        if path.stat().st_size != len(data) or _source_bytes(path, len(data)) != data:
            path = directory / digest / source.name
            if path.parent.is_symlink():
                raise ValueError("The backup directory must not be a symbolic link.")
            try:
                _publish_file(path, data)
            except FileExistsError:
                if _source_bytes(path, len(data)) != data:
                    raise ValueError(f"Existing backup does not match the source at {path}") from None
    return path


def _read_state(path: Path, *, directory: int | None = None) -> dict:
    try:
        if directory is not None:
            data = _read_bytes_at(path, directory)
        else:
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise ValueError(f"{path.name}: migration state must be a regular file")
            data = path.read_bytes()
    except FileNotFoundError:
        return {}
    raw = _mapping(json.loads(data), path.name)
    if raw.get("version") not in (1, 2, _MIGRATION_VERSION):
        raise ValueError(f"{path.name}: unsupported migration state version")
    state = _mapping(raw.get("presets"), f"{path.name} presets")
    for entry in state.values():
        receipt = _mapping(entry, f"{path.name} receipt")
        result = _mapping(receipt.get("result"), f"{path.name} receipt result")
        if not isinstance(result.get("source"), str):
            raise ValueError(f"{path.name}: invalid migration receipt source filename")
        if type(receipt.get("committed")) is not bool or not isinstance(receipt.get("output_hash"), str):
            raise ValueError(f"{path.name}: invalid migration receipt")
        version = receipt.get("migration_version", 1)
        if version not in (1, 2, _MIGRATION_VERSION):
            raise ValueError(f"{path.name}: unsupported receipt migration version")
        if "previous_output_hash" in receipt and (
            version not in (2, _MIGRATION_VERSION) or receipt["committed"] or not isinstance(receipt["previous_output_hash"], str)
        ):
            raise ValueError(f"{path.name}: invalid pending upgrade receipt")
        if "source_path" in receipt and (
            not isinstance(receipt["source_path"], str)
            or not isinstance(receipt.get("source_hash"), str)
        ):
            raise ValueError(f"{path.name}: invalid source identity")
        if "revisions" in receipt and (
            not isinstance(receipt["revisions"], list)
            or any(type(revision) is not int or revision < 1 for revision in receipt["revisions"])
        ):
            raise ValueError(f"{path.name}: invalid definition revisions")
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


def _receipt_for(state: dict, definition_id: str, source: str):
    for key, receipt in state.items():
        result = receipt["result"]
        if result["definition_id"] == definition_id and _source_label(result["source"]) == source:
            yield key, receipt


def _matches_revision(receipt: dict, definition_id: str, revision: int, destination: Path) -> bool:
    revisions = receipt.get("revisions")
    if receipt["committed"] and revisions is not None:
        return revision in revisions
    # Legacy and interrupted receipts have a byte-level proof of publication.
    data = _regular_bytes(destination)
    known_hashes = {receipt["output_hash"], receipt.get("previous_output_hash")}
    previous = receipt.get("previous")
    if previous is not None:
        known_hashes.add(previous["output_hash"])
        if previous["committed"] and revision in previous.get("revisions", ()):
            return True
    if sha256(data).hexdigest() not in known_hashes:
        return False
    document = _mapping(_bounded_yaml(data), "Saved Desk definition")
    return document.get("definition_id", definition_id) == definition_id and document.get("revision") == revision


def trusted_migration(definition_id: str, source: str, revision: object) -> bool:
    """Check migration provenance against the runtime's publication receipts.

    Args:
        definition_id: Namespaced user definition ID.
        source: Claimed original filename.
        revision: Definition revision shown in the authoring document.

    Returns:
        Whether the migrator has authorized the definition, source and revision.
    """
    if type(revision) is not int:
        return False
    desk = get_runtime_root() / "desk"
    try:
        namespace, name = _split_ref(definition_id, roles=False)
        if namespace != "user":
            return False
        with _directory_handle(desk) as directory:
            state = _read_state(desk / "migration_state.json", directory=directory)
        destination = desk / "definitions" / f"{name}.yaml"
        return any(
            _matches_revision(receipt, definition_id, revision, destination)
            for _, receipt in _receipt_for(state, definition_id, source)
        )
    except (OSError, ValueError, yaml.YAMLError, RecursionError):
        return False


def record_migration_edit(definition_id: str, source: str, revision: int, *, directory: int | None) -> None:
    """Authorize the successor to a trusted migrated definition.

    The editor holds the migration and definition locks through publication.

    Args:
        definition_id: Namespaced user definition ID.
        source: Preserved source filename.
        revision: Current, positively matched definition revision.
        directory: Descriptor for the locked Desk directory when supported.

    Raises:
        ValueError: If the existing tuple does not match a migration receipt.
    """
    desk = get_runtime_root() / "desk"
    state_path = desk / "migration_state.json"
    state = _read_state(state_path, directory=directory)
    destination = desk / "definitions" / f"{definition_id.removeprefix('user/')}.yaml"
    for key, receipt in _receipt_for(state, definition_id, source):
        if _matches_revision(receipt, definition_id, revision, destination):
            revisions = {*receipt.get("revisions", ()), revision, revision + 1}
            state[key] = {**receipt, "revisions": sorted(revisions), "committed": True}
            state[key].pop("previous_output_hash", None)
            state[key].pop("previous", None)
            content = json.dumps({"version": _MIGRATION_VERSION, "presets": state}, indent=2, ensure_ascii=False) + "\n"
            _atomic_text_at(state_path, content, directory)
            return
    raise ValueError("The existing definition is missing a trusted migration receipt.")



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


def _bind_legacy_receipt(
    state_path: Path, state: dict, digest: str, receipt: dict, source: Path, data: bytes,
) -> dict:
    if sha256(data).hexdigest() != receipt["output_hash"]:
        raise ValueError("Existing definition differs from the recorded migration output.")
    document = _mapping(_bounded_yaml(data), "Saved Desk definition")
    revision = document.get("revision")
    if document.get("definition_id") != receipt["result"]["definition_id"] or type(revision) is not int or revision < 1:
        raise ValueError("Existing definition does not match the recorded identity and revision.")
    source_path = _source_key(source)
    source_key = f"source:{source_path}"
    bound = {
        **receipt, "source_path": source_path, "source_hash": digest,
        "committed": True, "revisions": sorted({*receipt.get("revisions", ()), revision}),
    }
    updated = {key: value for key, value in state.items() if key != digest}
    updated[source_key] = bound
    _write_state(state_path, updated)
    del state[digest]
    state[source_key] = bound
    return bound


def _upgrade_receipt(
    key: str, target_dir: Path, state_path: Path, state: dict, *, source: Path | None = None,
    candidates: tuple[_Candidate, ...] | None = None,
) -> PresetMigration | None:
    receipt = state[key]
    old_hash = receipt.get("previous_output_hash")
    prior_version = receipt.get("migration_version", 1)
    if prior_version < _MIGRATION_VERSION and old_hash is None:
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
            data = _source_bytes(destination, None)
            output_hash = sha256(data).hexdigest()
            if (prior_version < _MIGRATION_VERSION or "previous_output_hash" not in receipt
                    or output_hash != receipt["output_hash"]):
                if output_hash not in {old_hash, receipt["output_hash"]}:
                    raise ValueError("Existing definition differs from the recorded migration output")
                document = _mapping(_bounded_yaml(data), "Saved Desk definition")
                revision = document["revision"] + 1
                node_ids = {}
                restored_matches, restored_review = [], []
                original = _source_bytes(Path(previous.backup), _DEFAULT_MAX_YAML_BYTES)
                expected_source = receipt.get("source_hash", key if not key.startswith("source:") else None)
                if expected_source is not None and sha256(original).hexdigest() != expected_source:
                    raise ValueError("Original YAML backup differs from its migration receipt")
                document = _convert(original, previous.definition_id, previous.source, candidates or _candidates(),
                                    _DEFAULT_MATCH_THRESHOLD, restored_matches, restored_review, node_ids)
                if document is None:
                    raise ValueError("Original YAML could not be restored")
                document["revision"] = revision
                document.setdefault("display_name", Path(previous.source).stem)
                compile_definition(document, _migration=(previous.definition_id, previous.source, revision))
                rendered = yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode("utf-8")
                success = replace(previous, node_ids=tuple(node_ids.items()), matches=tuple(restored_matches),
                                  review=tuple(restored_review),
                                  upgraded_from_version=previous.upgraded_from_version or prior_version)
                receipt = {
                    **receipt, "result": asdict(success), "output_hash": sha256(rendered).hexdigest(),
                    "migration_version": _MIGRATION_VERSION, "committed": False, "previous_output_hash": old_hash,
                    "revisions": sorted({*receipt.get("revisions", ()), revision}),
                }
                _write_state(state_path, {**state, key: receipt})
                state[key] = receipt
                _publish_file(destination, rendered, replace_existing=True)
                data = rendered
            committed = {key: value for key, value in receipt.items() if key != "previous_output_hash"}
            committed["committed"] = True
            if source is not None:
                committed = _bind_legacy_receipt(state_path, state, key, committed, source, data)
            else:
                _write_state(state_path, {**state, key: committed})
                state[key] = committed
            return _saved_result(committed)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return replace(previous, status="needs review", upgraded_from_version=None, review=(
            *previous.review, f"Node ID upgrade for {previous.definition_id} could not finish: {exc}.",
        ))


def _destination(target_dir: Path, definition_id: str) -> Path:
    stem = definition_id.split("/", 1)[1]
    return target_dir / f"{stem}.yaml"


def _source_key(source: Path) -> str:
    return str(source.parent.resolve() / source.name)


def _find_receipt(state: dict, source: Path, digest: str) -> tuple[str, dict | None]:
    source_path = _source_key(source)
    for key, receipt in state.items():
        if receipt.get("source_path") == source_path:
            return key, receipt
    legacy = state.get(digest)
    if legacy is not None and "source_path" not in legacy and legacy["result"]["source"] == source.name:
        return digest, legacy
    for key, receipt in state.items():
        if "source_path" not in receipt and receipt["result"]["source"] == source.name:
            return key, receipt
    return f"source:{source_path}", None


def _new_definition_id(source: Path, target_dir: Path, state: dict) -> str:
    base = re.sub(r"[^a-z0-9_-]+", "-", normalize("NFKC", source.stem).lower()).strip("-") or "preset"
    reserved = {receipt["result"]["definition_id"] for receipt in state.values()}
    stem = base
    suffix = 2
    while True:
        definition_id = f"user/{stem}"
        destination = _destination(target_dir, definition_id)
        if (valid_definition_name(stem) and definition_id not in reserved
                and not destination.exists() and not destination.is_symlink()):
            return definition_id
        stem = f"{base}-{suffix}"
        suffix += 1


def _receipt_status(receipt: dict, destination: Path) -> PresetMigration:
    prior = _saved_result(receipt)
    backup = Path(prior.backup) if prior.backup else None
    backup_missing = backup is None or backup.is_symlink() or not backup.is_file()
    if not destination.exists() and not destination.is_symlink():
        return replace(prior, status="deleted_by_user", backup_missing=backup_missing)
    if not destination.is_file() or destination.is_symlink():
        return replace(
            prior, status="failed", backup_missing=backup_missing,
            review=(*prior.review, "Existing definition must be a regular file."),
        )
    return replace(prior, status="backup_missing" if backup_missing else "skipped", backup_missing=backup_missing)


def _commit(state_path: Path, state: dict, key: str, receipt: dict) -> dict:
    committed = {name: value for name, value in receipt.items() if name != "previous"}
    committed["committed"] = True
    _write_state(state_path, {**state, key: committed})
    state[key] = committed
    return committed


def _one_file(
    source: Path, target_dir: Path, backups: Path, state_path: Path, state: dict,
    candidates: tuple[_Candidate, ...], threshold: float, byte_limit: int,
) -> PresetMigration:
    result = PresetMigration(source.name, "failed")
    matches: list[AgentMatch] = []
    review: list[str] = []
    try:
        data = _source_bytes(source, byte_limit)
        digest = sha256(data).hexdigest()
        key, receipt = _find_receipt(state, source, digest)
        dir_lock = target_dir / ".definitions.lock"
        if dir_lock.is_symlink():
            raise ValueError("The definition lock must not be a symbolic link.")
        with locked(dir_lock):
            definition_id = receipt["result"]["definition_id"] if receipt else _new_definition_id(source, target_dir, state)
            destination = _destination(target_dir, definition_id)
            backup_dir = backups
            if any(other_key != key and row["result"]["source"] == source.name for other_key, row in state.items()):
                if backups.is_symlink():
                    raise ValueError("The backup directory must not be a symbolic link.")
                backup_dir = backups / destination.stem
            revision = 1
            previous = None
            if receipt is not None:
                status = _receipt_status(receipt, destination)
                if not valid_definition_name(destination.stem):
                    return replace(status, status="needs review", review=(
                        *status.review, "STOP: legacy receipt has a nonportable ID. Review its references before renaming.",
                    ))
                legacy = not key.startswith("source:")
                if legacy and receipt["result"]["source"] != source.name:
                    return replace(status, status="needs review", review=(
                        *status.review, "Legacy receipt source filename does not match the current file.",
                    ))
                if legacy and key != digest:
                    return replace(status, status="needs review", review=(
                        *status.review, "STOP: legacy receipt source bytes changed. Verify the original source before rebinding its definition.",
                    ))
                if receipt["committed"] and status.status in ("deleted_by_user", "failed"):
                    return status
                if legacy and _source_bytes(source, byte_limit) != data:
                    return replace(status, status="needs review", review=(
                        *status.review, "Source changed while verifying its legacy receipt.",
                    ))
                upgraded = _upgrade_receipt(key, target_dir, state_path, state, source=source if legacy else None,
                                            candidates=candidates)
                if upgraded is not None:
                    return replace(upgraded, backup_missing=status.backup_missing)
                if legacy:
                    try:
                        receipt = _bind_legacy_receipt(
                            state_path, state, key, receipt, source, _source_bytes(destination, None),
                        )
                    except (OSError, ValueError, yaml.YAMLError) as exc:
                        return replace(status, status="needs review", review=(*status.review, str(exc)))
                    return _receipt_status(receipt, destination)
                if (receipt["committed"] and receipt.get("source_hash", key) == digest
                        and receipt.get("migration_version", 1) == _MIGRATION_VERSION):
                    return status
                if destination.is_file() and not destination.is_symlink():
                    current = _source_bytes(destination, max(byte_limit, _DEFAULT_MAX_YAML_BYTES))
                    output_hash = sha256(current).hexdigest()
                    if not receipt["committed"] and output_hash == receipt["output_hash"]:
                        receipt = _commit(state_path, state, key, receipt)
                    if not receipt["committed"] and receipt.get("previous") is not None:
                        receipt = receipt["previous"]
                    if (receipt["committed"] and receipt.get("source_hash", key) == digest
                            and receipt.get("migration_version", 1) == _MIGRATION_VERSION):
                        if receipt is not state[key] and output_hash == receipt["output_hash"]:
                            _commit(state_path, state, key, receipt)
                        return _receipt_status(receipt, destination)
                    if not receipt["committed"] or output_hash != receipt["output_hash"]:
                        backup = _backup(source, backup_dir, data, digest)
                        result = replace(result, definition_id=definition_id, backup=str(backup))
                        raise ValueError(f"Duplicate definition ID {definition_id!r}. The existing definition has edits.")
                    previous = receipt
                    revision = _mapping(_bounded_yaml(current), "Saved Desk definition")["revision"] + 1
                elif receipt.get("previous") is not None:
                    return status

            backup = _backup(source, backup_dir, data, digest)
            result = replace(result, backup=str(backup))
            node_ids: dict[str, str] = {}
            document = _convert(data, definition_id, source.name, candidates, threshold, matches, review, node_ids)
            if document is None:
                return replace(result, status="needs review", matches=tuple(matches), review=tuple(review))
            document["revision"] = revision
            compile_definition(document, _migration=(definition_id, _source_label(source.name), revision))
            if _source_bytes(source, byte_limit) != data:
                raise ValueError("Source changed during conversion; retry after saving has finished.")

            rendered = yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode("utf-8")
            success = replace(
                result, status="migrated", definition_id=definition_id, matches=tuple(matches), review=tuple(review),
                node_ids=tuple(node_ids.items()),
            )
            pending = {
                "result": asdict(success), "output_hash": sha256(rendered).hexdigest(),
                "migration_version": _MIGRATION_VERSION, "committed": False,
                "source_path": _source_key(source), "source_hash": digest, "revisions": [revision],
            }
            if previous is not None:
                pending["previous"] = previous
                pending["revisions"] = sorted({*previous.get("revisions", (revision - 1,)), revision})
            _write_state(state_path, {**state, key: pending})
            state[key] = pending
            _publish_file(destination, rendered, replace_existing=previous is not None)
            _commit(state_path, state, key, pending)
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
    except (OSError, ValueError, RecursionError, OverflowError) as exc:
        review.append(str(exc))
    return replace(result, matches=tuple(matches), review=tuple(review))


def _markdown(results: tuple[PresetMigration, ...], threshold: float) -> str:
    lines = ["# Desk migration report", "", f"Minimum role match score: {threshold:.3f}", ""]
    if not results:
        lines.append("No Swarm YAML presets found.")
    for result in results:
        lines += [f"## {_source_label(result.source)}", "", f"- Result: {result.status}"]
        if result.definition_id:
            lines.append(f"- Definition: {result.definition_id}")
        if result.backup:
            lines.append(f"- Backup: {result.backup}")
        if result.backup_missing:
            lines.append("- The recorded backup is missing or is no longer a regular file.")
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
    if target_dir == get_runtime_root() / "desk" / "definitions":
        _check_directory(target_dir)
    if any(path.is_symlink() for path in (desk_dir, target_dir, desk_dir / ".migration.lock")):
        raise ValueError("Migration output paths must not use symbolic links")
    with locked(desk_dir / ".migration.lock"):
        threshold, byte_limit = _settings(desk_dir)
        state = _read_state(state_path)
        paths = tuple(sources)
        candidates = _candidates() if paths else ()
        results = [
            _one_file(path, target_dir, backups, state_path, state, candidates, threshold, byte_limit)
            for path in paths
        ]
        if upgrade_unseen:
            reported = {result.definition_id for result in results}
            scanned_names = {path.name for path in paths}
            for digest, receipt in tuple(state.items()):
                if not digest.startswith("source:") and receipt["result"]["source"] in scanned_names:
                    continue  # A scanned legacy source must pass the identity check in _one_file.
                if receipt["result"]["definition_id"] not in reported:
                    definition_id = receipt["result"]["definition_id"]
                    status = _receipt_status(receipt, _destination(target_dir, definition_id))
                    if receipt["committed"] and status.status in ("deleted_by_user", "backup_missing", "failed"):
                        results.append(status)
                        reported.add(definition_id)
                        continue
                    if not valid_definition_name(definition_id.split("/", 1)[1]):
                        results.append(replace(status, status="needs review", review=(
                            *status.review, "STOP: legacy receipt has a nonportable ID. Review its references before renaming.",
                        )))
                        reported.add(definition_id)
                        continue
                    upgraded = _upgrade_receipt(digest, target_dir, state_path, state, candidates=candidates)
                    if upgraded is not None:
                        results.append(upgraded)
                        reported.add(upgraded.definition_id)
        if results or not report_path.is_file():
            write_atomic(report_path, _markdown(tuple(results), threshold))
    return MigrationReport(tuple(results), report_path)


def _scan_sources(directory: Path) -> list[Path]:
    if directory.is_symlink() or directory.parent.is_symlink():
        raise ValueError("The Swarm preset root must not use symbolic links.")
    return sorted(directory.glob("*.yaml"))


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
    sources = _scan_sources(source_dir)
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
        for path in _scan_sources(directory):
            sources.setdefault(directory.resolve() / path.name, path)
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
