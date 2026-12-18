"""Timing, weighting and truthful-empty invariants for factor combination."""

from __future__ import annotations

from src.tools.path_utils import FileRoots
from src.config.accessor import get_env_config


import json

import numpy as np
import pandas as pd
import pytest

from src.quantlib.combination import combine_factors
from src.tools.quantlib_tool import ALLOWED_MODULES, QuantlibCallTool

ASSETS = 20


def panel(values, columns=ASSETS, start="2024-01-01"):
    values = np.atleast_2d(np.asarray(values, dtype=float))
    index = pd.date_range(start, periods=values.shape[0], freq="D")
    return pd.DataFrame(values, index=index, columns=[f"s{i}" for i in range(columns)])


def sample(rows=40, seed=11):
    rng = np.random.default_rng(seed)
    first = panel(rng.normal(size=(rows, ASSETS)))
    second = panel(rng.normal(size=(rows, ASSETS)))
    return first, second


def test_equal_weights_reproduce_the_mean_of_standardized_factors():
    first, second = sample()
    result = combine_factors({"a": first, "b": second}, method="equal")

    def z(frame):
        return frame.sub(frame.mean(axis=1), axis=0).div(frame.std(axis=1, ddof=1), axis=0)

    expected = (z(first) + z(second)) / 2
    np.testing.assert_allclose(result.composite.to_numpy(), expected.to_numpy(), atol=1e-12)
    assert result.weights["a"].eq(0.5).all()
    assert result.weights["b"].eq(0.5).all()


def test_a_missing_factor_is_excluded_not_read_as_zero():
    first, second = sample(rows=5)
    second.iloc[2] = np.nan
    result = combine_factors({"a": first, "b": second}, method="equal")
    row = first.iloc[2]
    expected = (row - row.mean()) / row.std(ddof=1)
    np.testing.assert_allclose(result.composite.iloc[2].to_numpy(), expected.to_numpy(), atol=1e-12)


def test_a_row_with_no_available_factor_stays_nan():
    first, second = sample(rows=4)
    first.iloc[1] = np.nan
    second.iloc[1] = np.nan
    result = combine_factors({"a": first, "b": second}, method="equal")
    assert result.composite.iloc[1].isna().all()


def test_ic_weights_favour_the_predictive_factor():
    first, second = sample(rows=60)
    returns = first * 0.01  # monotone in the first factor: IC = 1, second is noise
    result = combine_factors({"a": first, "b": second}, returns, method="ic", min_periods=20)
    tail = result.weights.dropna(how="all").iloc[-5:]
    assert (tail["a"] > 0.8).all()
    assert (tail["b"].abs() < 0.2).all()


def test_weights_never_use_the_return_of_the_row_they_apply_to():
    first, second = sample(rows=40)
    returns = panel(np.random.default_rng(3).normal(size=(40, ASSETS)))
    baseline = combine_factors({"a": first, "b": second}, returns, method="ic", min_periods=10, window=20)
    changed = returns.copy()
    changed.iloc[20:] = changed.iloc[20:] * -3.0
    altered = combine_factors({"a": first, "b": second}, changed, method="ic", min_periods=10, window=20)
    pd.testing.assert_frame_equal(baseline.weights.iloc[:20], altered.weights.iloc[:20])
    assert not baseline.weights.iloc[20:].equals(altered.weights.iloc[20:])


@pytest.mark.parametrize("method", ["ic", "icir"])
@pytest.mark.parametrize("as_text", [False, True], ids=["timestamp", "iso-label"])
def test_staggered_panels_use_past_observations_but_keep_output_labels(method, as_text):
    values = np.tile(np.arange(1.0, 7.0), (8, 1))
    full = panel(values, columns=6)
    if as_text:
        full.index = full.index.strftime("%Y-%m-%d")
    late = full.iloc[4:]
    warmup = full.index[:2]
    scored = full.index[2:4]
    future = late.index
    output_index = future.append(full.index[:4])

    returns = full * 0.01
    returns.iloc[1::2, -2:] = returns.iloc[1::2, [-1, -2]].to_numpy()
    changed = returns.copy()
    changed.iloc[4:] *= -1
    opts = {"method": method, "min_periods": 2, "standardize": False}
    result = combine_factors({"late": late, "full": full}, returns, **opts)
    different_future = combine_factors({"late": late, "full": full}, changed, **opts)
    chronological = combine_factors({"full": full, "late": late}, returns, **opts)

    assert result.weights.index.equals(output_index)
    assert result.composite.index.equals(output_index)
    assert result.composite.loc[scored].notna().all().all()
    pd.testing.assert_frame_equal(
        result.composite.loc[scored], different_future.composite.loc[scored]
    )
    pd.testing.assert_frame_equal(
        result.weights.loc[scored], different_future.weights.loc[scored]
    )
    assert not result.composite.loc[future].equals(
        different_future.composite.loc[future]
    )
    assert result.weights.loc[warmup].isna().all().all()
    assert result.composite.loc[warmup].isna().all().all()
    pd.testing.assert_frame_equal(
        result.composite.loc[warmup], different_future.composite.loc[warmup]
    )
    pd.testing.assert_frame_equal(
        result.composite, chronological.composite.reindex(output_index)
    )
    pd.testing.assert_frame_equal(
        result.weights,
        chronological.weights.reindex(
            index=output_index, columns=result.weights.columns
        ),
    )


