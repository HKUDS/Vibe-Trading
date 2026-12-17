"""Trading clock, cash, entitlement, restart and execution evidence regressions."""

from datetime import datetime, date
from decimal import Decimal
import json
import pytest

from src.paper.fees import calculate
from src.paper.minute_portfolio import MinutePortfolio, compare_portfolio
from src.paper.tape import ExecutionRequest, compare_execution

N = 60_000_000_000


def _at(t):
    return int(datetime.fromisoformat(t + "+00:00").timestamp()) * 10**9


def _row(at, prices, weights=None, decision=None):
    row = dict(at=str(at), open=prices, volume={s: 100000 for s in prices}, hkd_per_usd=8)
    if weights:
        row.update(weights=weights, decided_at=str(decision if decision is not None else at - N))
    return row


def _req():
    hk = _at("2024-12-02T07:58")
    us = _at("2024-12-02T14:30")
    return dict(
        kind="minute_portfolio",
        instruments={"0700.HK": dict(market="hk", tick=".2", lot=100), "US": dict(market="us", tick=".01", lot=1)},
        initial_cash=10000,
        participation=1,
        slippage_bps=0,
        impact=0,
        fx_spread_bps=2,
        fee_periods=[dict(effective="2024-01-01", commission_per_share=0)],
        bars=[
            _row(hk, {"0700.HK": 300}),
            _row(hk + N, {"0700.HK": 300}, {"0700.HK": 0.8}),
            _row(us, {"US": 10}),
            _row(us + N, {"US": 10}, {"US": 1}),
        ],
    )


def _run(tmp_path, data):
    report = compare_portfolio(MinutePortfolio.model_validate(data), tmp_path)
    assert report["identical"], report["differences"]
    return report["batch"]


def test_cash_competes_across_venues_and_fx(tmp_path):
    b = _run(tmp_path, _req())
    assert b["positions"] == {"0700.HK": 200, "US": 248}
    assert [r["currency"] for r in b["fills"]] == ["HKD", "USD"]
    assert b["conversions"][0]["usd"] == "-7511.02"
    assert b["balance"] == "8.98"


def test_fee_boundaries():
    params = {"schedule": "engine", "hk_exchange": True, "overrides": {}}

    def cost(d):
        return calculate(params, "hk", date.fromisoformat(d), "buy", 100, Decimal("401.20")).breakdown

    assert cost("2025-06-27")["settlement"] == 2
    fee = cost("2025-06-30")
    assert fee["settlement"] == Decimal("1.69") and fee["stamp_tax"] == 41
    assert fee["sfc"] == Decimal("1.08") and fee["afrc"] == Decimal(".06")
    assert fee["trading"] == Decimal("2.27")


@pytest.mark.parametrize(
    "case", ["gap", "no_fx", "uncommitted", "future", "duplicate", "missed_market", "off_lot", "lunch"]
)
def test_invalid_inputs(tmp_path, case):
    data = _req()
    rows = data["bars"]
    if case == "gap":
        del rows[1]
    elif case == "no_fx":
        del rows[0]["hkd_per_usd"]
    elif case == "uncommitted":
        rows[0].update(weights={"0700.HK": 1}, decided_at=str(int(rows[0]["at"]) - 1))
    elif case == "future":
        rows[-1]["decided_at"] = rows[-1]["at"]
    elif case == "duplicate":
        rows.insert(1, rows[0])
    elif case == "missed_market":
        rows[-1]["at"] = str(_at("2024-12-03T14:31"))
    elif case == "off_lot":
        data["instruments"]["0700.HK"]["lot"] = 0
    else:
        rows[0]["at"] = str(_at("2024-12-02T04:15"))
    with pytest.raises(ValueError):
        _run(tmp_path, data)


def _actions():
    data = _req()
    data["instruments"] = {s: dict(market="us", tick=".01", lot=1) for s in ("A", "B")}
    prices = {"A": 10, "B": 20}
    fri = _at("2024-11-29T17:58")
    mon = _at("2024-12-02T14:30")
    data["bars"] = [_row(fri, prices), _row(fri + N, prices, {"A": ".101", "B": 0})]
    data["bars"].extend(_row(mon + i * N, {"A": 20, "B": 20}) for i in range(390))
    data["actions"] = [
        dict(symbol="A", ex_date="2024-12-02", cash=".30", ratio=".5", fractional_close=22, pay_date="2024-12-03")
    ]
    return data


