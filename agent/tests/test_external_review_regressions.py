"""Exercise the reported failures through evidence formatting and provider settings."""

from src.tools.path_utils import FileRoots


from src.config.accessor import get_env_config


import json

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
