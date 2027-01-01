"""Persisted Lab evidence stays directly reachable in bounded tool replies."""

import json

import pytest

from src.tools.research_lab_tool import ResearchLabTool


@pytest.mark.parametrize("padding", [0, 15000])
def test_saved_lab_link_survives_summary_budget(monkeypatch, padding):
    from src.research_lab import service

    identifier = "09d5763d99764f28acd0c9650df278f9"
    data = dict(id=identifier, status="completed", action="cost_sensitivity",
                result=dict(kind="cost_sensitivity", rows=[], details="x" * padding),
                report_sha256="a" * 64, source_check=dict(status="verified"))
    monkeypatch.setattr(service, "review_job", lambda *_: data)
    response = ResearchLabTool().execute(action="show", request=dict(job_id=identifier))
    result = json.loads(response)
    assert result["review_url"] == "/research-lab?job=" + identifier
    assert result["source_check"] == dict(status="verified")
    assert result["report_sha256"] == "a" * 64
    assert len(response) <= 9000


def test_no_model_text_is_used_as_a_review_link(monkeypatch):
    from src.research_lab import service

    monkeypatch.setattr(service, "review_job", lambda *_: dict(id="../other", status="failed"))
    result = json.loads(ResearchLabTool().execute(action="show", request=dict(job_id="../other")))
    assert "review_url" not in result
