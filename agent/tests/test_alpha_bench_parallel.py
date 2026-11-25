"""Tests for ``alpha bench --universe a,b`` (one process per universe, one JSON).

Nothing here touches a real loader or the network: panels are small synthetic
frames and the registry is a four-factor fake. The parallel tests use the
production ``spawn`` start method, so the fake loader and registry are
module-level objects that pickle into the worker processes.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.factors import bench_parallel, cli_handlers

_PERIOD = "2021-2021"
_ENTRY_KEYS = {
    "universe",
    "market",
    "currency",
    "start",
    "end",
    "n_assets",
    "status",
    "error",
    "factors",
    "skipped",
}
_FACTOR_KEYS = {
    "name",
    "ic_mean",
    "ic_ir",
    "ls_sharpe_local",
    "ls_sharpe_usd",
    "turnover",
    "n_periods",
}


def _no_volume(close: pd.DataFrame) -> pd.DataFrame:
    raise ValueError("panel has no volume")


_FACTORS = {
    "fake_mom": lambda close: close.pct_change(5),
    "fake_rev": lambda close: -close.pct_change(1),
    "fake_gap": lambda close: close / close.rolling(20).mean() - 1.0,
    "fake_volume": _no_volume,
}
_BENCHED = ["fake_mom", "fake_rev", "fake_gap"]


class FakeRegistry:
    """The slice of ``Registry`` the bench uses."""

    def list(self, zoo=None):
        return list(_FACTORS)

    def get(self, aid):
        return SimpleNamespace(
            zoo="fakezoo",
            meta={
                "columns_required": ["close"],
                "theme": ["test"],
                "formula_latex": aid,
            },
        )

    def compute(self, aid, panel):
        return _FACTORS[aid](panel["close"])


def _panel(universe: str) -> dict:
    """80 business days x 12 names; different data for every universe."""
    seed = sum(map(ord, universe))
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2021-01-04", periods=80, freq="B")
    if universe.endswith("hk"):
        codes = [f"{i + 1:05d}.HK" for i in range(12)]
        meta = {"currency": "HKD"}  # stated by the loader
    else:
        codes = [f"TST{i}.US" for i in range(12)]  # currency read off the codes
        meta = {}
    close = pd.DataFrame(
        np.cumsum(rng.standard_normal((80, 12)), axis=0) + 100.0,
        index=dates,
        columns=codes,
    )
    close.iloc[:5, 0] = np.nan  # one name starts late
    return {"close": close, "_meta": meta}


def load_fake(universe: str, period: str) -> dict:
    if universe == "test_bad":
        raise RuntimeError("feed down")
    return _panel(universe)


def load_or_crash(universe: str, period: str) -> dict:
    if universe == "test_crash":
        os._exit(3)  # the worker dies without returning anything
    return _panel(universe)


def load_together(universe: str, period: str) -> dict:
    """Return only once every universe in the run has started loading.

    Run one after another, the first universe would wait for the second
    forever, so finishing at all proves the universes overlapped in time.
    """
    marks = Path(os.environ["B4_TEST_MARKS"])
    (marks / universe).write_text(str(os.getpid()), encoding="utf-8")
    deadline = time.monotonic() + 120
    while len(list(marks.iterdir())) < int(os.environ["B4_TEST_EXPECTED"]):
        if time.monotonic() > deadline:
            raise RuntimeError("the other universe never started")
        time.sleep(0.05)
    return _panel(universe)


def _run(universes: list[str], load_panel=load_fake) -> dict:
    return bench_parallel.run_universes(
        universes,
        zoo="fakezoo",
        period=_PERIOD,
        load_panel=load_panel,
        registry=FakeRegistry(),
    )


def _alone(universe: str) -> dict:
    return bench_parallel.bench_universe(
        universe,
        zoo="fakezoo",
        period=_PERIOD,
        load_panel=load_fake,
        registry=FakeRegistry(),
    )


# ── metrics ─────────────────────────────────────────────────────────────────


def _reference_long_short(
    factor: pd.DataFrame, returns: pd.DataFrame, dates
) -> tuple[list[float], list[float]]:
    """Per-date loop version of the long-short returns and turnovers."""
    ls, turnovers, previous = [], [], None
    for date in dates:
        f, r = factor.loc[date], returns.loc[date]
        names = [c for c in factor.columns if pd.notna(f[c]) and pd.notna(r[c])]
        ordered = sorted(names, key=lambda c: (f[c], list(factor.columns).index(c)))
        k = max(1, int(len(names) * bench_parallel.LS_QUANTILE))
        weights = {c: 0.0 for c in factor.columns}
        for c in ordered[-k:]:
            weights[c] = 1.0 / k
        for c in ordered[:k]:
            weights[c] = -1.0 / k
        ls.append(sum(weights[c] * r[c] for c in names))
        if previous is not None:
            turnovers.append(
                sum(abs(weights[c] - previous[c]) for c in factor.columns) / 4.0
            )
        previous = weights
    return ls, turnovers


def test_factor_metrics_match_a_per_date_reference() -> None:
    from src.factors.factor_analysis_core import compute_ic_series
    from src.tools.alpha_bench_tool import _compute_forward_returns

    panel = _panel("test_us")
    returns = _compute_forward_returns(panel)
    factor = _FACTORS["fake_gap"](panel["close"])

    metrics = bench_parallel.factor_metrics(factor, returns)

    ic = compute_ic_series(factor, returns)
    ls, turnovers = _reference_long_short(factor, returns, ic.index)
    assert metrics["n_periods"] == len(ic) == len(ls)
    assert metrics["ic_mean"] == round(float(ic.mean()), 6)
    assert metrics["ic_ir"] == round(float(ic.mean()) / float(ic.std()), 4)
    assert metrics["ls_sharpe_local"] == pytest.approx(
        np.mean(ls) / np.std(ls, ddof=1), abs=1e-6
    )
    assert metrics["turnover"] == pytest.approx(np.mean(turnovers), abs=1e-4)


def test_turnover_is_zero_for_a_fixed_ranking_and_one_for_a_full_flip() -> None:
    from src.tools.alpha_bench_tool import _compute_forward_returns

    panel = _panel("test_us")
    # From row 6 on every name has a return, so the cross-section never changes.
    returns = _compute_forward_returns(panel).iloc[6:]
    fixed = pd.DataFrame(
        np.tile(np.arange(12.0), (len(returns), 1)),
        index=returns.index,
        columns=returns.columns,
    )
    flip = fixed.mul(np.where(np.arange(len(returns)) % 2 == 0, 1.0, -1.0), axis=0)

    assert bench_parallel.factor_metrics(fixed, returns)["turnover"] == 0.0
    assert bench_parallel.factor_metrics(flip, returns)["turnover"] == 1.0


def test_ic_numbers_match_the_single_universe_bench(monkeypatch) -> None:
    from src.factors import bench_runner

    monkeypatch.setattr(bench_runner, "_load_universe_panel", load_fake)
    single = bench_runner.run_bench(
        "fakezoo", "test_us", _PERIOD, registry=FakeRegistry()
    )
    assert single["status"] == "ok", single

    entry = _alone("test_us")

    rows = {row["id"]: row for row in single["rows"]}
    assert [f["name"] for f in entry["factors"]] == _BENCHED
    for factor in entry["factors"]:
        row = rows[factor["name"]]
        assert (factor["ic_mean"], factor["ic_ir"], factor["n_periods"]) == (
            row["ic_mean"],
            row["ir"],
            row["ic_count"],
        )


def test_market_currency_and_coverage_come_from_the_universe_and_its_panel(
    monkeypatch,
) -> None:
    import src.tools.alpha_bench_tool as tool

    monkeypatch.setattr(
        tool, "_UNIVERSE_TAG", {"test_us": "equity_us", "test_hk": "equity_hk"}
    )

    us, hk = _alone("test_us"), _alone("test_hk")

    assert (us["market"], us["currency"]) == ("us", "USD")
    assert (hk["market"], hk["currency"]) == ("hk", "HKD")
    for entry in (us, hk):
        assert (entry["start"], entry["end"], entry["n_assets"]) == (
            "2021-01-04",
            "2021-04-23",
            12,
        )
        assert entry["skipped"] == [
            {"name": "fake_volume", "reason": "panel has no volume"}
        ]
    # A universe with no tag is still benched; its market is just unknown.
    assert _alone("test_untagged")["market"] is None


def test_a_universe_that_fails_to_load_is_recorded_not_raised() -> None:
    entry = _alone("test_bad")

    assert set(entry) == _ENTRY_KEYS
    assert entry["status"] == "error"
    assert entry["error"] == "universe load failed: feed down"
    assert (entry["factors"], entry["n_assets"], entry["currency"]) == ([], None, None)
    assert (entry["start"], entry["end"]) == (
        "2021-01-01",
        "2021-12-31",
    )  # the requested window


# ── parallel runs (spawned worker processes) ──────────────────────────────────


def test_two_universes_run_in_parallel_and_produce_the_schema(
    tmp_path, monkeypatch
) -> None:
    marks = tmp_path / "marks"
    marks.mkdir()
    monkeypatch.setenv("B4_TEST_MARKS", str(marks))
    monkeypatch.setenv("B4_TEST_EXPECTED", "2")
    monkeypatch.setattr(os, "cpu_count", lambda: 8)

    result = _run(["test_us", "test_hk"], load_panel=load_together)

    # Both loaders waited for each other, in two processes other than this one.
    pids = {p.read_text(encoding="utf-8") for p in marks.iterdir()}
    assert len(pids) == 2 and str(os.getpid()) not in pids

    json.dumps(result, allow_nan=False)  # plain JSON: no NaN or infinity
    assert set(result) == {
        "run_id",
        "created_at",
        "zoo",
        "period",
        "horizon",
        "method",
        "universes",
    }
    assert re.fullmatch(r"\d{8}T\d{6}Z-[0-9a-f]{8}", result["run_id"])
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", result["created_at"])
    assert (result["zoo"], result["period"], result["horizon"]) == (
        "fakezoo",
        _PERIOD,
        1,
    )
    assert [entry["universe"] for entry in result["universes"]] == [
        "test_us",
        "test_hk",
    ]
    for entry in result["universes"]:
        assert set(entry) == _ENTRY_KEYS
        assert (entry["status"], entry["error"]) == ("ok", None)
        assert entry["n_assets"] == 12
        assert [f["name"] for f in entry["factors"]] == _BENCHED
        for factor in entry["factors"]:
            assert set(factor) == _FACTOR_KEYS
            assert factor["ls_sharpe_usd"] is None
            assert isinstance(factor["n_periods"], int) and factor["n_periods"] > 30
            for key in ("ic_mean", "ic_ir", "ls_sharpe_local", "turnover"):
                assert isinstance(factor[key], float) and math.isfinite(factor[key])
            assert 0.0 <= factor["turnover"] <= 1.0
    assert [e["currency"] for e in result["universes"]] == ["USD", "HKD"]


def test_one_failing_universe_still_produces_output_for_the_other() -> None:
    result = _run(["test_bad", "test_us"])

    bad, good = result["universes"]
    assert (bad["universe"], bad["status"], bad["error"]) == (
        "test_bad",
        "error",
        "universe load failed: feed down",
    )
    assert bad["factors"] == []
    assert (good["status"], good["error"]) == ("ok", None)
    assert good == _alone("test_us")


def test_a_crashed_worker_only_loses_its_own_universe() -> None:
    result = _run(["test_us", "test_crash", "test_hk"], load_panel=load_or_crash)

    us, crashed, hk = result["universes"]
    assert crashed["universe"] == "test_crash"
    assert crashed["status"] == "error"
    assert crashed["error"].startswith("worker process died")
    assert us == _alone("test_us")
    assert hk == _alone("test_hk")


def test_parallel_results_match_each_universe_run_alone() -> None:
    result = _run(["test_us", "test_hk"])

    assert result["universes"] == [_alone("test_us"), _alone("test_hk")]
    # The two universes differ, so the comparison above is not vacuous.
    assert result["universes"][0]["factors"] != result["universes"][1]["factors"]


def test_run_universes_needs_a_universe() -> None:
    with pytest.raises(ValueError):
        _run([])


# ── CLI ─────────────────────────────────────────────────────────────────────


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vibe-trading")
    cli_handlers.add_subparser(parser.add_subparsers())
    return parser


def test_universe_accepts_a_comma_list(monkeypatch) -> None:
    monkeypatch.setattr(
        cli_handlers, "_UNIVERSE_CHOICES", ["csi300", "sp500", "nifty100", "hsi"]
    )
    parser = _parser()

    args = parser.parse_args(
        [
            "alpha",
            "bench",
            "--zoo",
            "z",
            "--universe",
            "sp500,nifty100,hsi",
            "--out",
            "r.json",
        ]
    )
    assert (args.universe, args.out) == ("sp500,nifty100,hsi", "r.json")
    assert parser.parse_args(["alpha", "bench", "--universe", "hsi"]).universe == "hsi"
    assert parser.parse_args(["alpha", "bench"]).universe == "csi300"


@pytest.mark.parametrize("bad", ["nasdaq", "sp500,nasdaq", ",", ""])
def test_bad_universes_fail_exactly_like_a_plain_choices_list(bad, capsys) -> None:
    def reference_error() -> str:
        reference = argparse.ArgumentParser(prog="vibe-trading")
        sub = (
            reference.add_subparsers()
            .add_parser("alpha")
            .add_subparsers()
            .add_parser("bench")
        )
        sub.add_argument("--universe", choices=list(cli_handlers._UNIVERSE_CHOICES))
        with pytest.raises(SystemExit):
            reference.parse_args(["alpha", "bench", "--universe", bad])
        return capsys.readouterr().err.splitlines()[-1]

    expected = reference_error()
    with pytest.raises(SystemExit) as exc:
        _parser().parse_args(["alpha", "bench", "--universe", bad])
    assert exc.value.code == 2
    assert capsys.readouterr().err.splitlines()[-1] == expected


def test_help_lists_the_universes_as_before(capsys) -> None:
    with pytest.raises(SystemExit):
        _parser().parse_args(["alpha", "bench", "--help"])

    assert (
        "--universe {" + ",".join(cli_handlers._UNIVERSE_CHOICES) + "}"
        in capsys.readouterr().out
    )


def _ns(**overrides) -> argparse.Namespace:
    base = dict(
        zoo="fakezoo",
        universe="sp500",
        period=_PERIOD,
        top=20,
        horizon=1,
        yes=True,
        strict=False,
        oos_split=None,
        training_cutoff=None,
        random_seeds=5,
        out=None,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def _canned(universes, **kwargs) -> dict:
    entries = [
        dict(bench_parallel._entry(u, kwargs["period"]), status="ok") for u in universes
    ]
    entries[-1].update(status="error", error="universe load failed: feed down")
    return {"run_id": "r", "created_at": "c", "universes": entries}


@pytest.fixture()
def cli(monkeypatch):
    monkeypatch.setattr(cli_handlers, "Registry", FakeRegistry)
    monkeypatch.setattr(cli_handlers, "_UNIVERSE_CHOICES", ["csi300", "sp500", "hsi"])
    calls = []

    def fake_run(universes, **kwargs):
        calls.append((universes, kwargs))
        return _canned(universes, **kwargs)

    monkeypatch.setattr(bench_parallel, "run_universes", fake_run)
    return calls


def test_comma_list_prints_one_json_writes_out_and_exits_1_when_any_failed(
    cli, tmp_path, capsys
) -> None:
    out = tmp_path / "results" / "b4.json"

    rc = cli_handlers.cmd_alpha_bench(
        _ns(universe="sp500, hsi", out=str(out), horizon=5)
    )

    assert rc == 1
    assert cli == [
        (["sp500", "hsi"], {"zoo": "fakezoo", "period": _PERIOD, "horizon": 5})
    ]
    printed = capsys.readouterr()
    assert json.loads(printed.out) == json.loads(out.read_text(encoding="utf-8"))
    assert [e["universe"] for e in json.loads(printed.out)["universes"]] == [
        "sp500",
        "hsi",
    ]
    assert "1 of 2 universes ok. Failed: hsi." in printed.err
    assert not list(out.parent.glob(".*.tmp"))


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"universe": "sp500,nasdaq"}, "unknown universe(s) nasdaq"),
        (
            {"universe": "sp500,hsi", "strict": True},
            "--strict benches one universe at a time",
        ),
        ({"universe": "sp500", "out": "x.json"}, "--out is for comma-list runs"),
    ],
)
def test_usage_errors_exit_2_before_any_work(cli, capsys, overrides, message) -> None:
    rc = cli_handlers.cmd_alpha_bench(_ns(**overrides))

    assert rc == 2
    assert message in capsys.readouterr().err
    assert cli == []


def test_one_name_with_a_trailing_comma_is_a_single_universe_run(
    cli, monkeypatch
) -> None:
    seen = {}

    def single(**kwargs):
        seen.update(kwargs)
        return {"status": "error", "error": "stop here"}

    monkeypatch.setattr(cli_handlers, "_run_single_zoo_with_progress", single)

    assert cli_handlers.cmd_alpha_bench(_ns(universe="sp500,")) == 1
    assert seen["universe"] == "sp500"
    assert cli == []
