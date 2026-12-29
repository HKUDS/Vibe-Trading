"""Offline migration checks using classic Swarm files and the public CLI."""

from __future__ import annotations

import json
import os
import re
from hashlib import sha256
from pathlib import Path
from shutil import copyfile, copytree

import pytest
import yaml
from rich.console import Console

from cli import main
from cli.commands import common
from src.config.paths import get_runtime_root
from src.desk import migrate
from src.desk.contracts import NodeKind
from src.desk.definitions import load_definition, load_definition_document, load_role_card
from src.desk.playbook import compile_playbook
from src.desk import presets
from .test_templates import desk_home as desk_home

PRESETS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "swarm_presets"


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    """Use a fresh runtime root without touching the developer's Swarm presets."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    root = get_runtime_root()
    (root / "swarm" / "presets").mkdir(parents=True)
    monkeypatch.setattr(presets, "USER_PRESETS_DIR", root / "swarm" / "presets")
    return root


@pytest.fixture
def valuation_preset():
    """Create a classic graph whose typed outputs strongly match one shipped card."""
    card = load_role_card("builtin/valuation")
    return {
        "agents": [{
            "id": "analyst",
            "system_prompt": "Return " + ", ".join(field.name for field in card.output_fields),
            "skills": list(card.skills),
            "tools": sorted({need.tool_name for need in card.data_requirements if need.tool_name}),
        }],
        "tasks": [
            {"id": "collect", "agent_id": "analyst", "prompt_template": "Review {market}."},
            {"id": "finish", "agent_id": "analyst", "depends_on": ["collect"]},
        ],
        "variables": ["market", {"name": "goal", "required": True}],
    }


def _write(directory, name, preset):
    path = directory / f"{name}.yaml"
    path.write_text(yaml.safe_dump(preset), encoding="utf-8")
    return path


def test_all_31_classic_presets_are_backed_up_and_only_matched_ones_are_published(runtime):
    source = runtime / "swarm" / "presets"
    originals = sorted(PRESETS_DIR.glob("*.yaml"))
    assert len(originals) == 31
    for path in originals:
        copyfile(path, source / path.name)

    report = migrate.ensure_user_presets_migrated()
    assert [result.source for result in report.presets] == [path.name for path in originals]
    markdown = report.report_path.read_text(encoding="utf-8")
    published = []
    for path, result in zip(originals, report.presets, strict=True):
        raw = yaml.safe_load(path.read_bytes())
        agents = {agent["id"]: agent for agent in raw["agents"]}
        matches = {match.agent_id: match for match in result.matches}
        assert list(matches) == list(agents)
        assert (source / path.name).read_bytes() == path.read_bytes()
        assert Path(result.backup).read_bytes() == path.read_bytes()
        assert f"## {path.name}\n" in markdown
        for match in result.matches:
            card = load_role_card(match.role_id)
            if match.mode is not None:
                assert match.mode in {mode.name for mode in card.modes}
            assert match.role_id in markdown and f"({match.score:.3f})" in markdown
        if any(match.score < 0.30 for match in result.matches):
            assert result.status == "needs review"
            assert result.definition_id is None
            assert any("Migration paused" in finding for finding in result.review)
            continue
        assert result.status == "migrated", (path.name, result.review)
        definition = load_definition(result.definition_id)
        assert definition.definition_id == f"user/{path.stem}"
        assert definition.migrated_from == path.name
        nodes = {node.node_id: node for node in definition.nodes}
        node_ids = dict(result.node_ids)
        assert set(node_ids) == {task["id"] for task in raw["tasks"]}
        playbook = compile_playbook(
            load_definition_document(result.definition_id),
            {variable.name: "Fixture value" for variable in definition.variables},
            "ko",
        )
        assert playbook.definition_id == definition.definition_id
        assert playbook.language == "ko"
        assert {step.step_id for step in playbook.steps} == set(node_ids.values())
        assert len(nodes) == len(raw["tasks"]) + 2
        assert all(re.fullmatch(r"[A-Za-z0-9_-]+", node_id) for node_id in nodes)
        for task in raw["tasks"]:
            node = nodes[node_ids[task["id"]]]
            match = matches[task["agent_id"]]
            assert (node.role_ref.role_id, node.mode) == (match.role_id, match.mode)
            if task.get("prompt_template", "").strip():
                assert task["prompt_template"] in node.custom_instructions
            original = agents[task["agent_id"]].get("system_prompt", "")
            if original.strip():
                assert original in node.custom_instructions
            if "tools" in task:
                assert {need.tool_name for need in node.data_requirements if need.tool_name} <= set(task["tools"])
        published.append(result.definition_id)
    assert len(set(published)) == 8
    assert {path.stem for path in (runtime / "desk" / "definitions").glob("*.yaml")} == {ref.split("/")[1] for ref in published}
    research = next(item for item in report.presets if item.source == "research.yaml")
    assert any("'publish'" in item and "'analyze'" in item and '"path": "metrics.json"' in item
               and '"copy_to": "metrics.json"' in item and '"execution": true' in item for item in research.review)
    assert any("preserved selected file" in item and '"compute.py"' in item for item in research.review)
    # read_url is now a declared reader capability. Migration must still keep
    # the original explicit whitelist instead of granting the new local reader.
    assert any("original tool whitelist retained" in item and "read_url" in item for item in research.review)
    # The generic collector still lacks a positive role match. Reader support
    # must not force it past the original migration confirmation threshold.
    assert research.status == "needs review" and research.definition_id is None


def test_reader_role_migration_preserves_original_explicit_tools(runtime):
    card = load_role_card("builtin/company_fundamentals")
    original_tools = sorted({need.tool_name for need in card.data_requirements if need.tool_name} - {"read_url"})
    source = dict(agents=[dict(id="analyst", system_prompt="Return " + ", ".join(f.name for f in card.output_fields),
                              skills=list(card.skills), tools=original_tools)],
                  tasks=[dict(id="collect", agent_id="analyst", tools=original_tools, prompt_template="Review {market}.")],
                  variables=["market"])
    path = _write(runtime / "swarm" / "presets", "original_reader", source)
    result, = migrate.ensure_user_presets_migrated().presets
    assert result.status == "migrated" and result.matches[0].role_id == card.role_id
    assert Path(result.backup).read_bytes() == path.read_bytes()
    book = compile_playbook(load_definition_document(result.definition_id), {"market": "US"}, "en")
    assert set(book.steps[0].tool_allowlist) == set(original_tools)
    assert "read_url" not in book.steps[0].tool_allowlist


@pytest.mark.parametrize(("content", "finding"), [
    (b"agents: [\n", "Invalid YAML"),
    (b"agents: []\ntasks: []\n", "No agents declared"),
    (b"agents: [{id: same}, {id: same}]\n", "duplicate agent ID"),
    (b"agents: [{id: one}]\ntasks: [{id: same, agent_id: one}, {id: same, agent_id: one}]\n",
     "Duplicate task ID"),
])
def test_bad_input_is_backed_up_and_reported(runtime, content, finding):
    source = runtime / "swarm" / "presets" / "broken.yaml"
    source.write_bytes(content)
    report = migrate.ensure_user_presets_migrated()
    result, = report.presets

    assert result.status == "failed"
    assert result.definition_id is None
    assert finding in report.report_path.read_text(encoding="utf-8")
    assert not (runtime / "desk" / "definitions" / source.name).exists()
    assert Path(result.backup).read_bytes() == source.read_bytes() == content
    assert Path(result.backup).parent.name.startswith(".migrated_backup_")


def test_variable_defaults_survive_conversion(runtime, valuation_preset):
    valuation_preset["variables"][0] = {"name": "market", "default": "US"}
    _write(runtime / "swarm" / "presets", "valuation", valuation_preset)
    result, = migrate.ensure_user_presets_migrated().presets
    assert result.status == "migrated"
    market, = (v for v in load_definition("user/valuation").variables if v.name == "market")
    assert market.default == "US"


def test_unknown_tool_is_preserved_for_runtime_policy_and_reported(runtime, valuation_preset):
    source = runtime / "swarm" / "presets"
    assert "get_financial_statements" in valuation_preset["agents"][0]["tools"]
    valuation_preset["agents"][0]["tools"].append("custom_tool_outside_desk")
    _write(source, "valuation", valuation_preset)
    report = migrate.ensure_user_presets_migrated()
    result, = report.presets

    assert result.status == "migrated"
    match, = result.matches
    assert match.role_id == "builtin/valuation"
    assert match.score > 0.30
    markdown = report.report_path.read_text(encoding="utf-8")
    assert "retained explicit tools beyond packaged role cards: custom_tool_outside_desk" in markdown
    definition = load_definition("user/valuation")
    assert all("custom_tool_outside_desk" in node.tool_allowlist for node in definition.nodes if node.role_ref)
    assert any(edge.source == "task-collect" and edge.target == "task-finish" for edge in definition.edges)
    assert {item.name: item.required for item in definition.variables} == {"market": False, "goal": True}


def test_matching_uses_named_mode_fields_instead_of_legacy_role_label(runtime, valuation_preset):
    source = runtime / "swarm" / "presets"
    card = load_role_card("builtin/equity_research")
    mode = next(item for item in card.modes if item.name == "stock_selection")
    valuation_preset["agents"][0].update(
        role="Weather Observer",
        system_prompt="Return " + ", ".join(field.name.replace("_", " ") for field in card.output_fields),
        skills=list(mode.skills),
        tools=sorted({need.tool_name for need in card.data_requirements if need.tool_name}),
    )
    _write(source, "selection", valuation_preset)

    result, = migrate.ensure_user_presets_migrated().presets
    assert result.status == "migrated"
    match, = result.matches
    assert (match.role_id, match.mode, match.score) == (card.role_id, mode.name, 1.0)
    assert all(node.mode == mode.name for node in load_definition("user/selection").nodes if node.role_ref)


def test_low_match_pauses_before_publishing_and_preserves_source(runtime, valuation_preset):
    source = runtime / "swarm" / "presets"
    desk_dir = runtime / "desk"
    desk_dir.mkdir()
    (desk_dir / "migration.yaml").write_text("match_threshold: 1.0\n", encoding="utf-8")
    valuation_preset["agents"][0].update(system_prompt="Apply a proprietary workflow for the user.", tools=[], skills=[])
    preset = _write(source, "custom_flow", valuation_preset)

    report = migrate.ensure_user_presets_migrated()
    result, = report.presets

    assert result.status == "needs review"
    assert result.matches[0].score == 0
    assert result.definition_id is None
    assert not (desk_dir / "definitions" / "custom_flow.yaml").exists()
    assert Path(result.backup).read_bytes() == preset.read_bytes()
    report_text = report.report_path.read_text(encoding="utf-8")
    assert "Minimum role match score: 1.000" in report_text
    assert "scored below 1.000" in report_text and "Migration paused" in report_text
    assert "proprietary workflow" not in report_text


def test_matched_migration_preserves_agent_and_task_prompts(runtime, valuation_preset):
    preset = _write(runtime / "swarm" / "presets", "custom_flow", valuation_preset)
    report = migrate.ensure_user_presets_migrated()
    result, = report.presets
    assert result.status == "migrated"
    definition = load_definition(result.definition_id)
    assert definition.migrated_from == preset.name
    _, collect, finish, _ = definition.nodes
    original = valuation_preset["agents"][0]["system_prompt"]
    task_prompt = valuation_preset["tasks"][0]["prompt_template"]
    assert original in collect.custom_instructions
    assert collect.custom_instructions.endswith(task_prompt)
    assert finish.custom_instructions == original
    playbook = compile_playbook(load_definition_document(result.definition_id), {"market": "HK", "goal": "Review"}, "en")
    first, second = playbook.steps
    assert "Review HK." in first.instruction and "{market}" not in first.instruction
    assert original in first.instruction and original in second.instruction
    assert second.after == (first.step_id,)
    assert Path(result.backup).read_bytes() == preset.read_bytes()


def test_explicit_task_tools_cannot_enable_unmatched_or_implicit_compute_tools(runtime, valuation_preset):
    source = runtime / "swarm" / "presets"
    whitelist = valuation_preset["agents"][0]["tools"]
    assert "quantlib_call" not in whitelist
    valuation_preset["tasks"][0]["tools"] = list(whitelist)
    preset = _write(source, "no_compute", valuation_preset)

    result, = migrate.ensure_user_presets_migrated().presets
    assert result.status == "migrated"
    assert result.matches[0].role_id == "builtin/valuation"
    assert Path(result.backup).read_bytes() == preset.read_bytes()
    definition = load_definition(result.definition_id)
    assert all("quantlib_call" not in node.tool_allowlist for node in definition.nodes if node.role_ref)


def test_auto_scan_uses_both_paths_once_and_keeps_outputs_in_runtime_root(runtime, tmp_path, monkeypatch, valuation_preset):
    classic = tmp_path / "classic" / "presets"
    classic.mkdir(parents=True)
    monkeypatch.setattr(presets, "USER_PRESETS_DIR", classic)
    override = tmp_path / "override"
    monkeypatch.setenv("VIBE_TRADING_HOME", str(override))
    runtime_presets = override / "swarm" / "presets"
    runtime_presets.mkdir(parents=True)
    first = _write(classic, "classic_only", valuation_preset)
    second = _write(runtime_presets, "runtime_only", {**valuation_preset, "name": "runtime_only"})
    (runtime_presets / "same_file_alias.yaml").symlink_to(first)

    result = migrate.ensure_user_presets_migrated()
    assert [item.source for item in result.presets] == [first.name, second.name, "same_file_alias.yaml"]
    assert [item.status for item in result.presets] == ["migrated", "migrated", "failed"]
    assert result.presets[-1].backup is None
    assert result.report_path == override / "desk" / "migration_report.md"
    assert not (runtime / "desk").exists()
    for item in result.presets[:2]:
        assert Path(item.backup).is_relative_to(runtime_presets)
        assert load_definition(item.definition_id).migrated_from == item.source


def test_content_receipt_is_idempotent_and_different_content_cannot_overwrite_id(runtime, valuation_preset):
    source = runtime / "swarm" / "presets"
    preset = _write(source, "valuation", valuation_preset)
    first, = migrate.ensure_user_presets_migrated().presets
    assert first.status == "migrated"
    destination = runtime / "desk" / "definitions" / preset.name
    editor_version = destination.read_bytes() + b"\n# Added by the user.\n"
    destination.write_bytes(editor_version)
    state_path = runtime / "desk" / "migration_state.json"
    state_before = state_path.read_bytes()
    digest = sha256(preset.read_bytes()).hexdigest()
    receipt, = json.loads(state_before)["presets"].values()
    assert receipt["committed"] and receipt["source_hash"] == digest

    repeated, = migrate.ensure_user_presets_migrated().presets
    assert repeated.status == "skipped"
    assert repeated.matches == first.matches
    assert state_path.read_bytes() == state_before
    assert destination.read_bytes() == editor_version
    assert Path(repeated.backup) == Path(first.backup)

    prior = Path(first.backup).read_bytes()
    valuation_preset["tasks"][0]["prompt_template"] = "A revised question."
    _write(source, "valuation", valuation_preset)
    conflict, = migrate.ensure_user_presets_migrated().presets
    assert conflict.status == "failed"
    assert "Duplicate definition ID" in " ".join(conflict.review)
    assert destination.read_bytes() == editor_version
    assert Path(first.backup).read_bytes() == prior
    assert Path(conflict.backup).read_bytes() == preset.read_bytes()


def test_task_id_collision_mapping_is_stable_and_rewrites_all_references(runtime, valuation_preset):
    source = runtime / "swarm" / "presets"
    ids = ("risk.v1", "risk-v1", "risk-v1-2", "risk/v1", "RISK-V1", "风控|核对", "report")
    tasks = [
        {"id": task_id, "agent_id": "analyst", "depends_on": [ids[index - 1]] if index else []}
        for index, task_id in enumerate(ids)
    ]
    _write(source, "ordered", {**valuation_preset, "tasks": tasks})
    _write(source, "reversed", {**valuation_preset, "tasks": tasks[::-1]})

    report = migrate.ensure_user_presets_migrated()
    ordered, reversed_result = report.presets
    assert ordered.status == reversed_result.status == "migrated"
    assert ordered.node_ids == reversed_result.node_ids
    node_ids = dict(ordered.node_ids)
    assert node_ids["risk-v1"] == "task-risk-v1"
    assert node_ids["risk-v1-2"] == "task-risk-v1-2"
    assert node_ids["report"] == "task-report"
    assert len(set(node_ids.values())) == len(ids)
    assert all(re.fullmatch(r"[A-Za-z0-9_-]+", node_id) for node_id in node_ids.values())
    for result in report.presets:
        definition = load_definition(result.definition_id)
        chain = ["collect", *(node_ids[task_id] for task_id in ids), "report"]
        assert {(edge.source, edge.target) for edge in definition.edges if edge.binding is None} == set(
            zip(chain, chain[1:])
        )
        bindings = [edge for edge in definition.edges if edge.binding is not None]
        assert {edge.target for edge in bindings if edge.source == "collect"} == set(node_ids.values())
        report_node = next(node for node in definition.nodes if node.kind is NodeKind.REPORT)
        assert {edge.binding.input_port for edge in bindings if edge.target == "report"} == {
            port.name for port in report_node.inputs
        }
        assert all(
            edge.binding.input_port == f"{edge.source}.{edge.binding.output_port}"
            for edge in bindings if edge.target == "report"
        )
    markdown = report.report_path.read_text(encoding="utf-8")
    assert "| Classic task ID | Desk node ID |" in markdown
    assert f"风控&#124;核对&quot;</code> | `{node_ids['风控|核对']}`" in markdown


@pytest.fixture
def legacy_receipt(runtime, valuation_preset):
    """Write an authoring definition and receipt in the original v1 formats."""
    source = runtime / "swarm" / "presets"
    preset = _write(source, "valuation", valuation_preset)
    backup = source / ".migrated_backup_2026-12-10" / preset.name
    backup.parent.mkdir()
    copyfile(preset, backup)
    card = load_role_card("builtin/valuation")
    nodes = [
        {"node_id": "collect", "kind": "collect", "outputs": [{"name": "snapshot", "schema": "snapshot/v1"}]},
        {"node_id": "task.collect", "kind": "role", "role_ref": {"role_id": card.role_id, "revision": card.revision},
         "mode": None, "custom_instructions": "Review {market}."},
        {"node_id": "task.finish", "kind": "role", "role_ref": {"role_id": card.role_id, "revision": card.revision},
         "mode": None},
        {"node_id": "report", "kind": "report", "inputs": [],
         "outputs": [{"name": "report_md", "schema": "report_md/v1"}]},
    ]
    edges = [
        {"source": "collect", "target": "task.collect"},
        {"source": "task.collect", "target": "task.finish"},
        {"source": "task.finish", "target": "report"},
    ]
    for node in nodes[1:3]:
        edges.append({"source": "collect", "target": node["node_id"],
                      "binding": {"output_port": "snapshot", "input_port": "snapshot"}})
        for port in card.output_fields:
            name = f"{node['node_id']}.{port.name}"
            nodes[-1]["inputs"].append({"name": name, "schema": port.schema})
            edges.append({"source": node["node_id"], "target": "report",
                          "binding": {"output_port": port.name, "input_port": name, "required": False}})
    definition_id = "user/valuation"
    target = runtime / "desk" / "definitions"
    target.mkdir(parents=True)
    definition = _write(target, "valuation", {
        "definition_id": definition_id, "revision": 1, "migrated_from": preset.name,
        "variables": [{"name": "market", "value_type": "string", "required": False}], "nodes": nodes, "edges": edges,
    })
    state_path = target.parent / "migration_state.json"
    digest = sha256(preset.read_bytes()).hexdigest()
    state_path.write_text(json.dumps({"version": 1, "presets": {digest: {
        "result": {"definition_id": definition_id, "source": preset.name, "status": "migrated",
                   "backup": str(backup), "matches": [], "review": ["Confirm the matched role."]},
        "output_hash": sha256(definition.read_bytes()).hexdigest(), "committed": True,
    }}}), encoding="utf-8")
    return preset, definition, state_path


@pytest.mark.parametrize("source_present", [True, False])
def test_v1_receipt_rewrites_definition_once(runtime, legacy_receipt, source_present):
    preset, destination, state_path = legacy_receipt
    original = preset.read_bytes()
    digest = sha256(original).hexdigest()
    if not source_present:
        preset.unlink()
    legacy = load_definition("user/valuation")
    assert [node.node_id for node in legacy.nodes] == ["collect", "task.collect", "task.finish", "report"]

    report = migrate.ensure_user_presets_migrated()
    result, = report.presets
    assert result.status == "migrated"
    assert result.upgraded_from_version == 1
    assert dict(result.node_ids) == {"collect": "task-collect", "finish": "task-finish"}
    assert "Node IDs upgraded from migration version 1." in report.report_path.read_text(encoding="utf-8")
    assert Path(result.backup).read_bytes() == original
    if source_present:
        assert preset.read_bytes() == original

    definition = load_definition("user/valuation")
    assert definition.revision == legacy.revision + 1
    assert definition.migrated_from == legacy.migrated_from
    assert legacy.nodes[1].custom_instructions in definition.nodes[1].custom_instructions
    original_agent = yaml.safe_load(original)["agents"][0]
    assert original_agent["system_prompt"] in definition.nodes[1].custom_instructions
    assert definition.nodes[1].tool_allowlist == tuple(original_agent["tools"])
    assert [node.node_id for node in definition.nodes] == ["collect", "task-collect", "task-finish", "report"]
    assert all("task." not in edge.source and "task." not in edge.target for edge in definition.edges)
    assert {edge.binding.input_port for edge in definition.edges if edge.target == "report" and edge.binding} == {
        port.name for port in definition.nodes[-1].inputs
    }
    assert all(port.name.startswith(("task-collect.", "task-finish.")) for port in definition.nodes[-1].inputs)
    state_before = state_path.read_bytes()
    upgraded = destination.read_bytes()
    state = json.loads(state_before)
    assert state["version"] == 3
    key = f"source:{preset}" if source_present else digest
    assert set(state["presets"]) == {key}
    receipt = state["presets"][key]
    assert receipt["migration_version"] == 3 and receipt["committed"] is True
    assert receipt["output_hash"] == sha256(upgraded).hexdigest()
    assert receipt["result"]["node_ids"] == [list(pair) for pair in result.node_ids]

    repeated = migrate.ensure_user_presets_migrated().presets
    assert [item.status for item in repeated] == (["skipped"] if source_present else [])
    assert state_path.read_bytes() == state_before
    assert destination.read_bytes() == upgraded


@pytest.mark.parametrize("publication_finished", [False, True])
def test_retry_finishes_interrupted_node_id_upgrade(legacy_receipt, monkeypatch, publication_finished):
    preset, destination, state_path = legacy_receipt
    digest = sha256(preset.read_bytes()).hexdigest()
    real_write = migrate.write_atomic
    real_publish = migrate._publish_file

    def interrupt_publication(path, data, *, replace_existing=False):
        if path == destination:
            raise OSError("interrupted before definition publication")
        return real_publish(path, data, replace_existing=replace_existing)

    def interrupt_commit(path, text):
        if path == state_path:
            receipt, = json.loads(text)["presets"].values()
            if receipt["committed"]:
                raise OSError("interrupted before committing the upgraded receipt")
        return real_write(path, text)

    with monkeypatch.context() as patch:
        if publication_finished:
            patch.setattr(migrate, "write_atomic", interrupt_commit)
        else:
            patch.setattr(migrate, "_publish_file", interrupt_publication)
        for _ in range(2):
            report = migrate.ensure_user_presets_migrated()
            interrupted, = report.presets
            assert interrupted.status == "needs review"
            assert any("interrupted" in finding for finding in interrupted.review)
            assert "Node IDs upgraded" not in report.report_path.read_text(encoding="utf-8")
    assert json.loads(state_path.read_bytes())["presets"][digest]["committed"] is False
    assert load_definition("user/valuation").revision == (2 if publication_finished else 1)

    recovered, = migrate.ensure_user_presets_migrated().presets
    assert recovered.status == "migrated" and recovered.upgraded_from_version == 1
    assert load_definition("user/valuation").revision == 2
    committed = json.loads(state_path.read_bytes())["presets"][f"source:{preset}"]
    assert committed["committed"] is True and "previous_output_hash" not in committed


def test_v1_receipt_does_not_replace_user_edits(legacy_receipt):
    _, destination, state_path = legacy_receipt
    edited = destination.read_bytes() + b"\n# Added by the user.\n"
    destination.write_bytes(edited)
    state_before = state_path.read_bytes()

    report = migrate.ensure_user_presets_migrated()
    result, = report.presets
    assert result.status == "needs review"
    assert "differs from the recorded migration output" in report.report_path.read_text(encoding="utf-8")
    assert destination.read_bytes() == edited
    assert state_path.read_bytes() == state_before


def test_v1_receipt_does_not_upgrade_nodes_when_source_changed(legacy_receipt):
    source, destination, state_path = legacy_receipt
    source.write_bytes(source.read_bytes() + b"\n# Source edited.\n")
    original_definition = destination.read_bytes()
    original_state = state_path.read_bytes()

    result, = migrate.ensure_user_presets_migrated().presets

    assert result.status == "needs review" and result.definition_id == "user/valuation"
    assert any("source bytes changed" in issue for issue in result.review)
    assert destination.read_bytes() == original_definition
    assert state_path.read_bytes() == original_state


@pytest.mark.parametrize(
    ("scenario", "finding"),
    [
        ("untouched", ""),
        ("custom target", ""),
        ("transitional", ""),
        ("source edited", "source bytes changed"),
        ("definition edited", "differs from the recorded migration output"),
        ("nonportable ID", "nonportable ID"),
    ],
)
def test_v2_content_receipt_binds_only_verified_source(runtime, valuation_preset, scenario, finding):
    directory = runtime / "swarm" / "presets"
    preset = _write(directory, "valuation", valuation_preset)
    digest = sha256(preset.read_bytes()).hexdigest()
    first, = migrate.ensure_user_presets_migrated().presets
    target_dir = runtime / "desk" / "definitions"
    destination = target_dir / "valuation.yaml"
    state_path = target_dir.parent / "migration_state.json"
    scan = migrate.ensure_user_presets_migrated
    if scenario == "custom target":
        target_dir = copytree(target_dir, runtime.parent / "import" / "definitions")
        destination = target_dir / destination.name
        state_path = Path(copyfile(state_path, target_dir.parent / state_path.name))

        def scan():
            return migrate.migrate_user_presets(directory, target_dir)

    state = json.loads(state_path.read_bytes())
    receipt, = state["presets"].values()
    if scenario != "transitional":
        del receipt["source_path"]
        del receipt["source_hash"]
    del receipt["revisions"]
    state["presets"] = {digest: receipt}
    if scenario == "source edited":
        preset.write_bytes(preset.read_bytes() + b"\n# Edited preset.\n")
    if scenario == "definition edited":
        destination.write_bytes(destination.read_bytes() + b"\n# Edited definition.\n")
    if scenario == "nonportable ID":
        document = yaml.safe_load(destination.read_bytes())
        document["definition_id"] = receipt["result"]["definition_id"] = "user/Valuation"
        destination = destination.rename(target_dir / "Valuation.yaml")
        destination.write_text(yaml.safe_dump(document), encoding="utf-8")
        receipt["output_hash"] = sha256(destination.read_bytes()).hexdigest()
    state_path.write_text(json.dumps(state), encoding="utf-8")
    backup = Path(first.backup)
    original = {path: path.read_bytes() for path in (preset, destination, state_path, backup)}

    report = scan()
    result, = report.presets

    assert result.definition_id == receipt["result"]["definition_id"]
    assert {path: path.read_bytes() for path in (preset, destination, backup)} == {
        path: data for path, data in original.items() if path != state_path
    }
    assert list(target_dir.glob("*.yaml")) == [destination]
    if finding:
        assert result.status == "needs review"
        assert finding in report.report_path.read_text(encoding="utf-8")
        assert state_path.read_bytes() == original[state_path]
        if scenario == "nonportable ID":
            definition = load_definition(result.definition_id)
            assert definition.definition_id == "user/Valuation" and definition.migrated_from == preset.name
    else:
        assert result.status == "skipped" and not result.backup_missing
        upgraded_state = state_path.read_bytes()
        assert json.loads(upgraded_state)["presets"] == {
            f"source:{preset}": {**receipt, "source_path": str(preset), "source_hash": digest, "revisions": [1]},
        }
        if scenario != "custom target":
            assert load_definition(result.definition_id).revision == 1
        assert scan().presets == report.presets
        assert state_path.read_bytes() == upgraded_state


def test_retry_recovers_definition_published_before_receipt_commits(runtime, valuation_preset, monkeypatch):
    source = runtime / "swarm" / "presets"
    preset = _write(source, "valuation", valuation_preset)
    real_write = migrate._write_state

    def fail_commit(path, state):
        if any(entry["committed"] for entry in state.values()):
            raise OSError("simulated interrupted receipt write")
        return real_write(path, state)

    with monkeypatch.context() as patch:
        patch.setattr(migrate, "_write_state", fail_commit)
        interrupted, = migrate.ensure_user_presets_migrated().presets
    assert interrupted.status == "failed"
    assert any("interrupted receipt" in issue for issue in interrupted.review)
    assert (runtime / "desk" / "definitions" / preset.name).is_file()

    recovered, = migrate.ensure_user_presets_migrated().presets
    assert recovered.status == "skipped"
    assert recovered.definition_id == "user/valuation"
    assert load_definition(recovered.definition_id).definition_id == recovered.definition_id


def test_corrupt_receipt_has_a_cli_error_and_does_not_overwrite_state(runtime, valuation_preset, capsys):
    source = runtime / "swarm" / "presets"
    preset = _write(source, "valuation", valuation_preset)
    desk = runtime / "desk"
    desk.mkdir()
    state = desk / "migration_state.json"
    damaged = '{"version": 1, "presets": {"invalid": {"result": {}}}}\n'
    state.write_text(damaged, encoding="utf-8")

    assert main(["desk", "migrate"]) == 1
    assert "invalid migration receipt" in capsys.readouterr().out
    assert state.read_text(encoding="utf-8") == damaged
    assert not (desk / "definitions" / preset.name).exists()


def test_cli_import_migrate_and_list_use_the_public_dispatch(runtime, valuation_preset, capsys, monkeypatch):
    # The xdist worker component lengthens the temporary report path. Give the
    # public dispatch its own console wide enough to capture the path intact.
    report_width = len(str(runtime / "desk" / "migration_report.md")) + len("Report: ")
    monkeypatch.setattr(common, "console", Console(width=max(80, report_width)))
    external = runtime / "imports"
    external.mkdir()
    preset = _write(external, "my_valuation", valuation_preset)

    assert main(["desk", "list"]) == 0
    initial = capsys.readouterr().out
    assert "builtin/equity_research_team" in initial
    assert "user/my_valuation" not in initial
    assert not (runtime / "desk" / "migration_state.json").exists()

    assert main(["desk", "import", str(preset)]) == 0
    imported = capsys.readouterr().out
    assert "my_valuation.yaml: migrated (user/my_valuation)" in imported
    assert "migration_report.md" in imported
    assert main(["desk", "list"]) == 0
    assert "user/my_valuation" in capsys.readouterr().out

    report_path = runtime / "desk" / "migration_report.md"
    original_report = report_path.read_bytes()
    assert not migrate.ensure_user_presets_migrated().presets
    assert report_path.read_bytes() == original_report

    source = runtime / "swarm" / "presets"
    copyfile(preset, source / preset.name)
    assert main(["desk", "migrate"]) == 0
    assert "my_valuation.yaml: migrated (user/my_valuation-2)" in capsys.readouterr().out
    backups = sorted(source.glob(f".migrated_backup_*/**/{preset.name}"))
    assert len(backups) == 2 and all(path.read_bytes() == preset.read_bytes() for path in backups)

    (source / "broken.yaml").write_text("agents: []\n", encoding="utf-8")
    assert main(["desk", "migrate"]) == 1
    assert "broken.yaml: failed" in capsys.readouterr().out
    assert main(["desk"]) == 2
    assert "desk_command" in capsys.readouterr().err


def test_changed_source_updates_untouched_definition_and_keeps_prior_backup(runtime, valuation_preset):
    directory = runtime / "swarm" / "presets"
    source = _write(directory, "valuation", valuation_preset)
    first, = migrate.ensure_user_presets_migrated().presets
    original = source.read_bytes()
    valuation_preset["tasks"][0]["prompt_template"] = "Completed source prompt."
    _write(directory, source.stem, valuation_preset)

    updated, = migrate.ensure_user_presets_migrated().presets
    assert (updated.status, updated.definition_id) == ("migrated", first.definition_id)
    definition = load_definition(updated.definition_id)
    assert definition.revision == 2
    assert "Completed source prompt." in definition.nodes[1].custom_instructions
    assert Path(first.backup).read_bytes() == original
    assert Path(updated.backup).read_bytes() == source.read_bytes()
    assert migrate.ensure_user_presets_migrated().presets[0].status == "skipped"


@pytest.mark.parametrize("publication_finished", [False, True])
def test_changed_source_recovers_interrupted_publication(runtime, valuation_preset, monkeypatch, publication_finished):
    directory = runtime / "swarm" / "presets"
    _write(directory, "valuation", valuation_preset)
    first, = migrate.ensure_user_presets_migrated().presets
    destination = runtime / "desk" / "definitions" / "valuation.yaml"
    valuation_preset["tasks"][0]["prompt_template"] = "Completed source prompt."
    _write(directory, "valuation", valuation_preset)
    real_publish = migrate._publish_file

    def interrupt(path, data, *, replace_existing=False):
        if path != destination or publication_finished:
            real_publish(path, data, replace_existing=replace_existing)
        if path == destination:
            raise OSError("Interrupted source update")

    with monkeypatch.context() as patch:
        patch.setattr(migrate, "_publish_file", interrupt)
        interrupted, = migrate.ensure_user_presets_migrated().presets
        assert interrupted.status == "failed"
        assert load_definition(first.definition_id).revision == (2 if publication_finished else 1)
    recovered, = migrate.ensure_user_presets_migrated().presets
    assert recovered.status == ("skipped" if publication_finished else "migrated")
    assert load_definition(first.definition_id).revision == 2


def test_identical_content_has_separate_receipts_with_normalized_stable_ids(runtime, valuation_preset):
    directory = runtime / "swarm" / "presets"
    stems = ["Local Research", "Local:Research", "ＡＬＰＨＡ", "风控"]
    for stem in stems:
        _write(directory, stem, valuation_preset)
    report = migrate.ensure_user_presets_migrated()
    by_source = {result.source: result for result in report.presets}
    expected = ["local-research", "local-research-2", "alpha", "preset"]
    for stem, expected_id in zip(stems, expected, strict=True):
        result = by_source[f"{stem}.yaml"]
        assert result.status == "migrated"
        assert result.definition_id == f"user/{expected_id}"
        definition = load_definition(result.definition_id)
        assert definition.display_name == stem and definition.migrated_from == result.source
    assert len({item.backup for item in report.presets}) == len(stems)
    (directory / "Local Research.yaml").unlink()
    replay = migrate.ensure_user_presets_migrated()
    assert next(item for item in replay.presets if item.source == "Local:Research.yaml").definition_id == "user/local-research-2"


@pytest.mark.parametrize("byte_limit", [4096, 1_048_576], ids=["configured", "default"])
def test_yaml_limits_are_per_file_and_report_backup_status(runtime, valuation_preset, byte_limit):
    directory = runtime / "swarm" / "presets"
    desk = runtime / "desk"
    desk.mkdir()
    if byte_limit == 4096:
        (desk / "migration.yaml").write_text("max_yaml_bytes: 4096\n", encoding="utf-8")
    _write(directory, "z-good", valuation_preset)
    (directory / "a-large.yaml").write_bytes(b"#" + b"x" * byte_limit)
    (directory / "b-deep.yaml").write_bytes(b"nodes: " + b"[" * 65 + b"1" + b"]" * 65)
    (directory / "c-recursive.yaml").write_text("nodes: &nested [*nested]\n", encoding="utf-8")
    report = migrate.ensure_user_presets_migrated()
    large, deep, recursive, good = report.presets
    assert [row.status for row in report.presets] == ["failed", "failed", "failed", "migrated"]
    assert large.backup is None and f"max_yaml_bytes ({byte_limit})" in large.review[0]
    assert "nesting" in deep.review[0] and Path(deep.backup).is_file()
    assert "Recursive YAML aliases" in recursive.review[0] and Path(recursive.backup).is_file()
    assert good.definition_id == "user/z-good" and report.report_path.is_file()


def test_scan_reports_dangling_and_outside_source_links(runtime, valuation_preset):
    directory = runtime / "swarm" / "presets"
    ordinary = _write(directory, "z-good", valuation_preset)
    outside = _write(runtime, "outside", valuation_preset)
    (directory / "a-link.yaml").symlink_to(outside)
    (directory / "b-broken.yaml").symlink_to(runtime / "missing.yaml")
    linked, dangling, good = migrate.ensure_user_presets_migrated().presets

    assert linked.status == dangling.status == "failed"
    assert linked.backup is dangling.backup is None
    assert all("regular file" in row.review[0] for row in (linked, dangling))
    assert good.source == ordinary.name and good.status == "migrated"
    assert sorted(path.name for path in (runtime / "desk" / "definitions").glob("*.yaml")) == ["z-good.yaml"]


def test_receipt_reports_deleted_target_and_missing_backup_independently(runtime, valuation_preset):
    directory = runtime / "swarm" / "presets"
    source = _write(directory, "valuation", valuation_preset)
    first, = migrate.ensure_user_presets_migrated().presets
    destination = runtime / "desk" / "definitions" / source.name
    backup = Path(first.backup)
    initial_backup = backup.read_bytes()

    backup.unlink()
    missing, = migrate.ensure_user_presets_migrated().presets
    assert missing.status == "backup_missing" and missing.backup_missing
    backup.write_bytes(initial_backup)
    destination.unlink()
    deleted, = migrate.ensure_user_presets_migrated().presets
    assert deleted.status == "deleted_by_user" and not deleted.backup_missing
    backup.unlink()
    both, = migrate.ensure_user_presets_migrated().presets
    assert both.status == "deleted_by_user" and both.backup_missing
    assert not destination.exists() and not backup.exists()


@pytest.mark.parametrize("interactive", [False, True], ids=["desk-list", "interactive"])
def test_first_cli_entry_migrates_user_preset(runtime, valuation_preset, monkeypatch, capsys, interactive):
    from importlib import import_module

    cli_main = import_module("cli.main")
    _write(runtime / "swarm" / "presets", "first", valuation_preset)
    if interactive:
        monkeypatch.setattr(cli_main, "_is_interactive_invocation", lambda argv: True)
        monkeypatch.setattr(cli_main, "_maybe_run_onboarding", lambda: True)
        monkeypatch.setattr(cli_main, "_show_banner", lambda: None)

        def loop(*_args):
            assert load_definition("user/first").revision == 1
            return 0

        monkeypatch.setattr(cli_main, "_interactive_loop", loop)
        assert main([]) == 0
    else:
        assert main(["desk", "list"]) == 0
        assert "user/first" in capsys.readouterr().out
    assert (runtime / "desk" / "migration_report.md").is_file()


def test_source_change_during_conversion_does_not_publish(runtime, valuation_preset, monkeypatch):
    directory = runtime / "swarm" / "presets"
    preset = _write(directory, "valuation", valuation_preset)
    convert = migrate._convert

    def change_source(*args, **kwargs):
        with preset.open("ab") as stream:
            stream.write(b"# New source bytes.\n")
        return convert(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(migrate, "_convert", change_source)
        result, = migrate.ensure_user_presets_migrated().presets
    assert result.status == "failed" and "changed during conversion" in result.review[-1]
    assert not (runtime / "desk" / "definitions" / "valuation.yaml").exists()
    assert migrate.ensure_user_presets_migrated().presets[0].status == "migrated"


@pytest.mark.skipif(os.name == "nt", reason="Windows filenames cannot contain line breaks")
def test_original_filename_with_line_break_is_preserved_in_receipt(runtime, valuation_preset):
    source = _write(runtime / "swarm" / "presets", "two\nlines", valuation_preset)
    result, = migrate.ensure_user_presets_migrated().presets
    assert result.status == "migrated" and result.source == source.name
    definition = load_definition("user/two-lines")
    assert definition.display_name == source.stem
    assert definition.migrated_from == r"two\nlines.yaml"


def test_original_instructions_execution_tools_skills_and_files_are_preserved(runtime, valuation_preset):
    agent = valuation_preset["agents"][0]
    agent.update(model_name="alternate-model", max_iterations=7, timeout_seconds=43, max_retries=1,
                 system_prompt="Keep the original method and challenge every unsupported step.")
    valuation_preset["tasks"][1]["input_from"] = {"results": {"task": "collect", "files": [
        {"path": "metrics.json", "copy_to": "metrics.json", "execution": True}, "compute.py"]}}
    valuation_preset["tasks"][0]["tools"] = []
    source = _write(runtime / "swarm/presets", "preserve", valuation_preset)
    result, = migrate.ensure_user_presets_migrated().presets
    assert result.status == "migrated", result
    document = load_definition_document(result.definition_id)
    roles = [node for node in document["nodes"] if node.get("role_ref")]
    assert all(node["execution"] == {"model_name": "alternate-model", "max_iterations": 7,
                                      "timeout_seconds": 43, "max_retries": 1} for node in roles)
    assert all(agent["system_prompt"] in node["custom_instructions"] for node in roles)
    assert roles[0]["tool_allowlist"] == []
    assert roles[1]["tool_allowlist"] == agent["tools"]
    assert roles[1]["skill_allowlist"] == agent["skills"]
    assert roles[1]["handoffs"] == [
        {"source": "task-collect", "path": "metrics.json", "copy_to": "metrics.json", "execution": True},
        {"source": "task-collect", "path": "compute.py", "copy_to": "upstream/task-collect/compute.py", "execution": False},
    ]
    book = compile_playbook(document, {"market": "US", "goal": "Review"}, "en")
    assert book.steps[1].handoffs == tuple(roles[1]["handoffs"])
    assert book.steps[1].execution.max_iterations == 7
    assert Path(result.backup).read_bytes() == source.read_bytes()


@pytest.mark.parametrize("edited,strict", [(False, False), (True, False), (False, True)])
def test_v2_receipt_restores_original_settings_once_and_preserves_user_edits(runtime, valuation_preset, edited, strict):
    if strict:
        valuation_preset["agents"][0]["system_prompt"] = "Report the valuation_range."
    valuation_preset["agents"][0].update(model_name="saved-model", max_iterations=9, timeout_seconds=42, max_retries=1)
    _write(runtime / "swarm/presets", "upgrade", valuation_preset)
    original, = migrate.ensure_user_presets_migrated().presets
    destination = runtime / "desk/definitions/upgrade.yaml"
    document = yaml.safe_load(destination.read_bytes())
    for node in document["nodes"]:
        node.pop("execution", None)
        node.pop("tool_allowlist", None)
        node.pop("skill_allowlist", None)
    old = yaml.safe_dump(document).encode()
    destination.write_bytes(old)
    state_path = runtime / "desk/migration_state.json"
    state = json.loads(state_path.read_bytes())
    receipt, = state["presets"].values()
    receipt.update(migration_version=2, output_hash=sha256(old).hexdigest())
    state["version"] = 2
    state_path.write_text(json.dumps(state))
    if edited:
        document["display_name"] = "My own title"
        destination.write_text(yaml.safe_dump(document))
    if strict:
        (runtime / "desk/migration.yaml").write_text("match_threshold: 1.0\n")
    before = destination.read_bytes()
    restored, = migrate.ensure_user_presets_migrated().presets
    if strict:
        assert any("scored below 1.000" in item for item in restored.review)
    if edited or strict:
        assert restored.status == "needs review"
        assert destination.read_bytes() == before
    else:
        assert restored.status == "migrated" and restored.upgraded_from_version == 2
        assert load_definition(original.definition_id).revision == 2
        role = next(n for n in load_definition_document(original.definition_id)["nodes"] if n.get("role_ref"))
        assert role["execution"]["model_name"] == "saved-model"
        assert role["execution"]["max_iterations"] == 9
        stable = destination.read_bytes()
        again, = migrate.ensure_user_presets_migrated().presets
        assert again.status == "skipped" and destination.read_bytes() == stable
