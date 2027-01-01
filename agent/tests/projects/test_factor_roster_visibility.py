"""Historical member facts and closing screens retain distinct signal clocks."""

from src.factors.incremental import compare_increment
from src.projects import panel
from src.projects.thesis_case import write
from src.paper.calendar import session
from datetime import date
import json
import pytest


DAYS = ["2024-09-18", "2024-09-19", "2024-09-20", "2024-09-23"]
SYMBOLS = ["AAPL.US", "MSFT.US", "PLTR.US"]


def compare(rosters):
    bars = [dict(day=day, symbol=symbol, open=100 + i, high=103 + i, low=98 + i,
                 close=101 + i + j / 10, volume=100000)
            for j, day in enumerate(DAYS) for i, symbol in enumerate(SYMBOLS)]
    return compare_increment(dict(base=["alpha101_101"], candidate="alpha101_101", bars=bars,
                                  membership=rosters, locked_through=DAYS[0], test_start=DAYS[1], cost_bps=0))


def test_daily_closing_screen_uses_last_signal_visible_version():
    rows = [dict(day=day, known_on=day, members=members) for day, members in zip(
        DAYS, [SYMBOLS[:2], [SYMBOLS[0], SYMBOLS[2]], SYMBOLS[1:], SYMBOLS[:2]])]
    result = compare(rows)
    assert result["status"] == "measured"
    assert [r["members"] for r in result["coverage"]] == [SYMBOLS[:2], [SYMBOLS[0], SYMBOLS[2]], SYMBOLS[1:]]


def test_known_deletion_and_expired_membership_never_resurrect_old_members():
    base = dict(day=DAYS[0], known_on="2024-09-17", members=SYMBOLS[:2])
    deletion = dict(day=DAYS[2], known_on="2024-09-17", members=[])
    result = compare([base, deletion])
    assert result["coverage"][0]["members"] == SYMBOLS[:2]
    assert result["coverage"][1]["members"] == [] and result["status"] == "insufficient"
    expiry = dict(day=DAYS[2], known_on=DAYS[2], members=[], unknown=SYMBOLS)
    result = compare([base, expiry])
    assert result["coverage"][1]["members"] == []
    assert result["coverage"][1]["unknown_membership"] == SYMBOLS
    assert result["status"] == "insufficient" and "original" not in result


def test_after_close_disclosure_cannot_enter_the_prior_close_signal():
    rows = [dict(day=DAYS[0], known_on="2024-09-17", members=SYMBOLS[:2]),
            dict(day=DAYS[2], known_on=DAYS[1], known_at="2024-09-19T21:00:00Z", members=SYMBOLS[1:])]
    result = compare(rows)
    assert result["coverage"][1]["members"] == SYMBOLS[:2]
    assert result["coverage"][2]["members"] == SYMBOLS[1:]
    rows[1]["known_at"] = "2024-09-19T12:00:00"
    with pytest.raises(ValueError, match="timezone"):
        compare(rows)


def test_no_visible_roster_stays_unknown_instead_of_using_current_symbols():
    result = compare([dict(day=DAYS[-1], known_on=DAYS[-1], members=SYMBOLS[:2])])
    assert result["status"] == "insufficient"
    assert all(not row["members"] for row in result["coverage"])


def test_panel_member_clocks_and_expiry_reach_factor_comparison(store, project):
    idea = store.create_idea(project.project_id, kind="strategy", title="Roster clocks", universe="US")
    records = []
    for symbol in ("AAL.US", "PLTR.US"):
        for j, day in enumerate([*DAYS, "2024-09-24"]):
            at = session("us", date.fromisoformat(day)).closes.isoformat()
            records.append(dict(kind="bar", security=symbol, symbol=symbol, day=day, source="Synthetic",
                                published=at, received=at, version=str(j), open=10, high=12, low=9,
                                close=11, volume=1000, unit="USD"))
        for day, member in [(DAYS[1], symbol == "AAL.US"), (DAYS[-1], symbol == "PLTR.US")]:
            records.append(dict(kind="member", security=symbol, symbol=symbol, day=day, source="Synthetic",
                                published="2024-09-09T13:30:00Z", received=day + "T16:00:00Z",
                                version=day, member=member, sector="unknown"))

    def save(schema, **value):
        return write(store, idea, dict(schema=schema, input=value), "user")["revision"]

    part = save(panel.PART, records=records)
    ref = save(panel.PANEL, parts=[part], clock="published", source="Synthetic", membership="historical",
               metric="close", units={"close": "USD"}, freshness={"member": 0})
    result = panel.adapt(store, idea, dict(panel=ref), "search")
    rosters = result["membership"]
    assert rosters[0]["members"] == [] and rosters[0]["unknown"] == ["AAL.US", "PLTR.US"]
    assert rosters[1]["members"] == ["AAL.US"] and rosters[1]["known_on"] == "2024-09-09"
    assert rosters[1]["known_at"] == "2024-09-09T13:30:00+00:00"
    assert rosters[2]["members"] == [] and rosters[2]["unknown"] == ["AAL.US", "PLTR.US"]
    assert rosters[3]["members"] == ["PLTR.US"] and rosters[4]["unknown"] == ["AAL.US", "PLTR.US"]
    from src.tools.project_tool import ProjectTool, ProjectWriteTool
    from src.tools.path_utils import FileRoots
    from src.config.accessor import get_env_config

    read = json.loads(ProjectTool(store=store).execute(action="get", id=ref, run_dir="unused"))
    assert "factor-search/v1" in read["workflow_hint"]
    doc = json.loads(store.get_revision(ref).content)
    saved = json.loads(ProjectWriteTool(store=store, roots=FileRoots.from_config(get_env_config().api)).execute(
                       action="research", id=idea.idea_id,
                       config=dict(schema=panel.PANEL, input=doc["input"])))
    assert "input.panel=revision_id" in saved["workflow_hint"]


