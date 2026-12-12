"""Deterministic imitation and temporal leakage tests."""

import numpy as np
import pandas as pd
import pytest

from src.paper.calendar import session
from src.personal.learner import evaluate, fit
from src.personal.study import reconstruct
from src.personal.validation import learn


def world(random=False):
    rng = np.random.default_rng(27)
    dates = pd.DatetimeIndex([d for d in pd.bdate_range("2021-01-04", "2025-12-31") if session("us",d.date())])
    frames = {}
    records = []
    for symbol in ["AAPL.US","AMD.US","NVDA.US","MSFT.US","INTC.US","TSLA.US","META.US","AMZN.US","SPY.US"]:
        returns = rng.normal(0, 0.012, len(dates))
        close = 40 * (1+returns).cumprod()
        prices = np.roll(close, 1)
        frames[symbol] = pd.DataFrame(dict(open=prices, close=close, high=np.maximum(prices,close),
                                           low=np.minimum(prices,close), volume=rng.integers(1000,3000,len(dates))),
                                      index=dates)
        if symbol=="SPY.US":
            continue
        entry = None
        for i in range(265,len(dates)):
            if entry is not None:
                if i-entry < 4:
                    continue
                side,entry = "sell",None
            elif i == 265 or (rng.random()<0.05 if random else returns[i-1] < -0.02):
                side,entry = "buy",i
            else:
                continue
            records.append(dict(symbol=symbol,when=dates[i].isoformat(),side=side,qty=100,price=prices[i],fee=1))
    return sorted(records,key=lambda r:r["when"]),frames


@pytest.fixture(scope="module")
def study():
    return reconstruct(*world(),100000)


def test_two_splits_and_filled_frequency(study):
    result = learn(study)
    assert result["accepted"], result["quarters"]
    assert result["model"]["hold"] == 4
    assert all(q["actual"] >= 15 and q["p"] < 0.01 for q in result["quarters"])


def test_no_signal_no_model():
    result = learn(reconstruct(*world(True), 100000))
    assert not result["accepted"] and result["model"] is None


def test_held_out_prices_cannot_change_parameters(study):
    model, start = fit(study,len(study.dates))
    records, frames = world()
    frames["AAPL.US"].loc[study.dates[start]:,"close"] *= 2
    other = reconstruct(records,frames,100000)
    assert fit(other,len(other.dates))[0] == model


def test_saturated_pool_cannot_pass():
    actual = [(i, c) for i in range(8) for c in ("A","B")]
    buckets = [(i, ["A","B"], ["A","B"]) for i in range(8)]
    result = evaluate(actual,buckets)
    assert result["p"] == 1 and result["matched"] == 16 and not result["passed"]


def test_canonical_backtest_binds_and_does_not_change_original(study, tmp_path, monkeypatch):
    from src.personal.experiment import experiment
    from src.paper.strategy import load_run
    from src.paper.personal import SOURCE

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    model, valid = fit(study, len(study.dates))
    first = study.dates[valid].date().isoformat()
    report = experiment(model, study.frames, first, study.dates[-1].date().isoformat(), 100000, robustness=True)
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
    idx = pd.DatetimeIndex([d for d in pd.bdate_range("2022-01-01",end) if session("hk",d.date())])
    frames = {}
    for c,s in zip(["00700.HK","00005.HK","02800.HK"],["AAPL.US","MSFT.US","SPY.US"]):
        frames[c] = study.frames[s].iloc[-len(idx):].copy().set_axis(idx)
    report = experiment(model,frames,first,end,1000000,target=["00700.HK","00005.HK"])
    assert report["derived"] and report["market"] == "hk"
    assert report["sessions"] == len(idx[idx>=first])
    assert model["benchmark"] == "SPY.US"
    assert load_run(report["run_id"]).config["benchmark"] == "02800.HK"
    assert (tmp_path/"runs"/report["run_id"]/"artifacts/fills.jsonl").read_text().strip()
    with pytest.raises(ValueError,match="single_market"):
        experiment(model,frames,first,end,1000000,target=["00700.HK","MSFT.US"])


