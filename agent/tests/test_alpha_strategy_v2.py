"""Regression cases at the Alpha Zoo / execution boundary."""

import ast
import importlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.factors import bench_runner_strict as strict
from src.factors.registry import get_default_registry


@pytest.mark.parametrize("horizon", [1, 5])
def test_future_labels_never_change_train_statistics(monkeypatch, horizon):
    registry = get_default_registry()
    aid = "alpha101_012"
    monkeypatch.setattr(registry, "list", lambda **kwargs: [aid])
    rng = np.random.default_rng(420)
    dates = pd.bdate_range("2025-01-01", periods=61)
    close = pd.DataFrame(100 + rng.normal(size=(61, 10)).cumsum(0), index=dates)
    volume = pd.DataFrame(rng.integers(1000, 5000, size=close.shape), index=dates)
    factor = registry.compute(aid, {"close": close, "volume": volume})
    values = []
    for direction in (1, -1):
        changed = close.copy()
        changed.iloc[30 + horizon] = close.iloc[30] * (1 + direction * factor.iloc[30] * 0.01)
        monkeypatch.setattr(strict, "_load_universe_panel", lambda *args: {"close": changed, "volume": volume})
        result = strict.run_bench_strict(
            "alpha101",
            "sp500",
            "2025-2025",
            random_control=True,
            training_cutoff=str(dates[30].date()),
            horizon=horizon,
            registry=registry,
        )
        assert result["top5_by_alpha_t_train"][0]["alpha_t_train"] == result["rows"][0]["alpha_t_train"]
        values.append(result["rows"][0])
    assert values[0]["alpha_t_train"] == values[1]["alpha_t_train"]
    assert values[0]["ic_count_train"] == (29 if horizon == 1 else 5)
    assert values[0]["alpha_t_test"] != values[1]["alpha_t_test"]


def test_skill_example_and_invalid_id():
    module = importlib.import_module("src.skills.multi-factor.zoo_signal_engine")
    skill = Path(module.__file__).with_name("SKILL.md").read_text()
    sample = next(s for s in skill.splitlines() if s.startswith("alpha_ids = "))
    ids = ast.literal_eval(sample.split("=", 1)[1])
    assert set(ids) <= set(get_default_registry().list())
    with pytest.raises((ValueError, KeyError), match="unknown_factor"):
        module.ZooSignalEngine.from_zoo(["unknown_factor"]).compute_signal({"close": pd.DataFrame([[1]])})


@pytest.fixture
def local_universe(tmp_path, monkeypatch):
    from src.paper.calendar import session
    from src.projects import shared

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path / "runtime"))
    monkeypatch.delenv("API_AUTH_KEY", raising=False)
    shared.reset()
    # LocalLoader may have been imported before this fixture changed HOME.
    from backtest.loaders import local_loader
    bridge = tmp_path / ".vibe-trading/data-bridge"
    monkeypatch.setattr(local_loader, "_CONFIG_PATH", bridge / "config.yaml")
    bridge.mkdir(exist_ok=True, parents=True)
    codes = ["AAPL.US", "MSFT.US", "NVDA.US", "GOOG.US", "META.US", "AMZN.US"]
    rng = np.random.default_rng(117)
    days = [d for d in pd.bdate_range("2026-01-02", "2026-04-01") if session("us", d.date())]
    sources, frames = [], {}
    for c in codes:
        p = 100 + rng.normal(size=len(days)).cumsum()
        path = tmp_path / (c + ".csv")
        frames[c] = pd.DataFrame(
            dict(date=days, open=p, close=p + 0.05, high=p + 1, low=p - 1, volume=rng.integers(1000, 3000, len(days)))
        )
        frames[c].to_csv(path, index=False)
        sources.append(dict(type="csv", symbol=c, path=str(path)))
    (bridge / "config.yaml").write_text(json.dumps(dict(sources=sources)))
    try:
        yield (
            dict(
                codes=codes,
                alpha_ids=["alpha101_012", "alpha101_101"],
                top_n=2,
                source="local",
                start_date="2026-01-02",
                end_date="2026-04-01",
                rebalance="weekly",
                adv_window=5,
                impact_coefficient=0.01,
            ),
            frames,
        )
    finally:
        shared.reset()


