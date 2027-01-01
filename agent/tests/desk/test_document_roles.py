"""Original web readers retain the Desk's existing file and policy boundaries."""

from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from src.config.accessor import get_env_config
from src.desk.definitions import compile_definition, load_definition_document, load_role_card
from src.desk.evidence_capture import capture_registry
from src.desk.lead import _build_desk_registry
from src.desk.playbook import _role_binding
from src.product.tool_policy import ToolPolicy
from src.tools.path_utils import FileRoots


def test_only_original_reading_roles_receive_the_web_reader():
    for name in ("company_fundamentals", "independent_review"):
        card = load_role_card("builtin/" + name)
        assert card.revision >= 3
        for mode in (None, *card.modes):
            binding = _role_binding(card, mode)
            assert "read_url" in binding.tools and "read_document" not in binding.tools
            assert "web-reader" in binding.skills
    chair = load_role_card("builtin/chair_decision")
    assert "read_url" not in _role_binding(chair, None).tools


def test_web_reader_obeys_denial_and_does_not_register_broad_document_reader():
    policy = ToolPolicy.from_config(get_env_config())
    registry = _build_desk_registry({"read_url", "read_document"}, policy=policy)
    assert "read_url" in registry.tool_names
    assert "read_document" not in registry.tool_names
    masked = _build_desk_registry({"read_url"}, policy=replace(policy, prefixes=("read_",)))
    assert "read_url" not in masked.tool_names


def test_original_workspace_reader_cannot_read_a_sibling_run(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "home"))
    roots = FileRoots.from_config(get_env_config().api)
    policy = replace(ToolPolicy.from_config(get_env_config()), file_roots=roots)
    work = roots.swarm_runs_root / "own" / "nodes" / "analyst"
    work.mkdir(parents=True)
    original = work / "handed-off.txt"
    original.write_text("Authorized handoff.")
    sibling = roots.runtime_root / "runs" / "other-test-session" / "foreign.txt"
    sibling.parent.mkdir(parents=True)
    sibling.write_text("Isolated other-session test marker.")
    base = _build_desk_registry({"read_file"}, policy=policy)
    registry = capture_registry(
        base, work, {"read_file"}, owner="analyst",
        capture=SimpleNamespace(capture=lambda *args, **kwargs: "E1"),
        frozen=None, observations=set(), stopped=lambda: False,
    )
    tool = registry.get("read_file")
    ok = json.loads(tool.execute(path=str(original)))
    assert ok["status"] == "ok" and "Authorized handoff" in ok["content"]
    denied = json.loads(tool.execute(path=str(sibling)))
    assert denied["status"] == "error"
    assert "Isolated other-session test marker" not in json.dumps(denied)


def test_old_pinned_role_is_not_silently_upgraded():
    document = load_definition_document("builtin/fundamental_research_team")
    original = next(
        n for n in document["nodes"]
        if n.get("role_ref", {}).get("role_id") == "builtin/company_fundamentals"
    )
    original["role_ref"]["revision"] = 1
    with pytest.raises(ValueError, match="has revision 3, requested 1"):
        compile_definition(document)
