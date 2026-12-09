"""Tests for the durable hypothesis registry MVP."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.config.accessor import get_env_config
from src.hypotheses import HypothesisRegistry, default_hypotheses_path
from src.tools.path_utils import FileRoots
from src.tools.hypothesis_tool import (
    CreateHypothesisTool,
    LinkBacktestTool,
    SearchHypothesesTool,
    UpdateHypothesisTool,
)


@pytest.fixture()
def storage_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Use env-isolated storage for each test."""
    path = tmp_path / "hypotheses.json"
    monkeypatch.setenv("VIBE_TRADING_HYPOTHESES_PATH", str(path))
    return path


def test_default_path_uses_env_override(storage_path: Path) -> None:
    assert default_hypotheses_path() == storage_path


def test_create_persists_hypothesis(storage_path: Path) -> None:
    registry = HypothesisRegistry()
    hyp = registry.create(
        title="BTC funding mean reversion",
        thesis="Extreme perp funding mean-reverts over the next session.",
        universe="BTC-USDT perpetuals",
        signal_definition="zscore(funding) > 2",
        data_sources=["okx", "ccxt"],
        skills=["crypto-derivatives"],
    )

    assert hyp.hypothesis_id.startswith("hyp_")
    assert hyp.status == "exploring"
    assert storage_path.exists()

    reloaded = HypothesisRegistry().list()
    assert len(reloaded) == 1
    assert reloaded[0].title == "BTC funding mean reversion"
    assert reloaded[0].data_sources == ["okx", "ccxt"]


def test_update_status_and_invalidation_notes(storage_path: Path) -> None:
    registry = HypothesisRegistry()
    hyp = registry.create(title="A-share reversal", thesis="Post-gap reversal works.")

    updated = registry.update(
        hyp.hypothesis_id,
        status="testing",
        invalidation_notes="Reject if walk-forward Sharpe stays below 0.5.",
    )

    assert updated.status == "testing"
    assert "Sharpe" in updated.invalidation_notes
    assert updated.updated_at >= updated.created_at


def test_reject_invalid_status(storage_path: Path) -> None:
    registry = HypothesisRegistry()
    hyp = registry.create(title="Invalid status probe", thesis="Probe.")

    with pytest.raises(ValueError, match="unknown hypothesis status"):
        registry.update(hyp.hypothesis_id, status="live_trading")


@pytest.mark.parametrize(
    ("updates", "error"),
    [
        ({"title": "   "}, "title is required"),
        ({"title": "Changed title", "thesis": "\t\n"}, "thesis is required"),
    ],
)
def test_update_rejects_blank_required_fields_before_mutation(
    storage_path: Path,
    updates: dict[str, str],
    error: str,
) -> None:
    registry = HypothesisRegistry()
    hyp = registry.create(title="Original title", thesis="Original thesis")
    before = storage_path.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match=error):
        registry.update(hyp.hypothesis_id, **updates)

    assert storage_path.read_text(encoding="utf-8") == before
    persisted = HypothesisRegistry().list()[0]
    assert persisted.title == "Original title"
    assert persisted.thesis == "Original thesis"


def test_update_tool_reports_blank_required_field_without_persisting_it(storage_path: Path) -> None:
    registry = HypothesisRegistry()
    hyp = registry.create(title="Tool title", thesis="Tool thesis")

    result = json.loads(UpdateHypothesisTool().execute(hypothesis_id=hyp.hypothesis_id, title="  "))

    assert result == {"status": "error", "error": "title is required"}
    persisted = HypothesisRegistry().list()[0]
    assert persisted.title == "Tool title"
    assert persisted.thesis == "Tool thesis"


def test_link_backtest_run_card(storage_path: Path) -> None:
    registry = HypothesisRegistry()
    hyp = registry.create(title="ETF momentum", thesis="ETF momentum persists monthly.")

    updated = registry.link_backtest(
        hyp.hypothesis_id,
        run_card_path="/tmp/run_card.json",
        backtest_run_dir="/tmp/backtest_run",
        metrics={"sharpe": 1.2},
        notes="First daily vectorized run.",
    )

    assert len(updated.run_cards) == 1
    link = updated.run_cards[0]
    assert link["run_card_path"] == "/tmp/run_card.json"
    assert link["metrics"]["sharpe"] == 1.2
    assert link["notes"] == "First daily vectorized run."


