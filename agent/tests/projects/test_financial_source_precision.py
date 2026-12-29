"""Peer comparison keeps date precision and uses a source's explicit timezone."""

from types import SimpleNamespace
import json

import pytest

from src.projects.financial_facts import validate_financial_facts
from src.projects.thesis_review import _rows, instant
from src.projects.disclosure import compare
from .test_thesis_case import filing


def test_date_only_source_is_rejected_in_an_exact_timestamp_field():
    value = filing()["input"]
    value["sources"][0]["available_at"] = "2025-03-05"
    with pytest.raises(ValueError, match="available_date"):
        validate_financial_facts(value)
    value["sources"][0].update(available_at=None, available_date="2025-03-05", zone="Europe/Amsterdam")
    assert validate_financial_facts(value)["sources"][0]["available_at"] is None
    value["sources"][0]["zone"] = "unknown"
    with pytest.raises(ValueError, match="known source IANA"):
        validate_financial_facts(value)


def test_peer_uses_the_known_date_zone_but_never_an_intraday_guess():
    value = filing()["input"]
    value["sources"][0].update(available_at=None, available_date="2025-01-20", zone="Europe/Amsterdam",
                               retrieved_at="2025-01-20T12:00:00Z")
    revision = SimpleNamespace(content=json.dumps(value), revision_id="fact-r1", schema="financial-facts/v1")
    same_day = _rows([revision], "DEMO", instant("2025-01-20T22:59:59Z"), include_preliminary=True)
    assert next(iter(same_day.values()))["issue"] == "not_visible"
    cutoff = instant("2025-01-20T23:00:00Z")
    visible = next(iter(_rows([revision], "DEMO", cutoff, include_preliminary=True).values()))
    assert not visible["issue"] and visible["precision"] == "date"
    assert visible["source"]["available_at"] is None
    assert next(iter(_rows([revision], "DEMO", cutoff).values()))["issue"] == "timestamp"
    assert compare([revision], cutoff)["matrix"][0]["cells"]["DEMO"]["precision"] == "date"


def test_unknown_timezone_does_not_become_a_peer_release_instant():
    value = filing()["input"]
    value["sources"][0].update(available_at=None, available_date="2025-01-20")
    revision = SimpleNamespace(content=json.dumps(value), revision_id="fact-r1", schema="financial-facts/v1")
    result = _rows([revision], "DEMO", instant("2026-01-20T23:00:00Z"), include_preliminary=True)
    assert next(iter(result.values()))["issue"] == "timestamp"
