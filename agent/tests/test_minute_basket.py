"""Cash competition, tick rounding, broker evidence and calendar gaps in minute replay."""

from datetime import datetime
from decimal import Decimal
import json

import pytest

from src.paper.minute_basket import MinuteBasket, compare_basket
from src.paper.fees import calculate

T = 1733153400000000000
MINUTE = 60_000_000_000


def _tape():
    bars = [
        dict(at=str(T + i * MINUTE), open={"AAA": 10, "BBB": 5}, volume={"AAA": 1000, "BBB": 2000}) for i in range(3)
    ]
    bars[1].update(weights={"BBB": 0.5, "AAA": 0.5}, decided_at=str(T))
    bars[2].update(weights={"BBB": 1, "AAA": 0}, decided_at=str(T + MINUTE))
    return dict(
        kind="minute_basket",
        initial_cash=1000,
        participation=1,
        slippage_bps=0,
        impact=0,
        fee_periods=[dict(effective="2024-01-01", commission_per_share=0.01, commission_min=1)],
        bars=bars,
    )


def _check(tape):
    req = MinuteBasket.model_validate(tape)
    assert MinuteBasket.model_validate(json.loads(json.dumps(req.model_dump()))) == req
    result = compare_basket(req)
    assert result["batch"] == result["incremental"]
    return result


def test_cash_competition_sells_first_and_reserves_both_minimums():
    data = _tape()
    journal = _check(data)["batch"]
    assert [(f["symbol"], f["quantity"]) for f in journal["fills"]] == [
        ("AAA", 49),
        ("BBB", 99),
        ("AAA", -49),
        ("BBB", 100),
    ]
    assert journal["balance"] == "1.00" and journal["positions"] == {"AAA": 0, "BBB": 199}
    assert journal["equity"] == "996.00"
    for bar in data["bars"]:
        bar["open"] = dict(reversed(bar["open"].items()))
    assert _check(data)["batch"] == journal


def test_zero_volume_and_current_volume_are_distinct():
    data = _tape()
    data["bars"][0]["volume"] = {"AAA": 0, "BBB": 8}
    data["bars"][1]["volume"]["BBB"] = 0
    data["participation"] = 0.5
    journal = _check(data)["batch"]
    assert [o["filled"] for o in journal["orders"]] == [0, 4, 0]
    assert [o.get("rejected") for o in journal["orders"]] == ["volume_cap", None, "volume_cap"]


def test_monthly_tier_and_new_period_apply_only_on_execution():
    data = _tape()
    data["fee_periods"] = [
        dict(effective="2024-01-01", commission_per_share=".10", tiers=[dict(after=45, per_share=".02")])
    ]
    fills = _check(data)["batch"]["fills"]
    assert fills[0]["fee"] == "4.90"
    assert Decimal(fills[1]["fee"]) == fills[1]["quantity"] * Decimal(".02")
    # Last two minutes of the Friday half-day then Monday's next session.
    at = [
        int(datetime.fromisoformat(t + "+00:00").timestamp()) * 10**9
        for t in ["2024-11-29T17:58", "2024-11-29T17:59", "2024-12-02T14:30"]
    ]
    for i, row in enumerate(data["bars"]):
        row["at"] = str(at[i])
        if i:
            row["decided_at"] = str(at[i - 1])
    data["fee_periods"].append(
        dict(effective="2024-12-01", commission_per_share=".03", tiers=[dict(after=1, per_share=".01")])
    )
    result = _check(data)["batch"]
    assert [f["fee"] for f in result["fills"]][2] == "1.47"
    assert result["sessions"]["2024-12-02"]["month_shares"] == sum(abs(f["quantity"]) for f in result["fills"][2:])


