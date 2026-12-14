"""Exercise the reported failures through the worker and shadow runner paths."""

from src.tools.path_utils import FileRoots


from src.config.accessor import get_env_config


import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

@pytest.mark.parametrize("value,expected", [("96.221B", True), ("96.22B", True), ("97.22B", False)])
def test_formatted_revenue_keeps_its_evidence_reference(tmp_path, value, expected):
    from evals.grounding import GroundingLedger

    ledger = GroundingLedger(roots=FileRoots.from_config(get_env_config().api), run_dir=tmp_path, user_message="Report revenue")
    ledger.ingest_tool_result(tool_name="financial_data", arguments={}, call_id="c1", success=True,
                              result=json.dumps({"revenue": 96221000000}))
    answer = f"Revenue was {value}.\n```figures\n{value} | observed | Revenue | c1::revenue\n```"
    assert ledger.validate_final_answer(answer).valid is expected


def test_native_anthropic_budget_is_explicit_by_default(monkeypatch):
    from src.config.env_schema import LLMConfig

    monkeypatch.delenv("ANTHROPIC_MAX_TOKENS", raising=False)
    assert LLMConfig().anthropic_max_tokens == 16384
    monkeypatch.setenv("ANTHROPIC_MAX_TOKENS", "2048")
    assert LLMConfig().anthropic_max_tokens == 2048


@pytest.mark.parametrize("capital", [10000.0, 2500000.0])
def test_shadow_zero_trades_preserves_requested_cash(tmp_path, monkeypatch, capital):
    """Run generated code in the real backtest subprocess on frozen prices."""
    from src.shadow_account import ShadowProfile, ShadowRule, run_shadow_backtest
    from src.tools.backtest_tool import run_backtest

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    rule = ShadowRule(rule_id="never", human_text="Impossible return threshold",
        entry_condition={"market": "us", "prior_5d_return": {"min": 1000}},
        exit_condition={}, holding_days_range=(2, 5), support_count=3,
        coverage_rate=1.0, sample_trades=())
    profile = ShadowProfile(shadow_id="cash_regression", created_at="2026-01-01T00:00:00Z",
        journal_hash="synthetic", source_market="us", profitable_roundtrips=3,
        total_roundtrips=3, date_range=("2026-01-05", "2026-03-27"),
        profile_text="Synthetic cash regression", rules=(rule,), preferred_markets=("us",),
        typical_holding_days=(2, 5))

    def execute(run_dir):
        directory = Path(run_dir)
        config = json.loads((directory / "config.json").read_text())
        frames = {}
        for index, code in enumerate(config["codes"]):
            frame = pd.DataFrame({"open": 100., "high": 101., "low": 99., "close": 100., "volume": 1e6},
                                 index=pd.bdate_range("2026-01-05", periods=60))
            path = directory / f"synthetic-{index}.csv"
            frame.to_csv(path)
            frames[code] = {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                            "attrs": {"price_caliber": "qfq", "source": "synthetic-test"}}
        manifest = directory / "frozen.json"
        manifest.write_text(json.dumps({"schema_version": 1, "interval": "1D", "frames": frames}))
        config["frozen_data_manifest"] = str(manifest)
        (directory / "config.json").write_text(json.dumps(config))
        payload = run_backtest(run_dir, roots=FileRoots.from_config(get_env_config().api))
        assert json.loads(payload)["status"] == "ok", payload
        return payload

    result = run_shadow_backtest(profile, window_start="2026-01-05", window_end="2026-03-27",
        markets=("us",), per_market_count=1, source="local", initial_capital=capital,
        run_backtest_fn=execute)
    assert result.combined["trade_count"] == 0
    assert result.combined["final_value"] == pytest.approx(capital)
    assert result.shadow_total_pnl == pytest.approx(0)
    # No journal was supplied, so the real side is unmeasured and the delta is
    # unknown; the old 0.0 read as a measured break-even (#2205).
    assert result.real_total_pnl is None
    assert result.delta_pnl is None
