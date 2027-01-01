"""Currency labels on a scale preserve original units and never imply FX."""

from decimal import Decimal

import pytest

from src.projects.thesis_case import write
from src.projects.thesis_review import _normalize
from .test_thesis_case import filing


@pytest.mark.parametrize("unit", ["millions", "million USD", "USD millions", " usd  million "])
def test_guidance_reads_the_same_declared_currency_without_rewriting_facts(store, project, unit):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Same currency",
                             instruments=["DEMO"], source="user")
    document = filing(revenue=1000, scale=unit)
    saved = write(store, idea, document, "user")
    assert saved["document"]["facts"][0]["unit"] == unit
    before = store.get_revision(saved["revision"]).content
    quote = "Revenue 0.9 to 1.1 billion USD."
    cfg = dict(schema="call-guidance/v1", input=dict(
        instrument="DEMO", metric="revenue", period_start="2024-01-01", period_end="2024-12-31",
        scope="consolidated", definition="GAAP", unit="USD billion", currency="USD",
        as_of="2025-08-02T12:00:00Z", facts=[saved["revision"]], passages=[dict(
            event="Annual revenue outlook", occurred="2024-01-01T12:00:00Z",
            published="2024-01-01T12:00:00Z", retrieved="2024-01-02T12:00:00Z", revision="1",
            speaker="CFO", role="management", locator="Outlook", source="https://example.org/call",
            quote=quote, excerpt=quote, low=0.9, high=1.1,
        )],
    ))
    result = write(store, idea, cfg, "user")["document"]["result"]
    assert result["actual"] == 1 and result["inside"] is True
    assert result["actual_raw"] == 1000 and result["actual_unit"] == unit
    assert store.get_revision(saved["revision"]).content == before


@pytest.mark.parametrize("unit", ["million EUR", "EUR millions", "USD per share", "USD percent"])
def test_other_currency_and_nonmonetary_labels_do_not_become_a_money_scale(unit):
    with pytest.raises(ValueError, match="unit"):
        _normalize(dict(unit=unit, currency="USD", value=12))


def test_ratio_and_shares_still_use_their_own_dimensions():
    assert _normalize(dict(unit="%", currency=None, value=12)) == ("ratio", Decimal("0.12"))
    assert _normalize(dict(unit="million shares", currency=None, value=2)) == ("shares", Decimal("2000000"))
