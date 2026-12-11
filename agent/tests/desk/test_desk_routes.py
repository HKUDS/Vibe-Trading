"""Desk API requests against the real compiler and on-disk run artifacts."""

from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api_server
from src.config.paths import get_runtime_root
from src.desk.contracts import DEFAULT_BUDGET_PROFILE, EvidenceKind, EvidenceRecord
from src.desk.definitions import load_definition
from src.desk.ledger import FileEvidenceLedger, _atomic_write_json, evidence_content_hash
from src.swarm.models import SwarmRun
from src.swarm.store import SwarmStore, swarm_runs_root

BASE = "/api/desk"
TEMPLATE = "builtin/investment_committee"
USER = "user/my_committee"


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Use a unique temporary home and the real mounted FastAPI routes."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("VIBE_TRADING_HOME", raising=False)
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    monkeypatch.setattr(api_server, "_API_KEY", "")
    return TestClient(api_server.app, client=("127.0.0.1", 50000))


def _copy(client: TestClient, definition_id: str = USER):
    return client.post(f"{BASE}/definitions/copy", params={"source_id": TEMPLATE, "definition_id": definition_id})


def test_desk_uses_existing_auth(client, monkeypatch):
    monkeypatch.setenv("API_AUTH_KEY", "desk-test-fixture")
    monkeypatch.setattr(api_server, "_API_KEY", "desk-test-fixture")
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


def test_run_projection_uses_frozen_snapshot_and_filters_node_visibility(client):
    store = SwarmStore(swarm_runs_root())
    as_of = datetime(2026, 1, 2, tzinfo=timezone.utc)
    definition = replace(load_definition(TEMPLATE), as_of=as_of)
    store.create_run(SwarmRun(id="classic", preset_name="legacy", created_at=as_of.isoformat()))
    run_dir = store.create_run(SwarmRun(id="desk-run", preset_name=TEMPLATE, kind="desk", created_at=as_of.isoformat()))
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
    _atomic_write_json(desk / "nodes" / "report.json", {"result": {"artifacts": [{"snapshot_id": first.snapshot_id}]}})
    _atomic_write_json(desk / "nodes" / "bull_bear_debate.json", {
        "debate": {"rounds": [{"number": 1, "snapshot_id": first.snapshot_id}], "unresolved": []},
    })
    (run_dir / "report.md").write_text("# Desk report\n\nA claim [evidence:shown]\n", encoding="utf-8")

    assert [item["id"] for item in client.get(f"{BASE}/runs").json()] == ["desk-run"]
    projection = client.get(f"{BASE}/runs/desk-run/evidence").json()
    assert projection["snapshot"]["evidence_ids"] == ["shown"]
    assert projection["projection"]["records"][0]["value"] == {"close": 10}
    other = client.get(f"{BASE}/runs/desk-run/evidence", params={"node_id": "bull_bear_debate", "snapshot_id": second.snapshot_id})
    assert other.json()["snapshot"]["evidence_ids"] == ["debate-only"]
    assert client.get(f"{BASE}/runs/desk-run/evidence?node_id=missing").status_code == 404
    assert client.get(f"{BASE}/runs/classic/report").status_code == 404
    debate = client.get(f"{BASE}/runs/desk-run/debates").json()[0]
    assert debate["rounds"][0]["snapshot_id"] == first.snapshot_id
    report = client.get(f"{BASE}/runs/desk-run/report")
    assert "attachment" in report.headers["content-disposition"]
    assert report.text.endswith("A claim [evidence:shown]\n")