def test_fraction_only_paid_at_close_and_dividend_on_old_shares(tmp_path):
    data = _actions()
    b = _run(tmp_path, data)
    assert b["positions"]["A"] == 50
    assert b["balance"] == "9001.00"
    assert b["receivables"][0]["amount"] == "30.30"
    assert b["equity"] == "10031.30"
    assert b["month_shares"] == 0


def test_partial_day_cannot_spend_fractional_close(tmp_path):
    req = _actions()
    req["bars"].pop()
    with pytest.raises(ValueError, match="local close"):
        _run(tmp_path, req)


def test_pinned_continuation_and_missing_open(tmp_path, monkeypatch):
    from src.research_lab import service

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    data = _actions()
    first = service.run("execution", data)
    assert first["status"] == "completed", first.get("error")
    data.update(actions=[], previous=dict(job_id=first["id"], report_sha256=first["report_sha256"]))
    t = _at("2024-12-03T14:30")
    data["bars"] = [_row(t + N, {"A": 20, "B": 20})]
    assert service.run("execution", data)["status"] == "failed"
    data["bars"] = [_row(t, {"A": 20, "B": 20})]
    later = service.run("execution", data)
    assert later["status"] == "completed", later.get("error")
    assert later["result"]["incremental"]["balance"] == "9031.30"
    assert not later["result"]["incremental"]["receivables"]
    path = service.job_root(first["id"]) / "minute.sqlite"
    with path.open("ab") as stream:
        stream.write(b"tampered")
    assert service.run("execution", data)["status"] == "failed"


def test_portfolio_evidence_includes_native_currency(tmp_path):
    req = _req()
    req["broker"] = dict(
        currency="USD", fills=[dict(symbol="0700.HK", at=req["bars"][1]["at"], quantity=200, price=300, currency="USD")]
    )
    r = compare_portfolio(MinutePortfolio.model_validate(req), tmp_path)
    assert r["simulation_identical"] and r["broker_check"]["status"] == "mismatch"
    assert r["broker_check"]["differences"]["fills"]["simulation"]["currency"] == "HKD"
    json.dumps(r)


def test_depth_venue_and_first_snapshot_after_latency():
    pytest.importorskip("nautilus_trader")
    at = _at("2024-12-02T14:30")
    depth = dict(bids=[[99, 100]], asks=[[100, 10]])
    data = dict(
        kind="equity",
        symbol="X",
        tick=0.01,
        initial_cash=10000,
        fee_per_unit=0,
        observations=[dict(at=at, **depth), dict(at=at + 100, decided_at=at - 10, target=1, **depth)],
        route=dict(venue="ARCA", latency_ns=20),
    )
    data["broker"] = dict(
        currency="USD",
        balance=9900,
        position=1,
        fills=[dict(symbol="X", at=str(at + 100), quantity=1, price=100, fee=0, venue="ARCA")],
        orders=[
            dict(
                symbol="X",
                at=str(at + 100),
                requested=1,
                filled=1,
                submitted=1,
                venue="ARCA",
                sent_at=str(at - 10),
                arrived_at=str(at + 10),
            )
        ],
    )

    def run():
        return compare_execution(ExecutionRequest.model_validate(data))

    result = run()
    assert result["identical"], result["broker_check"]
    data["broker"]["fills"][0]["venue"] = "NASDAQ"
    assert run()["broker_check"]["status"] == "mismatch"
    del data["broker"]["fills"][0]["venue"]
    assert run()["broker_check"]["status"] == "partial"
    for latency in (5, 200):
        data["route"]["latency_ns"] = latency
        with pytest.raises(ValueError, match="snapshot"):
            run()


def test_split_capacity_adjusted_once_across_restart(tmp_path, monkeypatch):
    from src.research_lab import service

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    spec = _actions()
    bars = spec.pop("bars")
    bars[1]["volume"]["A"] = 5
    bars[2].update(open={"A": 5, "B": 20}, weights={"A": ".5", "B": 0}, decided_at=bars[1]["at"])
    act = dict(symbol="A", ex_date="2024-12-02", ratio=2)
    whole = _run(tmp_path, dict(spec, bars=bars[:3], actions=[act]))
    prev = service.run("execution", dict(spec, bars=bars[:2], actions=[]))
    pin = dict(job_id=prev["id"], report_sha256=prev["report_sha256"])
    later = service.run("execution", dict(spec, bars=bars[2:3], actions=[act], previous=pin))["result"]
    assert later["identical"]
    assert later["incremental"]["fills"][0]["quantity"] == 10
    assert later["batch"]["state_sha256"] == whole["state_sha256"]


