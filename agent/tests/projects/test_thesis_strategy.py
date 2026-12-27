"""Valuation signals, verified paper records and versioned decisions."""

from datetime import date, timedelta
import json

import pandas as pd
import pytest
from pydantic import ValidationError

from src.config.accessor import get_env_config
from src.config.paths import get_runs_dir
from src.paper.calendar import session
from src.paper.service import PaperAction, write
from src.projects.thesis_case import CASE, research
from src.projects.thesis_strategy import RECHECK, TEST, Trial, _bars, execute, signal_source, valuation
from src.tools.path_utils import FileRoots
from src.tools.project_tool import ProjectWriteTool

from .test_thesis_case import setup_case


def rule(**changes):
    data = dict(
        symbol="AAPL",
        claim="Services growth",
        risk="Weaker hardware sales",
        source="2024 filing",
        available="2024-11-01",
        eps=5.0,
        multiple=20.0,
        start="2025-03-03",
        end="2025-04-30",
        cap=25.0,
        entry=5.0,
        full=25.0,
        cash=10000,
        review_loss=1.0,
    )
    return {**data, **changes}


def test_signal_is_capped_and_has_no_future_inputs():
    env = {}
    exec(signal_source(Trial(**rule()), 100.0), env)
    engine = env["SignalEngine"]()

    def apply(series):
        return engine.generate({"AAPL.US": pd.DataFrame({"close": series})})["AAPL.US"].to_list()

    assert apply([120, 95, 85, 75, 35, 103]) == pytest.approx([0, 0, 0.125, 0.25, 0.25, 0])
    assert apply([120, 95, 85]) == apply([120, 95, 85, 75])[:3]
    with pytest.raises(ValidationError):
        Trial(**rule(total_return=1))


def test_pinned_case_and_dates(store, project):
    idea, save, spec = setup_case(store, project)
    case = save(dict(schema=CASE, input=spec))
    scenario = case["document"]["valuation"]["scenarios"][0]
    common = {k: v for k, v in rule().items() if k in ("start", "end", "entry", "full", "cap", "cash", "review_loss")}
    trial = Trial(case_ref=case["revision"], scenario=scenario["id"], **common)
    value = valuation(store, idea, trial)
    assert value["price"] == scenario["per_share"]
    assert value["symbol"] == "DEMO.US"
    with pytest.raises(ValueError, match="mixed_valuation"):
        valuation(store, idea, trial.model_copy(update={"eps": 5.0}))
    with pytest.raises(ValueError, match="check_test_dates"):
        _bars(trial.model_copy(update={"start": value["available"]}), value)
    with pytest.raises(ValueError, match="check_instrument"):
        valuation(store, idea, Trial(**rule()))
    other = store.create_idea(project.project_id, kind="hypothesis", title="Another idea")
    with pytest.raises(ValueError, match="invalid"):
        valuation(store, other, trial)
    with pytest.raises(ValueError, match="missing_lot"):
        valuation(store, other, Trial(**rule(symbol="700.HK")))
    with pytest.raises(ValueError, match="check_thresholds"):
        valuation(store, other, Trial(**rule(full=4)))
    with pytest.raises(ValueError, match="use project research"):
        store.save_note(
            project_id=idea.project_id,
            idea_id=idea.idea_id,
            source="user",
            schema=TEST,
            subject="unsafe",
            data_as_of=spec["as_of"],
            content="{}",
        )


def quotes(**kw):
    assert kw["adjustment"] == "raw" and kw["codes"] == ["AAPL.US"]
    days = []
    d = date.fromisoformat(kw["start_date"])
    while d <= date.fromisoformat(kw["end_date"]):
        if session("us", d):
            price = [80, 85, 60, 94, 81, 68, 97][len(days) % 7]
            days.append(
                dict(trade_date=d.isoformat(), open=price, close=price, high=price + 2, low=price - 2, volume=200000)
            )
        d += timedelta(days=1)
    return {
        "AAPL.US": days,
        "_provenance": {"AAPL.US": {"quote_currency": "USD", "adjustment": "raw", "source": "fixture"}},
    }