def test_alpha_to_project_and_forward_paper(local_universe, tmp_path, capsys):
    from datetime import date, datetime, UTC
    from src.config.accessor import get_env_config
    from src.paper.binding import prepare
    from src.paper.ledger import Ledger
    from src.paper.prices import Instrument, Prices
    from src.paper.settle import settle
    from src.projects.shared import get_store
    from src.tools.backtest_tool import build_alpha_run
    from src.tools.path_utils import FileRoots

    spec, frames = local_universe
    store = get_store()
    project = store.create_project("Alpha", "Does the spread survive costs?")
    idea = store.create_idea(project.project_id, kind="factor", title="spread", universe="equity_us")
    spec["idea_id"] = idea.idea_id
    receipt = json.loads(build_alpha_run(spec, roots=FileRoots.from_config(get_env_config().api)))
    assert receipt["status"] == "ok", receipt
    assert receipt["bench_record"]["status"] == "recorded", receipt["bench_record"]
    run = Path(receipt["run_dir"])
    decisions = [json.loads(s) for s in (run / "artifacts/execution.jsonl").read_text().splitlines()]
    expected = {r["symbol"]: r for r in decisions if r["day"] == "2026-01-12"}
    assert expected and all(0 < r["filled"] < r["requested"] for r in expected.values())

    def fetch(**kwargs):
        reply = {"_provenance": {}}
        for code in kwargs["codes"]:
            frame = frames.get(code, frames["AAPL.US"])
            df = frame[frame.date.between(kwargs["start_date"], kwargs["end_date"])].copy()
            df.attrs["adjustment"] = "raw"
            reply[code] = df
            reply["_provenance"][code] = {"source": "yfinance"}
        return reply

    start = datetime(2026, 1, 9, 22, tzinfo=UTC)
    end = datetime(2026, 1, 12, 22, tzinfo=UTC)
    path = tmp_path / "runtime/paper/paper.db"
    path.parent.mkdir(exist_ok=True)
    with Ledger.open(path) as ledger:
        prices = Prices(ledger, fetch)
        opening = prepare(
            prices,
            run.name,
            start,
            report_sha256=receipt["report_sha256"],
            metadata=lambda s, m, d: Instrument(s, m, "USD", date(1990, 1, 1), False),
        )
        aid = ledger.create("Alpha", "USD", 100000, start, request_id="test", opening=opening, automatic=False)
        result = settle(ledger, prices, aid, end)
        assert result.status == "settled", result
        fills = ledger.connection.execute(
            "SELECT symbol,f.qty,f.price,f.fee FROM fills f JOIN orders o ON f.order_id=o.id"
        ).fetchall()
        assert {r["symbol"] for r in fills} == set(expected)
        for row in fills:
            order = expected[row["symbol"]]
            assert row["qty"] == order["filled"]
            assert float(row["price"]) == pytest.approx(float(order["price"]))
            assert row["fee"] == order["fee"]
        nav = pd.read_csv(run / "artifacts/account.csv", index_col="date").loc["2026-01-12"]
        last = ledger.connection.execute("SELECT * FROM nav ORDER BY date DESC LIMIT 1").fetchone()
        assert float(last["cash_base"]) == nav.cash_base
        assert float(last["nav_base"]) == nav.nav_base

    from cli.commands import project as project_cli
    from cli.commands.parser import build_parser
    from src.projects.scheduled import save_briefing
    from src.research_lab import service
    from src.scheduled_research.models import ScheduledResearchJob
    from src.tools.project_tool import ProjectWriteTool

    study = service.run("cost_sensitivity", {
        "run_dir": run.name, "source_card_sha256": receipt["report_sha256"],
        "scenarios": [{"name": "base"}, {"name": "stress", "extra_slippage_bps": 25}],
    })
    assert study["status"] == "completed", study.get("error")
    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api), store=store)
    linked = json.loads(tool.execute(action="link", id=idea.idea_id, runs=[{"paper_account_id": aid}]))
    assert linked["status"] == "ok", linked
    job = ScheduledResearchJob(id="alpha", prompt="review", schedule="60000", project_id=project.project_id)
    note = save_briefing(job, "alpha-session", "First review", 1_765_000_000_000)
    filed = store.latest_revision(note)
    links = {item["kind"]: item for item in filed.review_links}
    assert set(links) == {"run", "study", "paper"}
    assert links["paper"]["recorded_fills"] == len(fills)
    assert all(item["launch_sha256"] == item["idea_definition_sha256"] for item in links.values())
    store.update_idea(idea.idea_id, source="user", signal_definition="New factor")
    capsys.readouterr()
    assert project_cli.dispatch(build_parser().parse_args(["project", "show", filed.filed_reference])) == 0
    checks = json.loads(capsys.readouterr().out)["review_checks"]
    assert len(checks) == 3
    assert all(row["status"] == "matches" and row["launch_matches"] is False for row in checks.values())


