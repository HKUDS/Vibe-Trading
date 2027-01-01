"""Filing exhibit identifiers do not become unverified financial measurements."""

import pytest

from src.desk.markdown import verify_markdown

from .test_lead_markdown import _row


@pytest.mark.parametrize("identifier", ["EX-99.1", "Exhibit 99.1", "ex-10.12"])
def test_explicit_exhibit_identifier_is_not_a_measurement(identifier):
    checked = verify_markdown(f"The official SEC {identifier} earnings release.", {})
    assert checked.unverified_count == 0
    assert not checked.paragraphs[0].figures


def test_exhibit_identifier_does_not_hide_unbound_currency_or_percent_values():
    checked = verify_markdown("SEC EX-99.1: revenue USD 70.1 billion; growth 15%.", {})
    assert checked.unverified_count == 2
    assert len(checked.paragraphs[0].figures) == 2


@pytest.mark.parametrize("price, expected", [("99.1", "verified"), ("99.2", "unverified")])
def test_exhibit_identifier_preserves_correct_and_wrong_numeric_field_checks(price, expected):
    checked = verify_markdown(
        f"SEC EX-99.1: close was USD {price} {{E1:close}}.", {"E1": _row("E1", {"close": 99.1})},
    )
    figure, = checked.paragraphs[0].figures
    assert figure.role == expected


@pytest.mark.parametrize("suffix", ["%", " USD", " billion USD"])
def test_a_measurement_suffix_is_not_an_exhibit_identifier(suffix):
    checked = verify_markdown(f"An invalid claimed metric EX-99.1{suffix} still needs evidence.", {})
    assert checked.unverified_count == 1
