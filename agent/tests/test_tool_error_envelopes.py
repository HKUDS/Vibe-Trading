"""Shared error serialization keeps each tool's wire contract."""

import importlib
import json

import pytest

from src.tools.tool_errors import status_error, tool_error


@pytest.mark.parametrize("module,owner", [
    ("financial_statements_tool", None),
    ("etf_holdings_tool", None),
    ("fund_flow_tool", None),
    ("dragon_tiger_tool", "DragonTigerTool"),
    ("iwencai_tool", "IWenCaiSearchTool"),
    ("stock_news_tool", "StockNewsTool"),
    ("stock_profile_tool", "StockProfileTool"),
])
def test_market_errors_preserve_unicode_and_the_boolean_envelope(module, owner):
    target = importlib.import_module(f"src.tools.{module}")
    if owner is not None:
        target = getattr(target, owner)()

    result = target._error('行情失败 "retry"\nagain')

    assert json.loads(result) == {"ok": False, "error": '行情失败 "retry"\nagain'}
    assert "行情失败" in result


@pytest.mark.parametrize("module", ["institutional_holdings_tool", "project_tool"])
def test_error_details_survive_the_shared_serializer(module):
    target = importlib.import_module(f"src.tools.{module}")
    expected = {"ok": False} if module == "institutional_holdings_tool" else {"status": "error"}

    result = target._error("rate limited", retry_after=30, warnings=["retry later"])

    assert json.loads(result) == {
        **expected, "error": "rate limited", "retry_after": 30, "warnings": ["retry later"],
    }


def test_extra_fields_retain_the_original_override_order():
    assert json.loads(tool_error("first", ok=True, error="second")) == {"ok": True, "error": "second"}
    assert json.loads(status_error("first", status="refused", error="second")) == {
        "status": "refused", "error": "second",
    }


def test_distinct_error_contracts_remain_distinct():
    from src.tools import edit_file_tool, goal_tool, load_skill_tool, options_payoff_tool

    assert json.loads(edit_file_tool._error("denied")) == {"status": "error", "error": "denied"}
    assert json.loads(goal_tool._json_error("old target", error_type="stale_goal")) == {
        "status": "error", "error_type": "stale_goal", "error": "old target",
    }
    assert json.loads(load_skill_tool._error("missing")) == {"status": "error", "content": "missing"}
    assert json.loads(options_payoff_tool._error("invalid")) == {
        "status": "error", "tool": "options_payoff", "error": "invalid",
    }


def test_prediction_market_keeps_its_strict_json_error_encoding():
    from src.tools import prediction_market_tool

    with pytest.raises(ValueError, match="Out of range float"):
        prediction_market_tool._error(float("nan"))


@pytest.mark.parametrize("module,name", [
    ("alpha_zoo_tool", "_err"),
    ("doc_reader_tool", "_err"),
    ("financial_rigor_tool", "_err"),
])
def test_existing_message_keyword_names_remain_accepted(module, name):
    target = importlib.import_module(f"src.tools.{module}")
    assert json.loads(getattr(target, name)(msg="missing data")) == {
        "status": "error", "error": "missing data",
    }