def test_link_backtest_tool_forwards_validation_evidence(storage_path: Path) -> None:
    """The validation evidence an agent attaches via the tool must reach the
    persisted run card, not be silently dropped on the way to the registry.
    """
    registry = HypothesisRegistry()
    hyp = registry.create(title="ETF momentum", thesis="ETF momentum persists monthly.")

    result = json.loads(
        LinkBacktestTool(roots=FileRoots.from_config(get_env_config().api)).execute(
            hypothesis_id=hyp.hypothesis_id,
            backtest_run_dir="/tmp/backtest_run",
            metrics={"sharpe": 1.2},
            validation={"monte_carlo": {"p_value_sharpe": 0.83, "n_simulations": 1000}},
            notes="Attaching Monte Carlo permutation evidence.",
        )
    )

    assert result["status"] == "ok"
    link = result["hypothesis"]["run_cards"][0]
    assert link["validation"] == {"monte_carlo": {"p_value_sharpe": 0.83, "n_simulations": 1000}}

    persisted = HypothesisRegistry().list()[0]
    assert persisted.run_cards[0]["validation"]["monte_carlo"]["p_value_sharpe"] == 0.83


def test_search_by_text_and_status(storage_path: Path) -> None:
    registry = HypothesisRegistry()
    crypto = registry.create(
        title="Funding squeeze",
        thesis="Crowded negative funding predicts squeeze.",
        status="testing",
        universe="Crypto perps",
    )
    registry.create(
        title="Dividend drift",
        thesis="High dividend equities drift after ex-date.",
        status="exploring",
        universe="Global equities",
    )

    text_results = registry.search(query="funding squeeze")
    assert [hyp.hypothesis_id for hyp in text_results] == [crypto.hypothesis_id]

    status_results = registry.search(status="exploring")
    assert len(status_results) == 1
    assert status_results[0].title == "Dividend drift"


def test_search_limit_zero_returns_no_results(storage_path: Path) -> None:
    registry = HypothesisRegistry()
    registry.create(
        title="Funding squeeze",
        thesis="Crowded negative funding predicts squeeze.",
        status="testing",
        universe="Crypto perps",
    )

    assert registry.search(query="funding", limit=0) == []
    assert registry.search(query="funding", limit=-5) == []


def test_tool_wrappers_use_env_isolated_storage(storage_path: Path) -> None:
    created = json.loads(CreateHypothesisTool().execute(
        title="Tool-created carry",
        thesis="Carry works when trend agrees.",
        data_sources=["yfinance"],
    ))
    assert created["status"] == "ok"
    hypothesis_id = created["hypothesis"]["hypothesis_id"]

    updated = json.loads(UpdateHypothesisTool().execute(
        hypothesis_id=hypothesis_id,
        status="validated",
        invalidation_notes="Monitor decay after costs.",
    ))
    assert updated["hypothesis"]["status"] == "validated"

    linked = json.loads(LinkBacktestTool(roots=FileRoots.from_config(get_env_config().api)).execute(
        hypothesis_id=hypothesis_id,
        run_card_path="/tmp/tool_run_card.json",
    ))
    assert linked["status"] == "ok"
    assert linked["hypothesis"]["run_cards"][0]["run_card_path"] == "/tmp/tool_run_card.json"

    found = json.loads(SearchHypothesesTool().execute(query="carry", status="validated"))
    assert found["count"] == 1
    assert found["hypotheses"][0]["hypothesis_id"] == hypothesis_id

    assert storage_path.exists()


def test_update_hypothesis_tool_ignores_unknown_fields(storage_path: Path) -> None:
    created = json.loads(
        CreateHypothesisTool().execute(
            title="Unknown field regression",
            thesis="Unexpected tool arguments must not reach the registry.",
        )
    )
    hypothesis_id = created["hypothesis"]["hypothesis_id"]

    updated = json.loads(
        UpdateHypothesisTool().execute(
            hypothesis_id=hypothesis_id,
            status="testing",
            run_dir="runs/should-be-ignored",
        )
    )

    assert updated["status"] == "ok"
    assert updated["hypothesis"]["status"] == "testing"
    assert "run_dir" not in updated["hypothesis"]
