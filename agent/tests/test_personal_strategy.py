"""Deterministic imitation and temporal leakage tests."""

import numpy as np
import pandas as pd
import pytest

from src.paper.calendar import session
from src.personal.learner import evaluate, fit
from src.personal.study import reconstruct
from src.personal.validation import learn


def world(random=False, seed=27):
    rng = np.random.default_rng(seed)
    dates = pd.DatetimeIndex(
        [d for d in pd.bdate_range("2021-01-04", "2025-12-31") if session("us", d.date())]
    )
    frames = {}
    records = []
    for symbol in [
        "AAPL.US",
        "AMD.US",
        "NVDA.US",
        "MSFT.US",
        "INTC.US",
        "TSLA.US",
        "META.US",
        "AMZN.US",
        "SPY.US",
    ]:
        returns = rng.normal(0, 0.012, len(dates))
        close = 40 * (1 + returns).cumprod()
        prices = np.roll(close, 1)
        frames[symbol] = pd.DataFrame(
            dict(
                open=prices,
                close=close,
                high=np.maximum(prices, close),
                low=np.minimum(prices, close),
                volume=rng.integers(1000, 3000, len(dates)),
            ),
            index=dates,
        )
        if symbol == "SPY.US":
            continue
        entry = None
        for i in range(265, len(dates)):
            if entry is not None:
                if i - entry < 4:
                    continue
                side, entry = "sell", None
            elif i == 265 or (rng.random() < 0.05 if random else returns[i - 1] < -0.02):
                side, entry = "buy", i
            else:
                continue
            records.append(
                dict(symbol=symbol, when=dates[i].isoformat(), side=side, qty=100, price=prices[i], fee=1)
            )
    return sorted(records, key=lambda r: r["when"]), frames


@pytest.fixture(scope="module")
def study():
    return reconstruct(*world(), 100000)


def test_two_splits_and_filled_frequency(study):
    result = learn(study)
    assert result["accepted"], result["quarters"]
    assert result["model"]["hold"] == 4
    assert all(q["actual"] >= 15 and q["p"] < 0.01 for q in result["quarters"])


def test_no_signal_no_model():
    result = learn(reconstruct(*world(True), 100000))
    assert not result["accepted"] and result["model"] is None


def test_held_out_prices_cannot_change_parameters(study):
    model, start = fit(study, len(study.dates))
    records, frames = world()
    frames["AAPL.US"].loc[study.dates[start] :, "close"] *= 2
    other = reconstruct(records, frames, 100000)
    assert fit(other, len(other.dates))[0] == model


def test_saturated_pool_cannot_pass():
    actual = [(i, c) for i in range(8) for c in ("A", "B")]
    buckets = [(i, ["A", "B"], ["A", "B"]) for i in range(8)]
    result = evaluate(actual, buckets)
    assert result["p"] == 1 and result["matched"] == 16 and not result["passed"]


def test_canonical_backtest_binds_and_does_not_change_original(study, tmp_path, monkeypatch):
    from src.personal.experiment import experiment
    from src.paper.strategy import load_run
    from src.paper.personal import SOURCE

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    model, valid = fit(study, len(study.dates))
    first = study.dates[valid].date().isoformat()
    report = experiment(
        model, study.frames, first, study.dates[-1].date().isoformat(), 100000, robustness=True
    )
    assert "total_return" in report["metrics"]
    assert len(report["variants"]) == 2
    assert load_run(report["run_id"]).source == SOURCE
    assert load_run(report["run_id"]).config["signal_parameters"]["model"] == model


