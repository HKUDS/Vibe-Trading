"""Tests for deterministic multi-strategy options comparison."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import json

import numpy as np
import pytest


def _tool():
    from src.tools.options_payoff_tool import OptionsPayoffTool

    return OptionsPayoffTool()


def _long_call() -> dict:
    return {
        "label": "long_call",
        "legs": [{"option_type": "call", "strike": 100, "qty": 1, "premium": 8}],
    }


def _spread() -> dict:
    return {
        "label": "bull_spread",
        "legs": [
            {"option_type": "call", "strike": 95, "qty": 1, "premium": 8},
            {"option_type": "call", "strike": 105, "qty": -1, "premium": 3},
        ],
    }


def _execute(**overrides):
    kwargs = {
        **_long_call(), "alternatives": [_spread()],
        "entry_spot": 100,
        "expiry_days": 0,
        "commission_rate": 0,
        "spot_min": 80,
        "spot_max": 120,
        "spot_points": 21,
        "scenario_iv_values": [0.3],
    }
    kwargs.update(overrides)
    return json.loads(_tool().execute(**kwargs))


def test_common_grid_summaries_and_baseline_deltas() -> None:
    payload = _execute()

    assert payload["status"] == "ok"
    assert payload["tool"] == "options_payoff"
    assert payload["comparison"] == {"baseline_index": 0, "baseline_name": "long_call"}
    assert len(payload["expiry_curve"]["spot"]) == 21
    assert payload["expiry_curve"]["spot"][10] == 100
    assert payload["expiry_curve"]["pnl"][10] == -8
    assert payload["alternatives"][0]["expiry_curve"]["pnl"][10] == 0
    assert payload["alternatives"][0]["expiry_curve"]["delta_to_baseline"][10] == 8
    assert payload["expiry_curve"]["pnl"][-1] == 12
    assert payload["alternatives"][0]["expiry_curve"]["pnl"][-1] == 5
    assert payload["alternatives"][0]["expiry_curve"]["delta_to_baseline"][-1] == -7
    assert payload["expiry_curve"]["delta_to_baseline"] == [0] * 21
    assert (
        payload["scenario_grid"]["pnl"][0]
        == payload["expiry_curve"]["pnl"]
    )
    assert payload["alternatives"][0]["scenario_grid"]["delta_to_baseline"][0][-1] == -7
    assert payload["summary"]["entry_cost"] == 8
    assert payload["alternatives"][0]["summary"]["entry_cost"] == 5
    assert "best_strategy" not in payload
    assert "ranking" not in payload


def test_default_grid_covers_all_strikes_and_exact_expiry():
    far = {"label": "far", "legs": [{"option_type": "put", "strike": 200, "qty": 1, "premium": 3}]}
    kwargs = dict(spot_min=None, spot_max=None, alternatives=[_spread(), far], expiry_spot_values=[310.123])
    first = _execute(**kwargs)
    assert first == _execute(**kwargs)
    assert first["expiry_curve"]["spot"][-1] == 300
    for item in first["alternatives"]:
        assert item["expiry_curve"]["spot"] == first["expiry_curve"]["spot"]
        assert item["scenario_grid"]["spot"] == first["scenario_grid"]["spot"]
        assert item["expiry_scenarios"][0]["spot"] == 310.123
    assert first["alternatives"][1]["expiry_scenarios"][0]["pnl"] == -3


@pytest.mark.parametrize("index", [2, True, -1, 0.5])
def test_invalid_baseline(index):
    assert "baseline_index" in _execute(baseline_index=index)["error"]


def test_explicit_baseline_index_uses_the_selected_strategy() -> None:
    payload = _execute(baseline_index=1)

    assert payload["comparison"] == {
        "baseline_index": 1,
        "baseline_name": "bull_spread",
    }
    assert payload["expiry_curve"]["delta_to_baseline"][-1] == 7
    assert payload["alternatives"][0]["expiry_curve"]["delta_to_baseline"] == [0] * 21


def test_tool_is_auto_discovered_as_readonly_and_deterministic() -> None:
    from src.tools import build_registry

    tool = build_registry(policy=ToolPolicy.from_config(get_env_config())).get("options_payoff")

    assert tool is not None
    assert tool.is_readonly is True
    assert tool.deterministic is True
    strategy_schema = tool.parameters["properties"]["alternatives"]["items"]
    assert strategy_schema["required"] == ["label", "legs"]
    assert strategy_schema["properties"]["legs"]["items"]["required"] == [
        "option_type",
        "strike",
        "qty",
    ]


def _covered_calls() -> list[dict]:
    return [
        {
            "label": "A",
            "legs": [{"option_type": "call", "strike": 110, "qty": -1, "premium": 4}],
        },
        {
            "label": "B",
            "legs": [{"option_type": "call", "strike": 120, "qty": -1, "premium": 2}],
        },
    ]


@pytest.mark.parametrize("underlying_qty", [1.0, -0.5])
@pytest.mark.parametrize("days", [0, 30])
def test_comparison_keeps_stock_in_raw_pnl_but_not_deltas(
    underlying_qty: float, days: int
) -> None:
    kwargs = dict(
        **_covered_calls()[0], alternatives=_covered_calls()[1:],
        multiplier=100,
        spot_max=150,
        expiry_days=days,
        scenario_iv_values=[0.25, 0.4],
    )
    options_only = _execute(**kwargs)
    result = _execute(**kwargs, underlying_qty=underlying_qty)

    for key in ("expiry_curve", "scenario_grid"):
        for actual, bare in zip([result, *result["alternatives"]], [options_only, *options_only["alternatives"]]):
            grid = actual[key]
            stock = underlying_qty * 100 * (np.asarray(grid["spot"]) - 100)
            np.testing.assert_allclose(grid["pnl"], np.asarray(bare[key]["pnl"]) + stock, atol=1e-6)
            assert grid["delta_to_baseline"] == bare[key]["delta_to_baseline"]

    a = result["summary"]
    assert a["loss_unbounded"] is (underlying_qty < 0)
    assert a["max_loss"] == (-9600 if underlying_qty > 0 else None)
    assert a["max_profit"] == (1400 if underlying_qty > 0 else 5400)
    assert a["net_premium"] == -400
    assert result["inputs"]["underlying_qty"] == underlying_qty


def test_zero_stock_uses_the_options_only_response() -> None:
    assert _execute(underlying_qty=0) == _execute()
    assert _execute()["inputs"]["underlying_qty"] == 0


@pytest.mark.parametrize("transport", ["http", "mcp"])
def test_comparison_accepts_stock_position_on_the_wire(transport: str) -> None:
    request = {
        **_covered_calls()[0], "alternatives": _covered_calls()[1:],
        "entry_spot": 100,
        "expiry_days": 0,
        "underlying_qty": 1,
        "multiplier": 100,
        "commission_rate": 0,
        "baseline_index": 1,
        "expiry_spot_values": [150.25],
        "spot_min": 70,
        "spot_max": 150,
        "spot_points": 21,
        "scenario_iv_values": [0.3],
    }
    if transport == "http":
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from src.api.options_routes import register_options_routes

        app = FastAPI()
        register_options_routes(app, require_auth=lambda: None)
        response = TestClient(app, client=("127.0.0.1", 50000)).post(
            "/options/payoff", json=request
        )
        assert response.status_code == 200, response.text
        result = response.json()
    else:
        import asyncio

        import mcp_server
        from fastmcp import Client

        async def compare():
            async with Client(mcp_server.mcp) as client:
                output = await client.call_tool("analyze_options_payoff", request)
                return json.loads(output.content[0].text)

        result = asyncio.run(compare())

    assert result["expiry_curve"]["pnl"][-1] == 1400
    assert result["alternatives"][0]["scenario_grid"]["pnl"][0][-1] == 2200
    assert result["expiry_curve"]["delta_to_baseline"][-1] == -800
    assert result["alternatives"][0]["expiry_scenarios"][0]["spot"] == 150.25
    assert result["summary"]["loss_unbounded"] is False
    assert result["inputs"]["underlying_qty"] == 1


def test_extreme_finite_inputs_return_error_instead_of_nonstandard_json() -> None:
    payload = _execute(multiplier=1e308)

    assert payload["status"] == "error"
    assert "non-serializable" in payload["error"]