def test_sell_only_terms_cap_and_rounding():
    data = _tape()
    data["fee_periods"][0].update(
        commission_cap_rate=".01",
        sec_fee_rate=".0000192",
        sec_rounding="ceil_cent",
        taf_per_share=".000195",
        taf_cap=".01",
    )
    terms = MinuteBasket.model_validate(data).fee_periods[0]._params(0)
    day = datetime.fromtimestamp(T // 10**9).date()
    assert calculate(terms, "us", day, "buy", 1, Decimal("1")).total == Decimal(".01")
    fee = calculate(terms, "us", day, "sell", 100, Decimal("1"))
    assert fee.total == Decimal("1.02")
    assert fee.breakdown["sec_fee"] == fee.breakdown["taf"] == Decimal(".01")


@pytest.mark.parametrize("bad", ["gap", "missing", "same", "delay", "empty", "leveraged", "uncovered", "volume"])
def test_incomplete_and_noncausal_inputs_are_refused(bad):
    data = _tape()
    first, middle, last = data["bars"]
    if bad == "gap":
        last["at"] = str(T + 3 * MINUTE)
    elif bad == "missing":
        del middle["open"]["AAA"]
    elif bad == "same":
        middle["decided_at"] = middle["at"]
    elif bad == "delay":
        last["decided_at"] = first["at"]
    elif bad == "empty":
        middle["weights"] = {}
    elif bad == "leveraged":
        middle["weights"]["AAA"] = 0.6
    elif bad == "uncovered":
        data["fee_periods"][0]["effective"] = "2025-01-01"
    else:
        first["volume"]["AAA"] = None
    with pytest.raises(ValueError):
        MinuteBasket.model_validate(data)


def test_broker_is_not_a_price_or_fee_input():
    data = _tape()
    evidence = dict(currency="USD", balance="1", positions={"AAA": 0, "BBB": 199})
    data["broker"] = evidence
    evidence["fills"] = [
        dict(at=str(T + i * MINUTE), symbol=s, quantity=q, price=p, fee="1")
        for i, s, q, p in [(1, "AAA", 49, 10), (1, "BBB", 99, 5), (2, "AAA", -49, 10), (2, "BBB", 100, 5)]
    ]
    partial = _check(data)
    assert partial["broker_check"]["status"] == "partial" and not partial["identical"]
    evidence["orders"] = [
        dict(at=str(T + i * MINUTE), symbol=s, requested=r, submitted=n, filled=n)
        for i, s, r, n in [(1, "AAA", 50, 49), (1, "BBB", 100, 99), (2, "AAA", -49, 49), (2, "BBB", 100, 100)]
    ]
    assert _check(data)["broker_check"]["unchecked"] == ["fills.components"]
    for row in evidence["fills"]:
        row["components"] = dict(commission="1", sec_fee="0", taf="0")
    assert _check(data)["broker_check"]["status"] == "matched"
    evidence["fills"][0]["fee"] = "1.000001"
    evidence["positions"]["AAA"] = 1
    drift = _check(data)
    assert drift["batch"] == partial["batch"]
    assert set(drift["differences"]) == {"broker.fills", "broker.positions"}


def test_agent_and_archived_job(tmp_path, monkeypatch):
    from src.tools.research_lab_tool import ResearchLabTool
    from src.research_lab.service import review_job

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    job = json.loads(ResearchLabTool().execute(action="execution", request=_tape()))
    assert job["status"] == "completed"
    report = review_job(job["id"], job["report_sha256"])["result"]
    assert report["identical"] and report["incremental"]["positions"] == {"AAA": 0, "BBB": 199}


def test_volume_discount_can_make_a_larger_basket_affordable():
    data = _tape()
    data["bars"] = data["bars"][:2]
    for row in data["bars"]:
        row["open"] = {"AAA": 1, "BBB": 1}
    data["initial_cash"] = 100
    data["bars"][1]["weights"] = {"AAA": ".25", "BBB": ".75"}
    data["fee_periods"] = [
        dict(effective="2024-01-01", commission_per_share=".10", tiers=[dict(after=24, per_share=0)])
    ]
    # 23 + 71 costs 103.40, yet 24 + 73 costs 99.40 after the discount.
    result = _check(data)["batch"]
    assert result["positions"] == {"AAA": 24, "BBB": 73}
    assert result["balance"] == "0.60"
