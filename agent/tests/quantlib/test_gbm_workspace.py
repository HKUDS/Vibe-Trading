"""Seeded GBM paths must not depend on the working buffer size."""

import numpy as np
import pytest

from src.quantlib import risk


@pytest.mark.parametrize("batch_rows", [0, 1, 3, 7, 20])
@pytest.mark.parametrize("sigma", [0.0, 0.25])
def test_seeded_paths_match_one_draw_per_matrix(
    monkeypatch, batch_rows: int, sigma: float
) -> None:
    steps, count, seed = 17, 7, 2026
    size = batch_rows * steps * np.dtype(float).itemsize
    monkeypatch.setattr(risk, "_GBM_WORKSPACE_BYTES", max(1, size))
    initial, drift, dt = 125.0, -0.03, 1.0 / 365
    shocks = np.random.default_rng(seed).standard_normal((count, steps))
    increments = (drift - 0.5 * sigma**2) * dt + sigma * np.sqrt(dt) * shocks
    expected = initial * np.exp(np.cumsum(increments, axis=1))

    actual = risk.monte_carlo_gbm(
        initial, drift, sigma, steps, count, seed=seed, steps_per_year=365
    )
    assert actual.shape == (count, steps + 1)
    np.testing.assert_array_equal(actual[:, 0], initial)
    np.testing.assert_allclose(actual[:, 1:], expected, rtol=2e-15, atol=0.0)
