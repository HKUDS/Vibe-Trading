"""Expose the same calendar input validator that the research action actually uses."""

import json

from src.projects.data_coverage import coverage
from src.tools.research_fields import research_fields


def test_discovery_has_the_required_fields_and_real_market_enum():
    described = research_fields("data-coverage/v1")
    shape = described["input_alternatives"][0]
    assert set(shape["required"]) == {"market", "symbol", "source", "start", "end", "observed"}
    assert "us" in shape["properties"]["market"]["enum"]
    assert "dates/symbols" in described["usage"]


def test_wrong_natural_model_shape_is_recoverable_and_does_not_save(store, project, home):
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from src.tools.project_tool import ProjectWriteTool

    idea = store.create_idea(project.project_id, kind="strategy", universe="US", title="Coverage", source="user")
    tool = ProjectWriteTool(store=store, roots=FileRoots.from_config(get_env_config().api))
    wrong = dict(market="US", dates=["2025-01-09"], symbols=["AAPL.US"])
    result = json.loads(tool.execute(action="research", id=idea.idea_id,
                                    config=dict(schema="data-coverage/v1", input=wrong),
                                    run_dir=str(home / "runs" / "active")))
    assert result["status"] == "error" and "start" in result["error"]
    assert "observed:[]" in result["error"] and "singular symbol" in result["error"]
    assert not store.list_notes(project.project_id)
    corrected = dict(market="us", symbol="AAPL.US", source="calendar-only check", start="2025-01-09",
                     end="2025-01-09", observed=[])
    saved = json.loads(tool.execute(action="research", id=idea.idea_id,
                                    config=dict(schema="data-coverage/v1", input=corrected),
                                    run_dir=str(home / "runs" / "active")))
    assert saved["status"] == "ok"
    assert saved["document"]["result"]["closed"] == ["2025-01-09"]
    assert not saved["document"]["result"]["gaps"]


def test_closure_and_middle_gap_remain_distinct():
    data = dict(market="us", symbol="AAPL.US", source="licensed local observations", start="2025-01-07",
                end="2025-01-10", observed=["2025-01-07", "2025-01-08", "2025-01-10"])
    full = coverage(data)
    assert full["comparable"] and full["closed"] == ["2025-01-09"] and not full["gaps"]
    gap = coverage(dict(data, observed=["2025-01-07", "2025-01-10"]))
    assert not gap["comparable"] and not gap["stale"]
    assert gap["gaps"] == [dict(day="2025-01-08", reason="unknown", source=None)]


def test_dated_halts_are_still_gaps_and_cannot_override_exchange_calendar():
    import pytest
    row = dict(day="2024-09-06", reason="halt", source="601211 issuer notice")
    draft = dict(market="cn_a", symbol="601211.SH", start="2024-09-05", end="2024-09-07",
                 source="daily", observed=["2024-09-05"])
    answer = coverage(dict(draft, exceptions=[row]))
    assert answer["gaps"] == [row] and not answer["comparable"]
    assert answer == coverage(dict(draft, exceptions={row["day"]:dict(reason="halt", source=row["source"])}))
    assert coverage(dict(draft, exceptions=[dict(row, source=" ")]))["gaps"][0]["reason"] == "unknown"
    with pytest.raises(ValueError, match="duplicate dates"):
        coverage(dict(draft, exceptions=[row, row]))
    for day in ["2024-09-05", "2024-09-07", "2024-09-09"]:
        with pytest.raises(ValueError, match="missing sessions"):
            coverage(dict(draft, exceptions=[dict(row, day=day)]))
