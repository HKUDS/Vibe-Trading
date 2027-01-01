"""The ``project`` and ``project_write`` agent tools (#2518).

They replace the hypothesis, strategy-store, strategy-discovery and
research-artifact tools, so this file carries over what those tools' tests
pinned: model-governance wiring, strategy rule fields and decay horizons,
run-card linking, financial-facts notes, the evidence-gated search and its
argument checks, and the registry wiring.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from src.config.accessor import get_env_config
from src.factors.registry import MAX_DECAY_HORIZON
from src.projects import ProjectStore
from src.projects.financial_facts import REQUIRED_FACT_FIELDS, decode_financial_facts
from src.tools.path_utils import FileRoots
from src.tools.project_tool import ProjectTool, ProjectWriteTool

_SKILLS_DIR = Path(__file__).resolve().parents[2] / "src" / "skills"
_GOVERNED = {"developer": "Ada", "owner": "Bob", "validator": "Cy", "approver": "Dee",
             "model_tier": "tier_2_significant", "intended_use": "research sleeve",
             "limitations": "daily bars only"}


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Runtime root and allowed run root inside tmp_path."""
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path / "runs"))
    (tmp_path / "runs").mkdir()
    return tmp_path


@pytest.fixture()
def store(home: Path) -> ProjectStore:
    """A project store of its own."""
    return ProjectStore(home / "projects")


@pytest.fixture()
def project_id(store: ProjectStore) -> str:
    """One project to write into."""
    return store.create_project("Momentum", "Does momentum survive costs?").project_id


@pytest.fixture()
def write(store: ProjectStore):
    """Call ``project_write`` and decode its reply."""
    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api), store=store)
    return lambda **kwargs: json.loads(tool.execute(**kwargs))


@pytest.fixture()
def read(store: ProjectStore):
    """Call ``project`` and decode its reply."""
    tool = ProjectTool(store=store)
    return lambda **kwargs: json.loads(tool.execute(**kwargs))


def _strategy(write, project_id: str, **kwargs: Any) -> dict[str, Any]:
    payload = {"action": "save", "target": "idea", "project_id": project_id, "kind": "strategy",
               "title": "momentum", "universe": "CSI300", "signal_definition": "close > sma(20)"}
    payload.update(kwargs)
    return write(**payload)


# -- governance ------------------------------------------------------------------


def test_an_idea_without_governance_is_reported_as_unregistered(write, read, project_id) -> None:
    idea = _strategy(write, project_id)["idea"]
    governance = read(action="get", id=idea["idea_id"])["governance"]
    assert governance["registered"] is False
    assert "unregistered model" in governance["note"]


@pytest.mark.parametrize("partial", [{"developer": "Ada"}, {"developer": "Ada", "intended_use": "x"},
                                     {"owner": "Bob", "limitations": "y"}])
def test_partial_governance_is_refused(write, project_id, partial) -> None:
    reply = _strategy(write, project_id, governance=partial)
    assert reply["status"] == "error"
    assert "intended_use" in reply["error"] or "limitations" in reply["error"]


def test_a_complete_registration_is_stored(write, read, project_id) -> None:
    idea = _strategy(write, project_id, governance=_GOVERNED)["idea"]
    stored = read(action="get", id=idea["idea_id"])
    for field, value in _GOVERNED.items():
        assert stored["idea"][field] == value
    assert stored["governance"] == {"registered": True, "four_eyes_violation": False}
    assert stored["idea"]["validation_date"] is None, "validation_date is never auto-filled"


def test_a_developer_approving_their_own_model_is_flagged_not_refused(write, read, project_id) -> None:
    reply = _strategy(write, project_id, governance={**_GOVERNED, "approver": " ada "})
    assert reply["status"] == "ok"
    governance = read(action="get", id=reply["idea"]["idea_id"])["governance"]
    assert governance["four_eyes_violation"] is True