def test_explicit_transfer_to_hk_uses_local_sessions_and_preserves_model(study, tmp_path, monkeypatch):
    from src.personal.experiment import experiment
    from src.paper.strategy import load_run

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    model, valid = fit(study, len(study.dates))
    first = study.dates[valid].date().isoformat()
    end = study.dates[-1].date().isoformat()
    idx = pd.DatetimeIndex([d for d in pd.bdate_range("2022-01-01", end) if session("hk", d.date())])
    frames = {}
    for c, s in zip(["00700.HK", "00005.HK", "02800.HK"], ["AAPL.US", "MSFT.US", "SPY.US"]):
        frames[c] = study.frames[s].iloc[-len(idx) :].copy().set_axis(idx)
    with pytest.raises(ValueError, match="hk_lot_sizes_required"):
        experiment(model, frames, first, end, 1000000, target=["00700.HK", "00005.HK"])
    report = experiment(
        model,
        frames,
        first,
        end,
        1000000,
        target=["00700.HK", "00005.HK"],
        hk_lot_sizes={"00700.HK": 100, "00005.HK": 400},
    )
    assert report["derived"] and report["market"] == "hk"
    assert report["sessions"] == len(idx[idx >= first])
    assert model["benchmark"] == "SPY.US"
    assert load_run(report["run_id"]).config["benchmark"] == "02800.HK"
    assert (tmp_path / "runs" / report["run_id"] / "artifacts/fills.jsonl").read_text().strip()
    with pytest.raises(ValueError, match="single_market"):
        experiment(model, frames, first, end, 1000000, target=["00700.HK", "MSFT.US"])