@pytest.mark.parametrize("missing", [False, True])
def test_currency_and_coverage(monkeypatch, missing):
    def invalid(**kw):
        rows = quotes(**kw)
        if missing:
            rows["AAPL.US"].pop()
        else:
            rows["_provenance"]["AAPL.US"]["quote_currency"] = "CNY"
        return rows

    monkeypatch.setattr("src.market_data.fetch_market_data", invalid)
    with pytest.raises(ValueError, match="missing_raw_bars"):
        _bars(Trial(**rule()), dict(market="us", available="2024-11-01", symbol="AAPL.US", currency="USD"))


def test_daily_engine_paper_feedback_and_tamper(store, project, monkeypatch):
    monkeypatch.setattr("src.market_data.fetch_market_data", quotes)
    idea = store.create_idea(
        project.project_id, kind="hypothesis", title="Services", instruments=["AAPL.US"], source="user"
    )
    roots = FileRoots.from_config(get_env_config().api)
    result = execute(store, idea, TEST, rule(), "user", roots)
    evidence = result["document"]["result"]
    a, b = evidence["backtest"], evidence["replay"]
    assert a["version"] == b["version"] and a["end"] < b["start"]
    assert a["fills"] and b["fills"]
    account = write(
        PaperAction(
            action="create",
            base_currency="USD",
            label="Services",
            strategy_ref=b["run"],
            report_sha256=b["report"],
            request_id=result["revision"],
            automatic=False,
            cash=10000,
        )
    )
    tool = ProjectWriteTool(roots=roots, store=store, source="user")
    assert (
        json.loads(tool.execute(action="link", id=evidence["strategy"], runs=[{"paper_account_id": account["id"]}]))[
            "status"
        ]
        == "ok"
    )
    review = dict(
        test=result["revision"], decision="revise", reason="Large drawdown", updated_claim="Wait for better margins"
    )
    feedback = execute(store, idea, RECHECK, review, "user", roots)
    check = feedback["document"]["result"]
    assert "drawdown" in check["flags"]
    assert check["accounts"][0]["total_return"] is None
    assert check["accounts"][0]["paper_version"] == account["versions"][0]["sha256"]
    from src.portfolio.service import PortfolioService

    review_input = dict(research=dict(idea=idea.idea_id, revision=result["revision"], version=b["version"]))
    targets = PortfolioService().review(review_input)["research"]["targets"]
    assert targets[0]["run"] == b["run"] and not targets[0]["eligible"]
    assert check["periods"]["replay"]["fills"] == b["fills"]
    assert research(store, idea)["trials"][0]["revision"] == feedback["revision"]
    with pytest.raises(ValueError, match="check_instrument"):
        valuation(store, idea, Trial(**rule(symbol="MSFT", prior_feedback=feedback["revision"])))
    (get_runs_dir() / b["run"] / "artifacts/equity.csv").write_text("replaced")
    with pytest.raises(ValueError, match="invalid_evidence"):
        execute(store, idea, RECHECK, review, "user", roots)
    assert research(store, idea)["trials"][1]["check"]["error"] == "invalid_evidence"
    with pytest.raises(ValueError, match="version_mismatch"):
        PortfolioService().review(review_input)


def test_no_entries_are_evidence_but_not_decay_observations(store, project, monkeypatch):
    monkeypatch.setattr("src.market_data.fetch_market_data", quotes)
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Monitor", instruments=["AAPL.US"])
    roots = FileRoots.from_config(get_env_config().api)
    test = execute(store, idea, TEST, rule(multiple=5.0), "agent", roots)
    trial = research(store, idea)["trials"][0]
    assert trial["revision"] == test["revision"]
    assert trial["result"]["replay"]["fills"] == 0
    assert trial["check"]["flags"] == ["no_fills"]
    strategy = store.get_idea(trial["result"]["strategy"])
    assert not store._bench_path(strategy).exists()