def test_registering_straight_into_approved_is_refused(write, project_id) -> None:
    reply = _strategy(write, project_id, governance={**_GOVERNED, "validation_status": "approved"})
    assert reply["status"] == "error"
    assert "VALIDATED" in reply["error"]
    ok = _strategy(write, project_id, title="other", governance={**_GOVERNED, "validation_status": "in_validation"})
    assert ok["status"] == "ok"


@pytest.mark.parametrize("bad", [{"model_tier": "tier_9"}, {"reviewer": "Eve"}])
def test_unknown_governance_values_are_refused(write, project_id, bad) -> None:
    assert _strategy(write, project_id, governance={**_GOVERNED, **bad})["status"] == "error"


def test_every_governance_field_is_described_in_the_schema() -> None:
    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api))
    description = tool.parameters["properties"]["governance"]["description"]
    for field in ("developer", "owner", "validator", "approver", "model_tier", "intended_use",
                  "limitations", "validation_status", "validation_date"):
        assert field in description


# -- strategy definition fields ----------------------------------------------------


def test_rule_fields_are_stored_as_text_and_lists_are_joined(write, project_id) -> None:
    idea = _strategy(write, project_id, definition={
        "entry_rules": ["close > sma20", "volume rising"], "exit_rules": "close < sma20",
        "position_sizing": "equal weight"})["idea"]
    assert idea["entry_rules"] == "close > sma20\nvolume rising"
    assert idea["exit_rules"] == "close < sma20"
    assert idea["position_sizing"] == "equal weight"


def test_omitted_rules_stay_none(write, project_id) -> None:
    idea = _strategy(write, project_id)["idea"]
    assert idea["entry_rules"] is None and idea["exit_rules"] is None


def test_decay_horizon_round_trips_and_defaults(write, project_id) -> None:
    assert _strategy(write, project_id, definition={"decay_horizon": 63})["idea"]["decay_horizon"] == 63
    assert _strategy(write, project_id, title="b")["idea"]["decay_horizon"] == 20
    top = _strategy(write, project_id, title="c", definition={"decay_horizon": MAX_DECAY_HORIZON})
    assert top["idea"]["decay_horizon"] == MAX_DECAY_HORIZON


@pytest.mark.parametrize("horizon", [0, -1, MAX_DECAY_HORIZON + 1, "soon", True])
def test_invalid_decay_horizon_is_refused(write, project_id, horizon) -> None:
    reply = _strategy(write, project_id, definition={"decay_horizon": horizon})
    assert reply["status"] == "error"


def test_unknown_definition_fields_are_refused(write, project_id) -> None:
    reply = _strategy(write, project_id, definition={"notes": "stored nowhere"})
    assert reply["status"] == "error" and "notes" in reply["error"]


def _skill_project_write_calls() -> list[tuple[str, set[str]]]:
    calls = []
    for doc in sorted(_SKILLS_DIR.rglob("*.md")):
        text = doc.read_text(encoding="utf-8")
        for match in re.finditer(r"project_write\(\n(.*?)\n\)", text, re.S):
            names = set(re.findall(r"^\s{4}(\w+)=", match.group(1), re.M))
            calls.append((f"{doc.relative_to(_SKILLS_DIR)}:{text.count(chr(10), 0, match.start()) + 1}", names))
    return calls


def test_skill_examples_only_pass_arguments_the_tool_accepts() -> None:
    """An argument the schema lacks is dropped by the model's caller, so an example must not teach one."""
    accepted = set(ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api)).parameters["properties"])
    calls = _skill_project_write_calls()
    assert calls, "no multi-line project_write(...) example found in bundled skills"
    assert {where: sorted(names - accepted) for where, names in calls if names - accepted} == {}


def test_a_user_owned_idea_is_refused_to_the_agent(write, store, project_id) -> None:
    idea = store.create_idea(project_id, kind="strategy", title="mine", universe="CSI300", source="user")
    reply = write(action="save", target="idea", id=idea.idea_id, thesis="rewritten by the agent")
    assert reply["status"] == "refused"
    assert store.get_idea(idea.idea_id).thesis == ""


