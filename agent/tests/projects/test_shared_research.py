"""Two monthly top-five rules share capital and an isolated Paper account."""

import csv
import json
import pytest
from src.projects.panel import resolve
from src.projects.basket import allocate
from src.projects.cadence import tick
from .test_research_panel import sample, freeze, put, strategy


def saved(store, ref):
    return json.loads(store.get_revision(ref).content)["result"]


def test_allocations():
    a, b = allocate([100, -60], 25)
    assert (a["internal"], a["external"], a["remaining"]) == (60, 25, 15)
    assert (b["internal"], b["external"], b["remaining"]) == (-60, 0, 0)


def test_shared(store, project):
    st = strategy(store, project)
    raw = sample(100, 43)
    old = []
    newer = []
    dates = sorted({v["day"] for v in raw if v["kind"] == "bar"})
    for v in raw:
        i = int(v["security"])
        if v["kind"] == "fundamental":
            v["value"] += i
            old.append(dict(v, metric="cfo", value=i + 3.0, version="cfo"))
        if v["kind"] == "member" and i >= 98:
            newer.append(
                dict(
                    v,
                    member=False,
                    day="2026-10-30",
                    published="2026-10-30T12:00Z",
                    received="2026-10-30T12:00Z",
                    version="exit",
                    exit_return=0.0,
                )
            )
        if v["kind"] == "bar" and v["day"] == "2026-10-01":
            v["volume"] = 250
        if v["kind"] == "bar" and i == 99 and v["day"] == "2026-11-02":
            v["volume"] = 0
        (newer if v["day"] > "2026-10-02" else old).append(v)
    initial = freeze(store, st, old, metrics={"cfo": "USD"})
    config = dict(panel=initial, directory=True, event_mode="pulse", event_sessions=2, metrics={"cfo": "USD"})
    preview = put(store, st, "panel-feed", rule=config)
    on = put(store, st, "panel-feed", action="enable", previous=preview)
    ref = saved(store, on)["panel"]
    report, rows = resolve(store, st, ref)
    assert [r["event"] for r in rows if r["symbol"] == "DEMO.US"][1:4] == [1, 1, 0]
    rules = []
    for i, k in enumerate(["surprise", "cfo"]):
        rule = put(
            store,
            st,
            "panel-rule",
            panel=ref,
            text=k,
            weight=1.0,
            cadence="monthly",
            tests=[dict(metric="surprise", op="gt", value=0), dict(metric="cfo", op="gt", value=2 + i)],
        )
        rules.append(dict(revision=rule, top_n=5, rank_by=k, share=0.5))
    settings = dict(
        panel=ref,
        rules=rules,
        cash=100000.0,
        participation=0.1,
        through=report["result"]["end"],
        flows=[dict(id="deposit", amount_usd=1000.0, day="2026-10-01")],
        dividends=[dict(symbol=rows[99]["symbol"], source="issuer", day="2026-10-02", pay="2026-10-06", amount=0.1)],
    )
    twice = [
        dict(id=i, day="2026-10-01", amount_usd=1000.0, actual_usd=1000.0, actual_day="2026-10-01", receipt="x")
        for i in ("a", "b")
    ]
    with pytest.raises(ValueError, match="duplicate cash receipt"):
        put(store, st, "basket-replay", **dict(settings, flows=twice))
    with pytest.raises(ValueError, match="unknown ranking field"):
        put(store, st, "basket-replay", **dict(settings, rules=[dict(r, rank_by="future") for r in rules]))
    ranked = [dict(r, rank_by=key) for r, key in zip(rules, ("close", "volume"))]
    assert put(store, st, "basket-replay", **dict(settings, rules=ranked))
    history = put(store, st, "basket-replay", **settings)
    settings["dividends"] *= 2
    shadow = put(store, st, "basket-replay", **settings, compare=history)
    a = saved(store, shadow)
    assert a["first"] is None and a["account"] != saved(store, history)["account"]
    assert sum(r["flow"] for r in a["rows"]) == 1000
    assert len(a["members"]) == 5
    assert all(t["filled"] == 25 for t in a["rows"][-2]["fills"])
    folder = store.project_dir(project.project_id) / "panel-imports"
    newer.append(dict(raw[2], version="new", value=130.0, published="2026-10-06T14:00Z", received="2026-10-07T14:00Z"))
    with (folder / "next.csv").open("w") as f:
        writer = csv.DictWriter(f, fieldnames=sorted(set().union(*(r.keys() for r in newer))))
        writer.writeheader()
        writer.writerows(newer + [newer[-1]])
    tick()
    current = next(r for r in store.list_notes() if r.schema == "panel-feed/v1")
    fresh = saved(store, current.revision_id)
    assert fresh["changed"] == len(newer) and fresh["late"] == 1
    tick()
    assert next(r for r in store.list_notes() if r.schema == "panel-feed/v1").revision_id == current.revision_id
    ext = dict(settings, panel=fresh["panel"], previous=shadow, compare=history, through=dates[-1])
    b = saved(store, put(store, st, "basket-replay", **ext))
    assert b["account"] == a["account"]
    assert b["rows"] == saved(store, put(store, st, "basket-replay", **ext))["rows"]
    assert any(t.get("reason") == "suspended" for r in b["rows"] for t in r["fills"])
    for r in b["rows"]:
        assert sum(s["cash"] for s in r["sleeves"]) == pytest.approx(r["cash"])
        assert sum(s["pnl"] for s in r["sleeves"]) == pytest.approx(
            r["nav"] - (101000 if r["day"] >= "2026-10-01" else 100000)
        )
    assert sum(s["dividend"] for r in b["rows"] for s in r["sleeves"]) > 0


