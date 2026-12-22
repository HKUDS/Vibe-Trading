"""All terminal risk measures must describe the same simulated paths."""

from typing import Any

import numpy as np
import pytest

from src.quantlib.risk import analyze_mc_results, monte_carlo_gbm


@pytest.mark.parametrize("endpoint", [0, -1])
@pytest.mark.parametrize("invalid", [np.nan, np.inf, -np.inf])
def test_invalid_endpoint_cannot_dilute_loss_probability(
    endpoint: int, invalid: float
) -> None:
    paths = np.array([[100.0, 90.0], [100.0, 110.0]])
    paths[1, endpoint] = invalid
    with pytest.raises(ValueError, match="finite"):
        analyze_mc_results(paths)


def test_unrepresentable_return_is_rejected_before_reductions() -> None:
    paths = np.array([[100.0, 90.0], [1e-300, 1e300]])
    with np.errstate(over="raise"), pytest.raises(ValueError, match="finite"):
        analyze_mc_results(paths)


def test_empty_simulation_has_no_loss_probability() -> None:
    with pytest.raises(ValueError, match="at least one path"):
        analyze_mc_results(np.empty((0, 2)))


def test_zero_terminal_price_is_a_complete_loss() -> None:
    stats = analyze_mc_results(np.array([[100.0, 0.0]]))
    assert stats["prob_loss"] == 1.0
    assert stats["var"] == stats["cvar"] == 1.0
    assert stats["mean_return"] == -1.0
    assert stats["std_return"] == 0.0


@pytest.mark.parametrize("parameter", ["s0", "mu", "sigma", "steps_per_year"])
@pytest.mark.parametrize("invalid", [np.nan, np.inf, -np.inf])
def test_gbm_rejects_nonfinite_assumptions(parameter: str, invalid: float) -> None:
    args: dict[str, Any] = {
        "s0": 100.0,
        "mu": 0.05,
        "sigma": 0.2,
        "n_paths": 2,
        "n_steps": 3,
        "steps_per_year": 252,
    }
    args[parameter] = invalid
    with pytest.raises(ValueError, match=parameter):
        monte_carlo_gbm(**args, seed=7)