# -- linking runs ------------------------------------------------------------------


def _run(home: Path, name: str = "momentum", **card: Any) -> Path:
    run_dir = home / "runs" / name
    run_dir.mkdir(parents=True, exist_ok=True)
    if card is not None:
        (run_dir / "run_card.json").write_text(json.dumps({"schema_version": 1, **card}), encoding="utf-8")
    return run_dir


@pytest.fixture()
def hypothesis(write, project_id) -> str:
    return write(action="save", target="idea", project_id=project_id, kind="hypothesis",
                 title="A-share momentum", thesis="Momentum persists in large caps.")["idea"]["idea_id"]


def test_link_reads_metrics_and_validation_from_the_run_card(write, read, home, hypothesis) -> None:
    validation = {"walk_forward": {"consistency_rate": 0.2, "n_windows": 5}}
    run_dir = _run(home, metrics={"sharpe": 1.42}, validation=validation)
    reply = write(action="link", id=hypothesis, runs=[{"run_dir": str(run_dir), "notes": "first run"}])
    assert reply["status"] == "ok", reply
    [linked] = reply["linked"]
    assert linked["metrics"] == {"sharpe": 1.42} and linked["validation"] == validation
    [run] = read(action="get", id=hypothesis)["runs"]
    assert run["metrics"] == {"sharpe": 1.42} and run["notes"] == "first run"
    assert run["validation"] == validation


def test_a_card_without_metrics_links_with_a_warning(write, home, hypothesis) -> None:
    reply = write(action="link", id=hypothesis, runs=[{"run_dir": str(_run(home))}])
    assert reply["status"] == "ok"
    assert reply["linked"][0]["metrics"] == {}
    assert "empty metrics" in reply["warnings"][0]


def test_explicit_metrics_skip_the_card(write, home, hypothesis) -> None:
    run_dir = _run(home, metrics={"sharpe": 9.9})
    reply = write(action="link", id=hypothesis, runs=[{"run_dir": str(run_dir), "metrics": {"sharpe": 1.0}}])
    assert reply["linked"][0]["metrics"] == {"sharpe": 1.0}


def test_a_missing_or_corrupt_card_is_an_error(write, home, hypothesis) -> None:
    bare = home / "runs" / "bare"
    bare.mkdir()
    assert "run_card.json not found" in write(action="link", id=hypothesis, runs=[{"run_dir": str(bare)}])["error"]
    (bare / "run_card.json").write_text("{not json", encoding="utf-8")
    assert "parse error" in write(action="link", id=hypothesis, runs=[{"run_dir": str(bare)}])["error"]


def test_a_run_card_linked_outside_its_run_directory_is_refused(write, read, home, hypothesis,
                                                                 tmp_path_factory) -> None:
    """#2520: a run_card.json symlink must not pull metrics from outside the run."""
    outside = tmp_path_factory.mktemp("outside") / "run_card.json"
    outside.write_text('{"metrics": {"sharpe": 7.0}}', encoding="utf-8")
    run_dir = _run(home)
    (run_dir / "run_card.json").unlink()
    (run_dir / "run_card.json").symlink_to(outside)
    reply = write(action="link", id=hypothesis, runs=[{"run_dir": str(run_dir)}])
    assert reply["status"] == "error"
    assert "outside" in reply["error"]
    assert "7.0" not in json.dumps(read(id=hypothesis))


def test_a_run_outside_the_run_roots_is_refused(write, hypothesis, tmp_path_factory) -> None:
    outside = tmp_path_factory.mktemp("outside")
    (outside / "run_card.json").write_text('{"metrics": {"sharpe": 1}}', encoding="utf-8")
    reply = write(action="link", id=hypothesis, runs=[{"run_dir": str(outside)}])
    assert reply["status"] == "error"