def test_forward_shadow_is_independent_and_cashflows_are_applied_once(study, tmp_path, monkeypatch):
    from datetime import datetime, UTC
    from src.personal.store import save,store,get_study
    from src.personal.comparison import track,compare
    from src.paper.ledger import Ledger
    from src.paper.prices import Instrument,Prices,Bar
    from src.paper.fees import decimal
    from src.paper.settle import settle

    monkeypatch.setenv("VIBE_TRADING_HOME",str(tmp_path))
    start = datetime(2025,12,31,23,tzinfo=UTC)
    now = datetime(2026,1,2,23,tzinfo=UTC)
    instruments = {c:Instrument(c,"us","USD",None,c=="SPY.US") for c in study.frames}
    inputs = {"cash":"100000.00","initial":{},"flows":{}}
    summary = save(study,inputs,start,instruments=instruments)
    assert summary["accepted"]
    with Ledger.open(tmp_path/"test.db") as ledger:
        aid = track(ledger,summary["source_id"],summary["version"],"Forward","one",start,
                    metadata=lambda c,*_: instruments[c])
        assert not compare(ledger,aid)["curve"]
        updated = {s:f.copy() for s,f in study.frames.items()}
        for f in updated.values():
            f.loc[pd.Timestamp("2026-01-02")] = f.iloc[-1]
        held = list(study.ledger["2025-12-31"]["positions"])
        bought = next(c for c in study.universe if c not in held)
        records = study.records + [dict(symbol=bought,when="2026-01-02T12:00:00",side="buy",qty=1,price=10,fee=1)]
        refreshed = reconstruct(records,updated,100000,flows={"2026-01-02":100})
        with store() as db:
            previous = get_study(db,summary["source_id"])
        save(refreshed,{**inputs,"flows":{"2026-01-02":"100.00"}},now,instruments=instruments,previous=previous)

        class FixturePrices(Prices):
            def read(self,symbols,start,end,as_of,**kwargs):
                return {c:{d.date():Bar(d.date(),*map(decimal,values),"fixture")
                           for d,*values in updated[c].itertuples(name=None) if start<=d.date()<=end}
                        for c in symbols}

        prices = FixturePrices(ledger)
        result = settle(ledger,prices,aid,now)
        assert result.status == "settled"
        assert ledger.connection.execute("SELECT count(*) FROM events WHERE code='external_flow'").fetchone()[0] == 1
        report = compare(ledger,aid)
        assert report["through"]=="2026-01-02"
        assert report["deviations"]["real_only"] >= 1
        assert report["curve"][0]["real"] == pytest.approx(refreshed.ledger["2026-01-02"]["nav"]/
                                                           (study.ledger["2025-12-31"]["nav"]+100)-1)
        settle(ledger,prices,aid,now)
        assert compare(ledger,aid)==report


def test_trading_file_to_history_and_forward_only_api(tmp_path, monkeypatch, capsys):
    import asyncio
    import json
    from datetime import UTC,datetime
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from fastmcp import Client

    import mcp_server
    from cli.commands.paper_trade import dispatch
    from cli.commands.parser import build_parser
    from src.api import paper_trade_routes as routes
    from src.paper.ledger import Ledger
    from src.personal import service
    from src.tools.paper_account_tool import PaperAccountTool

    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return datetime(2025,12,31,23,tzinfo=UTC)

    monkeypatch.setattr(service,"datetime",Clock)
    monkeypatch.setenv("VIBE_TRADING_HOME",str(tmp_path))
    (tmp_path/"uploads").mkdir()
    (tmp_path/"paper").mkdir()
    records,frames = world()
    pd.DataFrame(records).rename(columns={"when":"datetime"}).to_csv(tmp_path/"uploads/test.csv",index=False)
    path=tmp_path/"paper/paper.db"
    with Ledger.open(path) as ledger, ledger.transaction() as db:
        for s,df in frames.items():
            db.execute("INSERT INTO symbols VALUES(?,?,?,?,?)",(s,"us","USD",None,int(s=="SPY.US")))
            db.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?,?,?)",[
                (s,str(d.date()),*map(str,values),"fixture",Clock.now().isoformat())
                for d,values in zip(df.index,df[["open","high","low","close","volume"]].values)])
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_auth]=lambda:None
    app.dependency_overrides[routes.require_settings_write_auth]=lambda:None
    client = TestClient(app)
    endpoint="/api/personal-strategies"
    assert client.get(endpoint).json()==[]
    assert not (tmp_path/"shadow").exists()
    req={"action":"import","journal_path":"uploads/test.csv","through":"2025-12-31","cash":100000}
    result=client.post(endpoint,json=req).json()
    assert result.get("accepted"),result
    assert client.post(endpoint,json=req).json()==result
    ref={k:result[k] for k in ("version","source_id")}
    assert json.loads(PaperAccountTool().execute(action="strategies"))==[result]
    review=client.post(endpoint,json=dict(ref,action="review")).json()
    assert len(review["windows"])==2
    report=client.post(endpoint,json=dict(ref,action="backtest",robustness=True)).json()
    assert report["sessions"]>100 and report["metrics"]["total_trades"]>0
    assert len(report["variants"])==2
    assert client.get("/api/paper-accounts").json()==[]
    assert client.post(endpoint,json=dict(ref,action="track",version="other",label="demo",request_id="1")).status_code==404
    tracking = dict(ref,action="track",label="demo",request_id="1")
    aid = client.post(endpoint,json=tracking).json()["account_id"]
    assert client.post(endpoint,json=tracking).json()["account_id"]==aid
    assert client.get("/api/paper-accounts/"+aid).json()["comparison"]["curve"]==[]
    capsys.readouterr()
    assert dispatch(build_parser().parse_args(["paper","compare",aid]))==0
    assert json.loads(capsys.readouterr().out)["through"] is None

    async def run():
        async with Client(mcp_server.mcp) as connection:
            response=await connection.call_tool("paper_account",{"action":"compare","account_id":aid})
            assert json.loads(response.content[0].text)["version"]==ref["version"]
            await connection.call_tool("paper_trade",{"action":"stop","params":{"account_id":aid}})

    asyncio.run(run())
    assert client.get("/api/paper-accounts/"+aid).json()["comparison"]["stopped"]
    assert client.post("/api/paper-accounts",json={"action":"settle","account_id":aid}).json()["status"]=="stopped"
