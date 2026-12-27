"""Read-only integration tests with dated synthetic evidence."""

import json
from copy import deepcopy

import pytest

from src.portfolio.service import PortfolioService
from src.portfolio.review import example
from src.tools.portfolio_tool import PortfolioSummaryTool


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    return PortfolioService().review


def test_recovery_never_resends(run):
    d = example()["execution"]
    result = run(dict(execution=d))["execution"]
    assert result["first"]["stage"] == "fill" and not result["resend"]
    assert "unknown_fill" in result["recovery"]
    d["actual"]["events"][2]["status"] = "unknown"
    assert run(dict(execution=d))["execution"]["unknown"] == 1
    d["actual"]["version"] = "other"
    assert run(dict(execution=d))["execution"]["conflicts"] == ["version"]


def test_two_formats_restart_late_fill_and_cancel(run):
    d = example()["imports"]
    r = run(dict(imports=d))["imports"]
    assert r["status"] == "unknown" and r["cursor"] is None
    assert r["duplicates"] == 1 and r["positions"] == {"DEMO.US": 6}
    order = r["orders"][0]
    assert (order["fees"], order["resting"], order["unfilled"]) == (0.6, 0, 4)
    header, *lines = d["csv_text"].splitlines()
    d["csv_text"] = "\n".join([header, *reversed(lines)])
    assert PortfolioService().review(dict(imports=d))["imports"] == r
    assert run(dict(imports=dict(d, cutoff="2026-12-21T15:03Z")))["imports"]["deferred"] == 2
    futu = dict(
        d,
        format="futu",
        csv_text=d["csv_text"]
        .replace("datetime", "Date,Time")
        .replace("symbol,side,quantity,price,fee", "Symbol,Side,Quantity,Price,Commission")
        .replace("21T15:01Z,", "21,10:01:00,")
        .replace("21T15:02Z,", "21,10:02:00,"),
    )
    assert run(dict(imports=futu))["imports"]["orders"] == r["orders"]
    d["csv_text"] += "\n" + lines[1].replace("101", "99")
    assert run(dict(imports=d))["imports"]["positions"] is None
    with pytest.raises(ValueError, match="account_scope"):
        run(dict(imports=dict(d, account="B")))


def test_paths_and_lots(run):
    j = example()["journal"]
    row = run(dict(journal=j))["journal"]["rows"][0]
    assert (row["mfe"], row["mae"], row["net"]) == (60, -48, 58.74)
    assert row["rule_net"] == pytest.approx(-1.2)
    j["bars"].pop(0)
    j["rule"]["defined_at"] = "2026-12-24T15:00Z"
    row = run(dict(journal=j))["journal"]["rows"][0]
    assert row["mfe"] is None and row["reason"] == "late_rule"
    d = example()["imports"]
    header = d["csv_text"].splitlines()[0]
    lines = [header]
    for i, (day, side, qty) in enumerate(
        [(21, "buy", 6), (21, "buy", 4), (22, "sell", 3), (23, "sell", 4), (24, "sell", 8)]
    ):
        at = f"2026-12-{day}T15:0{i}Z"
        lines.append(f"Example,A,USD,paper,{at},{at},o{i},{qty},fill,f{i},,DEMO.US,{side},{qty},100,1")
    d["csv_text"] = "\n".join(lines)
    j.update(fills=[], source="Example", use_import=True, start="2026-12-23", lots={"f2": "f1"})
    result = run(dict(imports=d, journal=j))["journal"]
    assert result["prior"] == [dict(lot="f1", close_id="f2", quantity=3)]
    assert sum(r["quantity"] for r in result["rows"]) == 12
    assert result["open_lots"][0]["quantity"] == 5


def test_protected_slices(run):
    d = example()["simulation"]

    def replay():
        return run(dict(simulation=d))["simulation"]["twap"]

    r = replay()
    assert sum(r["schedule"]) == r["bought"] + r["unfilled"] == 30
    assert r["rows"][1]["protected"] == 8 and r["trigger"] == "take" and r["sold"] == 18
    before = deepcopy(d)
    d["bars"][-1].update(low=80)
    assert replay()["reason"] == "ambiguous_bar"
    d["bars"][-1].update(cancel="unknown")
    assert replay()["reason"] == "cancel_unknown"
    assert PortfolioService().review(dict(simulation=before))["simulation"]["twap"] == r


