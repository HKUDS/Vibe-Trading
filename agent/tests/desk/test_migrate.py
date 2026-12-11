"""Offline migration checks using classic Swarm files and the public CLI."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from shutil import copyfile

import pytest
import yaml
from rich.console import Console

from cli import main
from cli.commands import common
from src.config.paths import get_runtime_root
from src.desk import migrate
from src.desk.definitions import load_definition, load_role_card
from src.swarm import presets
from src.swarm.presets import PRESETS_DIR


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


def test_all_31_shipped_swarm_presets_produce_compiled_user_definitions(runtime):
    """Feed all 31 live bundled files through the same path as user presets."""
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
        assert result.status == "migrated", (path.name, result.review)
        definition = load_definition(result.definition_id)
        assert definition.definition_id == f"user/{path.stem}"
        assert definition.migrated_from == path.name
        nodes = {node.node_id: node for node in definition.nodes}
        assert len(nodes) == len(raw["tasks"]) + 2
        for task in raw["tasks"]:
            node = nodes[f"task.{task['id']}"]
            match = matches[task["agent_id"]]
            assert (node.role_ref.role_id, node.mode) == (match.role_id, match.mode)
            if task.get("prompt_template", "").strip():
                assert task["prompt_template"] in node.custom_instructions
            original = agents[task["agent_id"]].get("system_prompt", "")
            if match.score < 0.30 and original.strip():
                assert original in node.custom_instructions
            if "tools" in task:
                assert {need.tool_name for need in node.data_requirements if need.tool_name} <= set(task["tools"])
        published.append(result.definition_id)
    assert len(set(published)) == 31
    assert {path.stem for path in (runtime / "desk" / "definitions").glob("*.yaml")} == {path.stem for path in originals}
    research = next(item for item in report.presets if item.source == "research.yaml")
    assert any("'publish'" in item and "'analyze'" in item and '"path": "metrics.json"' in item
               and '"copy_to": "metrics.json"' in item and '"execution": true' in item for item in research.review)
    assert any("confirm selected file" in item and '"compute.py"' in item for item in research.review)
    assert any("tools outside the selected card were omitted" in item and "read_url" in item for item in research.review)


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


def test_unknown_tool_is_reported_and_not_carried_into_definitions(runtime, valuation_preset):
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
    assert "tools not declared by any packaged Desk role: custom_tool_outside_desk" in markdown
    definition = load_definition("user/valuation")
    assert all(need.tool_name != "custom_tool_outside_desk" for node in definition.nodes for need in node.data_requirements)
    assert any(edge.source == "task.collect" and edge.target == "task.finish" for edge in definition.edges)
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


def test_configured_threshold_preserves_agent_and_task_prompts(runtime, valuation_preset):
    source = runtime / "swarm" / "presets"
    desk_dir = runtime / "desk"
    desk_dir.mkdir()
    (desk_dir / "migration.yaml").write_text("match_threshold: 1.0\n", encoding="utf-8")
    valuation_preset["agents"][0].update(system_prompt="Apply a proprietary workflow for the user.", tools=[], skills=[])
    preset = _write(source, "custom_flow", valuation_preset)

    report = migrate.ensure_user_presets_migrated()
    result, = report.presets

    assert result.status == "migrated"
    assert result.matches[0].score < 1
    definition = load_definition(result.definition_id)
    assert definition.migrated_from == preset.name
    _, collect, finish, _ = definition.nodes
    original = valuation_preset["agents"][0]["system_prompt"]
    task_prompt = valuation_preset["tasks"][0]["prompt_template"]
    assert original in collect.custom_instructions
    assert collect.custom_instructions.endswith(task_prompt)
    assert finish.custom_instructions == original
    assert Path(result.backup).read_bytes() == preset.read_bytes()
    report_text = report.report_path.read_text(encoding="utf-8")
    assert "Minimum role match score: 1.000" in report_text
    assert "scored below 1.000" in report_text and "custom instructions" in report_text
    assert "proprietary workflow" not in report_text


def test_explicit_task_tools_cannot_enable_unmatched_or_implicit_compute_tools(runtime, valuation_preset):
    source = runtime / "swarm" / "presets"
    whitelist = valuation_preset["agents"][0]["tools"]
    assert "quantlib_call" not in whitelist
    valuation_preset["tasks"][0]["tools"] = list(whitelist)
    preset = _write(source, "no_compute", valuation_preset)

    result, = migrate.ensure_user_presets_migrated().presets
    assert result.status == "needs review"
    assert result.matches[0].role_id == "builtin/valuation"
    assert any("STOP:" in issue and "quantlib_call" in issue for issue in result.review)
    assert Path(result.backup).read_bytes() == preset.read_bytes()
    assert not (runtime / "desk" / "definitions" / preset.name).exists()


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
    assert [item.source for item in result.presets] == [first.name, second.name]
    assert [item.status for item in result.presets] == ["migrated", "migrated"]
    assert result.report_path == override / "desk" / "migration_report.md"
    assert not (runtime / "desk").exists()
    for item in result.presets:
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
    assert json.loads(state_before)["presets"][digest]["committed"]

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
    assert "my_valuation.yaml: skipped (user/my_valuation)" in capsys.readouterr().out
    assert list(source.glob(".migrated_backup_*/*")) == [
        next(source.glob(".migrated_backup_*")) / preset.name,
    ]

    (source / "broken.yaml").write_text("agents: []\n", encoding="utf-8")
    assert main(["desk", "migrate"]) == 1
    assert "broken.yaml: failed" in capsys.readouterr().out
    assert main(["desk"]) == 2
    assert "desk_command" in capsys.readouterr().err