def test_pause_and_conversion(store, project):
    st = strategy(store, project)
    raw = sample(1, 10)
    event_day = "2026-09-14"
    raw.append(
        dict(
            raw[0],
            day=event_day,
            symbol="NEW.US",
            published=event_day + "T12:00Z",
            received=event_day + "T12:00Z",
            version="rename",
            member=False,
            exit_return=0.0,
        )
    )
    for v in raw:
        if v["kind"] == "bar" and v["day"] >= event_day:
            v.update(symbol="NEW.US", volume=0)
            for k in ("open", "close", "high", "low"):
                v[k] /= 2
    pin = freeze(store, st, raw)
    paused = put(
        store,
        st,
        "cooldown",
        losses=2,
        drawdown=0.1,
        cooldown=3,
        days=[
            dict(day=day, nav=100.0 - 2 * i, target=0.4, current=0.0, valid=True)
            for i, day in enumerate(("2026-09-04", "2026-09-08", "2026-09-09"))
        ],
    )
    rules = []
    for n in (0, 1):
        ref = put(store, st, "panel-rule", panel=pin, text=f"surprise > {n}", weight=0.5)
        rules.append(dict(revision=ref, pause=paused if not n else "", rank_by="surprise", share=0.5, top_n=1))
    change = dict(day=event_day, old_symbol="DEMO.US", new_symbol="NEW.US", source="filing", ratio=2.0)
    config = dict(
        panel=pin,
        cash=100000.0,
        rules=rules,
        participation=0.1,
        through="2026-09-10",
        conversions=[change, change],
        margin=1000.0,
        flows=[dict(id="withdraw", day=event_day, amount_usd=-2000.0)],
    )
    pin1 = put(store, st, "basket-replay", **config)
    config.update(previous=pin1, through=raw[-2]["day"])
    rows = saved(store, put(store, st, "basket-replay", **config))["rows"]
    for v in rows[2:5]:
        a, b = v["sleeves"]
        assert a["paused"] and not a["holdings"] and a["blocked"] and b["holdings"]
        assert v["protectedCash"] == 3000
    assert not rows[5]["sleeves"][0]["paused"]
    assert rows[-1]["holdings"] == {"NEW.US": rows[4]["holdings"]["DEMO.US"] * 2}
    assert rows[-1]["fills"][0]["reason"] == "suspended"
    assert rows == saved(store, put(store, st, "basket-replay", **config))["rows"]