def test_non_iso_string_dates_use_chronology_not_lexical_order():
    full = panel(np.tile(np.arange(1.0, 7.0), (13, 1)), columns=6)
    full.index = pd.Index([f"2024/1/{day}" for day in range(1, 14)])
    returns = full * 0.01 + pd.DataFrame(
        np.random.default_rng(17).normal(0, 0.02, full.shape),
        index=full.index,
        columns=full.columns,
    )
    changed = returns.copy()
    changed.iloc[-2:] *= -3
    early = full.index[2:6]
    other = full.copy()
    other.iloc[:] = other.to_numpy()[:, [1, 2, 0, 4, 5, 3]]
    panels = {"factor": full, "permuted": other}

    result = combine_factors(
        panels, returns, method="ic", min_periods=2, standardize=False
    )
    altered = combine_factors(
        panels, changed, method="ic", min_periods=2, standardize=False
    )

    assert result.weights.index.equals(full.index)
    pd.testing.assert_frame_equal(result.weights.loc[early], altered.weights.loc[early])
    pd.testing.assert_frame_equal(
        result.composite.loc[early], altered.composite.loc[early]
    )
    assert not result.weights.iloc[-1:].equals(altered.weights.iloc[-1:])


def test_lexically_sorted_non_iso_dates_still_use_chronology():
    full = panel(np.tile(np.arange(1.0, 7.0), (6, 1)), columns=6)
    full.index = pd.Index([
        "01 Apr 2024",
        "02 Jan 2024",
        "03 Feb 2024",
        "04 Mar 2024",
        "05 May 2024",
        "06 Jun 2024",
    ])
    assert full.index.is_monotonic_increasing
    returns = full * 0.01 + pd.DataFrame(
        np.random.default_rng(23).normal(0, 0.02, full.shape),
        index=full.index,
        columns=full.columns,
    )
    future = full.index[[0, 4, 5]]
    changed = returns.copy()
    changed.loc[future] += np.linspace(-0.4, 0.4, full.shape[1])
    early = full.index[1:4]
    other = full.copy()
    other.iloc[:] = other.to_numpy()[:, [1, 2, 0, 4, 5, 3]]
    panels = {"factor": full, "permuted": other}
    opts = {"method": "ic", "min_periods": 2, "standardize": False}

    result = combine_factors(panels, returns, **opts)
    altered = combine_factors(panels, changed, **opts)

    assert result.weights.index.equals(full.index)
    assert result.weights.loc[early[:2]].isna().all().all()
    assert result.weights.loc[early[2]].notna().all()
    pd.testing.assert_frame_equal(result.weights.loc[early], altered.weights.loc[early])
    pd.testing.assert_frame_equal(
        result.composite.loc[early], altered.composite.loc[early]
    )


def test_unparseable_reordered_labels_fail_instead_of_sorting_lexically():
    full = panel(np.tile(np.arange(1.0, 7.0), (3, 1)), columns=6)
    full.index = ["later", "earlier", "middle"]

    with pytest.raises(ValueError, match="observation times must be parseable dates"):
        combine_factors(
            {"factor": full},
            full * 0.01,
            method="ic",
            min_periods=2,
            standardize=False,
        )


def test_sparse_weight_table_holds_only_in_observation_time():
    full = panel(np.tile(np.arange(1.0, 7.0), (4, 1)), columns=6)
    late = full.iloc[2:]
    dates = full.index
    weights = pd.DataFrame(
        {"late": [0.0, 1.0], "full": [1.0, 0.0]}, index=dates[[1, 3]]
    )
    result = combine_factors(
        {"late": late, "full": full},
        method="explicit",
        weights=weights,
        standardize=False,
    )

    assert result.weights.index.equals(dates[[2, 3, 0, 1]])
    assert result.weights.loc[dates[0]].isna().all()
    assert result.weights.loc[dates[2]].tolist() == [0.0, 1.0]
    pd.testing.assert_series_equal(result.composite.loc[dates[2]], full.loc[dates[2]])


