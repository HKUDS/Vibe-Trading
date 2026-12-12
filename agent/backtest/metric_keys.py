"""Top-level keys emitted by the backtest engines and their conditions."""

from collections.abc import Mapping
from types import MappingProxyType

# Every daily engine emits these, including when the equity series is empty.
# Options also emits the first group, with its own undefined-value semantics.
_COMMON_DEFAULTS = {
    "final_value": 0,
    "total_return": 0,
    "annual_return": 0,
    "max_drawdown": 0,
    "sharpe": 0,
    "calmar": 0,
    "sortino": 0,
    "win_rate": 0,
    "profit_loss_ratio": 0,
    "trade_count": 0,
}
DAILY_METRIC_DEFAULTS = MappingProxyType({
    **_COMMON_DEFAULTS,
    "profit_factor": 0,
    "max_consecutive_loss": 0,
    "avg_holding_days": 0,
    "benchmark_return": 0,
    "excess_return": 0,
    "information_ratio": 0,
    "tracking_error": 0.0,
    "benchmark_beta": 0.0,
    "avg_turnover": 0.0,
    "total_turnover": 0.0,
    "omega_ratio": None,
    "tail_ratio": None,
    "return_skew": 0.0,
    "return_kurtosis": 0.0,
})

METRIC_KEY_CONDITIONS = MappingProxyType({
    **{
        key: "Daily and options metrics" if key in _COMMON_DEFAULTS else "Daily metrics"
        for key in DAILY_METRIC_DEFAULTS
    },
    "benchmark_kind": "Completed daily run",
    "benchmark_label": "Completed daily run",
    "benchmark_ticker": "External benchmark with usable prices in the evaluation window",
    "unfilled_plan_rejections": "Completed daily run",
    "unfilled_plan_rejections_by_symbol": "Completed daily run",
    "rebalance_mask": "Daily run with a rebalance mask",
    "rebalance_bars_executed": "Daily run with a rebalance mask",
    "by_symbol": "Completed daily run",
    "by_exit_reason": "Completed daily run",
    "target_change_count": "Completed daily run",
    "rebalance_executed_bars": "Completed daily run",
    "rebalance_executed_fills": "Completed daily run",
    "rebalance_realized_turnover": "Completed daily run",
    "rebalance_turnover_mean": "Completed daily run",
    "rebalance_turnover_max": "Completed daily run",
    "position_adjustment": "Completed daily run",
    "rebalance_tolerance": "Completed daily run",
    "dropped_target_adjustment_count": "Completed daily run",
    "dropped_target_adjustments": "Completed daily run",
    "risk_xray_hhi": "Risk X-ray computed successfully",
    "risk_xray_effective_n": "Risk X-ray computed successfully",
    "risk_xray_annualized_vol": "Risk X-ray computed successfully",
    "risk_xray_max_drawdown": "Risk X-ray computed successfully",
    "risk_xray_avg_invested": "Risk X-ray computed successfully",
    "validation": "Daily run with validation enabled",
    "execution_costs": "US GlobalEquityEngine run",
    "lot_assumptions": "Fallback board lot used in a global equity sleeve",
    "pricing_assumptions": "Generic pricing defaults used in a futures sleeve",
    "stop_outs": "Broker stop-out in a Forex sleeve",
    "market_diagnostics": "Composite run with at least one market diagnostic",
    "crypto_funding_pnl": "Crypto run or composite run with a crypto sleeve",
    "crypto_maker_rate": "CryptoEngine run",
    "crypto_taker_rate": "CryptoEngine run",
    "perpetual_funding_settlements": "Strict perpetual CryptoEngine run",
    "perpetual_funding_pnl": "Strict perpetual CryptoEngine run",
    "perpetual_liquidation_events": "Strict perpetual CryptoEngine run",
    "perpetual_liquidated_positions": "Strict perpetual CryptoEngine run",
    "perpetual_trading_fees": "Strict perpetual CryptoEngine run",
    "perpetual_liquidation_fees": "Strict perpetual CryptoEngine run",
    "settlement_currency": "ArgentinaEquityEngine run with equity observations",
    "ar_data_basis": "ArgentinaEquityEngine run with equity observations",
    "ar_net_pnl": "ArgentinaEquityEngine run with equity observations",
    "ar_total_fees": "ArgentinaEquityEngine run with equity observations",
    "ar_buy_fees": "ArgentinaEquityEngine run with equity observations",
    "ar_sell_fees": "ArgentinaEquityEngine run with equity observations",
    "ar_unsettled_sale_receivable_at_end": "ArgentinaEquityEngine run with equity observations",
    "ar_unliquidated_position_count": "ArgentinaEquityEngine run with equity observations",
    "ar_terminal_equity_basis": "ArgentinaEquityEngine run with equity observations",
    "ar_cedear_ratio_adjustments": "Argentina run or composite run with an Argentina sleeve and equity observations",
    "ar_metadata_provenance": "ArgentinaEquityEngine run with equity observations",
    "ar_fee_basis": "ArgentinaEquityEngine run with equity observations",
    "ar_dropped_no_trade_dates": "ArgentinaEquityEngine run with equity observations",
    "warnings": "Options metrics, with an empty list when there are no warnings",
    "options_margin_hold": "Options run with margin enabled",
    "options_rejected_opens": "Options run with margin enabled",
})


def validate_metric_keys(metrics: Mapping) -> None:
    """Reject an engine result containing an undeclared top-level metric.

    Args:
        metrics: Metrics emitted by an engine.

    Raises:
        ValueError: If any of the metric keys are outside the contract.
    """
    unknown = metrics.keys() - METRIC_KEY_CONDITIONS.keys()
    if unknown:
        raise ValueError(f"Undeclared backtest metrics: {', '.join(sorted(unknown))}")