def test_require_fx_and_rights_for_full_broker_match(tmp_path):
    import sqlite3
    from src.paper.reconciliation import reconcile

    data = _req()
    result = _run(tmp_path, data)
    with sqlite3.connect(tmp_path / "minute.sqlite") as db:
        assert [json.loads(row[0]) for row in db.execute("SELECT detail FROM events WHERE kind='fx'")] == result[
            "conversions"
        ]
    broker = dict(currency="USD", **{k: result[k] for k in ("positions", "balance", "orders")})
    broker["fills"] = [{k: v for k, v in f.items() if k != "components"} for f in result["fills"]]

    def check():
        return reconcile(MinutePortfolio.model_validate(dict(data, broker=broker)), result)

    assert check()["status"] == "partial"
    broker.update(receivables=[], conversions=[dict(result["conversions"][0])])
    assert check()["unchecked"] == ["fills.components"]
    broker["fills"] = result["fills"]
    assert check()["status"] == "matched"
    broker["conversions"][0]["usd"] = "-7511.03"
    assert check()["status"] == "mismatch"


def test_hkd_unsettled_cannot_fund_us_until_local_release(tmp_path, monkeypatch):
    from src.research_lab import service

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    spec = _req()
    rows = spec.pop("bars")
    hk = int(rows[0]["at"])
    rows.insert(0, _row(hk - N, {"0700.HK": 300}))
    rows[1].update(weights={"0700.HK": 0.8}, decided_at=str(hk - N))
    rows[2]["weights"] = {"0700.HK": 0}
    spec["settlement_sessions"] = {"us": {"2024-01-01": 1}, "hk": {"2024-01-01": 2}}
    us = int(rows[-1]["at"])
    rows.extend(_row(us + i * N, {"US": 10}) for i in range(1, 389))
    first = service.run("execution", dict(spec, bars=rows))
    assert first["status"] == "completed", first.get("error")
    day = first["result"]["batch"]
    assert day["positions"]["US"] == 248
    assert float(day["equity"]) > 9900 and float(day["balance"]) < 10
    release = _at("2024-12-04T01:30")
    assert day["pending_sales"][0]["at"] == str(release)
    hk2 = _at("2024-12-03T01:30")
    more = [_row(hk2 + i * N, {"0700.HK": 300}) for i in [*range(150), *range(210, 390)]]
    more.extend(_row(_at("2024-12-03T14:30") + i * N, {"US": 10}) for i in range(390))
    more.append(_row(release, {"0700.HK": 300}))
    pin = dict(job_id=first["id"], report_sha256=first["report_sha256"])
    child = service.run("execution", dict(spec, bars=more, previous=pin))["result"]
    assert child["identical"]
    assert child["batch"]["pending_sales"] == []
    assert float(child["batch"]["balance"]) > 7400
    assert child["batch"]["conversions"][0]["at"] == str(release)
    assert _run(tmp_path, dict(spec, bars=rows + more))["state_sha256"] == child["batch"]["state_sha256"]


def test_venue_specific_arrival_and_partial_depth():
    pytest.importorskip("nautilus_trader")
    at = _at("2024-12-02T14:30")
    arca = dict(venue="ARCA", latency_ns=25)
    nasdaq = dict(venue="XNAS", latency_ns=50)
    rows = [
        dict(at=at, route=arca, bids=[[99, 5]], asks=[[100, 4]]),
        dict(at=at + 40, route=nasdaq, bids=[[99, 5]], asks=[[100, 4]]),
        dict(at=at + 60, route=arca, bids=[[99, 5]], asks=[[101, 1], [102, 2]], target=5, decided_at=at),
        dict(at=at + 130, route=nasdaq, bids=[[99, 1]], asks=[[100, 2]], target=0, decided_at=at + 61),
    ]
    spec = dict(kind="equity", symbol="X", tick=0.01, initial_cash=10000, fee_per_unit=0, observations=rows)
    result = compare_execution(ExecutionRequest.model_validate(spec))
    assert result["identical"]
    assert [(f["venue"], f["quantity"], Decimal(f["price"])) for f in result["batch"]["fills"]] == [
        ("ARCA", 1, 101),
        ("ARCA", 2, 102),
        ("XNAS", -1, 99),
    ]
    assert result["batch"]["position"] == 2
    rows[1]["route"] = arca
    with pytest.raises(ValueError, match="first available"):
        ExecutionRequest.model_validate(spec)