def test_linking_to_an_unknown_idea_is_an_error(write, home) -> None:
    reply = write(action="link", id="idea_000000000000", runs=[{"run_dir": str(_run(home, metrics={}))}])
    assert reply["status"] == "error" and "not found" in reply["error"]


def test_a_thesis_and_a_goal_link_to_the_project(write, read, project_id) -> None:
    reply = write(action="link", id=project_id, thesis_symbol="aapl", goal_id="goal_1")
    assert {item["kind"] for item in reply["linked"]} == {"thesis", "goal"}
    links = read(action="get", id=project_id)["links"]
    assert {"memory:thesis/AAPL", project_id} <= {link["dst"] for link in links}


# -- notes and financial facts -------------------------------------------------------


def _facts(value: float = 100) -> dict[str, Any]:
    fact = {"metric": "revenue", "period_kind": "duration", "period_start": "2025-01-01",
            "period_end": "2025-12-31", "scope": "consolidated GAAP", "definition": "Total revenue",
            "value": value, "currency": "USD", "unit": "millions", "source_id": "annual",
            "source_section": "Income statement", "verification_status": "verified"}
    return {"schema_version": "financial-facts/v1", "subject": "Example Corp",
            "sources": [{"id": "annual", "url": "https://example.org/annual"}], "facts": [fact]}


def test_a_facts_note_round_trips_is_idempotent_and_revises(write, store, project_id) -> None:
    first = write(action="save", target="note", project_id=project_id, facts=_facts(), data_as_of="2026-11-04")
    assert first["status"] == "ok" and first["created"] is True
    revision = first["revision"]
    assert revision["evidence"] == [{"source_id": "annual", "url": "https://example.org/annual"}]
    again = write(action="save", target="note", id=revision["note_id"], facts=_facts(), data_as_of="2026-11-04")
    assert again["created"] is False and again["revision"]["revision_id"] == revision["revision_id"]
    revised = write(action="save", target="note", id=revision["note_id"], facts=_facts(105), data_as_of="2026-11-04")
    assert revised["created"] is True and revised["revision"]["revision_number"] == 2
    assert decode_financial_facts(store.get_revision(revision["revision_id"]).content)["facts"][0]["value"] == 100
    assert store.get_revision(revised["revision"]["revision_id"]).verification_status == "unverified"


def test_extra_evidence_is_merged_without_dropping_fact_sources(write, project_id) -> None:
    extra = {"source_uri": "https://example.org/call", "caveat": "transcript"}
    reply = write(action="save", target="note", project_id=project_id, facts=_facts(),
                  data_as_of="2026-11-04", evidence=[extra])
    assert reply["revision"]["evidence"] == [{"source_id": "annual", "url": "https://example.org/annual"}, extra]


@pytest.mark.parametrize("bad", [{"facts": "not an object"}, {"evidence": ["text"]}, {"facts": {**_facts(), "facts": []}}])
def test_invalid_facts_or_evidence_save_nothing(write, store, project_id, bad) -> None:
    payload = {"action": "save", "target": "note", "project_id": project_id, "facts": _facts(),
               "data_as_of": "2026-11-04", **bad}
    assert write(**payload)["status"] == "error"
    assert store.list_notes(project_id) == []


def test_an_explicitly_unavailable_fact_is_saved(write, store, project_id) -> None:
    document = _facts()
    document["facts"].append({**document["facts"][0], "metric": "cash", "period_kind": "instant",
                              "period_start": None, "period_end": None, "as_of_date": "2025-12-31",
                              "value": None, "source_id": None, "source_section": None,
                              "verification_status": "unavailable", "definition": "No balance sheet retrieved"})
    reply = write(action="save", target="note", project_id=project_id, facts=document, data_as_of="2026-11-04")
    facts = decode_financial_facts(store.get_revision(reply["revision"]["revision_id"]).content)["facts"]
    assert [f["verification_status"] for f in facts] == ["verified", "unavailable"]


