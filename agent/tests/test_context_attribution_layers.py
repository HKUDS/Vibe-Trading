"""Post-backtest attribution is loaded on demand with the strategy skill."""

from __future__ import annotations

import pytest

from src.product.context import _SYSTEM_PROMPT
from src.product.resources.skills import SkillsLoader

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def attribution() -> str:
    strategy = SkillsLoader().get_content("strategy-generate")
    heading = "## Post-backtest attribution"
    assert heading in strategy and heading not in _SYSTEM_PROMPT
    return strategy.split(heading, 1)[1]


@pytest.mark.parametrize(
    "layer",
    [
        "Layer 1 — Trade Attribution",
        "Layer 2 — Beta Regression",
        "Layer 3 — Regime Analysis",
        "Layer 4 — Monte Carlo Permutation Test",
    ],
)
def test_attribution_layers(attribution: str, layer: str) -> None:
    assert layer in attribution
    assert layer not in _SYSTEM_PROMPT


@pytest.mark.parametrize(
    ("section", "skill"),
    [
        ("### Layer 2", "performance-attribution"),
        ("### Layer 3", "correlation-analysis"),
        ("Before output", "backtest-diagnose"),
    ],
)
def test_attribution_skill_references(attribution: str, section: str, skill: str) -> None:
    instruction = attribution.split(section, 1)[1].split("### ", 1)[0]
    assert f"`{skill}`" in instruction


def test_strategy_routing_thresholds_are_self_contained(attribution: str) -> None:
    assert "Sharpe ≤ 0.5 or MaxDD ≥ 40%" in attribution
    assert "Sharpe ≤ 1.0 or MaxDD ≥ 20%" in attribution
    assert "docs/" not in attribution


def test_full_analysis_overrides_layer_selection(attribution: str) -> None:
    assert "explicitly requests full analysis, run all four layers" in attribution


def test_system_prompt_format_succeeds() -> None:
    result = _SYSTEM_PROMPT.format(
        tool_descriptions="[test tools]",
        skill_descriptions="[test skills]",
        memory_section="[test memory]",
        user_instructions="[test instructions]",
    )
    assert len(result) > 1000
    for section in ("tools", "skills", "memory", "instructions"):
        assert f"[test {section}]" in result


def test_threshold_reference_is_self_contained() -> None:
    """The prompt source points to the bundled skill."""
    from pathlib import Path
    import src.product.context as ctx_module

    source = Path(ctx_module.__file__).read_text(encoding="utf-8")
    assert "attribution thresholds" in source.lower()
    assert "docs/" not in source
