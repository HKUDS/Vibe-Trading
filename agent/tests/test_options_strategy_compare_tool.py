"""Tests for deterministic multi-strategy options comparison."""

from __future__ import annotations

from src.product.tool_policy import ToolPolicy
from src.config.accessor import get_env_config


import json

import pytest


def _tool():
    from src.tools.options_strategy_compare_tool import OptionsStrategyCompareTool

    return OptionsStrategyCompareTool()


def _long_call() -> dict:
    return {
        "name": "long_call",
        "legs": [{"option_type": "call", "strike": 100, "qty": 1, "premium": 8}],
    }


def _spread() -> dict:
    return {
        "name": "bull_spread",
        "legs": [
            {"option_type": "call", "strike": 95, "qty": 1, "premium": 8},
            {"option_type": "call", "strike": 105, "qty": -1, "premium": 3},
        ],
    }


def _execute(**overrides):
    kwargs = {
        "strategies": [_long_call(), _spread()],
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
    assert payload["tool"] == "options_strategy_compare"
    assert payload["comparison"] == {"baseline_index": 0, "baseline_name": "long_call"}
    assert len(payload["expiry_curve"]["spot"]) == 21
    assert payload["expiry_curve"]["spot"][10] == 100
    assert payload["expiry_curve"]["pnl"]["long_call"][10] == -8
    assert payload["expiry_curve"]["pnl"]["bull_spread"][10] == 0
    assert payload["expiry_curve"]["delta_to_baseline"]["bull_spread"][10] == 8
    assert payload["expiry_curve"]["pnl"]["long_call"][-1] == 12
    assert payload["expiry_curve"]["pnl"]["bull_spread"][-1] == 5
    assert payload["expiry_curve"]["delta_to_baseline"]["bull_spread"][-1] == -7
    assert payload["expiry_curve"]["delta_to_baseline"]["long_call"] == [0] * 21
    assert (
        payload["scenario_grid"]["pnl"]["long_call"][0]
        == payload["expiry_curve"]["pnl"]["long_call"]
    )
    assert payload["scenario_grid"]["delta_to_baseline"]["bull_spread"][0][-1] == -7
    assert payload["strategies"][0]["summary"]["entry_cost"] == 8
    assert payload["strategies"][1]["summary"]["entry_cost"] == 5
    assert "best_strategy" not in payload
    assert "ranking" not in payload


def test_output_is_byte_deterministic_and_preserves_input_order() -> None:
    first = _tool().execute(
        strategies=[_spread(), _long_call()],
        entry_spot=100,
        expiry_days=0,
        commission_rate=0,
        spot_points=21,
        scenario_iv_values=[0.3],
    )
    second = _tool().execute(
        strategies=[_spread(), _long_call()],
        entry_spot=100,
        expiry_days=0,
        commission_rate=0,
        spot_points=21,
        scenario_iv_values=[0.3],
    )

    assert first == second
    payload = json.loads(first)
    assert [row["name"] for row in payload["strategies"]] == [
        "bull_spread",
        "long_call",
    ]
    assert payload["comparison"]["baseline_name"] == "bull_spread"


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"strategies": [_long_call()]}, "at least two"),
        ({"strategies": [_long_call(), _long_call()]}, "unique"),
        ({"baseline_index": 2}, "baseline_index"),
        ({"baseline_index": True}, "baseline_index"),
        ({"spot_points": 202}, "between"),
        ({"strategies": [_long_call(), {"name": "", "legs": []}]}, "name"),
    ],
)
def test_invalid_comparison_inputs_return_error_envelopes(overrides, expected) -> None:
    payload = _execute(**overrides)

    assert payload["status"] == "error"
    assert expected in payload["error"]


def test_explicit_baseline_index_uses_the_selected_strategy() -> None:
    payload = _execute(baseline_index=1)

    assert payload["comparison"] == {
        "baseline_index": 1,
        "baseline_name": "bull_spread",
    }
    assert payload["expiry_curve"]["delta_to_baseline"]["long_call"][-1] == 7
    assert payload["expiry_curve"]["delta_to_baseline"]["bull_spread"] == [0] * 21