def test_actions_reuse_and_recovery(run):
    d = example()
    h = d["history"]
    result = run(d)["history"]
    assert (result["remaining"], result["cash"], result["receivable"], result["symbol"]) == (12, 0, 6, "NEW.US")
    assert result["rows"][1]["reference"] == 50
    h["actions"].append(dict(symbol="NEW.US", day="2026-12-24", delist=True, cash=10))
    assert run(d)["history"]["cash"] == 120
    h["listings"].append(dict(h["listings"][0], security="issuer-B"))
    with pytest.raises(ValueError, match="ambiguous"):
        run(d)
    imp = d["imports"]
    imp["csv_text"] = "\n".join(
        line + "," + n for line, n in zip(imp["csv_text"].splitlines(), ["sequence", "2", "1", "1"])
    )
    imp.update(
        cursor=0,
        disconnected_at="2026-12-21T15:00Z",
        restored_at="2026-12-21T15:07Z",
        restored_positions={"DEMO.US": 6},
    )
    recovered = run(dict(imports=imp))["imports"]
    assert recovered["cursor"] == 2 and recovered["status"] == "matched"
    imp["cursor"] = 1
    assert "sequence_gap" in run(dict(imports=imp))["imports"]["conflicts"]


def test_portfolio_to_queue_and_back(run):
    from pathlib import Path

    tape = json.loads((Path(__file__).parents[2] / "frontend/src/components/projects/examples/tape.json").read_text())
    d = dict(execution=example()["execution"], tape=tape)
    tape["depth"]["observations"][0]["target"] = 9
    with pytest.raises(ValueError, match="signed parent"):
        run(d)
    tape["depth"]["observations"][0]["target"] = 10
    pytest.importorskip("nautilus_trader")
    result = run(d)["tape"]
    assert result["parent"]["order"] == "leg1" and result["identical"]
    assert (result["orders"][0]["ahead"], result["orders"][0]["filled"], result["orders"][0]["cancelled"]) == (5, 6, 4)


def test_execution_import_requires_exact_scope(run):
    d = example()
    execution = d["execution"]
    execution["actual"]["events"] = []
    execution["use_import"] = True
    execution["expected"]["events"] = [
        dict(
            key="f1",
            order="o1",
            symbol="DEMO.US",
            stage="fill",
            side="buy",
            quantity=10,
            price=101,
            fee=0.6,
            at="2026-12-21T15:01Z",
        )
    ]
    assert run(d)["execution"]["first"]["differences"] == ["quantity"]
    execution["restart"]["account"] = "other"
    with pytest.raises(ValueError, match="match account"):
        run(d)


def test_protection_from_workspace_receipts(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots
    from src.product.result_artifacts import persist_calculation_result

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    roots = FileRoots.from_config(get_env_config().api)
    tool = PortfolioSummaryTool(roots=roots)
    root = tmp_path / "runs" / "receipt"
    symbol = "AAPL.US"

    def pin(rows, basis, adjustment="raw"):
        meta = dict(source="local", quote_currency="USD", volume_unit="shares", adjustment=adjustment,
                    timestamp_basis=basis, timezone="America/New_York")
        saved = persist_calculation_result(json.dumps({symbol: rows, "_provenance": {symbol: meta}}),
                                           root, roots=roots, export_csv=True)
        return json.loads(saved)["_result_file"]["sha256"]

    first = datetime.fromisoformat("2025-01-03T09:30:00-05:00")
    minute = [dict(trade_date=(first+timedelta(minutes=i*5)).isoformat(), low=95 if i else 99,
                   high=103 if i else 105, close=100, volume=100.) for i in range(78)]
    daily = [dict(trade_date=f"2025-01-0{d}", low=95, high=105, close=100, volume=7800.) for d in (2, 3)]
    args = dict(symbol=symbol, currency="USD", participation=.1, slices=2, cash=5000, quantity=20, take=104, stop=96,
                market_result=pin(daily, "session_date"), detail_day="2025-01-03",
                detail_result=pin(minute, "bar_open"))

    def call(**changes):
        return json.loads(tool.execute(review=dict(simulation=dict(args, **changes)), run_dir=str(root)))

    result = call()["simulation"]["twap"]
    assert result["trigger"] == "take" and result["rows"][-1]["trigger_at"].startswith("2025-01-03T09:35")
    assert call(detail_result=pin(minute[:-1], "bar_open"))["simulation"]["twap"]["reason"] == "ambiguous_bar"
    assert call(detail_result=pin(minute, "bar_open", "split_dividend"))["status"] == "error"
    assert call(bars=[])["status"] == "error"
    assert call(detail_result="../other")["status"] == "error"
    assert json.loads(tool.execute(review=dict(simulation=args), run_dir=str(root.parent/"other")))["status"] == "error"
    (root/"tool-results"/args["market_result"]/"result.json").write_text("{}")
    assert call()["status"] == "error"
