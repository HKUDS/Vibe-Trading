"""The strict JSON paths differ in how they handle mapping keys."""

from types import MappingProxyType

from src.utils.json_values import finite_float, finite_json


def test_nested_keys_follow_the_callers_policy():
    value = MappingProxyType({1: ({2: float("nan")}, float("inf"), 0)})
    assert finite_json(value) == {"1": [{"2": None}, None, 0]}
    assert finite_json(value, stringify_keys=False) == {1: [{2: None}, None, 0]}


def test_finite_float_keeps_zero_and_rejects_overflow():
    assert finite_float("0") == 0.0
    for value in ("1e400", "-inf", "NaN", 10**400, None, ""):
        assert finite_float(value) is None
