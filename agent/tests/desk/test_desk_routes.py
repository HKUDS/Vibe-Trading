"""Desk API requests against the real compiler and on-disk run artifacts."""

from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from shutil import copyfile
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from fastapi.testclient import TestClient

import api_server
from src.config.paths import get_runtime_root
from src.desk import entry
from src.desk.contracts import DEFAULT_BUDGET_PROFILE, EvidenceKind, EvidenceRecord
from src.desk.definitions import load_definition, load_definition_document, load_role_card
from src.desk.ledger import FileEvidenceLedger, _atomic_write_json, evidence_content_hash
from src.desk.playbook import compile_playbook
from src.providers import custom_profiles
from src.run_store.models import RunStatus, SwarmRun
from src.run_store.store import SwarmStore, swarm_runs_root
from src.config.accessor import reset_env_config

BASE = "/api/desk"
TEMPLATE = "builtin/investment_committee"
USER = "user/my_committee"
COMMITTEE_INPUTS = {"target": "DEMO", "market": "DEMO-MARKET"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Use a unique temporary home and the real mounted FastAPI routes."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.delenv("VIBE_TRADING_API_KEY", raising=False)
    reset_env_config()
    return TestClient(api_server.app, client=("127.0.0.1", 50000))


def _copy(client: TestClient, definition_id: str = USER):
    return client.post(f"{BASE}/definitions/copy", params={"source_id": TEMPLATE, "definition_id": definition_id})


def test_desk_uses_existing_auth(client, monkeypatch):
    monkeypatch.setenv("API_AUTH_KEY", "desk-test-fixture")
    reset_env_config()
    assert client.get(f"{BASE}/catalog").status_code == 401
    assert client.get(f"{BASE}/catalog", headers={"Authorization": "Bearer desk-test-fixture"}).status_code == 200


def test_catalog_and_plan_resolve_actual_definition(client):
    catalog = client.get(f"{BASE}/catalog").json()
    assert TEMPLATE in catalog["templates"]
    assert catalog["definitions"] == []
    roles = client.get(f"{BASE}/roles").json()
    debate = next(card for card in roles["cards"] if card["role_id"] == "builtin/bull_bear_debate")
    assert debate["group"]
    assert any(mode["name"] == "bull" for mode in debate["modes"])
    assert debate["data_requirements"] and debate["output_fields"]
    assert "buffett-quality-franchise" in roles["lenses"]

    as_of = datetime(2026, 1, 2, tzinfo=timezone.utc).isoformat()
    response = client.get(f"{BASE}/plan", params={"definition_id": TEMPLATE, "as_of": as_of})
    assert response.status_code == 200, response.text
    payload = response.json()
    compiled = load_definition(TEMPLATE)
    collect = next(node for node in compiled.nodes if node.kind == "collect")
    assert payload["revision"] == compiled.revision
    assert payload["as_of"] == as_of
    assert payload["budget"] == asdict(DEFAULT_BUDGET_PROFILE.run)
    assert payload["data_requirements"] == [asdict(need) for need in collect.data_requirements]


@pytest.mark.parametrize(("user_vars", "code", "fields"), [
    ({**COMMITTEE_INPUTS, "unexpected": "fixture-private-value"}, "desk_undeclared_user_vars", ["unexpected"]),
    ({}, "desk_missing_user_vars", ["target", "market"]),
    ({**COMMITTEE_INPUTS, "market": " \t "}, "desk_missing_user_vars", ["market"]),
])
def test_launch_rejects_invalid_variables_before_building_provider(client, monkeypatch, user_vars, code, fields):
    def must_not_launch(*args, **kwargs):
        pytest.fail("Invalid inputs reached registry or provider assembly")

    monkeypatch.setattr(entry, "_validate_model_configuration", must_not_launch)
    response = client.post("/api/desk/runs", json={"definition_id": TEMPLATE, "user_vars": user_vars})

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code
    assert detail["fields"] == fields
    assert detail["message"]
    assert "fixture-private-value" not in response.text
    assert client.get(f"{BASE}/runs").json() == []


@pytest.mark.parametrize(("settings", "code", "message"), [
    ({"LANGCHAIN_PROVIDER": "custom"}, "desk_custom_provider_unavailable", "Activate a custom provider"),
    ({"LANGCHAIN_PROVIDER": "openai"}, "desk_model_missing", "Select a model"),
    ({"LANGCHAIN_MODEL_NAME": "configured-model"}, "desk_model_key_missing", "Add an API key"),
    ({"LANGCHAIN_MODEL_NAME": "configured-model", "OPENAI_API_KEY": "offline key"},
     "desk_model_configuration_invalid", "Check the model provider configuration"),
    ({"LANGCHAIN_PROVIDER": "claude-cli"}, "desk_model_provider_unsupported", "output-token limits"),
])
def test_launch_returns_actionable_model_configuration_error(client, monkeypatch, settings, code, message):
    monkeypatch.setattr(entry, "current_settings", lambda: settings)

    def must_not_start(*args, **kwargs):
        pytest.fail("Invalid model settings must be rejected before creating a run")

    monkeypatch.setattr("src.desk.lead.start_desk_run", must_not_start)
    response = client.post("/api/desk/runs", json={"definition_id": TEMPLATE, "user_vars": COMMITTEE_INPUTS})
    assert response.status_code == 422, response.text
    error = response.json()["detail"]
    assert error["code"] == code
    assert message in error["message"]
    assert error["settings_path"] == "/settings"
    assert client.get(f"{BASE}/runs").json() == []


def test_launch_accepts_configured_model(client, monkeypatch):
    monkeypatch.setattr(entry, "current_settings", lambda: {
        "LANGCHAIN_MODEL_NAME": "offline-model", "OPENAI_API_KEY": "offline-key",
    })

    def run_offline(playbook, *, as_of, budget, origin_session):
        assert playbook.definition_id == TEMPLATE
        assert "AAPL.US" in playbook.identity_request.splitlines()
        assert as_of is None and origin_session is None
        assert budget.profile.run.tokens > 0
        return "offline"

    monkeypatch.setattr("src.desk.lead.start_desk_run", run_offline)
    response = client.post(f"{BASE}/runs", json={
        "definition_id": TEMPLATE, "user_vars": {**COMMITTEE_INPUTS, "target": "AAPL.US"},
    })
    assert response.status_code == 200, response.text
    assert response.json()["id"] == "offline"


@pytest.mark.parametrize("locked", [False, True])
def test_launch_reports_an_unavailable_active_custom_provider(client, monkeypatch, locked):
    monkeypatch.setattr(entry, "current_settings", lambda: {"LANGCHAIN_PROVIDER": "custom"})
    store = custom_profiles.CustomProviderStore()
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text('{"active_id": "test", "profiles": {"test": {}}}', encoding="utf-8")
    store.credentials = Mock()
    store.credentials.load.return_value = {}
    if locked:
        store.credentials.load.side_effect = Exception("Private vault backend diagnostic")
    monkeypatch.setattr(custom_profiles, "CustomProviderStore", lambda: store)

    response = client.post("/api/desk/runs", json={"definition_id": TEMPLATE, "user_vars": COMMITTEE_INPUTS})
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "desk_custom_provider_unavailable"
    assert "Private vault backend diagnostic" not in response.text


@pytest.fixture
def lifespan_client(client, monkeypatch):
    """Run the real lifespan while isolating unrelated startup services."""
    monkeypatch.setattr("src.config.migrate.migrate_legacy_state", lambda: None)
    monkeypatch.setattr("src.preflight.run_preflight", lambda console: None)
    monkeypatch.setattr(api_server, "_start_scheduled_research_executor", lambda: None)
    monkeypatch.setattr(api_server, "_stop_scheduled_research_on_shutdown", AsyncMock())
    monkeypatch.setenv("VIBE_TRADING_CHANNELS_AUTO_START", "false")
    monkeypatch.setattr("src.config.accessor._instance", None)
    return client


def test_api_startup_migrates_presets_idempotently_and_exposes_report(lifespan_client):
    root = get_runtime_root()
    source = root / "swarm" / "presets" / "local_research.yaml"
    source.parent.mkdir(parents=True)
    builtin = Path(__file__).resolve().parents[1] / "fixtures" / "swarm_presets" / "global_equities_desk.yaml"
    copyfile(builtin, source)
    assert not (root / "desk").exists()

    with lifespan_client as client:
        catalog = client.get(f"{BASE}/catalog").json()
        assert "user/local_research" in catalog["definitions"]
        assert "local_research.yaml" in catalog["migration_report"]
        assert "Result: migrated" in catalog["migration_report"]
    definition = root / "desk" / "definitions" / "local_research.yaml"
    before = definition.stat().st_mtime_ns
    with lifespan_client as client:
        catalog = client.get(f"{BASE}/catalog").json()
        assert catalog["definitions"] == ["user/local_research"]
        assert "local_research.yaml" in catalog["migration_report"]
    assert definition.stat().st_mtime_ns == before
    assert source.read_bytes() == builtin.read_bytes()
    backups = list(source.parent.glob(".migrated_backup_*/local_research.yaml"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == source.read_bytes()


def test_api_startup_continues_if_migration_fails(lifespan_client, caplog):
    state = get_runtime_root() / "desk" / "migration_state.json"
    state.parent.mkdir(parents=True)
    state.write_text("{invalid JSON", encoding="utf-8")
    with lifespan_client as client:
        assert client.get(f"{BASE}/catalog").status_code == 200
    assert "Desk user-preset migration failed" in caplog.text


def test_copy_save_reopen_and_delete_use_revision(client):
    template = client.get(f"{BASE}/definitions/{TEMPLATE}").json()
    assert any("position" in node for node in template["nodes"])
    copied = _copy(client)
    assert copied.status_code == 201, copied.text
    document = copied.json()
    assert document["definition_id"] == USER
    assert "data_requirements" not in document["nodes"][0]
    assert all("position" not in node for node in document["nodes"])
    assert client.get(f"{BASE}/definitions/{TEMPLATE}").json() == template
    assert _copy(client).status_code == 409

    document["nodes"][1]["parameters"]["rounds"] = 1
    document["nodes"][1]["lenses"] = [{"ref": "munger-inversion"}]
    document["nodes"][1]["position"] = {"x": 300, "y": 40}
    document["budget_override"] = {"seconds": 300}
    saved = client.put(f"{BASE}/definitions/{USER}", json=document)
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 2
    assert client.get(f"{BASE}/definitions/{USER}").json() == saved.json()
    assert load_definition(USER).nodes[1].parameters.rounds == 1
    assert asdict(load_definition(USER).nodes[1].position) == {"x": 300, "y": 40}
    assert client.get(f"{BASE}/plan", params={"definition_id": USER}).json()["budget"]["seconds"] == 300
    assert client.put(f"{BASE}/definitions/{USER}", json=document).status_code == 409
    assert client.delete(f"{BASE}/definitions/{USER}?revision=1").status_code == 409
    assert client.delete(f"{BASE}/definitions/{USER}?revision=2").status_code == 204
    assert client.get(f"{BASE}/definitions/{USER}").status_code == 404


def test_invalid_graph_points_to_location_without_overwriting(client):
    original = _copy(client).json()
    broken = {**original, "edges": [*original["edges"], {"source": "report", "target": "collect"}]}
    rejected = client.put(f"{BASE}/definitions/{USER}", json=broken)
    assert rejected.status_code == 422
    assert rejected.json()["detail"][0]["loc"] == ["edges"]
    assert "Cycle" in rejected.json()["detail"][0]["msg"]
    assert client.get(f"{BASE}/definitions/{USER}").json() == original

    original["nodes"][1]["mode"] = "absent"
    validation = client.post(f"{BASE}/validate", json=original)
    assert validation.status_code == 422
    assert validation.json()["detail"][0]["loc"] == ["nodes[1].mode"]


def test_playbook_edits_round_trip_through_the_definition_routes(client):
    original = _copy(client).json()
    url = f"{BASE}/definitions/{USER}"
    settings = {
        "stages": [["bull_bear_debate"], ["chair_decision", "independent_review"]],
        "required": {"independent_review": False},
        "report_sections": ["Committee decision on {target}", "Open issues", "Risk findings"],
    }
    edited = {**original, "playbook": settings}
    assert client.post(f"{BASE}/validate", json=edited).status_code == 200
    saved = client.put(url, json=edited)
    assert saved.status_code == 200, saved.text
    assert saved.json()["playbook"] == settings
    assert client.get(url).json() == saved.json()
    playbook = compile_playbook(load_definition_document(USER), COMMITTEE_INPUTS, "zh-CN")
    assert playbook.revision == 2
    chair, review = playbook.steps[-2:]
    assert chair.parallel_group == review.parallel_group
    assert chair.required and not review.required
    assert playbook.report_sections[0] == "Committee decision on DEMO"
    rejected = client.put(url, json={**saved.json(), "playbook": {**settings, "required": {"absent": False}}})
    assert rejected.status_code == 422
    assert rejected.json()["detail"][0]["loc"] == ["playbook.required"]
    assert client.get(url).json() == saved.json()


def test_definition_namespace_blocks_traversal_symlinks_and_builtin_writes(client):
    readonly = client.get(f"{BASE}/definitions/{TEMPLATE}").json()
    assert client.put(f"{BASE}/definitions/{TEMPLATE}", json=readonly).status_code == 403
    assert client.delete(f"{BASE}/definitions/{TEMPLATE}?revision=1").status_code == 403
    assert _copy(client, TEMPLATE).status_code == 403
    assert client.get(f"{BASE}/definitions/user%2F..%2Fsecret").status_code == 400
    assert client.put(f"{BASE}/definitions/user%2F..%2Fsecret", json=readonly).status_code == 400
    assert _copy(client, "user/../secret").status_code == 400
    assert _copy(client, "user/a:other").status_code == 400
    assert _copy(client, "user/NUL").status_code == 400

    outside = Path.home() / "other.yaml"
    outside.write_text("outside: true\n", encoding="utf-8")
    directory = get_runtime_root() / "desk" / "definitions"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "alias.yaml").symlink_to(outside)
    assert client.get(f"{BASE}/definitions/user/alias").status_code == 400
    assert client.delete(f"{BASE}/definitions/user/alias?revision=1").status_code == 400
    assert outside.read_text(encoding="utf-8") == "outside: true\n"


def test_legacy_definition_id_can_be_listed_read_and_launched(client, monkeypatch):
    definition_id = "user/Alpha.v1"
    original = client.get(f"{BASE}/definitions/{TEMPLATE}").json()
    original.update(definition_id=definition_id, revision=1)
    path = get_runtime_root() / "desk" / "definitions" / "Alpha.v1.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(original), encoding="utf-8")
    original_bytes = path.read_bytes()

    assert definition_id in client.get(f"{BASE}/catalog").json()["definitions"]
    response = client.get(f"{BASE}/definitions/{definition_id}")
    assert response.status_code == 200, response.text
    assert response.json() == original
    plan = client.get(f"{BASE}/plan", params={"definition_id": definition_id})
    assert plan.status_code == 200, plan.text
    assert plan.json()["definition_id"] == definition_id
    assert _copy(client, definition_id).status_code == 400
    assert _copy(client, "user/Beta.v1").status_code == 400

    run = SwarmRun(
        id="legacy-launch", preset_name=definition_id, kind="desk",
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    monkeypatch.setattr(entry, "_validate_model_configuration", Mock())
    launch = Mock(return_value=run.id)
    monkeypatch.setattr("src.desk.lead.start_desk_run", launch)
    response = client.post("/api/desk/runs", json={
        "definition_id": definition_id, "revision": 1, "user_vars": COMMITTEE_INPUTS,
    })
    assert response.status_code == 200, response.text
    assert response.json() == {"id": run.id, "status": "pending", "preset_name": definition_id}
    launch.assert_called_once()
    assert launch.call_args.args[0].definition_id == definition_id
    assert path.read_bytes() == original_bytes
    assert list(path.parent.glob("*.yaml")) == [path]


def test_run_projection_uses_frozen_snapshot_and_filters_node_visibility(client):
    store = SwarmStore(swarm_runs_root())
    as_of = datetime(2026, 1, 2, tzinfo=timezone.utc)
    definition = replace(load_definition(TEMPLATE), as_of=as_of)
    store.create_run(SwarmRun(id="classic", preset_name="legacy", created_at=as_of.isoformat()))
    run = SwarmRun(id="desk-run", preset_name=TEMPLATE, kind="desk", created_at=as_of.isoformat())
    run_dir = store.create_run(run)
    desk = run_dir / "desk"
    _atomic_write_json(desk / "definition.json", asdict(definition))
    ledger = FileEvidenceLedger(desk, as_of=as_of, node_grants={"report": True, "bull_bear_debate": True})

    def record(evidence_id, visibility):
        draft = EvidenceRecord(
            evidence_id=evidence_id, kind=EvidenceKind.OBSERVATION, subject="DEMO", source="offline",
            locator="fixture", value={"close": 10}, content_hash="", retrieved_at=as_of, available_at=as_of,
            visibility=frozenset(visibility),
        )
        return replace(draft, content_hash=evidence_content_hash(draft))

    first = ledger.publish((record("shown", ["report"]), record("debate-only", ["bull_bear_debate"])), parent_snapshot_id=None)
    second = ledger.publish((record("later", ["report"]),), parent_snapshot_id=first.snapshot_id)
    markdown = "# Desk report\n\nA claim [evidence:shown]\n"
    _atomic_write_json(desk / "nodes" / "report.json", {
        "result": {"node_id": "report", "artifacts": [{"snapshot_id": first.snapshot_id}]},
        "outputs": {"report_md": {"text": markdown, "evidence_ids": []}},
    })
    _atomic_write_json(desk / "nodes" / "bull_bear_debate.json", {
        "debate": {"rounds": [{"number": 1, "snapshot_id": first.snapshot_id}], "unresolved": []},
    })
    (run_dir / "report.md").write_text(markdown, encoding="utf-8")
    assert client.get(f"{BASE}/runs/desk-run/report").status_code == 404
    assert client.get(f"{BASE}/runs/desk-run/evidence").status_code == 404
    assert client.get(f"{BASE}/runs/desk-run/evidence", params={"snapshot_id": first.snapshot_id}).status_code == 404

    # Archives produced before report-node versioning have the Markdown in run.json.
    store.update_run(run.model_copy(update={"status": RunStatus.completed, "final_report": markdown}))
    (run_dir / "report.md").write_text("Uncommitted compatibility copy", encoding="utf-8")

    assert [item["id"] for item in client.get(f"{BASE}/runs").json()] == ["desk-run"]
    steps = client.get("/api/desk/runs/desk-run").json()["desk_steps"]
    assert steps["collect"] == {"kind": "collect"}
    role = load_role_card("builtin/bull_bear_debate")
    assert steps["bull_bear_debate"] == {"kind": "debate", "name_en": role.name_en, "name_zh": role.name_zh}
    assert "desk_steps" not in client.get("/api/desk/runs/classic").json()
    projection = client.get(f"{BASE}/runs/desk-run/evidence").json()
    assert projection["snapshot"]["evidence_ids"] == ["shown"]
    assert projection["projection"]["records"][0]["value"] == {"close": 10}
    assert client.get(f"{BASE}/runs/desk-run/evidence", params={"snapshot_id": first.snapshot_id}).status_code == 200
    assert client.get(f"{BASE}/runs/desk-run/evidence", params={"snapshot_id": second.snapshot_id}).status_code == 404
    other = client.get(f"{BASE}/runs/desk-run/evidence", params={"node_id": "bull_bear_debate", "snapshot_id": second.snapshot_id})
    assert other.json()["snapshot"]["evidence_ids"] == ["debate-only"]
    assert client.get(f"{BASE}/runs/desk-run/evidence?node_id=missing").status_code == 404
    assert client.get(f"{BASE}/runs/classic/report").status_code == 404
    debate = client.get(f"{BASE}/runs/desk-run/debates").json()[0]
    assert debate["rounds"][0]["snapshot_id"] == first.snapshot_id
    report = client.get(f"{BASE}/runs/desk-run/report")
    assert report.status_code == 200
    assert "attachment" in report.headers["content-disposition"]
    assert report.text.endswith("A claim [evidence:shown]\n")
    _atomic_write_json(desk / "nodes" / "report.json", {
        "result": {"node_id": "report", "artifacts": [{"snapshot_id": second.snapshot_id}]},
        "outputs": {"report_md": {"text": "Uncommitted node", "evidence_ids": []}},
    })
    assert client.get(f"{BASE}/runs/desk-run/evidence").status_code == 404


def test_run_name_survives_definition_rename_and_deletion(client):
    definition_url = f"{BASE}/definitions/{USER}"
    document = _copy(client).json()
    saved = client.put(definition_url, json={**document, "display_name": "Credit: 収益 & FX"})
    assert saved.status_code == 200, saved.text
    definition = load_definition(USER)

    store = SwarmStore(swarm_runs_root())
    run_dir = store.create_run(SwarmRun(
        id="named", preset_name="old_alias", kind="desk", created_at="2026-12-10T00:00:00+00:00",
    ))
    _atomic_write_json(run_dir / "desk" / "definition.json", asdict(definition))

    renamed = client.put(definition_url, json={**saved.json(), "display_name": "Current name"})
    assert renamed.status_code == 200, renamed.text
    assert client.get(definition_url).json()["display_name"] == "Current name"

    expected = {"definition_id": USER, "revision": 2, "display_name": "Credit: 収益 & FX"}

    def assert_run_metadata():
        listing = client.get(f"{BASE}/runs")
        detail = client.get("/api/desk/runs/named")
        assert listing.status_code == detail.status_code == 200
        assert {key: listing.json()[0][key] for key in expected} == expected
        assert {key: detail.json()[key] for key in expected} == expected
        assert detail.json()["preset_name"] == "old_alias"

    assert_run_metadata()
    assert client.delete(definition_url, params={"revision": renamed.json()["revision"]}).status_code == 204
    assert client.get(definition_url).status_code == 404
    assert_run_metadata()


@pytest.mark.parametrize(("display_name", "title", "expected_name"), [
    ("Frozen name", "Fallback title", "Frozen name"),
    (None, "Frozen title", "Frozen title"),
    ("  ", "Frozen title", "Frozen title"),
    (None, None, None),
])
def test_run_name_projects_display_name_or_title(client, display_name, title, expected_name):
    store = SwarmStore(swarm_runs_root())
    run_dir = store.create_run(SwarmRun(
        id="named", preset_name=TEMPLATE, kind="desk", created_at="2026-12-10T00:00:00+00:00",
    ))
    snapshot = asdict(replace(load_definition(TEMPLATE), display_name=display_name))
    if title is not None:
        snapshot["title"] = title
    _atomic_write_json(run_dir / "desk" / "definition.json", snapshot)

    for payload in (client.get(f"{BASE}/runs").json()[0], client.get("/api/desk/runs/named").json()):
        assert payload["definition_id"] == TEMPLATE
        assert payload["revision"] == snapshot["revision"]
        if expected_name is None:
            assert "display_name" not in payload
        else:
            assert payload["display_name"] == expected_name


@pytest.mark.parametrize("artifact", [None, "{", "[]", '{"definition_id":"user/local","revision":true}'])
def test_run_endpoints_fall_back_when_snapshot_identity_is_unavailable(client, artifact):
    store = SwarmStore(swarm_runs_root())
    run_dir = store.create_run(SwarmRun(
        id="legacy-desk", preset_name="legacy", kind="desk", created_at="2026-12-10T00:00:00+00:00",
    ))
    if artifact is not None:
        (run_dir / "desk").mkdir()
        (run_dir / "desk" / "definition.json").write_text(artifact, encoding="utf-8")

    listing = client.get(f"{BASE}/runs")
    detail = client.get("/api/desk/runs/legacy-desk")
    assert listing.status_code == detail.status_code == 200
    assert listing.json() == [{
        "id": "legacy-desk", "definition_id": "legacy", "status": "pending", "created_at": "2026-12-10T00:00:00+00:00",
    }]
    assert detail.json()["preset_name"] == "legacy"
    assert detail.json()["kind"] == "desk"
    assert not {"definition_id", "revision", "display_name"} & detail.json().keys()


def test_classic_detail_preserves_pre_projection_response_bytes(client):
    store = SwarmStore(swarm_runs_root())
    run_dir = store.create_run(SwarmRun(
        id="classic", preset_name="legacy", status=RunStatus.completed, user_vars={"target": "DEMO"},
        created_at="2026-12-10T00:00:00+00:00", completed_at="2026-12-10T00:00:01+00:00",
    ))
    _atomic_write_json(run_dir / "desk" / "definition.json", asdict(load_definition(TEMPLATE)))

    response = client.get("/api/desk/runs/classic")
    assert response.status_code == 200
    # Raw FastAPI response captured for this run before adding the Desk projection.
    assert response.content == (
        b'{"id":"classic","preset_name":"legacy","status":"completed","is_stale":false,'
        b'"user_vars":{"target":"DEMO"},"agents":[],"tasks":[],"created_at":"2026-12-10T00:00:00+00:00",'
        b'"completed_at":"2026-12-10T00:00:01+00:00","final_report":null,"report_is_partial":false,'
        b'"total_input_tokens":0,"total_output_tokens":0,"provider":null,"model":null,"token_source":null}'
    )


def test_rest_migration_provenance_is_issued_by_migrator(client, monkeypatch):
    from src.desk.migrate import ensure_user_presets_migrated

    ordinary = _copy(client).json()
    invented = {**ordinary, "migrated_from": "legacy.yaml"}
    assert client.post(f"{BASE}/validate", json=invented).status_code == 422
    assert client.put(f"{BASE}/definitions/{USER}", json=invented).status_code == 422
    assert client.get(f"{BASE}/definitions/{USER}").json() == ordinary

    source = get_runtime_root() / "swarm" / "presets" / "Local Research.yaml"
    source.parent.mkdir(parents=True)
    source.write_text("agents: [{id: analyst}]\ntasks: [{id: step, agent_id: analyst, prompt_template: 'Local notes'}]\n")
    monkeypatch.setattr("src.desk.presets.USER_PRESETS_DIR", source.parent)
    migrated, = ensure_user_presets_migrated().presets
    assert migrated.status == "needs review"
    assert "user/local-research" not in client.get(f"{BASE}/catalog").json()["definitions"]
    source.write_text(
        "agents: [{id: analyst, system_prompt: 'Return valuation_range and sensitivity_grid'}]\n"
        "tasks: [{id: step, agent_id: analyst, prompt_template: 'Local notes'}]\n"
    )
    migrated, = ensure_user_presets_migrated().presets
    assert migrated.definition_id == "user/local-research"
    url = f"{BASE}/definitions/{migrated.definition_id}"
    document = client.get(url).json()
    assert document["display_name"] == "Local Research"
    assert client.post(f"{BASE}/validate", json=document).status_code == 200
    assert client.post(f"{BASE}/validate", json={**document, "revision": 99}).status_code == 422
    assert client.put(url, json={**document, "migrated_from": "other.yaml"}).status_code == 422
    edited = {key: value for key, value in document.items() if key != "migrated_from"}
    edited["nodes"][1]["custom_instructions"] = "Reviewed local notes"
    edited["playbook"] = {"required": {"task-step": True}, "report_sections": ["Local findings"]}
    saved = client.put(url, json=edited)
    assert saved.status_code == 200, saved.text
    definition = load_definition(migrated.definition_id)
    assert definition.revision == 2 and definition.migrated_from == source.name
    assert definition.nodes[1].custom_instructions == "Reviewed local notes"
    playbook = compile_playbook(load_definition_document(migrated.definition_id), {}, "en")
    assert playbook.steps[0].required
    assert "Reviewed local notes" in playbook.steps[0].instruction
    assert playbook.report_sections == ("Local findings",)

    document["nodes"][1]["custom_instructions"] = "Keep the other editor's draft"
    stale = client.post(f"{BASE}/validate", json=document)
    assert stale.status_code == 409, stale.text
    assert client.put(url, json=document).status_code == 409
    assert client.get(url).json() == saved.json()
    assert client.post(f"{BASE}/validate", json={**document, "migrated_from": "other.yaml"}).status_code == 422
    rebased = {**document, "revision": saved.json()["revision"]}
    assert client.post(f"{BASE}/validate", json=rebased).status_code == 200
    kept = client.put(url, json=rebased)
    assert kept.status_code == 200, kept.text
    assert kept.json()["revision"] == 3
    assert load_definition(migrated.definition_id).nodes[1].custom_instructions == "Keep the other editor's draft"


def test_invalid_stored_definition_has_same_public_error_for_read_and_launch(client, monkeypatch):
    definition_id = "user/broken"
    directory = get_runtime_root() / "desk" / "definitions"
    directory.mkdir(parents=True)
    (directory / "broken.yaml").write_text("variables: [fixture-private-yaml\n", encoding="utf-8")
    monkeypatch.setattr("src.desk.lead.start_desk_run", lambda *args, **kwargs: pytest.fail("Ran invalid definition"))
    read = client.get(f"{BASE}/definitions/{definition_id}")
    launch = client.post("/api/desk/runs", json={"definition_id": definition_id})
    assert read.status_code == launch.status_code == 422
    assert read.json() == launch.json() == {"detail": {
        "code": "desk_definition_invalid", "message": "Stored Desk definition is invalid.",
    }}
    assert str(directory) not in launch.text and "fixture-private-yaml" not in launch.text


@pytest.mark.parametrize("link_component", ["desk", "definitions"])
def test_definition_loader_and_editor_reject_symlinked_namespace(client, link_component):
    outside = Path.home() / "unrelated"
    path = get_runtime_root() / "desk"
    target = outside / "definitions" if link_component == "desk" else outside
    target.mkdir(parents=True)
    if link_component == "definitions":
        path.mkdir(parents=True)
        path /= "definitions"
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(outside, target_is_directory=True)

    unrelated = target / "my_committee.yaml"
    unrelated.write_text("definition_id: user/my_committee\nrevision: 1\n")
    before = unrelated.read_bytes()
    with pytest.raises(ValueError, match="regular files and directories"):
        load_definition(USER)
    assert client.get(f"{BASE}/definitions/{USER}").status_code == 400
    assert client.delete(f"{BASE}/definitions/{USER}?revision=1").status_code == 400
    assert _copy(client, "user/new").status_code == 400
    assert unrelated.read_bytes() == before
    assert list(target.iterdir()) == [unrelated]


def test_legacy_and_editor_posts_launch_the_revised_playbook(client, monkeypatch):
    from src.desk import lead
    from src.run_store.store import swarm_runs_root

    from .test_lead import _answer, _await_finish, _provider

    monkeypatch.setattr(entry, "current_settings", lambda: {
        "LANGCHAIN_MODEL_NAME": "offline-model", "OPENAI_API_KEY": "offline-key",
    })
    monkeypatch.setattr(lead, "resolve_config", lambda: entry.resolve_config(environment=entry.current_settings()))
    _provider(monkeypatch, lambda messages, tools: _answer("The valuation was reviewed."))
    assert _copy(client).status_code == 201
    plan = client.get(f"{BASE}/plan", params={"definition_id": USER}).json()
    payload = {"definition_id": USER, "revision": plan["revision"], "user_vars": COMMITTEE_INPUTS}
    assert client.post(f"{BASE}/runs", json={**payload, "revision": plan["revision"] + 1}).status_code == 409
    assert client.post(f"{BASE}/runs", json={**payload, "as_of": "2026-10-07T00:00:00Z"}).status_code == 400
    store = SwarmStore(swarm_runs_root())
    assert not store.list_runs()

    assert client.post("/swarm/runs", json=payload).status_code == 404
    assert client.post(f"{BASE}/runs", json={"preset_name": USER}).status_code == 400
    response = client.post(f"{BASE}/runs", json=payload)
    assert response.status_code == 200, response.text
    run_id = response.json()["id"]
    view = _await_finish(store, run_id)
    assert view.status == "partial" and view.missing_steps
    assert store.load_run(run_id).preset_name == USER
    report = client.get(f"{BASE}/runs/{run_id}/report")
    assert report.status_code == 200
    assert report.text == view.report_markdown
    assert "The valuation was reviewed." in report.text


def test_blank_workflow_has_no_implicit_roles_and_cannot_overwrite(client):
    def create(name):
        return client.post(f"{BASE}/definitions", params={"definition_id": name})

    response = create(USER)
    assert response.status_code == 201, response.text
    doc = response.json()
    assert [node["kind"] for node in doc["nodes"]] == ["collect", "report"]
    assert create(USER).status_code == 409
    assert create(TEMPLATE).status_code in (400, 403)
    assert client.get(f"{BASE}/definitions/{USER}").json() == doc
    assert client.put(f"{BASE}/definitions/{USER}", json=doc).json()["revision"] == 2