def test_continuation_rechecks_each_ancestor_in_project_and_review(tmp_path, monkeypatch, capsys):
    from argparse import Namespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.research_lab_routes import register_research_lab_routes
    from src.research_lab.cli import dispatch
    from src.tools.research_lab_tool import ResearchLabTool
    from src.config.accessor import get_env_config
    from src.projects import shared
    from src.projects.lifecycle import research_records, study_evidence
    from src.projects.scheduled import review_checks, save_briefing
    from src.research_lab import service
    from src.scheduled_research.models import ScheduledResearchJob
    from src.tools.path_utils import FileRoots
    from src.tools.project_tool import ProjectWriteTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path / "runs"))
    spec = _actions()
    bars = spec.pop("bars")
    spec["actions"] = []
    jobs = []
    for bar in bars[:3]:
        result = service.run("execution", dict(spec, bars=[bar]))
        assert result["status"] == "completed", result.get("error")
        jobs.append(result)
        spec["previous"] = dict(job_id=result["id"], report_sha256=result["report_sha256"])
    first, middle, last = jobs
    key = last["id"]
    roots = FileRoots.from_config(get_env_config().api)
    shared.reset()
    try:
        store = shared.get_store()
        pid = store.create_project("Minute continuation").project_id
        linked = json.loads(ProjectWriteTool(roots=roots).execute(action="link", id=pid, runs=[{"study_id": key}]))
        assert linked["status"] == "ok", linked
        job = ScheduledResearchJob(id="minute", project_id=pid, prompt="review", schedule="60000")
        note = save_briefing(job, "original", "Review", 1_765_000_000_000)
        filed = store.latest_revision(note)
        edge, = store.edges(pid)
        assert review_checks(store, filed)[edge.edge_id]["status"] == "matches"
        assert service.review_job(key).get("source_check") == {"status": "verified", "checked_files": 6}
        app = FastAPI()
        register_research_lab_routes(app, lambda: None, lambda: None)
        client = TestClient(app)
        endpoint = f"/api/research-lab/jobs/{key}"
        archive = (service.job_root(key) / "report.json").read_bytes()
        for parent, name in [(first, "minute.sqlite"), (middle, "report.json"), (first, "study.json")]:
            path = service.job_root(parent["id"]) / name
            original = path.read_bytes()
            if name == "study.json":
                changed = json.loads(original)
                changed["request"]["initial_cash"] = 42
                path.write_text(json.dumps(changed))
            else:
                path.write_bytes(original + b" ")
            current = service.review_job(key)
            assert current["source_check"]["status"] == "unavailable"
            assert current["evidence_check"] == {"status": "verified", "checked_files": 1}
            assert client.get(endpoint).json()["source_check"] == current["source_check"]
            assert client.get(endpoint + "/report", params={"report_sha256": last["report_sha256"]}).content == archive
            reply = json.loads(ResearchLabTool().execute(action="show", request={"job_id": key}))
            assert reply["source_check"] == current["source_check"]
            capsys.readouterr()
            assert dispatch(Namespace(lab_command="show", job_id=key, json=True)) == 2
            assert json.loads(capsys.readouterr().out)["source_check"] == current["source_check"]
            with pytest.raises(ValueError, match="continuation"):
                service.review_job(key, last["report_sha256"])
            with pytest.raises(ValueError):
                study_evidence(key, roots)
            assert not research_records([edge])[0]["available"]
            assert review_checks(store, filed)[edge.edge_id]["status"] == "unavailable"
            assert service.run("execution", dict(spec, bars=[bars[3]]))["status"] == "failed"
            path.write_bytes(original)
            assert review_checks(store, filed)[edge.edge_id]["status"] == "matches"
        # An identical file via a redirect cannot establish custody of the
        # original ledger. The check must not rewrite the archived study.
        ledger = service.job_root(first["id"]) / "minute.sqlite"
        moved = tmp_path / "earlier.sqlite"
        ledger.rename(moved)
        try:
            assert service.review_job(key)["source_check"]["status"] == "unavailable"
            ledger.symlink_to(moved)
            assert service.review_job(key)["source_check"]["status"] == "unavailable"
            assert review_checks(store, filed)[edge.edge_id]["status"] == "unavailable"
        finally:
            moved.replace(ledger)
        assert service.run("execution", dict(spec, bars=[bars[3]]))["status"] == "completed"
    finally:
        shared.reset()