def test_the_facts_skill_names_every_required_fact_field() -> None:
    """The tool schema points at the skill for the document shape, so the skill must carry it."""
    skill = (_SKILLS_DIR / "financial-facts" / "SKILL.md").read_text(encoding="utf-8")
    assert [field for field in REQUIRED_FACT_FIELDS if f"`{field}`" not in skill] == []
    for rule in ("`duration`", "`instant`", "`period_start`", "`period_end`", "`as_of_date`"):
        assert rule in skill


def test_a_narrative_note_is_saved_compared_and_exported(write, read, project_id) -> None:
    receipt = write(action="save", target="note", project_id=project_id, subject="NVDA review",
                    body="Margins held.", data_as_of="2026-10-20")
    assert receipt["schema"] is None and receipt["scope"].startswith("Plain note")
    first = receipt["revision"]
    write(action="save", target="note", id=first["note_id"], body="Margins fell.", data_as_of="2026-10-27")
    comparison = read(action="compare", id=first["note_id"])["comparison"]
    assert comparison["from"]["revision_number"] == 1 and comparison["to"]["revision_number"] == 2
    exported = read(action="export", id=first["note_id"], format="json")["export"]
    assert exported["filename"].startswith(first["note_id"])
    found = read(action="search", target="notes", query="Margins")["notes"]
    assert [n["latest_revision_id"] for n in found] == [f"{first['note_id']}_r2"]


# -- search and argument checks -------------------------------------------------------


def test_an_ungated_search_lists_ideas_and_zoo(write, read, project_id) -> None:
    _strategy(write, project_id)
    reply = read(action="search", target="ideas", gated=False, scope="ideas")
    assert [i["title"] for i in reply["ideas"]] == ["momentum"]
    assert "zoo" not in reply


def test_a_gated_search_on_an_empty_cache_is_an_honest_empty(read) -> None:
    reply = read(action="search", target="ideas")
    assert reply["status"] == "ok" and reply["items"] == []
    assert "refresh_evidence" in reply["note"]
    assert reply["filters"]["include_stale"] is False


@pytest.mark.parametrize("bad", [{"limit": "abc"}, {"min_trades": "many"}, {"cost_feasible": "perhaps"},
                                 {"include_stale": "maybe"}, {"gated": "sometimes"}])
def test_unparseable_arguments_are_errors(read, bad) -> None:
    reply = read(action="search", target="ideas", **bad)
    assert reply["status"] == "error"


@pytest.mark.parametrize("bad_id", [123, "x" * 501, "sdm:old", ""])
def test_get_needs_a_known_id_shape(read, bad_id) -> None:
    assert read(action="get", id=bad_id)["status"] == "error"


def test_an_unknown_action_is_an_error(read, write) -> None:
    assert read(action="delete")["status"] == "error"
    assert write(action="attach")["status"] == "error"


def test_decay_check_needs_three_benches(write, read, project_id) -> None:
    idea = _strategy(write, project_id)["idea"]
    reply = read(action="decay_check", id=idea["idea_id"])
    assert reply["status"] == "ok" and reply["signal"] == "insufficient_data"


def test_enable_and_disable_set_the_lifecycle(write, project_id) -> None:
    idea = _strategy(write, project_id)["idea"]
    assert write(action="disable", id=idea["idea_id"], reason="IC below 0.03")["idea"]["lifecycle"] == "disabled"
    assert write(action="enable", id=idea["idea_id"])["idea"]["lifecycle"] == "active"


# -- registry ---------------------------------------------------------------------------