def test_month_end_guards_next_open(store, project):
    st = strategy(store, project)
    panel = freeze(store, st, sample(n=64))
    pause = put(
        store,
        st,
        "cooldown",
        losses=2,
        drawdown=0.1,
        cooldown=2,
        days=[dict(day=f"2026-09-{28 + i}", nav=100.0 - 2 * i, target=0.4, current=0.0, valid=True) for i in range(3)],
    )
    rules = [
        dict(
            revision=put(store, st, "panel-rule", panel=panel, text=f"monthly surprise > {i}", weight=0.5),
            pause=pause if not i else "",
            rank_by="surprise",
            share=0.5,
            top_n=1,
        )
        for i in range(2)
    ]
    config = dict(panel=panel, cash=100000.0, rules=rules, participation=0.1)
    previous = ""
    for end in ("2026-10-01", "2026-11-02", "2026-12-01"):
        previous = put(store, st, "basket-replay", **config, through=end, previous=previous)
        a, b = saved(store, previous)["rows"][-1]["sleeves"]
        assert b["holdings"] and not b["paused"]
        assert a["paused"] == (end != "2026-12-01") and bool(a["holdings"]) != a["paused"]

    from src.portfolio.review import example

    case = example()
    case["plan"].update(find_alternative=True)
    review = {k: case[k] for k in ("snapshot_id", "plan", "disclosures")}
    proof = put(store, st, "panel-review", paper=previous, symbol="DEMO.US", review=review, decision="keep reserve")
    assert saved(store, proof)["original"] == pytest.approx(0.5)
    assert len(saved(store, proof)["rule"]) == 2
    future = freeze(store, st, sample(n=90))
    result = saved(
        store,
        put(
            store,
            st,
            "decision-review",
            review=proof,
            panel=future,
            through=sample(n=90)[-1]["day"],
            outcome="unfilled",
            source="paper",
        ),
    )
    assert result["actual"]["residual"] == pytest.approx(0)


def test_two_sleeves_match_fractional_cent_paper_booking(store, project):
    st = strategy(store, project)
    raw = sample(2, 5)
    for item in raw:
        if item["kind"] == "bar":
            value = [333.26001, 770.58002][int(item["security"])]
            item.update(open=value, high=value+1, low=value-1, close=value, volume=10000)
    panel = freeze(store, st, raw)
    specs = []
    for weight in (.3, .4):
        rule = put(store, st, "panel-rule", panel=panel, text="members",
                   tests=[dict(metric="member", op="gt", value=0)], weight=weight)
        specs.append(dict(revision=rule, top_n=2, rank_by="close", share=.5))
    result = saved(store, put(store, st, "basket-replay", panel=panel, rules=specs, cash=10000.,
                              participation=.1, through="2026-09-11"))
    day = result["rows"][1]
    assert day["cash"] == 7563.12
    assert sum(s["cash"] for s in day["sleeves"]) == pytest.approx(7563.12)
    assert any(a["rounding"] for trade in day["fills"] for a in trade["allocation"])



def test_repeated_feed_preview_preserves_panel_version(store, project):
    st = strategy(store, project)
    raw = sample(1, 5)
    last = raw.pop()
    initial = freeze(store, st, raw)
    extra = put(store, st, "panel-part", records=[last])
    params = dict(panel=initial, parts=[extra], event_sessions=2)
    first = saved(store, put(store, st, "panel-feed", rule=params))
    count = len([v for v in store.list_notes(project.project_id) if v.schema == "history-panel/v1"])
    repeat = saved(store, put(store, st, "panel-feed", rule=params))
    assert repeat["version"] == first["version"] and repeat["panel"] == first["panel"]
    assert count == len([v for v in store.list_notes(project.project_id) if v.schema == "history-panel/v1"])
    successor = saved(store, put(store, st, "panel-feed", rule=dict(params, panel=first["panel"])))
    assert successor["changed"] == 0 and successor["panel"] == first["panel"]
    wrong = put(store, st, "panel-part", records=[dict(last, volume=99)])
    with pytest.raises(ValueError, match="conflicting edition"):
        put(store, st, "panel-feed", rule=dict(params, panel=first["panel"], parts=[wrong]))