def test_forward_shadow_is_independent_and_cashflows_are_applied_once(study, tmp_path, monkeypatch):
    from datetime import datetime, UTC
    from src.personal.store import save, store, get_study
    from src.personal.comparison import track, compare
    from src.paper.ledger import Ledger
    from src.paper.prices import Instrument, Prices, Bar
    from src.paper.fees import decimal
    from src.paper.settle import settle

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    start = datetime(2025, 12, 31, 23, tzinfo=UTC)
    now = datetime(2026, 1, 2, 23, tzinfo=UTC)
    instruments = {c: Instrument(c, "us", "USD", None, c == "SPY.US") for c in study.frames}
    inputs = {"cash": "100000.00", "initial": {}, "flows": {}}
    summary = save(study, inputs, start, instruments=instruments)
    assert summary["accepted"]
    with Ledger.open(tmp_path / "test.db") as ledger:
        aid = track(
            ledger,
            summary["source_id"],
            summary["version"],
            "Forward",
            "one",
            start,
            metadata=lambda c, *_: instruments[c],
        )
        assert not compare(ledger, aid)["curve"]
        updated = {s: f.copy() for s, f in study.frames.items()}
        for f in updated.values():
            f.loc[pd.Timestamp("2026-01-02")] = f.iloc[-1]
        held = list(study.ledger["2025-12-31"]["positions"])
        bought = next(c for c in study.universe if c not in held)
        records = study.records + [
            dict(symbol=bought, when="2026-01-02T12:00:00", side="buy", qty=1, price=10, fee=1)
        ]
        moves = {"2026-01-02": {"MSFT.US": 5}}
        refreshed = reconstruct(records, updated, 100000, flows={"2026-01-02": 100}, transfers=moves)
        assert refreshed.ledger["2026-01-02"]["flow"] == pytest.approx(
            100 + 5 * updated["MSFT.US"].close.iloc[-2]
        )
        with store() as db:
            previous = get_study(db, summary["source_id"])

        class FixturePrices(Prices):
            def read(self, symbols, start, end, as_of, **kwargs):
                return {
                    c: {
                        d.date(): Bar(d.date(), *map(decimal, values), "fixture")
                        for d, *values in updated[c].itertuples(name=None)
                        if start <= d.date() <= end
                    }
                    for c in symbols
                }

        prices = FixturePrices(ledger)
        from src.personal.comparison import change
        from src.paper.binding import Binding
        from src.paper.strategy import load_run
        from src.paper.ledger import encode
        import json

        # A second shadow settles ahead of the source update, with the same initial
        # state as a plain strategy account. Late cash must not be applied to either.
        late = track(
            ledger,
            summary["source_id"],
            summary["version"],
            "Lag",
            "late",
            start,
            metadata=lambda c, *_: instruments[c],
        )
        binding = Binding(
            load_run(summary["run_id"]),
            summary["run_id"],
            tuple(instruments.values()),
            "builtin",
            now.date(),
            {},
        )
        ordinary = ledger.create(
            "Control", "USD", ledger.cash(late, "USD"), start, request_id="control", opening=binding
        )
        with ledger.transaction() as db:
            for symbol, p in study.ledger["2025-12-31"]["positions"].items():
                db.execute(
                    """INSERT INTO positions(account_id,symbol,market,currency,qty,avg_cost,available_qty)
                              VALUES(?,?,'us','USD',?,?,?)""",
                    (ordinary, symbol, p["qty"], p["avg_cost"], p["qty"]),
                )
            pos = study.ledger["2025-12-31"]["positions"]["MSFT.US"]
            high = float(study.frames["MSFT.US"].loc[pos["opened"] :, "close"].max())
            state = encode({"tokens": 0, "active": {"MSFT.US": {"age": 2, "high": high}}})
            db.execute(
                "INSERT INTO personal_state VALUES(?,?,?)",
                (ordinary, ledger.account(ordinary)["binding_id"], state),
            )
        for control in (ordinary, late):
            assert settle(ledger, prices, control, now).status == "settled"
        assert compare(ledger, late)["curve"] == []
        candidate = save(
            refreshed,
            {**inputs, "flows": {"2026-01-02": "100.00"}, "transfers": moves},
            now,
            instruments=instruments,
            previous=previous,
        )
        assert candidate["accepted"]
        settle(ledger, prices, late, now)
        assert compare(ledger, late)["reason"] == "cashflow_break"
        assert compare(ledger, late)["curve"] == []
        assert json.loads(ledger.account(late)["initial_state"])["positions"]
        result = settle(ledger, prices, aid, now)
        assert result.status == "settled"
        assert (
            ledger.connection.execute("SELECT count(*) FROM events WHERE code='external_flow'").fetchone()[0]
            == 1
        )
        report = compare(ledger, aid)
        assert report["through"] == "2026-01-02"
        assert report["deviations"]["real_only"] >= 1
        assert report["curve"][0]["real"] == pytest.approx(
            refreshed.ledger["2026-01-02"]["nav"]
            / (study.ledger["2025-12-31"]["nav"] + refreshed.ledger["2026-01-02"]["flow"])
            - 1
        )
        settle(ledger, prices, aid, now)
        assert compare(ledger, aid) == report
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE code='asset_transfer' AND account_id=?", (aid,)
            ).fetchone()[0]
            == 1
        )
        assert report["attribution"]["gap"] == pytest.approx(
            report["attribution"]["fees_saved"] + report["attribution"]["unexplained"]
        )
        change(ledger, aid, now, candidate["version"])
        switched = compare(ledger, aid)
        assert switched["segments"][-1]["effective"] == "2026-01-05"
        assert switched["curve"] == report["curve"] and switched["version"] == candidate["version"]
        for f in updated.values():
            f.loc[pd.Timestamp("2026-01-05")] = f.iloc[-1]
        for control in (ordinary, late):
            settle(ledger, prices, control, datetime(2026, 1, 5, 23, tzinfo=UTC))

        def fills(account):
            return list(
                map(
                    tuple,
                    db.execute(
                        """SELECT symbol,side,f.qty,price,fee FROM fills f JOIN orders o ON f.order_id=o.id
                                                WHERE f.account_id=? ORDER BY f.session_date,symbol""",
                        (account,),
                    ),
                )
            )

        assert fills(ordinary) == fills(late) and fills(late)
        assert ledger.cash(ordinary, "USD") == ledger.cash(late, "USD")


