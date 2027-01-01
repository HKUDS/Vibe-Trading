"""Model selection errors identify the object that failed the eligibility guard."""

import pytest

from src.projects import trained


def test_training_requires_the_selected_strategy(store, project):
    wrong = store.create_idea(project.project_id, kind="hypothesis", title="Company", instruments=["AAPL.US"], source="user")
    right = store.create_idea(project.project_id, kind="strategy", title="Ridge", universe="US", instruments=["AAPL.US"], source="user")
    with pytest.raises(ValueError, match=f"research.id {wrong.idea_id} is kind=hypothesis") as error:
        trained.train(store, wrong, {})
    assert right.idea_id != wrong.idea_id
    assert "another idea does not change" in str(error.value)
    assert "research.id" in str(error.value)
    assert not store.list_notes(project.project_id)


def test_formula_only_search_preserves_duplicates_and_budget(store, project):
    from .test_review_research import sample
    from src.projects.thesis_case import write

    strategy = store.create_idea(project.project_id, kind="strategy", title="Expressions", universe="US", source="user")
    cfg = sample("search")
    cfg["input"].pop("candidates")
    formula = dict(field="close", operator="rank", window=2, scale=1.0)
    cfg["input"].update(formulas=[formula, dict(formula, scale=2.0),
                                 dict(formula, operator="ts_mean", window=3)], budget=3)
    record = write(store, strategy, cfg, "user")
    attempts = record["document"]["result"]["attempts"]
    assert len(attempts) == 3 and attempts[0]["status"] != "failed"
    assert attempts[1]["status"] == "duplicate"
    assert record["document"]["result"]["status"] == "budget_exhausted"
    empty = dict(cfg["input"], formulas=[])
    with pytest.raises(ValueError, match="at least one formula"):
        write(store, strategy, dict(schema="factor-search/v1", input=empty), "user")


def test_agent_factor_write_returns_results_without_echoing_the_large_input(store, project, home):
    from datetime import date, timedelta
    import json
    from .test_review_research import sample
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from src.tools.project_tool import ProjectWriteTool

    strategy = store.create_idea(project.project_id, kind="factor", title="Bounded write", universe="local", source="user")
    config = sample("search")
    original = config["input"]["bars"]
    days = sorted({row["day"] for row in original})
    config["input"]["bars"] = [dict(row, day=(date.fromisoformat(row["day"]) + timedelta(days=8*copy)).isoformat())
                              for copy in range(4) for row in original]
    assert len(days) == 8
    tool = ProjectWriteTool(store=store, roots=FileRoots.from_config(get_env_config().api))
    result = json.loads(tool.execute(action="research", id=strategy.idea_id, config=config,
                                    run_dir=str(home / "runs" / "active")))
    assert result["status"] == "ok" and result["summary_only"] is True
    assert len(json.dumps(result)) < 6800
    assert result["document"]["input"]["bars_count"] == 96
    assert "bars" not in result["document"]["input"]
    saved = json.loads(store.get_revision(result["revision"]).content)
    assert saved["input"]["bars"] == config["input"]["bars"]
    assert result["document"]["result"]["attempts_count"] == len(saved["result"]["attempts"])
    assert result["full_read"]["query"] == "full:" + result["revision"]


def test_expression_baseline_keeps_increment_direction_and_resume(store, project):
    from contextlib import closing
    from .test_review_research import sample
    from src.projects.store import ProjectStore
    from src.projects.thesis_case import write
    from src.projects.expressions import Formula, materialize
    from src.factors.incremental import compare_increment

    strategy = store.create_idea(project.project_id, kind="factor", title="Paper increment", universe="US", source="user")
    config = sample("search")
    data = config["input"]
    formula = dict(field="close", operator="rank", window=1, scale=1.0)
    data.update(base=["local:formula0"], formulas=[formula], candidates=["alpha101_101"], budget=1)
    saved = write(store, strategy, config, "user")
    result = saved["document"]["result"]
    assert result["attempts"][0]["spec"]["candidate"] == "alpha101_101"
    assert result["attempts"][0]["status"] == "measured"
    assert result["measurement"]["baseline"] == ["local:formula0"]
    assert result["measurement"]["score"].startswith("delta.total_return")
    days = sorted({r["day"] for r in data["bars"]})
    assert result["evaluation"]["attempt_scores"] == "development_validation"
    assert result["evaluation"]["training_through"] == days[data["train_bars"]-1]
    assert result["evaluation"]["validation_start"] == days[data["train_bars"]]
    assert result["evaluation"]["validation_end"] < result["holdout_start"]
    rows = materialize(Formula.model_validate(formula),
                       [r for r in data["bars"] if r["day"] < result["holdout_start"]], "local:formula0")
    expected = compare_increment(dict(
        bars=rows, base=data["base"], candidate="alpha101_101", cost_bps=data["cost_bps"],
        universe="local", membership=data.get("membership", []),
        locked_through=days[data["train_bars"] - 1], test_start=days[data["train_bars"]],
        test_end=rows[-1]["day"],
    ))
    assert result["attempts"][0]["delta"] == expected["delta"]
    with closing(ProjectStore()) as reopened:
        resumed = write(reopened, strategy, dict(schema="factor-search/v1", input={
            "resume": saved["revision"], "budget": 1,
        }), "user")
    attempts = resumed["document"]["result"]["attempts"]
    assert attempts[0] == result["attempts"][0]
    assert attempts[1]["status"] == "measured" and attempts[1]["params"]
    assert resumed["document"]["result"]["holdout_days"] == result["holdout_days"]
    with pytest.raises(ValueError, match="at least one formula"):
        write(store, strategy, dict(schema="factor-search/v1", input=dict(data, candidates=[])), "user")


def test_invalid_baseline_does_not_freeze_a_search_but_candidate_failure_is_retained(store, project):
    from .test_review_research import sample
    from src.projects.thesis_case import write

    idea = store.create_idea(project.project_id, kind="factor", title="Fixed reference", universe="US", source="user")
    config = sample("search")
    config["input"].update(base=["rank(close)"], candidates=["alpha101_101"], budget=1)
    with pytest.raises(ValueError, match="Unknown fixed baseline.*No search was frozen"):
        write(store, idea, config, "user")
    assert not store.list_notes(project.project_id)
    data = dict(config["input"], base=["local:formula0"],
                formulas=[dict(field="close",operator="rank",window=1,scale=1)], candidates=["missing_factor"])
    saved = write(store, idea, dict(schema="factor-search/v1", input=data), "user")
    assert saved["document"]["result"]["attempts"][0]["status"] == "failed"
    with pytest.raises(ValueError, match="holdout_used_or_stale_head"):
        write(store, idea, dict(schema="factor-search/v1", input=dict(data, candidates=["alpha101_101"])), "user")


@pytest.mark.parametrize("formula", [dict(field="missing",operator="rank",window=1,scale=1),
                                     dict(field="close",operator="ts_mean",window=120,scale=1)])
def test_declared_baseline_formula_cannot_use_holdout_to_make_itself_usable(store, project, formula):
    from .test_review_research import sample
    from src.projects.thesis_case import write

    idea = store.create_idea(project.project_id, kind="factor", title="Formula checks", universe="US", source="user")
    data = sample("search")["input"]
    data.update(base=["local:formula0"], formulas=[formula], candidates=["alpha101_101"], budget=1)
    with pytest.raises(ValueError, match="field|Fixed baseline"):
        write(store, idea, dict(schema="factor-search/v1", input=data), "user")
    assert not store.list_notes(project.project_id)
