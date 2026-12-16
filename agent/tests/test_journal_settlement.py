"""Execution-time FX evidence for private journal imports."""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from src.personal.settlement import verify_settlement
from src.personal.study import journal


def test_mixed_cash_legs_and_replay(tmp_path):
    path = tmp_path / "mixed.csv"
    path.write_text(
        "datetime,symbol,side,qty,price,amount,commission,platform fee,price_currency,commission_currency,fx_EUR,fx_HKD\n"
        "2025-01-03,AAPL,dividend,0,0,EUR 8,0,0,,,1.25,\n"
        "2025-01-02,AAPL,buy,10,40,,4,0.50,EUR,HKD,1.25,0.125\n"
    )
    buy, credit = journal(path)
    assert Decimal(buy["price"]) == 50 and Decimal(buy["amount"]) == 500
    assert Decimal(buy["fee"]) == 1 and Decimal(credit["amount"]) == 10
    assert verify_settlement(buy, "USD") == {"HKD", "EUR"}
    assert verify_settlement(credit, "USD") == {"EUR"}
    buy["settlement"]["legs"][0]["rate"] = "0.15"
    with pytest.raises(ValueError, match="journal_settlement_mismatch"):
        verify_settlement(buy, "USD")


@pytest.mark.parametrize("columns,values,error", [
    ("currency", "EUR", "journal_rate_required"),
    ("fee_currency,fx_EUR", "EUR,0", "journal_rate_required"),
    ("currency,fx_EUR", "EUR,NaN", "journal_rate_required"),
    ("currency,fx_EUR", "EUR,-1", "journal_rate_required"),
    ("currency,fx_EUR", "EUR,1.1234567890123", "journal_rate_required"),
    ("currency,fx_EUR,fx_EUR", "EUR,1,2", "journal_currency_ambiguous"),
    ("currency,币种", "EUR,USD", "journal_currency_ambiguous"),
    ("currency", "USDT", "journal_currency_invalid"),
    ("currency,fx_USD", "USD,2", "journal_currency_invalid"),
])
def test_bad_currency_evidence_blocks_import(tmp_path, columns, values, error):
    path = tmp_path / "bad.csv"
    path.write_text(f"datetime,symbol,side,qty,price,fee,{columns}\n2025-01-02,AAPL,buy,10,40,1,{values}\n")
    with pytest.raises(ValueError, match=error + ": 2"):
        journal(path)


@pytest.mark.parametrize("amount", ["EUR 5", "5€", "5USD0", "USD 5 EUR", "5¥"])
def test_conflicting_or_embedded_currency_labels(tmp_path, amount):
    path = tmp_path / "bad.csv"
    path.write_text(f"Date,Symbol,Side,Quantity,Price,Commission,Currency\n2025-01-02,AAPL,buy,1,40,{amount},USD\n")
    with pytest.raises(ValueError, match="journal_currency_invalid: 2 commission"):
        journal(path)


def test_chinese_and_native_currency(tmp_path):
    path = tmp_path / "china.csv"
    path.write_text("成交时间,证券代码,操作,成交数量,成交价格,手续费,费用币种,fx_USD\n"
                    "2025-01-02,600000,买入,100,￥10,1,USD,7.15\n")
    trade, = journal(path)
    assert Decimal(trade["fee"]) == Decimal("7.15")
    assert verify_settlement(trade, "CNY") == {"USD"}


def test_non_hkd_counter_cannot_use_hkd_ledger():
    from src.personal.store import fetch_frames

    day = date(2025, 1, 2)
    with pytest.raises(ValueError, match="journal_unsupported_quote_currency"):
        fetch_frames(None, {"80700.HK"}, day, day, datetime(2025, 1, 3, tzinfo=timezone.utc))


@pytest.mark.parametrize("amount", ["0.004", "-0.005", "1000000000000000.01", "1e200"])
def test_external_cash_precision_across_import_surfaces(tmp_path, monkeypatch, capsys, amount):
    import json
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from cli.commands import paper_trade
    from cli.commands.parser import build_parser
    from src.api import paper_trade_routes as routes
    from src.personal import store
    from src.tools.paper_account_tool import PaperTradeTool

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    day = "2025-07-07"
    req = dict(action="import", journal_path="uploads/ledger.csv", cash=100, through=day, flows={day: amount})
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_settings_write_auth] = lambda: None
    with TestClient(app) as client:
        response = client.post("/api/personal-strategies", json=req)
    assert response.status_code == 422 and "flows" in response.text
    assert "flows" in json.loads(PaperTradeTool().execute(**req))["error"]
    args = build_parser().parse_args(["paper", "import", "--journal-path", req["journal_path"],
                                      "--cash", "100", "--through", day, "--flows", '{"2025-07-07":' + amount + '}'])
    assert paper_trade.dispatch(args) == 1
    assert "flows" in capsys.readouterr().out
    with pytest.raises(ValueError, match="cash"):
        store.ingest(None, tmp_path / "missing.csv", 100, date.fromisoformat(day),
                     datetime.now(timezone.utc), flows={day: amount})
    assert not (tmp_path / "shadow").exists()


def test_opening_withdrawal_cannot_spend_later_sale_proceeds():
    import pandas as pd
    from src.personal.study import reconstruct

    frame = pd.DataFrame(dict(open=[10.], high=[11.], low=[9.], close=[10.], volume=[1000]),
                         index=pd.to_datetime(["2025-07-07"]))
    fill = dict(when="2025-07-07", symbol="AAPL.US", side="sell", qty=1, price="10", fee="0")
    with pytest.raises(ValueError, match="opening_cash"):
        reconstruct([fill], {"AAPL.US": frame, "SPY.US": frame}, 5,
                    initial={"AAPL.US": {"qty": 1, "avg_cost": 10}}, flows={"2025-07-07": -6})


@pytest.mark.parametrize("raw", [
    '{"2025-07-07":2,"2025-07-07":-1}',
    '{"2025-07-07":2,"2025-07-07T00:00:00":-1}',
    '{"2025-07-07":1000000000000000.01}',
    '{"2025-07-07":1.00000000000000001}',
])
def test_http_import_cannot_lose_amounts_in_json_parser(monkeypatch, raw):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api import paper_trade_routes as routes

    monkeypatch.setattr(routes, "execute", lambda req: pytest.fail("lossy request reached import"))
    app = FastAPI()
    routes.register_paper_trade_routes(app)
    app.dependency_overrides[routes.require_settings_write_auth] = lambda: None
    body = '{"action":"import","cash":100,"through":"2025-07-07","journal_path":"ledger.csv","flows":' + raw + '}'
    with TestClient(app) as client:
        response = client.post("/api/personal-strategies", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 422


def test_cli_preserves_signed_amounts_and_rejects_duplicate_dates():
    from cli.commands.parser import build_parser
    from src.personal.service import PersonalAction

    cmd = ["paper", "import", "--journal-path", "ledger.csv", "--through", "2025-07-07", "--cash", "0", "--flows"]
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([*cmd, '{"2025-07-07":5,"2025-07-07":-6}'])
    args = parser.parse_args([*cmd, '{"2025-07-07":-1.20}'])
    assert PersonalAction(action="import", flows=args.flows).flows == {date(2025, 7, 7): Decimal("-1.20")}
