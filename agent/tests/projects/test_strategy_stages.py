"""Production backtest, trial, and pre-open versus catch-up decisions."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import runpy
from types import SimpleNamespace

import pandas as pd
import pytest

from src.projects.strategy_stages import stages
from src.reports.verification import verify
from src.research_lab.diagnostics import compare_targets
from src.factors.incremental import compare_increment


def test_roster_increment():
    inputs = dict(
        candidate="local:copy",
        base=["local:old"],
        locked_through="2026-01-02",
        test_start="2026-01-05",
        cost_bps=3,
        membership=[
            dict(day="2026-01-02", known_on="2026-01-01", members=["A", "B"]),
            dict(day="2026-01-06", known_on="2026-01-05", members=["B", "C"]),
        ],
        bars=[
            dict(day=day, symbol=c, open=10, close=10 + i, **{"local:old": i, "local:copy": i})
            for day in ["2026-01-02", "2026-01-05", "2026-01-06"]
            for i, c in enumerate("ABC")
        ],
    )
    data = compare_increment(inputs)
    assert data["duplicate"] == "local:old" and not data["biased"]
    assert data["delta"]["total_return"] == 0
    assert [r["members"] for r in data["coverage"]] == [["A", "B"], ["B", "C"]]
    inputs["bars"].pop()
    assert compare_increment(inputs)["status"] == "insufficient"


def test_prefix_and_start():
    values = pd.DataFrame({"x": [1.0, 1.0, 0.0, -1.0]})
    assert compare_targets(values, values.iloc[:3])["first_change"] is None
    assert compare_targets(values, values.iloc[1:] + 1e-12)["first_change"] is None
    assert compare_targets(values, values.iloc[1:] * -1)["first_flip"]["day"] == "1"


def test_history_maximum_does_not_imply_persistent_difference():
    values = pd.DataFrame({"x": [1.0, 1.0, 0.0, 1.0], "y": [0.0, 1.0, 0.0, 0.0]})
    changed = values.copy()
    changed.loc[1, ["x", "y"]] = 0.0
    changed.loc[3, "x"] += 1e-12
    result = compare_targets(values, changed)
    assert result["max_delta"] == 1.0
    assert result["different_samples"] == 1 and result["samples"] == 4
    assert result["tolerance"] == 1e-10
    assert result["first_change"]["day"] == result["last_change"]["day"] == "1"
    assert result["first_flip"]["day"] == "1"
    same = compare_targets(values, values)
    assert same["different_samples"] == 0 and same["last_change"] is None


def test_request_gaps():
    from src.projects.data_coverage import coverage

    result = coverage(
        dict(
            market="us",
            symbol="AAPL",
            source="local",
            start="2026-01-01",
            end="2026-01-07",
            observed=["2026-01-02", "2026-01-07"],
            fallback="timeout",
            exceptions={"2026-01-05": {"reason": "suspended", "source": "notice"}},
        )
    )
    assert not result["comparable"] and "2026-01-01" in result["closed"]
    assert [g["reason"] for g in result["gaps"]] == ["suspended", "unknown"]


def test_actual_stages(tmp_path, monkeypatch):
    from src.projects.shared import get_store
    from src.tools.backtest_tool import _bench_launch, _bench_inputs, _record_bench_if_declared
    from src.research_lab.service import run
    from src.tools.project_tool import ProjectWriteTool
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from src.paper.binding import prepare
    from src.paper.ledger import Ledger
    from src.paper.prices import Prices
    from src.paper.settle import settle
    from src.paper.calendar import session
    from backtest import runner

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    root = tmp_path / "runs"
    root.mkdir(exist_ok=True)
    s = get_store()
    project = s.create_project("December")
    idea = s.create_idea(project.project_id, kind="strategy", title="Daily exposure", universe="US")
    tests = Path(__file__).parents[1]
    fixture = runpy.run_path(str(tests / "test_research_lab_execution.py"))["saved_run"]
    original = runner.main

    def before(path):
        config = json.loads((path / "config.json").read_text())
        launch = _bench_launch(config)
        inputs = _bench_inputs(path)
        original(path)
        assert (
            _record_bench_if_declared(config, path, success=True, launch=launch, inputs=inputs)["status"] == "recorded"
        )

    monkeypatch.setattr(runner, "main", before)
    r = fixture.__wrapped__(root, monkeypatch, SimpleNamespace(param={"idea_id": idea.idea_id}))
    res = run(
        "walk_forward",
        dict(
            run_dir=str(r),
            candidates=[dict(name="default", parameters={"direction": 1})],
            train_bars=15,
            test_bars=10,
            max_folds=1,
            holdout_bars=5,
            history_audit=True,
        ),
    )
    assert res["status"] == "completed"
    assert res["result"]["history_audit"]["cutoff"]["target_positions.csv"]["max_delta"] == 0
    module = runpy.run_path(str(tests / "test_paper_binding.py"))

    def bars(**kwargs):
        out = {"_provenance": {}}
        for c in kwargs["codes"]:
            frame = pd.DataFrame(
                [
                    dict(date=str(x.date()), open=10, close=11, high=12, low=9, volume=1e6)
                    for x in pd.date_range(kwargs["start_date"], kwargs["end_date"])
                    if session("us", x.date())
                ]
            )
            frame.attrs["adjustment"] = "raw"
            out[c] = frame
            out["_provenance"][c] = {"source": "yfinance"}
        return out

    (tmp_path / "paper").mkdir(exist_ok=True)
    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api), source="user")
    with Ledger.open(tmp_path / "paper/paper.db") as ledger:
        prices = Prices(ledger, bars)
        for kind in ("locked", "catchup"):
            opening = prepare(
                prices,
                r.name,
                module["START"],
                metadata=module["_metadata"],
                report_sha256=hashlib.sha256((r / "run_card.json").read_bytes()).hexdigest(),
            )
            aid = ledger.create(kind, "USD", 1000, module["START"], request_id=kind, opening=opening)
            if kind == "locked":
                settle(ledger, prices, aid, datetime(2026, 12, 7, 22, tzinfo=timezone.utc))
            settle(ledger, prices, aid, module["END"])
            for _ in range(2):
                assert (
                    json.loads(tool.execute(action="link", id=idea.idea_id, runs=[{"paper_account_id": aid}]))["status"]
                    == "ok"
                )
        result = stages(s, idea)
        assert result["missing"] == []
        assert [r["reason"] for r in result["stages"]] == [None, None, None, "late_decision"]
        from src.portfolio.service import PortfolioService
        from src.projects.trained import RunEvidence, _check_run

        backtest = result["stages"][0]
        pin = RunEvidence(**{k: backtest[k] for k in ("run", "version", "report")})
        _check_run(s, idea, pin)
        with pytest.raises(ValueError, match="reselect"):
            _check_run(s, idea, pin.model_copy(update={"report": "changed"}))
        shadow = result["stages"][2]
        checked = PortfolioService().review(dict(research=dict(idea=idea.idea_id, binding=shadow["binding"])))[
            "research"
        ]
        assert checked["decisions"][0]["binding"] == shadow["binding"]
        assert result["stages"][1]["overlaps"]
        package = result["stages"][0]["bundle"]
        assert verify(package)["valid"] and str(tmp_path) not in json.dumps(package)
        from src.projects.thesis_case import write
        from src.projects.strategy_stages import paired
        from src.reports.verification import _digest
        from datetime import timedelta

        assert write(s, idea, dict(schema="verify-report/v1", input=package), "user")["scope"] == "linked_report"
        package["summary"]["metrics"]["total_return"] = 100
        with pytest.raises(ValueError, match="linked report"):
            write(
                s,
                idea,
                dict(schema="verify-report/v1", input=dict(package, sha256=_digest(package["summary"]))),
                "user",
            )
        candidate = s.create_idea(project.project_id, kind="strategy", title="Half size", universe="US")
        second = root / "candidate"
        (second / "code").mkdir(parents=True)
        (second / "code/signal_engine.py").write_text(
            (r / "code/signal_engine.py")
            .read_text()
            .replace("self.direction=direction", "self.direction=0.5*direction")
        )
        config = json.loads((r / "config.json").read_text())
        config["idea_id"] = candidate.idea_id
        (second / "config.json").write_text(json.dumps(config))
        runner.main(second)
        opening = prepare(
            prices,
            second.name,
            module["START"],
            metadata=module["_metadata"],
            report_sha256=hashlib.sha256((second / "run_card.json").read_bytes()).hexdigest(),
        )
        replacement = ledger.create("candidate", "USD", 1000, module["START"], request_id="candidate", opening=opening)
        assert (
            json.loads(tool.execute(action="link", id=candidate.idea_id, runs=[{"paper_account_id": replacement}]))[
                "status"
            ]
            == "ok"
        )
        future = datetime.now(timezone.utc).date() + timedelta(days=2)
        request = dict(
            candidate=candidate.idea_id,
            original=result["stages"][2]["binding"],
            replacement=ledger.account(replacement)["binding_id"],
            start=future.isoformat(),
            end=(future + timedelta(days=10)).isoformat(),
            min_sessions=3,
            margin=0.01,
        )
        locked = write(s, idea, dict(schema="forward-pair/v1", input=request), "user")
        assert paired(s, locked["document"]) == dict(status="pending")
        assert len(locked["document"]["result"]["pins"]) == 2
        with pytest.raises(ValueError):
            verify(package)
        with ledger.transaction() as db:
            assert db.execute("UPDATE fills SET hindsight=1").rowcount == 2
        assert "shadow" in stages(s, idea)["missing"]
    updated = s.update_idea(idea.idea_id, signal_definition="different")
    assert len(stages(s, updated)["missing"]) == 3


def test_paper_formula_and_gaps():
    data = dict(
        universe="SP500",
        candidate="alpha101_101",
        base=["local:signal"],
        cost_bps=3,
        locked_through="2026-01-02",
        test_start="2026-01-05",
        membership=[dict(day="2026-01-02", known_on="2026-01-01", members=["A", "B"])],
        bars=[
            dict(symbol=c, day=d, open=10, high=13, low=9, close=10 + i, **{"local:signal": 1 - i})
            for i, c in enumerate("AB")
            for d in ["2026-01-02", "2026-01-05", "2026-01-06"]
        ],
    )
    formula = "(close - open) / ((high - low) + 0.001)"
    terms = dict(
        universe="SP500",
        published="2025-12-01",
        holding="next_open_to_close",
        cost_bps=3,
        missing="reject",
        benchmark="cash",
        claimed_return=0.1,
        start="2026-01-05",
        end="2026-01-06",
        rule="equal_top_rank",
    )
    data["paper"] = dict(
        terms,
        page=1,
        formula=formula,
        citations={k: 2 for k in terms},
        pages={"1": formula, "2": "\n".join(f"{k} {v}" for k, v in terms.items())},
    )
    report = compare_increment(data)["paper"]
    assert report["formula_match"] and report["strict"]["total_return"] > 0 and not report["alternative"]
    del data["paper"]["citations"]["missing"]
    report = compare_increment(data)["paper"]
    assert report["missing"] == ["missing"] and not report["strict"] and report["alternative"]
    data["bars"] = [r for r in data["bars"] if r["day"] != "2026-01-05"]
    assert compare_increment(data)["status"] == "insufficient"
    data["bars"][0].pop("high")
    data["candidate"] = "unknown"
    assert compare_increment(data)["status"] == "failed"


def test_paired_window_recommendation(monkeypatch):
    from src.projects import strategy_stages as module

    data = dict(start="2025-01-06", end="2025-01-07", min_sessions=2, margin=0.01)
    pins = [dict(idea=k, version=k, attachment=k, definition=k, binding=k) for k in ("a", "b")]
    document = dict(input=data, result=dict(pins=pins))
    store = SimpleNamespace(get_idea=lambda k: k)
    records = {k: dict(version=k, attachment_sha256=k, launch_sha256=k) for k in ("a", "b")}
    monkeypatch.setattr(module, "_linked", lambda store, idea, bid: records[idea])

    def row(ending):
        return dict(
            reason=None,
            start=data["start"],
            end=data["end"],
            currency="USD",
            trace=[
                dict(day=day, fee_schedule="engine", external_flow=False, nav=nav)
                for day, nav in [(data["start"], 100), (data["end"], ending)]
            ],
        )

    a, b = row(102), row(104)
    monkeypatch.setattr(module, "_shadow", lambda record: a if record["version"] == "a" else b)
    assert module.paired(store, document)["status"] == "review"
    b["trace"][-1]["nav"] = 101
    assert module.paired(store, document)["status"] == "retain"
    b["trace"][-1]["fee_schedule"] = "other"
    assert module.paired(store, document)["status"] == "incompatible"
    b["trace"].pop()
    assert module.paired(store, document)["status"] == "insufficient"
    records["b"]["version"] = "changed"
    assert module.paired(store, document)["status"] == "version_changed"


@pytest.mark.parametrize("signal", ["future", "recursive", "rolling"])
def test_sandbox_boundaries(tmp_path, monkeypatch, signal):
    from backtest import runner
    from src.research_lab.service import run

    fixture = runpy.run_path(str(Path(__file__).parents[1] / "test_research_lab_execution.py"))["saved_run"]
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    root = tmp_path / "runs"
    root.mkdir()
    expressions = {
        "future": "frame.close.shift(-1).fillna(1000) < frame.close",
        "recursive": "frame.close > frame.close.ewm(span=20, adjust=False).mean()",
        "rolling": "frame.close > frame.close.rolling(3).mean()",
    }
    original = runner.main

    def start(path):
        engine = path / "code/signal_engine.py"
        engine.write_text(
            engine.read_text().replace(
                "pd.Series(self.direction, index=frame.index)", "(" + expressions[signal] + ").astype(float)"
            )
        )
        original(path)

    monkeypatch.setattr(runner, "main", start)
    source = fixture.__wrapped__(root, monkeypatch, SimpleNamespace())
    result = run(
        "walk_forward",
        dict(
            run_dir=str(source),
            candidates=[dict(name="default", parameters={"direction": 1})],
            train_bars=15,
            test_bars=10,
            max_folds=1,
            holdout_bars=5,
            history_audit=True,
        ),
    )
    assert result["status"] == "completed", str(result)[-900:]
    record = result["result"]["history_audit"]
    assert not record["cutoff"]["target_positions.csv"]["first_change"]
    assert bool(record["cutoff"]["raw_signals.csv"]["first_change"]) == (signal == "future")
    if signal == "recursive":
        assert record["later_start"]["target_positions.csv"]["after_first_bar"]["first_change"]
    if signal == "rolling":
        assert not record["later_start"]["target_positions.csv"]["after_five_bars"]["first_change"]


def test_share_classes_and_chunked_panel(store, project):
    from src.projects.thesis_case import write
    from src.projects.store import ProjectRefused

    symbols = [f"S{i}" for i in range(503)]
    days = ["2026-01-02", "2026-01-05", "2026-01-06"]
    idea = store.create_idea(project.project_id, kind="factor", title="Index", universe="SP500")
    data = dict(
        universe="SP500",
        candidate="local:copy",
        base=["local:signal"],
        locked_through=days[0],
        test_start=days[1],
        cost_bps=3,
        membership=[dict(day=days[0], known_on="2026-01-01", members=symbols)],
        bars=[
            dict(day=d, symbol=c, open=10, close=10 + i % 4, **{"local:signal": i, "local:copy": i})
            for d in days
            for i, c in enumerate(symbols)
        ],
    )
    spec = dict(schema="factor-increment/v1", input=data)
    saved = write(store, idea, spec, "user")["document"]
    assert len(saved["input"]["bar_revisions"]) == 2
    assert saved["result"]["duplicate"] == "local:signal"
    assert all(r["coverage"] == 1 and len(r["members"]) == 503 for r in saved["result"]["coverage"])
    assert write(store, idea, dict(spec, input=saved["input"]), "user")["document"]["result"] == saved["result"]
    data["bars"][0]["open"] = 4111111111111111
    with pytest.raises(ProjectRefused):
        write(store, idea, spec, "user")


def test_personal_explanation(tmp_path):
    from src.paper.ledger import Ledger
    from src.paper.personal import plan
    from src.projects.forward import _explain

    model = dict(rate=1, cap=1, weight=0.4, universe={"A": "", "B": ""})
    config = json.dumps(dict(signal_parameters=dict(model=model)))
    account = dict(id="demo", binding_id="binding", strategy_config=config)
    with Ledger.open(tmp_path / "ledger.db") as ledger:
        for hits in ([], ["B", "A"]):
            obs = dict(pool=["A", "B"], ranked=hits, input_through="2026-01-02")
            weights, state, pool = plan(ledger, account, datetime(2026, 1, 5).date(), obs)
            event = dict(code="personal_plan", weights=weights, eligible=pool, cap=1, tokens=state["tokens"])
            day = dict(targets=dict(observation=obs), orders=[], constraints=[event])
            _explain(day)
            assert day["action"] == ("limited" if hits else "no_match")
            assert day["input_through"] == "2026-01-02"
        assert day["limits"] == {"A": "entry_limit"} and day["weights"]["B"] == 0.4
        day["orders"] = [dict(symbol="B", qty=1, filled=None)]
        _explain(day)
        assert day["action"] == "unfilled"
        day["constraints"].append(dict(code="capacity", symbol="B", requested=3, allowed=1))
        day["orders"][0]["filled"] = 1
        _explain(day)
        assert day["action"] == "filled" and day["limits"]["B"] == "volume_limit"
