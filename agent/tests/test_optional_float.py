"""Raw numeric parsing retains provider values before output sanitization."""

import math
from decimal import Decimal

import pytest

from src.utils.numeric import optional_float


@pytest.mark.parametrize("value", [None, "", " ", "invalid", [], {}])
def test_missing_and_unparseable_cells_are_none(value):
    assert optional_float(value) is None


@pytest.mark.parametrize(
    "value, expected",
    [(0, 0.0), (False, 0.0), (True, 1.0), (" -1.25 ", -1.25), (Decimal("0.01"), 0.01)],
)
def test_finite_cells_keep_their_scale(value, expected):
    assert optional_float(value) == expected


def test_nonfinite_cells_are_parsed_before_json_sanitization():
    assert math.isnan(optional_float("nan"))
    assert optional_float("1e400") == math.inf
    assert optional_float("-Infinity") == -math.inf
    with pytest.raises(OverflowError):
        optional_float(10**500)
