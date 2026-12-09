"""``link_backtest`` reads a finished run's ``run_card.json`` itself.

Ported from the removed ``link_autopilot_backtest`` tests: with ``metrics``
omitted and a ``backtest_run_dir`` given, the tool reads the run card, links
its metrics and its ``validation`` section (a top-level sibling of
``metrics``, see ``backtest/run_card.py``), and returns both. A directory
outside the run roots, a missing or corrupt card and an unknown hypothesis
are errors.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.config.accessor import get_env_config
from src.hypotheses import HypothesisRegistry
from src.tools.hypothesis_tool import LinkBacktestTool
from src.tools.path_utils import FileRoots


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate the hypothesis registry and allow tmp_path as a run root."""
    monkeypatch.setenv("VIBE_TRADING_HYPOTHESES_PATH", str(tmp_path / "hypotheses.json"))
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    return tmp_path


def _tool() -> LinkBacktestTool:
    return LinkBacktestTool(roots=FileRoots.from_config(get_env_config().api))


def _make_hypothesis() -> str:
    return HypothesisRegistry().create(
        title="A-share momentum",
        thesis="Cross-sectional momentum persists in large caps.",
        universe="CSI 300",
        signal_definition="rank(returns_20d) top decile",
        data_sources=["akshare"],
    ).hypothesis_id


def _run_dir(base: Path) -> Path:
    run_dir = base / "runs" / "momentum"
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def _write_card(run_dir: Path, **sections: dict) -> None:
    card = {"schema_version": 1, "run_dir": str(run_dir), **sections}
    (run_dir / "run_card.json").write_text(json.dumps(card), encoding="utf-8")


def _stored(hyp_id: str):
    return next(h for h in HypothesisRegistry().list() if h.hypothesis_id == hyp_id)


def _link(**kwargs) -> dict:
    return json.loads(_tool().execute(**kwargs))


def test_reads_metrics_and_links(isolated_env: Path) -> None:
    hyp_id = _make_hypothesis()
    run_dir = _run_dir(isolated_env)
    _write_card(run_dir, metrics={"sharpe": 1.42, "total_return": 0.31})

    result = _link(hypothesis_id=hyp_id, backtest_run_dir=str(run_dir), notes="first run")

    assert result["status"] == "ok"
    assert result["metrics"] == {"sharpe": 1.42, "total_return": 0.31}
    card = _stored(hyp_id).run_cards[0]
    assert card["backtest_run_dir"] == str(run_dir.resolve())
    assert card["metrics"] == {"sharpe": 1.42, "total_return": 0.31}
    assert card["notes"] == "first run"


def test_reads_validation_section(isolated_env: Path) -> None:
    hyp_id = _make_hypothesis()
    run_dir = _run_dir(isolated_env)
    validation = {"walk_forward": {"consistency_rate": 0.2, "n_windows": 5, "profitable_windows": 1}}
    _write_card(run_dir, metrics={"sharpe": 1.9}, validation=validation)

    result = _link(hypothesis_id=hyp_id, backtest_run_dir=str(run_dir))

    assert result["validation"] == validation
    assert _stored(hyp_id).run_cards[0]["validation"] == validation


def test_card_without_metrics_links_with_warning(isolated_env: Path) -> None:
    hyp_id = _make_hypothesis()
    run_dir = _run_dir(isolated_env)
    _write_card(run_dir)

    result = _link(hypothesis_id=hyp_id, backtest_run_dir=str(run_dir))

    assert result["status"] == "ok"
    assert result["metrics"] == {}
    assert "empty metrics" in result["warning"]


def test_explicit_metrics_skip_the_card(isolated_env: Path) -> None:
    hyp_id = _make_hypothesis()
    run_dir = _run_dir(isolated_env)
    _write_card(run_dir, metrics={"sharpe": 9.9})

    result = _link(hypothesis_id=hyp_id, backtest_run_dir=str(run_dir), metrics={"sharpe": 1.0})

    assert result["metrics"] == {"sharpe": 1.0}


def test_missing_card_is_an_error(isolated_env: Path) -> None:
    result = _link(hypothesis_id=_make_hypothesis(), backtest_run_dir=str(_run_dir(isolated_env)))

    assert result["status"] == "error"
    assert "run_card.json not found" in result["error"]


def test_corrupt_card_is_an_error(isolated_env: Path) -> None:
    run_dir = _run_dir(isolated_env)
    (run_dir / "run_card.json").write_text("{not json", encoding="utf-8")

    result = _link(hypothesis_id=_make_hypothesis(), backtest_run_dir=str(run_dir))

    assert result["status"] == "error"
    assert "parse error" in result["error"]


def test_directory_outside_run_roots_is_refused(isolated_env: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    outside = tmp_path_factory.mktemp("outside")
    _write_card(outside, metrics={"sharpe": 1.0})

    result = _link(hypothesis_id=_make_hypothesis(), backtest_run_dir=str(outside))

    assert result["status"] == "error"
    assert "run roots" in result["error"]


def test_unknown_hypothesis_is_an_error(isolated_env: Path) -> None:
    run_dir = _run_dir(isolated_env)
    _write_card(run_dir, metrics={"sharpe": 1.2})

    result = _link(hypothesis_id="hyp_missing", backtest_run_dir=str(run_dir))

    assert result["status"] == "error"
    assert "not found" in result["error"]
