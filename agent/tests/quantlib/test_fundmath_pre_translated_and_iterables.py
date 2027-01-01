"""Regression tests for pre-translated deal pooling and kind iterables in fundmath."""

from __future__ import annotations

import datetime as dt

import pytest

from src.entities.cashflow import CashFlow, CashFlowSeries
from src.quantlib.fundmath import (
    american_waterfall,
    european_waterfall,
    gp_clawback,
)


def _us_deal() -> CashFlowSeries:
    return CashFlowSeries(
        (
            CashFlow(dt.date(2020, 1, 1), -100.0, "capital_call", "USD"),
            CashFlow(dt.date(2020, 6, 1), 250.0, "distribution", "USD"),
        ),
        currency="USD",
    )


def _eu_deal_pre_translated() -> CashFlowSeries:
    return CashFlowSeries(
        (
            CashFlow(dt.date(2020, 1, 1), -100.0, "capital_call", "EUR"),
            CashFlow(dt.date(2021, 1, 1), 20.0, "distribution", "EUR"),
        ),
        currency="USD",
        pre_translated=True,
    )


def _mixed_pre_translated_deal() -> CashFlowSeries:
    return CashFlowSeries(
        (
            CashFlow(dt.date(2020, 1, 1), -100.0, "capital_call", "EUR"),
            CashFlow(dt.date(2021, 1, 1), 150.0, "distribution", "USD"),
        ),
        currency="USD",
        pre_translated=True,
    )


def _eur_untranslated_deal() -> CashFlowSeries:
    return CashFlowSeries(
        (
            CashFlow(dt.date(2020, 1, 1), -100.0, "capital_call", "EUR"),
            CashFlow(dt.date(2021, 1, 1), 150.0, "distribution", "EUR"),
        ),
    )


class TestPreTranslatedDealsInGpClawback:
    """_pool_deals must preserve pre_translated and stay order-independent."""

    def test_gp_clawback_accepts_pre_translated_multi_currency_deals_in_both_orders(
        self,
    ) -> None:
        us = _us_deal()
        eu = _eu_deal_pre_translated()

        # Both european_waterfall and american_waterfall already succeed on these deals.
        assert european_waterfall(eu, preferred_rate=0.0, carry_rate=0.20).gp_total == (
            pytest.approx(0.0)
        )
        assert american_waterfall(
            {"us": us, "eu": eu}, preferred_rate=0.0, carry_rate=0.20
        ).gp_total == pytest.approx(30.0)

        us_first = gp_clawback(
            {"us": us, "eu": eu},
            preferred_rate=0.0,
            carry_rate=0.20,
            catch_up_rate=1.0,
        )
        eu_first = gp_clawback(
            {"eu": eu, "us": us},
            preferred_rate=0.0,
            carry_rate=0.20,
            catch_up_rate=1.0,
        )
        assert us_first == eu_first
        assert us_first.carry_received == pytest.approx(30.0)
        assert us_first.carry_entitled == pytest.approx(14.0)
        assert us_first.clawback_amount == pytest.approx(16.0)

    def test_gp_clawback_accepts_single_pre_translated_multi_currency_deal(
        self,
    ) -> None:
        intl = _mixed_pre_translated_deal()
        result = gp_clawback(
            {"intl": intl}, preferred_rate=0.0, carry_rate=0.20, catch_up_rate=1.0
        )
        assert result.carry_received == pytest.approx(10.0)
        assert result.carry_entitled == pytest.approx(10.0)
        assert result.clawback_amount == pytest.approx(0.0)

    def test_gp_clawback_with_empty_no_currency_deal_is_order_independent(
        self,
    ) -> None:
        # CashFlowSeries() has currency=None; pairing it with a pre-translated
        # deal must produce the same result regardless of dict insertion order.
        empty = CashFlowSeries()
        intl = _mixed_pre_translated_deal()

        empty_first = gp_clawback(
            {"empty": empty, "intl": intl},
            preferred_rate=0.0,
            carry_rate=0.20,
            catch_up_rate=1.0,
        )
        intl_first = gp_clawback(
            {"intl": intl, "empty": empty},
            preferred_rate=0.0,
            carry_rate=0.20,
            catch_up_rate=1.0,
        )
        assert empty_first == intl_first
        assert empty_first.carry_received == pytest.approx(10.0)
        assert empty_first.carry_entitled == pytest.approx(10.0)
        assert empty_first.clawback_amount == pytest.approx(0.0)

    def test_gp_clawback_refuses_untranslated_other_currency_deal_in_both_orders(
        self,
    ) -> None:
        # A nonempty untranslated EUR deal next to a USD-reporting translated deal
        # must be explicitly refused in either input order.
        intl = _mixed_pre_translated_deal()
        eur = _eur_untranslated_deal()

        with pytest.raises(ValueError, match="multiple currencies"):
            gp_clawback(
                {"eur": eur, "intl": intl},
                preferred_rate=0.0,
                carry_rate=0.20,
            )
        with pytest.raises(ValueError, match="multiple currencies"):
            gp_clawback(
                {"intl": intl, "eur": eur},
                preferred_rate=0.0,
                carry_rate=0.20,
            )

    def test_gp_clawback_still_refuses_different_reporting_currencies_in_both_orders(
        self,
    ) -> None:
        with pytest.raises(ValueError, match="multiple currencies"):
            gp_clawback(
                {"us": _us_deal(), "eu": _eur_untranslated_deal()},
                preferred_rate=0.0,
                carry_rate=0.20,
            )
        with pytest.raises(ValueError, match="multiple currencies"):
            gp_clawback(
                {"eu": _eur_untranslated_deal(), "us": _us_deal()},
                preferred_rate=0.0,
                carry_rate=0.20,
            )