def test_trading_file_to_history_and_forward_only_api(tmp_path, monkeypatch, capsys):
    import asyncio
    import json
    from datetime import UTC, datetime
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from fastmcp import Client

    import mcp_server
    from cli.commands.paper_trade import dispatch
    from cli.commands.parser import build_parser
    from src.api import paper_trade_routes as routes
    from src.paper.ledger import Ledger
    from src.personal import service
    from src.tools.paper_account_tool import PaperAccountTool, PaperTradeTool

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2025, 12, 31, 23, tzinfo=UTC)

    monkeypatch.setattr(service, "datetime", Clock)
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    (tmp_path / "uploads").mkdir()
    (tmp_path / "paper").mkdir()
    records, frames = world()
    pd.DataFrame(records).rename(columns={"when": "datetime"}).to_csv(
        tmp_path / "uploads/test.csv", index=False
    )
    path = tmp_path / "paper/paper.db"
    with Ledger.open(path) as ledger, ledger.transaction() as db:
        for s, df in frames.items():
            db.execute("INSERT INTO symbols VALUES(?,?,?,?,?)", (s, "us", "USD", None, int(s == "SPY.US")))
            db.executemany(
                "INSERT INTO bars VALUES(?,?,?,?,?,?,?,?,?)",
                [
                    (s, str(d.date()), *map(str, values), "fixture", Clock.now().isoformat())
                    for d, values in zip(df.index, df[["open", "high", "low", "close", "volume"]].values)
                ],
            )
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_auth] = lambda: None
    app.dependency_overrides[routes.require_settings_write_auth] = lambda: None
    client = TestClient(app)
    endpoint = "/api/personal-strategies"
    assert client.get(endpoint).json() == []
    assert not (tmp_path / "shadow").exists()
    req = {"action": "import", "journal_path": "uploads/test.csv", "through": "2025-12-31", "cash": 100000}
    writer = PaperTradeTool()
    invalid = json.loads(writer.execute(**req, source_id="invented"))
    assert invalid["error"] == "personal_source_not_found"
    assert not (tmp_path / "shadow").exists()
    result = client.post(endpoint, json=req).json()
    assert result.get("accepted"), result
    assert client.post(endpoint, json=req).json() == result
    ref = {k: result[k] for k in ("version", "source_id")}
    listed, = json.loads(PaperAccountTool().execute(action="strategies"))
    rules = listed.pop("entry_rules")
    assert rules[0].startswith("r1 <= -") and listed == result
    combined = json.loads(writer.execute(**req, include_review=True))
    assert combined["entry_rules"] == rules
    review = client.post(endpoint, json=dict(ref, action="review")).json()
    assert len(review["windows"]) == 2 and combined["review"] == review
    report = client.post(endpoint, json=dict(ref, action="backtest", robustness=True)).json()
    assert report["sessions"] > 100 and report["metrics"]["total_trades"] > 0
    assert len(report["variants"]) == 2
    assert client.get("/api/paper-accounts").json() == []
    assert (
        client.post(
            endpoint, json=dict(ref, action="track", version="other", label="demo", request_id="1")
        ).status_code
        == 404
    )
    assert "opening" not in result
    assert client.get(endpoint).json()[0]["opening"]["holdings"] == {"MSFT.US": 100}
    tracking = dict(ref, action="track", label="demo", request_id="1")
    assert client.post(endpoint, json={**tracking, "anchor_version": "stale"}).status_code == 422
    aid = client.post(endpoint, json=tracking).json()["account_id"]
    assert client.post(endpoint, json=tracking).json()["account_id"] == aid
    receipt = json.loads(writer.execute(**tracking))
    assert receipt["paper"]["id"] == aid
    assert receipt["paper"]["comparison"] == client.get("/api/paper-accounts/" + aid).json()["comparison"]
    assert receipt["paper"]["comparison"]["curve"] == []
    duplicated = client.post(
        endpoint, json=dict(action="combine", account_ids=[aid, aid], base_currency="USD")
    )
    assert duplicated.status_code == 422 and "distinct_shadow_sources" in duplicated.text
    changed = dict(req, source_id=ref["source_id"], cash=101000)
    assert client.post(endpoint, json=changed).status_code == 422
    changed["reconcile_from"] = ref["version"]
    fork = client.post(endpoint, json=changed).json()
    assert fork["source_id"] != ref["source_id"]
    assert client.get("/api/paper-accounts/" + aid).json()["comparison"]["source_id"] == ref["source_id"]
    capsys.readouterr()
    assert dispatch(build_parser().parse_args(["paper", "compare", aid])) == 0
    assert json.loads(capsys.readouterr().out)["through"] is None

    async def run():
        async with Client(mcp_server.mcp) as connection:
            response = await connection.call_tool("paper_account", {"action": "compare", "account_id": aid})
            assert json.loads(response.content[0].text)["version"] == ref["version"]
            await connection.call_tool("paper_trade", {"action": "stop", "params": {"account_id": aid}})

    asyncio.run(run())
    assert client.get("/api/paper-accounts/" + aid).json()["comparison"]["stopped"]
    assert (
        client.post("/api/paper-accounts", json={"action": "settle", "account_id": aid}).json()["status"]
        == "stopped"
    )