def test_weight_turnover_follows_observation_time_with_staggered_panels():
    full = panel(np.tile(np.arange(1.0, 7.0), (4, 1)), columns=6)
    late = full.iloc[2:]
    weights = pd.DataFrame(
        {"late": [0.0, 0.4, 1.0], "full": [1.0, 0.6, 0.0]}, index=full.index[[0, 1, 3]]
    )
    result = combine_factors(
        {"late": late, "full": full},
        method="explicit",
        weights=weights,
        standardize=False,
    )

    assert result.diagnostics["weight_turnover"] == pytest.approx(2 / 3)


def test_history_shorter_than_min_periods_is_skipped_not_defaulted():
    first, second = sample(rows=30)
    returns = first * 0.01
    result = combine_factors({"a": first, "b": second}, returns, method="ic", min_periods=15)
    assert result.weights.iloc[:15].isna().all().all()
    assert result.composite.iloc[:15].isna().all().all()
    assert result.composite.iloc[15:].notna().any().any()
    assert result.diagnostics["rows_without_weights"] == 15


def test_combination_is_invariant_to_factor_units():
    first, second = sample(rows=40)
    returns = first * 0.01
    base = combine_factors({"a": first, "b": second}, returns, method="ic", min_periods=10)
    for scale in (1e6, 1e-6):
        scaled = combine_factors(
            {"a": first * scale, "b": second * scale},
            returns,
            method="ic",
            min_periods=10,
        )
        np.testing.assert_allclose(base.composite, scaled.composite, atol=1e-10)
        np.testing.assert_allclose(base.weights, scaled.weights, atol=1e-12)


def test_correlation_diagnostic_marks_duplicate_factors():
    first, _ = sample()
    result = combine_factors({"a": first, "b": first.copy()}, method="equal")
    correlation = result.diagnostics["correlation"]
    assert correlation.loc["a", "b"] == pytest.approx(1.0, abs=1e-9)


def test_static_weights_are_normalised_and_must_cover_every_factor():
    first, second = sample(rows=10)
    result = combine_factors({"a": first, "b": second}, method="explicit", weights={"a": 3.0, "b": 1.0})
    assert result.weights["a"].iloc[0] == pytest.approx(0.75)
    assert result.weights["b"].iloc[0] == pytest.approx(0.25)
    with pytest.raises(ValueError, match="cover every factor"):
        combine_factors({"a": first, "b": second}, method="explicit", weights={"a": 1.0})
    with pytest.raises(ValueError, match="at least one weight"):
        combine_factors({"a": first, "b": second}, method="explicit", weights={"a": 0.0, "b": 0.0})


def test_weights_source_names_the_kind_of_weights_supplied():
    first, second = sample(rows=6)
    mapping = combine_factors(
        {"a": first, "b": second}, method="explicit", weights={"a": 3.0, "b": 1.0}
    )
    table = combine_factors(
        {"a": first, "b": second},
        method="explicit",
        weights=pd.DataFrame({"a": [3.0], "b": [1.0]}, index=first.index[:1]),
    )
    equal = combine_factors({"a": first, "b": second}, method="equal")

    assert mapping.diagnostics["weights_source"] == "caller_mapping"
    assert table.diagnostics["weights_source"] == "caller_table"
    assert equal.diagnostics["weights_source"] == "equal"


@pytest.mark.parametrize("weight_kind", ["mapping", "table"])
def test_large_finite_explicit_weights_are_normalised_without_overflow(weight_kind):
    first, second = sample(rows=5)
    if weight_kind == "mapping":
        weights = {"a": 1e308, "b": 1e308}
    else:
        weights = pd.DataFrame(
            {"a": [1e308] * len(first), "b": [1e308] * len(first)}, index=first.index
        )

    result = combine_factors(
        {"a": first, "b": second}, method="explicit", weights=weights
    )

    np.testing.assert_allclose(result.weights.to_numpy(), 0.5, atol=1e-12)
    assert result.composite.notna().all().all()