def test_us_only_does_not_require_a_fictitious_fx_quote(tmp_path):
    data = _actions()
    with_rate = _run(tmp_path, data)
    for row in data["bars"]:
        del row["hkd_per_usd"]
    directory = tmp_path / "usd"
    directory.mkdir()
    assert _run(directory, data) == with_rate
    mixed = _req()
    del mixed["bars"][-1]["hkd_per_usd"]
    with pytest.raises(ValueError, match="including US hours"):
        MinutePortfolio.model_validate(mixed)


@pytest.mark.parametrize(("sold", "lag", "due"), [
    ("2023-10-05T13:30", 2, "2023-10-10T13:30"),
    ("2024-11-08T14:30", 1, "2024-11-12T14:30"),
    ("2024-11-11T14:30", 1, "2024-11-12T14:30"),
    ("2025-10-10T13:30", 1, "2025-10-14T13:30"),
    ("2025-11-10T14:30", 1, "2025-11-12T14:30"),
])
def test_us_bank_closure_delays_cash_without_closing_exchange(tmp_path, sold, lag, due):
    data = _req()
    data["instruments"]["OTHER"] = data["instruments"]["US"]
    del data["instruments"]["0700.HK"]
    data["settlement_sessions"] = {"us": {"2023-01-01": lag}}
    data["fee_periods"][0]["effective"] = "2023-01-01"
    start = _at(sold)
    prices = {"US": 10, "OTHER": 20}
    data["bars"] = [
        _row(start, prices),
        _row(start + N, prices, {"US": ".5", "OTHER": 0}),
        _row(start + 2 * N, prices, {"US": 0, "OTHER": 0}),
    ]
    result = _run(tmp_path, data)
    assert len(result["fills"]) == 2
    sale, = result["pending_sales"]
    assert sale["at"] == str(_at(due))
    assert Decimal(result["balance"]) + Decimal(sale["amount"]) == Decimal(result["equity"])


@pytest.mark.parametrize(("sold", "due"), [
    ("2025-01-24", "2025-02-03"),
    ("2025-12-22", "2025-12-29"),
    ("2025-12-29", "2026-01-02"),
    ("2026-12-29", "2027-01-04"),
    ("2027-02-03", "2027-02-05"),
])
def test_hk_half_day_settlement_follows_effective_date(sold, due):
    from src.paper.calendar import sale_release, session

    trade = session("hk", date.fromisoformat(sold))
    assert sale_release("hk", trade, 2).day == date.fromisoformat(due)


@pytest.mark.parametrize("start,step,expected", [
    (5, ".001", ("5.005", "4.998")),
    (5, ".01", ("5.01", "4.99")),
    (1, ".001", ("1.002", "0.999")),
    (10, ".001", ("10.01", "9.995")),
])
def test_etp_crosses_tick_boundary_after_slippage(tmp_path, start, step, expected):
    data = _req()
    hk = _at("2025-01-02T01:30")
    data["instruments"]["ETF.HK"] = dict(market="hk", lot=100, tick=step, is_etf=True)
    del data["instruments"]["0700.HK"]
    data.update(slippage_bps=1, bars=[
        _row(hk, {"ETF.HK": start}),
        _row(hk + N, {"ETF.HK": start}, {"ETF.HK": 0.1}),
        _row(hk + 2 * N, {"ETF.HK": start}, {"ETF.HK": 0}),
    ])
    result = _run(tmp_path, data)
    assert [Decimal(row["price"]) for row in result["fills"]] == list(map(Decimal, expected))


@pytest.mark.parametrize("day,start,step,expected", [
    ("2025-08-01", 50, ".001", ("50.05", "49.95")),
    ("2025-08-04", 50, ".001", ("50.05", "49.98")),
    ("2025-08-04", 20, ".001", ("20.02", "19.99")),
    ("2026-07-31", 10, ".001", ("10.01", "9.99")),
    ("2026-08-03", 10, ".001", ("10.01", "9.995")),
    ("2025-08-04", 50, ".01", ("50.01", "49.99")),
])
def test_hk_stock_dated_ticks_after_impact(tmp_path, day, start, step, expected):
    data = _req()
    hk = _at(day + "T01:30")
    symbol = "0700.HK"
    data["instruments"][symbol]["tick"] = step
    data.update(slippage_bps=1, bars=[
        _row(hk, {symbol: start}),
        _row(hk + N, {symbol: start}, {symbol: 0.1}),
        _row(hk + 2 * N, {symbol: start}, {symbol: 0}),
    ])
    result = _run(tmp_path, data)
    assert [Decimal(row["price"]) for row in result["fills"]] == list(map(Decimal, expected))