def test_source_reconciliation_and_missing_fee_rejection(tmp_path):
    from src.personal.study import journal
    from src.personal.comparison import _check_portfolio
    from datetime import datetime, UTC, date

    path = tmp_path / "invalid.csv"
    path.write_text("datetime,symbol,side,qty,price,fee\n2025-12-31,AAPL,buy,1,123,unknown\n")
    with pytest.raises(ValueError, match="explicit_fees"):
        journal(path)
    anchor = date(2025, 12, 31)
    now = datetime(2025, 12, 31, 23, tzinfo=UTC)
    info = {"currency": "USD", "available_cash": 10, "frozen_cash": 0, "settling_cash": 0}
    account = {"source_id": "test", "status": "ok", "balance_details": [{"cash_infos": [info]}]}
    p = {
        "source_id": "test",
        "asset_type": "stock",
        "priced": True,
        "currency": "USD",
        "symbol": "AAPL",
        "quantity": 1,
    }
    snapshot = {"created_at": now.isoformat(), "accounts": [account], "positions": [p]}
    marks = {"cash": "10", "positions": {"AAPL.US": {"qty": 1}}}
    _check_portfolio(snapshot, "test", "us", anchor, marks, now)
    p["quantity"] = 2
    with pytest.raises(ValueError, match="position_mismatch"):
        _check_portfolio(snapshot, "test", "us", anchor, marks, now)
    p["quantity"] = 1
    info["settling_cash"] = 1
    with pytest.raises(ValueError, match="unsettled"):
        _check_portfolio(snapshot, "test", "us", anchor, marks, now)


def test_correct_split_changes_native_units_without_adding_a_new_entry():
    records, frames = world()
    first = records[0]
    symbol = first["symbol"]
    ex = frames[symbol].index[266]
    assert first["side"] == "buy"
    frames[symbol].loc[ex:, ["open", "high", "low", "close"]] /= 2
    for record in records:
        if record["symbol"] == symbol and pd.Timestamp(record["when"]) >= ex:
            record["qty"] *= 2
            record["price"] /= 2
    study = reconstruct(records, frames, 100000, actions={str(ex.date()): {symbol: {"ratio": 2, "cash": 0}}})
    mark = study.ledger[str(ex.date())]
    assert mark["positions"][symbol]["qty"] == 200
    assert symbol not in mark["entries"]
    assert study.signals[symbol].at[ex, "close"] == 2 * frames[symbol].at[ex, "close"]


