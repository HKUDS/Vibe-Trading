"""The shadow-report route must read from where reports are written."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.uploads_routes import register_uploads_routes


def _client() -> TestClient:
    app = FastAPI()
    register_uploads_routes(app, require_auth=lambda: None)
    return TestClient(app)


def test_shadow_report_is_served_from_the_configured_runtime_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.shadow_account.storage import reports_dir

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "state-root"))
    report = reports_dir() / "shadow_0123abcd.html"
    report.write_text("<html>report</html>", encoding="utf-8")

    response = _client().get("/shadow-reports/shadow_0123abcd")

    assert response.status_code == 200
    assert "report" in response.text


def test_saved_profile_can_be_read_without_loading_a_scanner(tmp_path, monkeypatch):
    import json

    from src.shadow_account.storage import load_profile, profiles_dir

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    profile = {
        "shadow_id": "shadow_0123abcd", "created_at": "2026-01-12", "journal_hash": "legacy",
        "source_market": "hk", "profitable_roundtrips": 2, "total_roundtrips": 3,
        "date_range": ["2025-01-01", "2025-12-31"], "profile_text": "Old profile",
        "preferred_markets": ["hk"], "typical_holding_days": [2, 5],
        "rules": [{
            "rule_id": "R1", "human_text": "Original", "entry_condition": {"entry_rsi14": ["gt", 40]},
            "exit_condition": {}, "holding_days_range": [2, 5], "support_count": 2,
            "coverage_rate": 1.0, "sample_trades": [],
        }],
    }
    path = profiles_dir() / "shadow_0123abcd.json"
    path.write_text(json.dumps(profile), encoding="utf-8")
    before = path.read_bytes(), path.stat().st_mtime_ns
    saved = load_profile(profile["shadow_id"])
    assert saved.profile_text == profile["profile_text"]
    assert saved.rules[0].entry_condition == profile["rules"][0]["entry_condition"]
    assert saved.rules[0].weight == 1.0
    assert before == (path.read_bytes(), path.stat().st_mtime_ns)