def test_http_to_frozen_capacity_and_walk_forward(local_universe, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.alpha_routes import register_alpha_routes
    from src.research_lab.models import CostRequest, WalkForwardRequest
    from src.research_lab.studies import cost_sensitivity, walk_forward

    app = FastAPI()
    register_alpha_routes(app, lambda: None, lambda: None)
    spec, _ = local_universe
    with TestClient(app) as client:
        assert client.post("/alpha/strategy", json={**spec, "codes": ["AAPL.US", "00700.HK"]}).status_code == 422
        response = client.post("/alpha/strategy", json=spec)
        assert response.status_code == 200, response.text
    receipt = response.json()
    assert "run_dir" not in receipt
    source = dict(
        run_dir=str(tmp_path / "runtime/runs" / receipt["run_id"]), source_card_sha256=receipt["report_sha256"]
    )
    costs = CostRequest(
        **source,
        scenarios=[
            dict(name="base"),
            dict(name="large", initial_cash=1000000),
            dict(name="stress", extra_slippage_bps=25),
        ],
    )
    base, large, stress = cost_sensitivity(costs, tmp_path / "costs", lambda _: None)["rows"]
    assert base["replay"]["identical"]
    assert "replay" not in stress
    assert base["execution"]["fill_ratio"] > large["execution"]["fill_ratio"]
    assert base["execution"]["slippage"] < stress["execution"]["slippage"]
    request = WalkForwardRequest(
        **source,
        candidates=[dict(name="one", parameters={"top_n": 1}), dict(name="two", parameters={"top_n": 2})],
        train_bars=20,
        test_bars=10,
        holdout_bars=8,
        max_folds=1,
        objective="total_return",
    )
    wf = walk_forward(request, tmp_path / "folds", lambda _: None)
    assert wf["oos_bars"] == 10
    assert wf["holdout"]["selection_sha256"]
    assert "without_liquidation" in wf["position_policy"]


@pytest.mark.parametrize("method", ["equal", "explicit", "ic", "icir"])
def test_factor_portfolio_available_at_each_cutoff(local_universe, method):
    from src.factors.portfolio import compute_portfolio
    from src.factors.strategy_run import AlphaStrategyRequest, verify_portfolio

    spec, frames = local_universe
    if method == "explicit":
        spec["weights"] = dict(zip(spec["alpha_ids"], [1, -1], strict=True))
    config, source = AlphaStrategyRequest(**spec, method=method, window=5).compile()
    recipe = config["alpha_portfolio"]
    assert "execution/price_limits.py" in recipe["versions"]
    bars = {c: frame.set_index("date") for c, frame in frames.items()}
    complete = compute_portfolio(bars, recipe, 2, 5)
    prefix = compute_portfolio({k: v.iloc[:35] for k, v in bars.items()}, recipe, 2, 5)
    for k in bars:
        pd.testing.assert_series_equal(complete[0][k].iloc[:35], prefix[0][k])
    for panel in (1, 2):
        pd.testing.assert_frame_equal(complete[panel].iloc[:35], prefix[panel])
    recipe["versions"][spec["alpha_ids"][0]] = "0" * 64
    with pytest.raises(ValueError, match="changed|Changed"):
        verify_portfolio(config, source)


def test_consolidation_is_pinned_as_of_and_fails_closed(tmp_path):
    from hashlib import sha256
    from src.research_lab.consolidation import consolidate
    from src.research_lab.models import Reporting

    path = tmp_path / "artifacts"
    path.mkdir()
    marks = path / "account.csv"
    marks.write_text("date,nav_base,provisional\n2026-01-08,780,0\n2026-01-09,800,0\n")
    card = tmp_path / "run_card.json"
    card.write_text(
        json.dumps(
            {
                "artifacts": [{"path": "artifacts/account.csv", "sha256": sha256(marks.read_bytes()).hexdigest()}],
                "alpha_portfolio": {"codes": ["00700.HK"], "execution": {"model": "paper_daily", "currency": "HKD"}},
            }
        )
    )
    pin = sha256(card.read_bytes()).hexdigest()
    rates = {"2026-01-06": {"HKD": 7.8}, "2026-01-07": {"HKD": 8}, "2026-01-08": {"HKD": 99}}
    reporting = Reporting(base="USD", rates=rates)
    result = consolidate(tmp_path, pin, [], reporting)
    assert result["opening"] == result["closing"] == 100
    assert result["fx_pnl"] == -2.5
    assert result["local_pnl"] == 2.5
    for missing in [{}, {"2025-12-01": {"HKD": 7.8}}, {"2026-01-09": {"HKD": 1}}]:
        with pytest.raises(ValueError, match="stale"):
            consolidate(tmp_path, pin, [], Reporting(base="USD", rates=missing))
    marks.write_text("unverified")
    with pytest.raises(ValueError, match="pinned"):
        consolidate(tmp_path, pin, [], reporting)


def test_dated_membership_and_split_are_causal(local_universe):
    from backtest.action_history import generate_history
    from src.factors.strategy_run import AlphaStrategyRequest

    spec, frames = local_universe
    frames = {c: f.set_index("date") for c, f in frames.items()}
    symbols = spec["codes"]
    stock = symbols[-1]
    calendar = frames[stock].index
    entry, ex = (str(calendar[n].date()) for n in (10, 30))
    history = [
        dict(day=spec["start_date"], known_on=spec["start_date"], members=symbols[:-1]),
        dict(day=entry, known_on=entry, members=symbols),
    ]
    actions = [dict(day=ex, symbol=stock, ratio=2, cash=0.5)]
    cfg, source = AlphaStrategyRequest(**spec, membership=history, actions=actions).compile()
    with pytest.raises(ValueError, match="known"):
        AlphaStrategyRequest(**spec, membership=[dict(history[0], known_on=entry)])
    with pytest.raises(ValueError, match="explicit cash"):
        AlphaStrategyRequest(**spec, actions=[dict(day=ex, symbol=stock, delist=True)])
    namespace = {}
    exec(source, namespace)
    engine = namespace["SignalEngine"](2)
    targets, prices = generate_history(engine, frames, cfg)
    assert (targets[stock].iloc[:10] == 0).all()
    assert engine.scores[stock].iloc[:10].isna().all()
    assert prices[stock].loc[ex, "close"] == pytest.approx(2 * frames[stock].loc[ex, "close"] + 0.5)
    before = namespace["SignalEngine"](2)
    before.generate({c: f.iloc[:30] for c, f in frames.items()})
    pd.testing.assert_frame_equal(before.scores, engine.scores.iloc[:30])


def test_retirement_has_cash_consideration_without_a_fake_fill(local_universe):
    from src.config.accessor import get_env_config
    from src.factors.strategy_run import AlphaStrategyRequest, run_strategy
    from src.tools.path_utils import FileRoots

    spec, frames = local_universe
    stock = spec["codes"][0]
    key = frames[stock].iloc[20]["date"].date().isoformat()
    spec.update(top_n=len(spec["codes"]), max_participation=1, rebalance="daily")
    action = dict(symbol=stock, day=key, cash=0, delist=True)
    result = run_strategy(
        AlphaStrategyRequest(**spec, actions=[action]), roots=FileRoots.from_config(get_env_config().api)
    )
    assert result["status"] == "ok", result
    folder = Path(result["run_dir"]) / "artifacts"
    weights = pd.read_csv(folder / "target_positions.csv", index_col="timestamp")
    assert weights.loc[key, stock] > 0  # Decision from the previous session
    assert (weights.loc[weights.index > key, stock] == 0).all()
    events = [json.loads(row) for row in (folder / "actions.jsonl").read_text().splitlines()]
    assert any(r["code"] == "delist" and r["quantity"] > 0 and float(r["amount"]) == 0 for r in events)
    assert not any(
        r["symbol"] == stock and r["day"] >= key
        for r in map(json.loads, (folder / "execution.jsonl").read_text().splitlines())
    )


def test_shared_settlement_reuses_paper_and_does_not_borrow(local_universe, tmp_path, capsys, monkeypatch):
    from src.config.accessor import get_env_config
    from src.factors.strategy_run import AlphaStrategyRequest, run_strategy
    from src.paper.calendar import session
    from src.research_lab.funding import shared_replay
    from src.research_lab.models import Reporting
    from src.tools.path_utils import FileRoots

    spec, frames = local_universe
    roots = FileRoots.from_config(get_env_config().api)
    spec.update(end_date="2026-02-06", rebalance="daily", max_participation=1)
    us = run_strategy(AlphaStrategyRequest(**spec), roots=roots)
    assert us["status"] == "ok", us
    bridge = tmp_path / ".vibe-trading/data-bridge/config.yaml"
    sources = []
    for i, frame in enumerate(frames.values(), 1):
        code = f"{i:05}.HK"
        path = tmp_path / (code + ".csv")
        # Each market keeps its own actual schedule.
        days = [d for d in pd.bdate_range(spec["start_date"], spec["end_date"]) if session("hk", d.date())]
        frame.iloc[: len(days)].assign(date=days).to_csv(path, index=False)
        sources.append(dict(type="csv", symbol=code, path=str(path)))
    bridge.write_text(json.dumps(dict(sources=sources)))
    codes = [s["symbol"] for s in sources]
    spec.update(codes=codes, hk_lot_sizes=dict.fromkeys(codes, 100))
    # The last HK open earns a dividend on yesterday's holdings. Without
    # payment dates none of these credits can be swept into available USD.
    dividends = [dict(day=spec["end_date"], symbol=s, cash=0.39) for s in codes]
    hk = run_strategy(AlphaStrategyRequest(**spec, actions=dividends), roots=roots)
    assert hk["status"] == "ok", hk
    runs = [(Path(r["run_dir"]), r["report_sha256"]) for r in (us, hk)]
    rates = {str(d.date()): {"HKD": 7.8} for d in pd.date_range(spec["start_date"], spec["end_date"])}
    terms = dict(
        allocations=[0.5, 0.5], fx_spread_bps=5, settlement_sessions={m: {spec["start_date"]: 2} for m in ("us", "hk")}
    )
    policy = Reporting(base="USD", rates=rates, shared_cash=terms)
    result = shared_replay(tmp_path, runs, policy)
    assert result["opening"] == us["metrics"].get("initial_cash", 100000)
    assert result["fills"] > 0 and result["conversions"] > 0 and result["fx_cost"] > 0
    journal = pd.read_csv(tmp_path / "consolidated.csv")
    assert (journal.cash >= 0).all()
    assert journal.unsettled.max() > 0
    assert result["undated_dividend_count"] > 0
    assert result["dividend_receivable_base"] == result["undated_dividend_base"] > 0
    assert journal.iloc[-1].dividend_receivable_base == result["dividend_receivable_base"]
    assert journal.iloc[-1].pending_sales_base == result["pending_sales_base"]
    assert (journal.unsettled - journal.dividend_receivable_base - journal.pending_sales_base).abs().max() < 0.011
    assert json.loads(journal.iloc[-1].units_per_usd) == {"USD": "1", "HKD": "7.8"}
    assert (journal.loc[journal.instant.str[:10] < spec["end_date"], "dividend_receivable_base"] == 0).all()
    assert (journal.released != "[]").any()
    assert (journal.loc[journal.sale_pending > 0, "local_flow"] <= 0).all()
    from src.research_lab import service

    payload = dict(
        paper_id="restart",
        run_dir=us["run_id"],
        source_card_sha256=us["report_sha256"],
        reporting=dict(
            base="USD",
            rates=rates,
            shared_cash=terms,
            accounts=[dict(run_id=hk["run_id"], report_sha256=hk["report_sha256"])],
        ),
    )
    day = journal.loc[journal.sale_pending > 0, "instant"].iloc[0][:10]
    queued = service.create_job("execution", dict(payload, through=day))
    job_root = service.job_root(queued["id"])
    queued.pop("input_hashes")
    queued["request"]["paper_id"] = "unrequested"
    service._write(job_root / "study.json", queued)
    refused = service.execute_job(queued["id"])
    assert refused["status"] == "failed" and "inputs changed" in refused["error"]
    ledger_root = tmp_path / "runtime" / "paper" / "funded"
    assert not (ledger_root / "unrequested.sqlite3").exists()
    assert not (job_root / "report.json").exists()
    partial = service.run("execution", dict(payload, through=day))
    assert (ledger_root / "restart.sqlite3").is_file()
    assert partial["status"] == "completed", partial.get("error")
    assert partial["result"]["pending"]
    for _ in range(2):
        completed = service.run("execution", dict(payload, through=spec["end_date"]))
        assert completed["status"] == "completed", completed.get("error")
        assert completed["result"]["sha256"] == result["sha256"]
        assert completed["result"]["positions"] == result["positions"]
        assert service.review_job(completed["id"], completed["report_sha256"])["source_check"]["status"] == "verified"
    changed = dict(payload["reporting"], rates={day: {"HKD": 8.2}})
    assert service.run("execution", dict(payload, through=spec["end_date"], reporting=changed))["status"] == "failed"
    assert service.run("execution", dict(payload, through=day))["status"] == "failed"
    with pytest.raises(ValueError, match="stale"):
        shared_replay(tmp_path, runs, Reporting(base="USD", rates={}, shared_cash=terms))
    with pytest.raises(ValueError, match="allocations"):
        Reporting(base="USD", rates=rates, shared_cash=dict(terms, allocations=[0.7, 0.6]))
    from src.paper.ledger import Ledger

    # Even a correctly pinned reference may disagree with a recomputation.
    # The transaction must fail before that bad target can fund an order.
    from src.research_lab import funding

    compute = funding.compute_portfolio
    with monkeypatch.context() as patch, Ledger.open(":memory:") as check:
        first_day = pd.Timestamp(journal.instant.iloc[0]).date()
        shared_replay(tmp_path, runs, policy, through=first_day, ledger=check)
        count, last = check.connection.execute("SELECT count(*),max(session_date) FROM strategy_targets").fetchone()
        assert count == ((journal.phase == "open") & (journal.instant.str[:10] == first_day.isoformat())).sum()
        assert last == first_day.isoformat()
        published = (tmp_path / "consolidated.csv").read_bytes()
        decisions = 0

        def changed_weight(frames, *args, **kwargs):
            nonlocal decisions
            result = compute(frames, *args, **kwargs)
            decisions += 1
            if decisions == 1:
                return result  # Let the first new event reach the journal.
            for series in result[0].values():
                series.iloc[-1] = 0.12345
            return result

        patch.setattr(funding, "compute_portfolio", changed_weight)
        with pytest.raises(ValueError, match="Independent Paper weights"):
            shared_replay(tmp_path, runs, policy, ledger=check)
        assert check.connection.execute("SELECT count(*) FROM strategy_targets").fetchone()[0] == count
        assert (tmp_path / "consolidated.csv").read_bytes() == published

    # Rebuild the US pre-trade equity from the last published portfolio NAV
    # and overnight moves. FX is constant in this fixture. Capacity events
    # record the requested amount before liquidity or settled-cash clipping.
    with Ledger.open(":memory:") as book:
        shared_replay(tmp_path, runs, policy, ledger=book)
        targets = pd.read_csv(runs[0][0] / "artifacts/target_positions.csv", index_col=0)
        prices = {s: f.set_index("date") for s, f in frames.items()}
        requested = {}
        for (detail,) in book.connection.execute("SELECT detail FROM events WHERE code='capacity'"):
            event = json.loads(detail)
            requested[event["day"], event["symbol"]] = event["requested"] * (1 if event["side"] == "buy" else -1)
        held = dict.fromkeys(prices, 0)
        previous, changed = None, 0
        for i, row in journal.query("market == 'us' and phase == 'open'").iterrows():
            day = row.instant[:10]
            if previous:
                prior = journal.iloc[i - 1].nav
                opening = prior + sum(held[s] * (p.at[pd.Timestamp(day), "open"] -
                                                  p.at[pd.Timestamp(previous), "close"]) for s, p in prices.items())
                for s, weight in targets.loc[day].items():
                    price = prices[s].at[pd.Timestamp(day), "open"]
                    desired = int(opening * 0.5 * weight / price)
                    assert held[s] + requested.get((day, s), 0) == desired
                    changed += desired != int(prior * 0.5 * weight / price)
            for fill in json.loads(row.fills):
                held[fill["symbol"]] += fill["qty"] * (1 if fill["side"] == "buy" else -1)
            previous = day
        assert changed > 0

        # Resume a sealed pre-split journal without inventing historical FX or amounts.
        from src.research_lab.funding import _checkpoint

        with book.transaction() as db:
            legacy = [(json.dumps(json.loads(raw)[:13]), seq) for seq, raw in db.execute("SELECT seq, entry FROM journal")]
            db.executemany("UPDATE journal SET entry=? WHERE seq=?", legacy)
            db.execute("INSERT OR REPLACE INTO meta VALUES('funding_digest', ?)", (_checkpoint(db),))
        resumed = shared_replay(tmp_path, runs, policy, ledger=book)
        exported = pd.read_csv(tmp_path / "consolidated.csv")
        pd.testing.assert_frame_equal(exported.iloc[:, :13], journal.iloc[:, :13])
        assert exported.iloc[:, 13:].isna().all().all()
        assert resumed["dividend_receivable_base"] == result["dividend_receivable_base"]
        assert resumed["units_per_usd"] == result["units_per_usd"]
        assert [tuple(r) for r in book.connection.execute("SELECT entry, seq FROM journal ORDER BY seq")] == legacy

    for corruption in (
        "UPDATE strategy_targets SET targets='{}'",
        "UPDATE strategy_targets SET version_sha256='broken'",
        "UPDATE strategy_targets SET fee_params='{}'",
        "DELETE FROM journal WHERE seq=1",
        "UPDATE portfolio SET state='{}'",
    ):
        with Ledger.open(":memory:") as book:
            shared_replay(tmp_path, runs, policy, ledger=book, through=pd.Timestamp(day).date())
            with book.transaction() as db:
                db.execute(corruption)
            before = db.total_changes
            with pytest.raises(ValueError, match="integrity mismatch"):
                shared_replay(tmp_path, runs, policy, ledger=book)
            assert db.total_changes == before

    from src.projects.lifecycle import study_evidence

    study_evidence(completed["id"], roots)
    paper_csv = service.consolidated_csv(completed["id"], completed["report_sha256"], 1)
    assert paper_csv.startswith(b"instant,market,phase,")
    assert paper_csv == (service.job_root(completed["id"]) / "consolidated.csv").read_bytes()
    from argparse import Namespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.research_lab_routes import register_research_lab_routes
    from src.research_lab import cli
    from src.tools.research_lab_tool import ResearchLabTool

    app = FastAPI()
    register_research_lab_routes(app, lambda: None, lambda: None)
    client = TestClient(app)
    args = dict(job_id=completed["id"], report_sha256=completed["report_sha256"], accounts_csv=1)
    url = f"/api/research-lab/jobs/{completed['id']}/report"
    params = dict(format="consolidated_csv", scenario=1, report_sha256=completed["report_sha256"])
    assert client.get(url, params=params).content == paper_csv
    capsys.readouterr()
    assert cli.dispatch(Namespace(lab_command="show", **args)) == 0
    assert capsys.readouterr().out.splitlines() == paper_csv.decode().splitlines()
    page = json.loads(ResearchLabTool().execute(action="show", request={**args, "offset": len(journal) - 1}))
    final = dict(zip(page["columns"], page["rows"][0], strict=True))
    assert float(final["dividend_receivable_base"]) == result["dividend_receivable_base"]
    assert json.loads(final["units_per_usd"]) == result["units_per_usd"]
    saved_csv = service.job_root(completed["id"]) / "consolidated.csv"
    altered = paper_csv.replace(b'""HKD"":""7.8""', b'""HKD"":""8.8""', 1)
    assert altered != paper_csv
    saved_csv.write_bytes(altered)
    assert client.get(url, params=params).status_code == 409
    with pytest.raises(ValueError):
        study_evidence(completed["id"], roots)
    saved_csv.write_bytes(paper_csv)
    study_evidence(completed["id"], roots)
    (runs[1][0] / "artifacts/target_positions.csv").write_text("edited")
    with pytest.raises(ValueError, match="Source backtest"):
        study_evidence(completed["id"], roots)
    assert service.review_job(completed["id"])["source_check"]["status"] == "unavailable"
    with pytest.raises(ValueError, match="Unverified"):
        shared_replay(tmp_path, runs, policy)


def test_linked_minutes_recompute_the_opening_order(local_universe):
    pytest.importorskip("nautilus_trader")
    from src.config.accessor import get_env_config
    from src.factors.strategy_run import AlphaStrategyRequest, run_strategy
    from src.paper.calendar import session
    from src.research_lab import service
    from src.tools.path_utils import FileRoots

    spec, _ = local_universe
    spec.update(end_date="2026-02-06", rebalance="daily", max_participation=1)
    us = run_strategy(AlphaStrategyRequest(**spec), roots=FileRoots.from_config(get_env_config().api))
    assert us["status"] == "ok", us
    data = Path(us["run_dir"]) / "artifacts"
    orders = [json.loads(line) for line in (data / "execution.jsonl").read_text().splitlines()]
    sale = next(o for o in orders if o["side"] == "sell" and o["submitted"] > 1)
    day = pd.Timestamp(sale["day"]).date()
    t = int(session("us", day).opens.timestamp()) * 10**9
    request = dict(
        run_dir=us["run_id"],
        source_card_sha256=us["report_sha256"],
        symbol=sale["symbol"][:-3],
        initial_cash=100000,
        kind="equity",
        tick=0.01,
        fee_per_unit=0,
        observations=[dict(at=t, open=50, prior_volume=10000), dict(at=t + 60 * 10**9, open=90, prior_volume=1)],
    )
    job = service.run("execution", request)
    assert job["status"] == "completed", job.get("error")
    journal = job["result"]["batch"]
    assert journal["sizing_equal"] and not journal["fills_equal"]
    assert not journal["prices_equal"]
    assert journal["orders"][0]["requested"] == -sale["submitted"]
    from decimal import Decimal

    comparison = journal["comparison"][0]
    assert comparison["sizing_source"] == "observed_open"
    difference = {k: Decimal(v) for k, v in comparison["price_difference"].items()}
    assert difference["open_change"] == 90 - Decimal(sale["open"])
    assert difference["fill_change"] == (
        difference["open_change"] + difference["minute_execution"] - difference["daily_execution"]
    )
    assert journal["position"] == journal["opening_position"] - 1
    assert journal["fills"][0]["at"] == str(t + 60 * 10**9)
    # Giving the independent planner a different auction price must be
    # observable even though the daily journal and the post-open bar are fixed.
    buy = next(o for o in orders if o["side"] == "buy" and o["submitted"] > 10)
    start = int(session("us", pd.Timestamp(buy["day"]).date()).opens.timestamp()) * 10**9
    changed = dict(request, symbol=buy["symbol"][:-3], observations=[
        dict(at=start, open=float(buy["open"]) * 2, prior_volume=10000),
        dict(at=start + 60 * 10**9, open=90, prior_volume=10000),
    ])
    second = service.run("execution", changed)
    assert second["status"] == "completed", second.get("error")
    assert not second["result"]["batch"]["sizing_equal"]
    request["observations"].pop()
    assert service.run("execution", request)["status"] == "failed"


def test_missing_common_session_is_not_a_holiday(local_universe):
    from backtest.action_history import validate_sessions
    from src.factors.strategy_run import AlphaStrategyRequest

    spec, frames = local_universe
    config, _ = AlphaStrategyRequest(**spec).compile()
    data = {s: f.set_index("date") for s, f in frames.items()}
    validate_sessions(config, data)
    for index in (0, 10, -1):
        bad = {s: f.drop(f.index[index]) for s, f in data.items()}
        with pytest.raises(ValueError, match="Missing market session"):
            validate_sessions(config, bad)


def test_prefix_execution_matches_paper_despite_full_sample_statistics():
    from backtest.signal_timing import causal_daily_signals
    from src.paper.matching.strategy_api import StrategyExecutor

    class SignalEngine:
        def generate(self, data_map):
            f = data_map["AAPL.US"]
            return {"AAPL.US": (f.close > f.close.mean()).astype(float)}

    dates = pd.bdate_range("2024-05-01", periods=5)
    frame = pd.DataFrame({"close": [10, 11, 12, 9, 300]}, index=dates)
    symbol = "AAPL.US"
    actual = causal_daily_signals(SignalEngine(), {symbol: frame})[symbol]
    for i in range(1, len(frame)):
        paper = StrategyExecutor(SignalEngine, orders=False).execute(
            dates[i].date().isoformat(), {symbol: frame.iloc[:i]}
        )
        assert actual.iloc[i - 1] == paper[symbol]
    assert actual.iloc[1] == 1 and SignalEngine().generate({symbol: frame})[symbol].iloc[1] == 0


def test_technical_skill_uses_tool_wilder_rsi():
    from src.quantlib.indicators import compute_rsi
    from src.tools.technical_indicator_tool import _compute_rsi

    from backtest.runner import _load_module_from_file

    path = Path(__file__).parents[1] / "src/skills/technical-basic/example_signal_engine.py"
    example = _load_module_from_file(path, "signal_engine")
    assert example.compute_rsi is compute_rsi
    series = pd.Series([10, 11, 9, 14, 15, 8, 10, 13, 7, 19, 20, 9, 10, 14, 11, 15])
    assert example.compute_rsi(series).iloc[-1] == _compute_rsi(series)


def test_unsettled_dividends_distinguish_pending_from_missing_dates():
    import sqlite3
    from datetime import UTC, datetime

    from decimal import Decimal
    from src.research_lab.funding import _closing_dividends

    db = sqlite3.connect(":memory:")
    try:
        db.executescript("""
            CREATE TABLE fx_rates(currency,day,rate);
            INSERT INTO fx_rates VALUES('HKD','2024-06-10','7.8'),('HKD','2024-06-12','8');
            CREATE TABLE dividend_dates(symbol,ex_date,pay_date);
            INSERT INTO dividend_dates VALUES('A','2024-06-10','2024-07-01');
            CREATE TABLE dividend_receivables(symbol,ex_date,currency,amount,pay_date);
            INSERT INTO dividend_receivables VALUES
                ('A','2024-06-10','HKD','78',NULL),
                ('B','2024-06-10','HKD','39',NULL),
                ('C','2024-06-10','USD','3','2024-06-28');
        """)
        at = datetime(2024, 6, 12, 20, tzinfo=UTC)
        assert _closing_dividends(db, "USD", {"USD", "HKD"}, at) == {
            "pending_sales_base": 0,
            "quote_date": "2024-06-10",
            "units_per_usd": {"USD": "1", "HKD": "7.8"},
            "dividend_receivable_base": 18,
            "undated_dividend_base": 5,
            "undated_dividend_count": 1,
        }
        with pytest.raises(ValueError, match="Unreconciled"):
            _closing_dividends(db, "USD", {"USD", "HKD"}, at, unsettled=Decimal("19"))
    finally:
        db.close()


def test_independent_actions_cover_both_sides_and_pin_source(local_universe):
    from src.factors.strategy_run import AlphaStrategyRequest, verify_portfolio

    spec, _ = local_universe
    event = dict(symbol=spec["codes"][0], day="2026-01-12", cash="0.25", pay_date="2026-01-26")
    ref = dict(source="exchange bulletins", source_sha256="1"*64, codes=spec["codes"],
               start=spec["start_date"], end=spec["end_date"], actions=[event])

    def compile_with(primary, **changes):
        return AlphaStrategyRequest(**spec, actions=primary, action_reference={**ref, **changes}).compile()

    config, source = compile_with([dict(event, pay_date=None)])
    assert config["corporate_actions"][0]["pay_date"] == event["pay_date"]
    verify_portfolio(config, source)
    config["corporate_actions"][0]["pay_date"] = None
    with pytest.raises(ValueError, match="Independent action mismatch"):
        verify_portfolio(config, source)
    config["corporate_actions"][0]["pay_date"] = event["pay_date"]
    config["action_reference"]["source_sha256"] = "2"*64
    with pytest.raises(ValueError, match="Changed independent"):
        verify_portfolio(config, source)
    for primary in ([], [dict(event, cash=1)], [dict(event, pay_date="2026-01-27")]):
        with pytest.raises(ValueError, match="Independent action mismatch"):
            compile_with(primary)
    with pytest.raises(ValueError, match="Independent action mismatch"):
        compile_with([event], actions=[])
    with pytest.raises(ValueError, match="Invalid or duplicate reference action"):
        compile_with([event], start="2026-01-13")
    for change in (dict(source="local"), dict(codes=spec["codes"][:-1]), dict(start="2026-01-06")):
        with pytest.raises(ValueError, match="independent action reference"):
            compile_with([event], **change)


def test_independent_paper_events_compare_only_effective_sessions(tmp_path):
    from datetime import date
    from src.paper.corporate import require_actions
    from src.paper.ledger import Ledger

    reference = dict(start="2026-01-05", end="2026-01-30", codes=["AAPL.US"],
                     actions=[dict(symbol="AAPL.US", day="2026-01-06", pay_date="2026-01-15")])
    config = dict(start_date=reference["start"], action_reference=reference)
    with Ledger.open(tmp_path / "ledger.db") as ledger:
        db = ledger.connection
        require_actions(db, config, date(2026, 1, 5))
        with pytest.raises(ValueError, match="corporate_action_mismatch"):
            require_actions(db, config, date(2026, 1, 6))
        for day in ("2026-01-06", "2026-01-07"):
            db.execute("INSERT INTO corporate_events VALUES ('AAPL.US',?,'1','1','test',?)", (day, day))
        require_actions(db, config, date(2026, 1, 6))
        with pytest.raises(ValueError, match="2026-01-07"):
            require_actions(db, config, date(2026, 1, 7))
        db.execute("INSERT INTO dividend_dates VALUES ('AAPL.US','2026-01-06','2026-01-07')")
        with pytest.raises(ValueError, match="2026-01-06"):
            require_actions(db, config, date(2026, 1, 6))


def test_multi_account_study_rechecks_every_report_in_lab_and_projects(local_universe, capsys):
    from argparse import Namespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.project_routes import register_project_routes
    from src.api.research_lab_routes import register_research_lab_routes
    from src.config.accessor import get_env_config
    from src.factors.strategy_run import AlphaStrategyRequest, run_strategy
    from src.projects.scheduled import save_briefing
    from src.projects.shared import get_store
    from src.research_lab import cli, service
    from src.scheduled_research.models import ScheduledResearchJob
    from src.tools.path_utils import FileRoots
    from src.tools.research_lab_tool import ResearchLabTool

    spec, _ = local_universe
    roots = FileRoots.from_config(get_env_config().api)
    spec.update(end_date="2026-02-06", rebalance="daily")
    primary, other = [run_strategy(AlphaStrategyRequest(**dict(spec, top_n=n)), roots=roots) for n in (1, 2)]
    assert primary["status"] == other["status"] == "ok"
    payload = dict(run_dir=primary["run_id"], source_card_sha256=primary["report_sha256"],
                   scenarios=[{"name": "base"}, {"name": "stress", "extra_slippage_bps": 10}],
                   reporting=dict(base="USD", rates={}, accounts=[
                       {"run_id": other["run_id"], "report_sha256": other["report_sha256"]},
                   ]))
    study = service.run("cost_sensitivity", payload)
    assert study["status"] == "completed", study.get("error")
    app = FastAPI()
    register_research_lab_routes(app, lambda: None, lambda: None)
    register_project_routes(app, lambda: None, lambda: None)
    client = TestClient(app)
    pid = get_store().create_project("Multi-account", "Can we reproduce both balances?").project_id
    identifier, digest = study["id"], study["report_sha256"]
    link = {"id": pid, "runs": [{"study_id": identifier, "report_sha256": digest}]}
    response = client.post("/api/projects/links", json=link)
    assert response.is_success, response.text
    job = ScheduledResearchJob(id="costs", prompt="review", schedule="60000", project_id=pid)
    note = save_briefing(job, "cost-review", "Cost study review", 1_765_000_000_000)

    def review():
        detail = client.get(f"/api/projects/notes/{note}").json()
        entry, = detail["note"]["review_links"]
        return detail["review_checks"][entry["edge_id"]]["status"]

    assert review() == "matches"
    url = f"/api/research-lab/jobs/{identifier}"
    archived = client.get(url + "/report", params={"report_sha256": digest}).content
    assert json.loads(archived)["rows"][0]["consolidated"]
    params = {"format": "consolidated_csv", "scenario": 1, "report_sha256": digest}
    expected = service.job_root(identifier) / "trials/cost-0/consolidated.csv"
    data = expected.read_bytes()
    assert data.startswith(b"as_of_utc,quote_date,base,nav,")
    assert client.get(url + "/report", params=params).content == data
    stress = client.get(url + "/report", params=params | {"scenario": 2})
    assert stress.content == (service.job_root(identifier) / "trials/cost-1/consolidated.csv").read_bytes()
    assert stress.content != data
    for changes in (dict(scenario=3), dict(report_sha256=""), dict(report_sha256="f" * 64)):
        assert client.get(url + "/report", params=params | changes).is_error
    args = Namespace(lab_command="show", job_id=identifier, report_sha256=digest, accounts_csv=1)
    capsys.readouterr()
    assert cli.dispatch(args) == 0
    assert capsys.readouterr().out.splitlines() == data.decode().splitlines()
    request = dict(job_id=identifier, report_sha256=digest, accounts_csv=1, offset=1)
    page = json.loads(ResearchLabTool().execute(action="show", request=request))
    assert page["columns"][3] == "nav"
    assert page["rows"][0][0] == data.decode().splitlines()[2].split(",")[0]
    expected.write_bytes(data + b"changed")
    assert client.get(url + "/report", params=params).status_code == 409
    expected.write_bytes(data)
    secondary = Path(other["run_dir"]) / "artifacts/account.csv"
    original = secondary.read_bytes()
    queued = service.create_job("cost_sensitivity", payload)
    secondary.write_bytes(original + b"\n")
    assert service.execute_job(queued["id"])["status"] == "failed"
    assert not (service.job_root(queued["id"]) / "trials").exists()
    assert review() == "unavailable"
    assert client.get(url + "/report", params=params).status_code == 409
    assert cli.dispatch(args) == 2
    assert not capsys.readouterr().out
    assert json.loads(ResearchLabTool().execute(action="show", request=request))["status"] == "error"
    assert client.post("/api/projects/links", json=link).is_error
    changed = client.get(url).json()
    assert changed["source_check"]["status"] == "unavailable"
    assert changed["evidence_check"]["status"] == "verified"
    assert client.get(url + "/report", params={"report_sha256": digest}).content == archived
    assert json.loads(ResearchLabTool().execute(action="show", request={"job_id": identifier}))["source_check"]["status"] == "unavailable"
    capsys.readouterr()
    assert cli.dispatch(Namespace(lab_command="show", job_id=identifier)) == 2
    assert json.loads(capsys.readouterr().out)["source_check"]["status"] == "unavailable"
    with pytest.raises(ValueError, match="Source backtest"):
        service.review_job(identifier, digest)
    secondary.write_bytes(original)
    assert review() == "matches"
    files = sum(1 + len(json.loads((Path(run["run_dir"]) / "run_card.json").read_bytes())["artifacts"])
                for run in (primary, other))
    assert service.review_job(identifier, digest)["source_check"] == {"status": "verified", "checked_files": files}


def test_python_cash_uses_native_ledger_and_action_cutoff(local_universe):
    from hashlib import sha256
    from backtest import runner
    from src.config.paths import get_runs_dir
    from src.paper.strategy import load_run

    spec, frames = local_universe
    run = get_runs_dir() / "python-cash"
    (run / "code").mkdir(parents=True)
    source = """class SignalEngine:
    def generate(self, history):
        return {s: (f.open < 75).astype(float) * .2 for s, f in history.items()}
"""
    (run / "code/signal_engine.py").write_text(source)
    codes = spec["codes"][:2]
    day = "2026-01-13"
    for code in codes:
        frame = frames[code]
        frame.loc[frame.date >= day, ["open", "high", "low", "close"]] /= 2
        frame.to_csv(run.parents[2] / (code + ".csv"), index=False)
    config = dict(
        source="local", codes=codes, start_date=spec["start_date"], end_date="2026-01-16",
        initial_cash=100000, engine="daily", interval="1D", position_adjustment="rebalance",
        cash_execution=dict(rebalance="daily", adv_window=5, max_participation=.01),
        corporate_actions=[dict(symbol=s, day=day, ratio=2) for s in codes],
        warmup_bars=5, commission_min=1., commission_per_share=.005,
    )
    (run / "config.json").write_text(json.dumps(config))
    runner.main(run)
    card = (run / "run_card.json").read_bytes()
    execution = json.loads(card)["cash_execution"]
    assert execution["model"] == "paper_daily" and execution["terminal"] == "mark_to_market"
    assert execution["fees"] > 0
    bound = load_run(run.name, report_sha256=sha256(card).hexdigest())
    assert bound.config["cash_execution"] == execution["policy"]
    assert "_strategy_runtime" in bound.config and bound.interface == "generate"
    rows = [json.loads(s) for s in (run / "artifacts/execution.jsonl").read_text().splitlines()]
    assert rows and min(r["day"] for r in rows) == "2026-01-14"
    assert all(0 < r["filled"] <= r["allowed"] < r["requested"] for r in rows)
    assert all(r["side"] == "buy" and r["fee"] == "1.00" for r in rows)

    from src.research_lab import service
    from src.research_lab.consolidation import _account
    from src.research_lab.target_tape import _resize

    pin = sha256(card).hexdigest()
    assert _account(run, pin)[:2] == ("us", "USD")
    first = pd.Timestamp(execution_day := rows[0]["day"]).date()
    order = next(r for r in rows if r["day"] == execution_day and r["symbol"] == codes[0])
    sized = _resize(run, pin, codes[0], {first: None})
    assert sized[first] == order["submitted"]
    # An observed auction above 75 changes today's sizing only. Reusing it
    # for tomorrow's Python signal would disagree with the pinned history.
    later = pd.Timestamp("2026-01-15").date()
    projected = _resize(run, pin, codes[0], {first: 1000, later: None})
    assert projected[first] < sized[first] and projected[later] > projected[first]
    study = service.run("cost_sensitivity", {
        "run_dir": run.name, "source_card_sha256": pin, "scenarios": [{"name": "base"}, {"name":"smaller","initial_cash":1000}],
    })
    assert study["status"] == "completed", study.get("error")
    assert study["result"]["rows"][0]["replay"]["identical"]
    assert study["result"]["rows"][1]["capacity"]["status"] == "clear"
    capacity = study["result"]["rows"][0]["capacity"]
    assert capacity["status"] == "limited" and capacity["first"] == rows[0]
    (run / "config.json").write_text(json.dumps(dict(config, initial_cash=1)))
    with pytest.raises(ValueError, match="configuration"):
        _account(run, pin)



@pytest.mark.parametrize("change", [
    {"warmup_bars": 1}, {"source": "yfinance"}, {"leverage": 2},
    {"cash_execution": {"adv_window": 2, "max_participation": 2}},
    {"codes": ["AAPL.US", "00700.HK"]},
    {"corporate_actions": [{"symbol": "INVALID", "day": "2026-01-12", "cash": 1}]},
])
def test_python_cash_rejects_incompatible_inputs(change):
    from backtest.paper_replay import prepare_python_cash

    cfg = dict(source="local", codes=["AAPL.US"], initial_cash=100000, warmup_bars=5,
               start_date="2026-01-02", end_date="2026-02-01", cash_execution={"adv_window": 5})
    with pytest.raises(ValueError):
        prepare_python_cash({**cfg, **change}, "class SignalEngine:\n    def generate(self, data): return {}")


def test_cash_slippage_and_action_settings_are_never_silently_ignored():
    from backtest.paper_replay import prepare_python_cash
    from backtest.runner import BacktestConfigSchema, _unrecognized_config_warning

    source = "class SignalEngine:\n    def generate(self, data): return {}"
    cfg = dict(source="local", codes=["AAPL.US"], initial_cash=100000, warmup_bars=5,
               start_date="2026-01-02", end_date="2026-02-01", slippage_us=.0012)
    assert not _unrecognized_config_warning(dict(cfg, commission_per_share=.005, commission_min=1))
    with pytest.raises(ValueError, match="cash_execution"):
        BacktestConfigSchema.model_validate(dict(cfg, corporate_actions=[dict(symbol="AAPL.US", ratio=2)]))
    cfg["cash_execution"] = {"adv_window": 5}
    prepare_python_cash(cfg, source)
    assert cfg["cash_execution"]["slippage_bps"] == 12
    with pytest.raises(ValueError, match="conflicts"):
        prepare_python_cash(dict(cfg, slippage_us=0), source)


def test_alpha_strategy_cli_reaches_spec_validation(capsys):
    from argparse import Namespace
    from src.factors.cli_handlers import dispatch

    assert dispatch(Namespace(alpha_command="strategy", spec="{}")) == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "error"
    assert "alpha_ids" in receipt["error"]