def test_warmup_preserves_native_execution_and_quarter_boundaries():
    from src.personal.study import adjusted
    from src.personal.experiment import _periods

    dates = pd.to_datetime(["2025-03-27", "2025-03-28", "2025-03-31", "2025-04-01"])
    bars = pd.DataFrame(
        {key: [202.0, 100.0, 110.0, 121.0] for key in ("open", "high", "low", "close")}, index=dates
    )
    bars["volume"] = 100
    terms = {"2025-03-28": {"A": {"cash": 2, "ratio": 2}}}
    data = adjusted({"A": bars}, terms, anchor_end=True)["A"]
    assert list(data.close) == pytest.approx([100, 100, 110, 121])
    assert list(data.volume) == [200, 100, 100, 100]
    data.loc[dates[2], "open"] = 100
    equity = pd.DataFrame({"equity": [102.0, 103.0]}, index=dates[2:])
    assert [p["market_return"] for p in _periods(equity, data, 100)] == pytest.approx([0.1, 0.1])
    with pytest.raises(ValueError, match="missing_benchmark"):
        _periods(equity, data.iloc[:-1], 100)


def test_each_fill_matches_at_most_one_entry():
    result = evaluate([(1, "A"), (3, "A")], [(2, ["A", "B"], ["A"])])
    assert result["matched"] == 1 and result["precision"] == 1
    assert result["recall"] == 0.5 and result["f1"] == pytest.approx(2 / 3)
    assert evaluate([(3, "A"), (1, "A")], [(6, ["A"], ["A"]), (2, ["A"], ["A"])])["matched"] == 2
    assert evaluate([(1, "A")], [(5, ["A"], ["A"])])["matched"] == 0


def test_native_split_execution_preserves_value(study, tmp_path, monkeypatch):
    from src.personal.experiment import experiment

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    model, begin = fit(study, len(study.dates))
    start = str(study.dates[begin].date())
    end = str(study.dates[-1].date())
    frames = {s: f.copy() for s, f in study.frames.items()}
    ex = str(study.dates[-100].date())
    for frame in frames.values():
        for col in ["open", "high", "low", "close"]:
            frame.loc[ex:, col] /= 2
        frame.loc[ex:, "volume"] *= 2
    actions = {ex: {c: {"ratio": "2", "cash": "0"} for c in frames}}
    report = experiment(model, frames, start, end, 100000, actions=actions, robustness=True)
    assert report["execution"] == "native_ledger" and report["metrics"]["total_trades"] > 0
    assert report["metrics"]["max_drawdown"] > -0.1
    assert len(report["variants"]) == 2
    assert min(p["market_return"] for p in report["periods"]) > -0.4


def test_combined_shadow_twr_uses_shared_fx_observation_and_blocks_gaps():
    from decimal import Decimal as D
    from src.personal.combined import _aggregate
    from src.paper.ledger import Ledger

    days = ["2025-12-30", "2026-01-02"]
    usd = {days[0]: (D(100), D(100), D(0)), days[1]: (D(110), D(120), D(10))}
    hkd = {days[0]: (D(800), D(800), D(0)), days[1]: (D(800), D(800), D(0))}
    with Ledger.open(":memory:") as ledger:
        db = ledger.connection

        def run():
            return _aggregate(db, [("USD", usd), ("HKD", hkd)], "USD", days, {"USD", "HKD"})

        assert run()["reason"] == "missing_fx"
        db.executemany(
            "INSERT INTO fx_rates VALUES('HKD',?,?)",
            [("2025-12-26", "8"), ("2025-12-31", "8"), ("2026-01-01", "7")],
        )
        r = run()
        assert r["curve"][-1]["fx_date"] == "2025-12-31"
        assert r["curve"][-1]["real"] == 0 and r["difference_pp"] == pytest.approx(1000 / 210)
        hkd["2025-12-31"] = (D(800), D(800), D(1))
        assert run()["reason"] == "unmatched_flow" and not run()["curve"]


def test_asset_transfers_have_no_entry_labels_or_negative_inventory(study):
    day = str(study.dates[-1].date())
    symbol = "MSFT.US"
    with pytest.raises(ValueError, match="unverified_asset_transfer"):
        reconstruct(study.records, study.frames, 100000, transfers={day: {symbol: -101}})
    moved = reconstruct(study.records, study.frames, 100000, transfers={day: {symbol: -99}})
    assert moved.ledger[day]["positions"][symbol]["qty"] == 1
    assert moved.ledger[day]["entries"] == study.ledger[day]["entries"]
    assert moved.ledger[day]["flow"] == pytest.approx(-99 * study.frames[symbol].close.iloc[-2])