def test_tool_is_auto_discovered_as_readonly_and_deterministic() -> None:
    from src.tools import build_registry

    tool = build_registry(policy=ToolPolicy.from_config(get_env_config())).get("options_strategy_compare")

    assert tool is not None
    assert tool.is_readonly is True
    assert tool.deterministic is True
    strategy_schema = tool.parameters["properties"]["strategies"]["items"]
    assert strategy_schema["required"] == ["name", "legs"]
    assert strategy_schema["properties"]["legs"]["items"]["required"] == [
        "option_type",
        "strike",
        "qty",
    ]


def test_mcp_wrapper_delegates_the_same_comparison() -> None:
    import mcp_server

    payload = json.loads(
        mcp_server.compare_options_strategies(
            strategies=[_long_call(), _spread()],
            entry_spot=100,
            expiry_days=0,
            commission_rate=0,
            spot_min=80,
            spot_max=120,
            spot_points=21,
            scenario_iv_values=[0.3],
        )
    )

    assert payload["status"] == "ok"
    assert payload["expiry_curve"]["delta_to_baseline"]["bull_spread"][-1] == -7


def _covered_calls() -> list[dict]:
    return [
        {
            "name": "A",
            "legs": [{"option_type": "call", "strike": 110, "qty": -1, "premium": 4}],
        },
        {
            "name": "B",
            "legs": [{"option_type": "call", "strike": 120, "qty": -1, "premium": 2}],
        },
    ]


@pytest.mark.parametrize("underlying_qty", [1.0, -0.5])
@pytest.mark.parametrize("days", [0, 30])
def test_comparison_keeps_stock_in_raw_pnl_but_not_deltas(
    underlying_qty: float, days: int
) -> None:
    kwargs = dict(
        strategies=_covered_calls(),
        multiplier=100,
        spot_max=150,
        expiry_days=days,
        scenario_iv_values=[0.25, 0.4],
    )
    options_only = _execute(**kwargs)
    result = _execute(**kwargs, underlying_qty=underlying_qty)

    for key in ("expiry_curve", "scenario_grid"):
        grid = result[key]
        stock_pnl = [underlying_qty * 100 * (spot - 100) for spot in grid["spot"]]
        for name in ("A", "B"):
            actual = [grid["pnl"][name]] if key == "expiry_curve" else grid["pnl"][name]
            bare = options_only[key]["pnl"][name]
            expected = [bare] if key == "expiry_curve" else bare
            for row, base_row in zip(actual, expected, strict=True):
                assert row == pytest.approx(
                    [
                        pnl + stock
                        for pnl, stock in zip(base_row, stock_pnl, strict=True)
                    ],
                    abs=1e-6,
                )
        assert grid["delta_to_baseline"] == options_only[key]["delta_to_baseline"]

    a = result["strategies"][0]["summary"]
    assert a["loss_unbounded"] is (underlying_qty < 0)
    assert a["max_loss"] == (-9600 if underlying_qty > 0 else None)
    assert a["max_profit"] == (1400 if underlying_qty > 0 else 5400)
    assert a["net_premium"] == -400
    assert result["inputs"]["underlying_qty"] == underlying_qty


def test_zero_stock_uses_the_options_only_response() -> None:
    assert _execute(underlying_qty=0) == _execute()
    assert "underlying_qty" not in _execute()["inputs"]


@pytest.mark.parametrize("transport", ["http", "mcp"])
def test_comparison_accepts_stock_position_on_the_wire(transport: str) -> None:
    request = {
        "strategies": _covered_calls(),
        "entry_spot": 100,
        "expiry_days": 0,
        "underlying_qty": 1,
        "multiplier": 100,
        "commission_rate": 0,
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
            "/options/strategy-compare", json=request
        )
        assert response.status_code == 200, response.text
        result = response.json()
    else:
        import asyncio

        import mcp_server
        from fastmcp import Client

        async def compare():
            async with Client(mcp_server.mcp) as client:
                output = await client.call_tool("compare_options_strategies", request)
                return json.loads(output.content[0].text)

        result = asyncio.run(compare())

    assert result["expiry_curve"]["pnl"]["A"][-1] == 1400
    assert result["scenario_grid"]["pnl"]["B"][0][-1] == 2200
    assert result["expiry_curve"]["delta_to_baseline"]["B"][-1] == 800
    assert result["strategies"][0]["summary"]["loss_unbounded"] is False
    assert result["inputs"]["underlying_qty"] == 1


def test_extreme_finite_inputs_return_error_instead_of_nonstandard_json() -> None:
    payload = _execute(multiplier=1e308)

    assert payload["status"] == "error"
    assert "non-serializable" in payload["error"]