def test_registry_builds_both_tools_and_binds_the_write_tool_to_the_session(home) -> None:
    from src.product.tool_policy import ToolPolicy
    from src.tools import build_registry, session_bound_tool_classes

    registry = build_registry(policy=ToolPolicy.from_config(get_env_config()), session_id="sess-1")
    assert registry.get("project").is_readonly is True
    write_tool = registry.get("project_write")
    assert write_tool.is_readonly is False
    assert write_tool.default_session_id == "sess-1"
    assert ProjectWriteTool in session_bound_tool_classes()
    removed = {"create_hypothesis", "link_backtest", "save_research_artifact", "save_financial_research_artifact",
               "sdm_register", "sdm_status", "sdm_decay_scan", "query_strategies", "refresh_strategy_evidence"}
    assert removed.isdisjoint(registry.tool_names)


def test_pinned_run_replaces_manual_metrics_and_rechecks_before_refresh(write, read, home, hypothesis):
    from hashlib import sha256

    data = b"100"
    run = _run(home, metrics={"sharpe": 1.5}, artifacts=[
        {"path": "equity.csv", "sha256": sha256(data).hexdigest(), "size_bytes": len(data)}
    ])
    equity = run / "equity.csv"
    equity.write_bytes(data)
    assert write(action="link", id=hypothesis, runs=[{"run_dir": str(run), "metrics": {"sharpe": 99}}])["status"] == "ok"
    link = dict(action="link", id=hypothesis, runs=[{"run_id": run.name}])
    assert write(**link)["status"] == "ok"
    [record] = read(action="get", id=hypothesis)["runs"]
    assert record["available"] and record["metrics"] == {"sharpe": 1.5}
    equity.write_bytes(b"999")
    [stale] = read(action="get", id=hypothesis)["runs"]
    assert not stale["available"] and "metrics" not in stale and "validation" not in stale
    assert "artifacts" in write(action="refresh_evidence", id=hypothesis)["error"]
    assert "artifacts" in write(**link)["error"]
    equity.write_bytes(data)
    assert read(action="get", id=hypothesis)["runs"][0]["available"]


def test_nested_idea_run_keeps_metrics_only_while_it_matches(write, read, home, hypothesis):
    run = _run(home, "batch/subrun", metrics={"sharpe": 1.5})
    assert write(action="link", id=hypothesis, runs=[{"run_dir": str(run)}])["status"] == "ok"
    [record] = read(action="get", id=hypothesis)["runs"]
    assert record["available"] and record["metrics"] == {"sharpe": 1.5}
    (run / "run_card.json").write_text("{}")
    [record] = read(action="get", id=hypothesis)["runs"]
    assert not record["available"] and "metrics" not in record


def test_duplicate_metric_cannot_be_filed_or_summarized(write, read, home, hypothesis):
    from src.tools.backtest_summary import try_build_backtest_summary

    run = _run(home, metrics={"sharpe": 0.1})
    card = run / "run_card.json"
    original = card.read_bytes()
    card.write_bytes(original.replace(b'"sharpe":', b'"sharpe": 9, "sharpe":'))
    assert try_build_backtest_summary(run) is None
    response = write(action="link", id=hypothesis, runs=[{"run_dir": str(run)}])
    assert "Duplicate JSON field" in response["error"]
    assert not read(action="get", id=hypothesis)["runs"]
    card.write_bytes(original)
    response = write(action="link", id=hypothesis, runs=[{"run_dir": str(run)}])
    assert response["linked"][0]["metrics"] == {"sharpe": 0.1}


def test_filing_section_summary_keeps_full_read_and_does_not_mutate_source():
    from src.tools.research_fields import revision_summary

    row = dict(schema="filing-section/v1", revision="note_a_r1", idea_id="idea_a",
               document=dict(input=dict(section="Item 1A", excerpt="risks " * 2000, complete=True)))
    summary = revision_summary(row)
    assert summary["full_read"]["query"] == "full:note_a_r1"
    assert summary["characters"] == len(row["document"]["input"]["excerpt"]) == 12000
    assert summary["document"]["input"] == {"section": "Item 1A", "complete": True}