def test_a_weight_table_changes_the_composite_over_time():
    first, second = sample(rows=6)
    weights = pd.DataFrame(
        {"a": [1.0, 1.0, 1.0, 0.0, 0.0, 0.0], "b": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]},
        index=first.index,
    )
    result = combine_factors({"a": first, "b": second}, method="explicit", weights=weights)

    def z(frame):
        return frame.sub(frame.mean(axis=1), axis=0).div(frame.std(axis=1, ddof=1), axis=0)

    np.testing.assert_allclose(result.composite.iloc[0], z(first).iloc[0], atol=1e-12)
    np.testing.assert_allclose(result.composite.iloc[-1], z(second).iloc[-1], atol=1e-12)
    assert result.diagnostics["weights_source"] == "caller_table"


def test_a_weight_table_may_cover_only_rebalance_dates():
    first, second = sample(rows=6)
    weights = pd.DataFrame({"a": [1.0, 0.0], "b": [0.0, 1.0]}, index=[first.index[0], first.index[3]])
    result = combine_factors({"a": first, "b": second}, method="explicit", weights=weights)
    assert result.weights["a"].iloc[2] == pytest.approx(1.0)
    assert result.weights["b"].iloc[4] == pytest.approx(1.0)


def test_a_missing_weight_in_a_later_row_is_not_refilled_from_an_earlier_row():
    first, second = sample(rows=6)
    weights = pd.DataFrame(
        {"a": [0.5, 1.0], "b": [0.5, np.nan]}, index=[first.index[0], first.index[3]]
    )
    result = combine_factors({"a": first, "b": second}, method="explicit", weights=weights)
    later = result.weights.iloc[3:]
    assert later["a"].tolist() == pytest.approx([1.0, 1.0, 1.0])
    assert later["b"].isna().all()
    assert result.weights["b"].iloc[2] == pytest.approx(0.5)


@pytest.mark.parametrize("empty", [np.nan, 0.0])
def test_an_explicit_empty_rebalance_stops_carrying_previous_weights(empty):
    first, second = sample(rows=8)
    weights = pd.DataFrame(
        {"a": [0.5, empty, 1.0], "b": [0.5, empty, np.nan]},
        index=[first.index[0], first.index[3], first.index[6]],
    )
    result = combine_factors({"a": first, "b": second}, method="explicit", weights=weights)
    assert result.weights.iloc[2].tolist() == pytest.approx([0.5, 0.5])
    assert result.weights.iloc[3:6].isna().all().all()
    assert result.composite.iloc[3:6].isna().all().all()
    assert result.weights["a"].iloc[6:].tolist() == [1.0, 1.0]
    assert result.weights["b"].iloc[6:].isna().all()


def test_weights_are_rejected_outside_explicit_mode():
    first, second = sample(rows=5)
    with pytest.raises(ValueError, match="only accepted with method='explicit'"):
        combine_factors({"a": first, "b": second}, weights={"a": 0.5, "b": 0.5})


def test_ic_method_requires_returns():
    first, second = sample(rows=5)
    with pytest.raises(ValueError, match="requires a forward-return panel"):
        combine_factors({"a": first, "b": second}, method="ic")


def test_rebalance_holds_weights_between_estimates():
    first, second = sample(rows=40)
    returns = first * 0.01
    result = combine_factors(
        {"a": first, "b": second},
        returns,
        method="ic",
        min_periods=10,
        rebalance=5,
    )
    defined = result.weights.dropna(how="all")
    changes = defined.diff().abs().sum(axis=1)
    rebalance_dates = set(result.weights.index[::5])
    for timestamp, change in changes.items():
        if timestamp not in rebalance_dates:
            assert change == pytest.approx(0.0)


def test_combination_is_allowlisted_and_dispatchable():
    assert ALLOWED_MODULES["combination"] == "src.quantlib.combination"
    tool = QuantlibCallTool(roots=FileRoots.from_config(get_env_config().api))
    listed = json.loads(tool.execute(action="list", module="combination"))
    names = {entry["name"] for entry in listed["functions"]}
    assert "combine_factors" in names


@pytest.mark.parametrize("method", ["equal", "explicit", "ic", "icir"])
def test_decision_only_combination_preserves_scores_and_weights(method):
    first, second = sample(rows=25)
    params = dict(method=method, window=4, min_periods=4)
    if method == "explicit":
        params["weights"] = {"a": 0.7, "b": -0.3}
    panels = {"a": first, "b": second}
    full = combine_factors(panels, first, **params)
    decisions = combine_factors(panels, first, diagnostics=False, **params)
    assert full.diagnostics["correlation"] is not None
    assert decisions.diagnostics == {}
    pd.testing.assert_frame_equal(full.weights, decisions.weights, check_exact=True)
    pd.testing.assert_frame_equal(full.composite, decisions.composite, check_exact=True)