class TestSinglePassKindIterables:
    """Re-iterated contribution_kinds / distribution_kinds must not exhaust generators."""

    def test_gp_clawback_matches_list_result_for_generator_kinds(self) -> None:
        deals = {"A": _us_deal(), "B": _eu_deal_pre_translated()}
        expected = gp_clawback(
            deals,
            preferred_rate=0.0,
            carry_rate=0.20,
            contribution_kinds=["capital_call"],
            distribution_kinds=["distribution"],
        )
        actual = gp_clawback(
            deals,
            preferred_rate=0.0,
            carry_rate=0.20,
            contribution_kinds=(k for k in ("capital_call",)),
            distribution_kinds=(k for k in ("distribution",)),
        )
        assert actual == expected

    def test_american_waterfall_matches_list_result_for_generator_kinds(self) -> None:
        deals = {"A": _us_deal(), "B": _eu_deal_pre_translated()}
        expected = american_waterfall(
            deals,
            preferred_rate=0.08,
            carry_rate=0.20,
            contribution_kinds=["capital_call"],
            distribution_kinds=["distribution"],
        )
        actual = american_waterfall(
            deals,
            preferred_rate=0.08,
            carry_rate=0.20,
            contribution_kinds=(k for k in ("capital_call",)),
            distribution_kinds=(k for k in ("distribution",)),
        )
        assert actual.lp_total == pytest.approx(expected.lp_total)
        assert actual.gp_total == pytest.approx(expected.gp_total)
        assert actual.distributable == pytest.approx(expected.distributable)

    def test_single_string_kind_remains_supported(self) -> None:
        deals = {"A": _us_deal(), "B": _eu_deal_pre_translated()}
        result = gp_clawback(
            deals,
            preferred_rate=0.0,
            carry_rate=0.20,
            contribution_kinds="capital_call",
            distribution_kinds="distribution",
        )
        assert result.carry_received == pytest.approx(30.0)
        assert result.carry_entitled == pytest.approx(14.0)
        assert result.clawback_amount == pytest.approx(16.0)