def test_two_market_sources_settle_and_compare_in_one_currency(tmp_path, monkeypatch):
    from datetime import datetime, UTC
    from src.paper.prices import Instrument, Prices, Bar
    from src.paper.fees import decimal
    from src.paper.ledger import Ledger
    from src.paper.settle import settle
    from src.personal.comparison import track
    from src.personal.store import save, store, get_study
    from src.personal.service import execute, PersonalAction

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    start = datetime(2025, 12, 31, 23, tzinfo=UTC)
    finish = datetime(2026, 1, 2, 23, tzinfo=UTC)
    records, original = world()
    ids = []
    (tmp_path / "paper").mkdir()
    with Ledger.open(tmp_path / "paper" / "paper.db") as ledger:
        for market, ccy in [("us", "USD"), ("hk", "HKD")]:
            symbols = (
                list(original)
                if market == "us"
                else [
                    "00700.HK",
                    "00005.HK",
                    "00941.HK",
                    "00001.HK",
                    "00388.HK",
                    "00002.HK",
                    "00003.HK",
                    "00006.HK",
                    "02800.HK",
                ]
            )
            codes = dict(zip(original, symbols, strict=True))
            index = next(iter(original.values())).index
            dates = pd.DatetimeIndex(
                [d for d in pd.bdate_range("2020-01-01", "2025-12-31") if session(market, d.date())]
            )[-len(index) :]
            mapping = dict(zip(index, dates, strict=True))
            frames = {codes[c]: df.copy().set_axis(dates) for c, df in original.items()}
            journal = [
                dict(r, symbol=codes[r["symbol"]], when=mapping[pd.Timestamp(r["when"])].isoformat())
                for r in records
            ]
            instruments = {s: Instrument(s, market, ccy, None, s == symbols[-1]) for s in symbols}
            inputs = {"cash": "100000.00", "initial": {}, "flows": {}}
            if market == "hk":
                inputs["hk_lot_sizes"] = {c: 10 for c in symbols[:-1]}
            r = save(reconstruct(journal, frames, 100000), inputs, start, instruments=instruments)
            assert r["accepted"], r["quarters"]
            aid = track(
                ledger,
                r["source_id"],
                r["version"],
                market,
                market,
                start,
                metadata=lambda c, *_: instruments[c],
            )
            ids.append(aid)
            with store(readonly=True) as db:
                previous = get_study(db, r["source_id"])
            for frame in frames.values():
                frame.loc[pd.Timestamp("2026-01-02")] = frame.iloc[-1]
            save(
                reconstruct(journal, frames, 100000),
                inputs,
                finish,
                instruments=instruments,
                previous=previous,
            )

            class History(Prices):
                def read(self, symbols, start, end, as_of, **kwargs):
                    return {
                        c: {
                            d.date(): Bar(d.date(), *map(decimal, values), "fixture")
                            for d, *values in frames[c].itertuples(name=None)
                            if start <= d.date() <= end
                        }
                        for c in symbols
                    }

            assert settle(ledger, History(ledger), aid, finish).status == "settled"
        ledger.connection.executemany(
            "INSERT INTO fx_rates VALUES('HKD',?,?)", [("2025-12-29", "8"), ("2025-12-31", "8")]
        )
        ledger.connection.commit()
    monkeypatch.setattr("src.personal.combined.load_rates", lambda *args: None)
    report = execute(PersonalAction(action="combine", account_ids=ids, base_currency="USD"))
    assert report["through"] == "2026-01-02" and report["curve"][0]["fx_date"] == "2025-12-31"
    assert report["curve"][0]["real"] == pytest.approx(0, abs=1e-6)