def test_bad_roster_is_request_error_before_any_attempt_is_saved(store, project):
    from src.projects.factor_search import Search
    from src.tools.research_fields import research_fields

    data = dict(source="Synthetic", base=["alpha101_101"], candidates=["alpha101_101"], budget=1,
                train_bars=3, holdout_bars=1, cost_bps=0, bars=[{}] * 8,
                membership=[dict(day=DAYS[1], symbol="AAL.US", member=True)])
    with pytest.raises(ValueError, match="known_on"):
        Search.model_validate(data)
    idea = store.create_idea(project.project_id, kind="factor", title="Roster input", universe="US")
    with pytest.raises(ValueError, match="known_on"):
        write(store, idea, dict(schema="factor-search/v1", input=data), "user")
    assert store.list_notes(project.project_id) == []
    shape = research_fields("factor-search/v1")["input_alternatives"][0]
    assert "panel" in shape["properties"] and "panel" in shape["required"]
    assert not {"bars", "source", "membership", "theme"}.intersection(shape["properties"])


def test_many_feedback_attempts_share_coverage_without_increasing_note_limit():
    from src.projects.factor_search import _freeze_coverage
    from src.projects.trained import digest

    rows = [dict(day=str(i), members=[f"S{j}.US" for j in range(100)], missing=[], unavailable=[])
            for i in range(22)]
    result = _freeze_coverage(dict(attempts=[dict(round=i, coverage=rows) for i in range(48)]), {})
    assert len(result["coverage_catalog"]) == 22
    assert len(json.dumps(result)) < 200000
    assert all(result["coverage_catalog"][ref] == row for attempt in result["attempts"]
               for ref, row in zip(attempt["coverage_refs"], rows, strict=True))
    resumed = _freeze_coverage(result, result["coverage_catalog"])
    assert resumed == result
    with pytest.raises(ValueError, match="changed or unavailable"):
        _freeze_coverage(dict(attempts=[dict(coverage_refs=[digest(rows[0])])]), {})


@pytest.mark.parametrize("ranked", [False, True])
def test_future_constituent_cannot_influence_feedback_training(ranked):
    from copy import deepcopy
    from src.projects.factor_search import _model_score
    from src.projects.expressions import Formula, materialize

    bars = [dict(day=day, symbol=symbol, open=100 + i, high=105 + i, low=95 + i,
                 close=101 + i + j / 10, volume=1000, **{"local:formula0": .5})
            for j, day in enumerate(DAYS) for i, symbol in enumerate(SYMBOLS)]
    changed = deepcopy(bars)
    for row in changed:
        if row["symbol"] == "PLTR.US":
            row.update(open=1, close=10000, high=10001, low=.5)
    members = [dict(day=DAYS[0], known_on="2024-09-17", members=SYMBOLS[:2]),
               dict(day=DAYS[-1], known_on="2024-09-17", members=SYMBOLS)]
    feature = "local:formula0" if ranked else "close"
    formulas = {"local:formula0": Formula(field="close", operator="rank", window=1, scale=1)} if ranked else None
    if ranked:
        bars = materialize(formulas["local:formula0"], bars, "local:formula0")
        changed = materialize(formulas["local:formula0"], changed, "local:formula0")
    a, pa = _model_score(bars, DAYS, 3, [feature], 1, members, formulas)
    b, pb = _model_score(changed, DAYS, 3, [feature], 1, members, formulas)
    assert pa == pb
    for x, y in zip(a, b, strict=True):
        if x["symbol"] in SYMBOLS[:2] and x["day"] < DAYS[2]:
            assert x["local:ridge"] == y["local:ridge"]
    assert _model_score(bars, DAYS, 3, [feature], 1, (), formulas)[1] != (
        _model_score(changed, DAYS, 3, [feature], 1, (), formulas)[1])
    with pytest.raises(ValueError, match="missing_training_membership"):
        _model_score(bars, DAYS, 3, [feature], 1, [members[-1]], formulas)
