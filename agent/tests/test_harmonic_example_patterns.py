"""The bundled harmonic example checks every ratio a pattern declares."""

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src/skills/harmonic/example_signal_engine.py"
_SPEC = importlib.util.spec_from_file_location("harmonic_example", _PATH)
harmonic = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(harmonic)


@pytest.mark.parametrize(
    ("points", "expected"),
    [
        # AB/XA 0.618, AD/XA 0.786, BC/AB 0.595, CD/BC 1.457
        ((100, 110, 103.82, 107.5, 102.14), "Gartley"),
        # AB/XA 0.5, AD/XA 0.886, BC/AB 0.6, CD/BC 2.29: inside Gartley's
        # widened B/D bands, so only the CD/BC rule tells it apart.
        ((100, 110, 105, 108, 101.14), "Bat"),
    ],
)
def test_patterns_are_told_apart_by_all_declared_ratios(points, expected):
    assert harmonic._classify_pattern(*points, tol=0.08) == expected


def test_a_c_leg_outside_every_bc_band_matches_nothing():
    # B and D retrace like a Gartley, but C retraces only 10% of AB.
    assert harmonic._classify_pattern(100, 110, 103.82, 104.44, 102.14, tol=0.08) is None
