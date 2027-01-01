"""Numerical stability of the Heston characteristic function and prices."""

import cmath
import math

import pytest

from src.quantlib.options import bs_price
from src.quantlib.volatility import heston_characteristic_function, heston_price


@pytest.mark.parametrize("v0, rho", [(0.04, 0.0), (0.09, -0.7)])
def test_price_converges_to_black_scholes_with_mean_reverting_variance(v0, rho):
    # In the limit the variance follows dv/dt = kappa * (theta - v).
    kappa, theta, expiry = 1.5, 0.04, 1.0
    integrated = theta * expiry + (v0 - theta) * (1 - math.exp(-kappa * expiry)) / kappa
    expected = bs_price(100, 100, expiry, 0.05, math.sqrt(integrated / expiry))

    price = heston_price(100, 100, expiry, 0.05, v0, kappa, theta, 1e-10, rho)
    assert price == pytest.approx(expected, abs=1e-7)


@pytest.mark.parametrize("moment", [1.0, 1.0 - 1e-12])
def test_characteristic_function_near_first_moment(moment):
    # With unit spot and zero carry, E[S_T] = 1. When kappa < rho * sigma_v
    # the two terms in the usual denominator cancel near u = -i.
    value = heston_characteristic_function(
        u=-1j * moment,
        S0=1.0,
        T=10.0,
        r=0.0,
        q=0.0,
        v0=0.04,
        kappa=0.2,
        theta=0.04,
        sigma_v=1.0,
        rho=0.95,
    )
    assert value == pytest.approx(1.0, abs=1e-9)


def test_characteristic_function_at_perfect_correlation():
    # At rho = sigma_v = 1 and kappa = 1/2, d is exactly 1/2 for all u.
    # T = log(4) then makes (1 - exp(-d*T)) / d = 1.
    u = 2**26 - 0.5j
    expiry = math.log(4.0)
    kappa, theta, v0 = 0.5, 0.04, 0.04
    w = 1j * u
    x = 1.0 - w / 2
    c = kappa * theta * (-w * expiry - 2 * cmath.log(x))
    d = -w * (1.0 - w) / (2 * x)
    expected = cmath.exp(c + v0 * d)

    value = heston_characteristic_function(
        u, 1.0, expiry, 0.0, 0.0, v0, kappa, theta, 1.0, 1.0
    )
    assert value == pytest.approx(expected, abs=1e-8)
