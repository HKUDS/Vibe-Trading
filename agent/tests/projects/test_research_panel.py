"""Frozen observations, strategy compilation and native daily replay."""

from datetime import date, timedelta
from src.projects.thesis_case import write
from src.projects.panel import resolve
from src.projects.panel_trial import execute, TRIAL, PAPER
from src.tools.path_utils import FileRoots
from src.config.accessor import get_env_config
from src.paper.calendar import session


def put(store, idea, schema, **data):
    return write(store, idea, dict(schema=schema + "/v1", input=data), "user")["revision"]


def sample(count=1, n=12):
    start = date(2026, 9, 4)
    days = [s for j in range(140) if (s := session("us", start + timedelta(days=j)))][:n]
    records = []
    for i in range(count):
        ticker = "DEMO.US" if i == 0 else f"S{chr(65 + i // 26)}{chr(65 + i % 26)}.US"

        def add(kind, day, pub, **kw):
            records.append(
                dict(
                    kind=kind,
                    security=str(i),
                    symbol=ticker,
                    day=day,
                    source="Synthetic",
                    published=pub,
                    received=kw.pop("received", pub),
                    version=str(len(records)),
                    **kw,
                )
            )

        add("member", "2026-09-04", "2026-09-04T10:00Z", sector="Tech", member=True)
        add("estimate", "2026-09-04", "2026-09-04T18:00Z", period="2026-06-30", unit="USD", value=95.0)
        add("fundamental", "2026-09-08", "2026-09-08T14:00Z", period="2026-06-30", unit="USD", value=100.0)
        add("estimate", "2026-09-08", "2026-09-08T15:00Z", period="2026-06-30", unit="USD", value=105.0)
        add("event", "2026-09-04", "2026-09-04T21:00Z", unit="flag", value=1.0)
        for j, s in enumerate(days):
            close = 100 + j % 4 + i
            add(
                "bar",
                str(s.day),
                s.closes.isoformat(),
                open=close,
                low=close - 2,
                high=close + 2,
                close=close,
                volume=200000,
            )
    return records


def freeze(s, i, records, **kw):
    parts = [put(s, i, "panel-part", records=records[k : k + 200]) for k in range(0, len(records), 200)]
    return put(
        s,
        i,
        "history-panel",
        parts=parts,
        source="Synthetic",
        metric="revenue",
        clock="received",
        membership="historical",
        units=dict(event="flag", estimate="USD", fundamental="USD"),
        **kw,
    )


def strategy(store, project):
    return store.create_idea(
        project.project_id, kind="strategy", title="Panel", source="user", universe="US", instruments=["DEMO.US"]
    )


def test_large(store, project):
    st = strategy(store, project)
    ref = freeze(store, st, sample(100, 60))
    doc, rows = resolve(store, st, ref)
    assert doc["result"]["count"] == 6000
    assert rows[100]["pre_estimate"] == 95 and rows[100]["estimate"] == 105 and rows[100]["surprise"] == 5
    assert rows[0]["event"] is None
    screen = put(
        store,
        st,
        "theme",
        panel=ref,
        source="local",
        cutoffs=[rows[0]["at"], rows[-1]["at"]],
        tests=[dict(metric="surprise", op="gt", value=0.0)],
    )

    import json
    from src.tools.research_fields import revision_summary

    doc = json.loads(store.get_revision(screen).content)
    receipt = revision_summary(dict(schema="theme/v1", revision=screen, document=doc))
    first, last = receipt["document"]["result"]["changes"]
    assert len(first["missing"]) == 100 and first["count"] == 0
    assert last["count"] == 100 and len(last["added"]) == 100 and not last["missing"]
    assert doc["result"]["count"] == 200


def test_trial(store, project):
    st = strategy(store, project)
    import json

    h = store.create_idea(
        project.project_id, kind="hypothesis", title="Revenue", instruments=["DEMO.US"], source="user"
    )
    q = put(
        store,
        h,
        "quarter-material",
        instrument="DEMO.US",
        period_end="2026-06-30",
        due="2026-09-12T00:00Z",
        required=["filing"],
        local=[
            dict(
                kind="filing",
                source="Local",
                version="v1",
                published="2026-09-04T21:00Z",
                received="2026-09-05T18:00Z",
                excerpt="Sales increased in the Americas.",
            )
        ],
    )
    grid = put(
        store,
        h,
        "evidence-grid",
        revisions=[q],
        questions=[dict(question="Revenue", terms=["Sales"])],
        as_of="2026-09-05T22:00Z",
    )
    records = [v for v in sample() if v["kind"] != "event"]
    ref = freeze(store, h, records + [dict(v, symbol="SPY.US", security="SPY") for v in records], revisions=[grid])
    rule = put(store, st, "panel-rule", panel=ref, text="surprise > 0 and event >= 1", weight=0.3)
    roots = FileRoots.from_config(get_env_config().api)
    result = execute(store, st, TRIAL, dict(revision=rule, symbol="DEMO.US", cash=10000.0), "user", roots)
    assert result["document"]["result"]["fills"] > 0
    assert result["document"]["result"]["slippage_bps"] == 5
    free = execute(store, st, TRIAL, dict(revision=rule, symbol="DEMO.US", cash=10000.0, slippage_bps=0), "user", roots)
    assert free["document"]["result"]["fixed_slippage"] == 0
    repeated = execute(store, st, TRIAL, dict(revision=rule, symbol="DEMO.US", cash=10000.0, slippage_bps=0), "user", roots)
    assert repeated["document"]["result"]["run"] != free["document"]["result"]["run"]
    assert repeated["document"]["result"]["examples"] == free["document"]["result"]["examples"]
    assert free["document"]["result"]["warmup"] < free["document"]["result"]["first_execution_day"]
    trial = result["revision"]
    recovery = dict(schema="recover-trial/v1", input=dict(trial=trial, license="synthetic"))
    package = write(store, st, recovery, "user")
    recovery["input"].update(**package, action="inspect")
    assert write(store, st, recovery, "user")["status"] == "ready"
    from fastapi.testclient import TestClient
    import api_server

    client = TestClient(api_server.app, client=("127.0.0.1", 50000))
    endpoint = "/api/projects/ideas/" + st.idea_id + "/research"
    reply = client.post(endpoint, json=recovery)
    assert reply.is_success and reply.json()["recovery"]["status"] == "ready", reply.text
    from src.projects.trained import digest

    wrong = dict(package["manifest"], runtime={})
    incompatible = dict(
        schema=recovery["schema"], input=dict(recovery["input"], manifest=wrong, checksum=digest(wrong))
    )
    assert client.post(endpoint, json=incompatible).json()["recovery"]["gaps"] == ["runtime"]
    broken = dict(schema=recovery["schema"], input=dict(recovery["input"], checksum="bad"))
    assert client.post(endpoint, json=broken).status_code == 422
    missing = dict(schema=recovery["schema"], input=dict(recovery["input"], panel="note_000000000000_r1"))
    assert client.post(endpoint, json=missing).json()["recovery"]["gaps"]
    recovery["input"]["action"] = "rerun"
    import pytest

    with pytest.raises(ValueError):
        write(store, st, recovery, "agent")
    restored = client.post(endpoint, json=recovery).json()["recovery"]
    assert restored["status"] == "matched", restored
    assert restored["run"] != result["document"]["result"]["run"]
    from src.projects import ProjectStore
    import tempfile

    with tempfile.TemporaryDirectory() as root, pytest.MonkeyPatch.context() as env:
        env.setenv("VIBE_TRADING_HOME", root)
        fresh_store = ProjectStore()
        new_project = fresh_store.create_project("Restore")
        new_strategy = strategy(fresh_store, new_project)
        new_h = fresh_store.create_idea(
            new_project.project_id, kind="hypothesis", title="Evidence", source="user", instruments=["DEMO.US"]
        )
        for change in (dict(excerpt="Sales decreased."), dict(received="2026-09-05T18:01Z"), {}):
            original = json.loads(store.get_revision(q).content)["input"]
            for key in ("issue", "imported"):
                original.pop(key, None)
            original["local"][0].update(change)
            new_q = put(fresh_store, new_h, "quarter-material", **original)
            new_grid = put(
                fresh_store,
                new_h,
                "evidence-grid",
                **dict(json.loads(store.get_revision(grid).content)["input"], revisions=[new_q]),
            )
            new_panel = freeze(
                fresh_store,
                new_h,
                records + [dict(v, symbol="SPY.US", security="SPY") for v in records],
                revisions=[new_grid],
            )
            new_rule = put(
                fresh_store, new_strategy, "panel-rule", panel=new_panel, text="surprise > 0 and event >= 1", weight=0.3
            )
            payload = dict(recovery, input=dict(recovery["input"], revision=new_rule, panel=new_panel))
            checked = write(fresh_store, new_strategy, payload, "user")
            if change:
                assert checked["gaps"] == ["data"]
            else:
                assert checked["status"] == "matched" and len(checked["rows"]) == 4, checked
        fresh_store.close()
    tr = result["document"]["result"]
    import csv
    from src.projects.strategy_stages import local_run

    with (local_run(tr["run"]) / "artifacts/equity.csv").open() as f:
        stamps = [v["timestamp"][:10] for v in csv.DictReader(f)]
    note = put(
        store,
        st,
        "chart-note",
        trial=trial,
        start=stamps[0],
        end=stamps[-1],
        day=stamps[-1],
        text="check",
        threshold=0.0,
    )
    assert json.loads(store.get_revision(note).content)["result"]["hits"]

    def chart(previous, threshold):
        return put(
            store,
            st,
            "chart-note",
            trial=trial,
            start=stamps[0],
            end=stamps[-1],
            day=stamps[-1],
            text="threshold",
            threshold=threshold,
            previous=previous,
            action="save",
        )

    linked = chart(note, 0.0)
    preview = put(store, st, "sequence-alert", rule=dict(revision=linked, chart=True))
    enabled = put(store, st, "sequence-alert", action="enable", previous=preview)
    paused = put(store, st, "sequence-alert", action="pause", previous=enabled)
    next_chart = chart(linked, 0.01)
    changed = put(store, st, "sequence-alert", rule=dict(revision=next_chart, chart=True, migrate=paused))
    assert json.loads(store.get_revision(changed).content)["result"]["removed"]
    migrated = put(store, st, "sequence-alert", action="enable", previous=changed)
    assert (
        json.loads(store.get_revision(migrated).content)["result"]["tickets"]
        == json.loads(store.get_revision(enabled).content)["result"]["tickets"]
    )
    put(store, st, "sequence-alert", action="pause", previous=migrated)

    def replay():
        return execute(
            store,
            st,
            PAPER,
            dict(trial=result["revision"], through=result["document"]["result"]["last"]),
            "user",
            roots,
        )["document"]["result"]

    a = replay()
    assert a["compared"] == 7 and not a["first"], a
    assert replay()["rows"] == a["rows"]
    from src.projects.watch import preview, confirm

    view = preview(
        store, st, dict(paper=next(v.revision_id for v in store.list_notes() if v.schema == PAPER), rule="archived")
    )
    assert view["members"] == ["DEMO.US"] and view["scope"] == "historical_replay"
    assert confirm(store, st, view, "user")["prompt"] is None
    from src.portfolio.review import example

    d = example()
    d["plan"].update(find_alternative=True)
    proof = put(
        store,
        st,
        "panel-review",
        paper=next(v.revision_id for v in store.list_notes() if v.schema == PAPER),
        review={k: d[k] for k in ("snapshot_id", "plan", "disclosures")},
        decision="review lots",
    )
    assert json.loads(store.get_revision(proof).content)["result"]["sources"] == [grid]
    future = sample(n=90)
    panel = freeze(store, st, future)
    decision = put(
        store,
        st,
        "decision-review",
        review=proof,
        panel=panel,
        through=future[-1]["day"],
        outcome="rejected",
        source="simulation",
    )
    decision = json.loads(store.get_revision(decision).content)["result"]
    assert decision["actual"]["residual"] == pytest.approx(0) and decision["rows"][1]["weight"] == 0.3
    longer = [v for v in sample(n=13) if v["kind"] != "event"]
    fresh = freeze(
        store, st, longer + [dict(v, symbol="SPY.US", security="SPY") for v in longer], previous=ref, revisions=[grid]
    )
    nxt = execute(
        store,
        st,
        PAPER,
        dict(
            trial=result["revision"],
            through=longer[-1]["day"],
            panel=fresh,
            previous=next(v.revision_id for v in store.list_notes() if v.schema == PAPER),
        ),
        "user",
        roots,
    )
    advanced = nxt["document"]["result"]
    assert advanced["rows"][:-1] == a["rows"] and advanced["account"] == a["account"]


def test_batch(store, project):
    from src.projects.panel_trial import BATCH

    st = store.create_idea(
        project.project_id,
        kind="strategy",
        title="Batch",
        source="user",
        universe="US",
        instruments=["DEMO.US", "SAB.US"],
    )
    ref = freeze(store, st, sample(2, 24))
    rule = put(store, st, "panel-rule", panel=ref, text="surprise > 0 and event >= 1", weight=0.3)
    roots = FileRoots.from_config(get_env_config().api)
    d = dict(
        revision=rule,
        symbols=["DEMO.US", "SAB.US"],
        cash=10000.0,
        holdout_start="2026-11-01",
        costs=[1.0, 2.0],
        periods=[dict(start="2026-09-04", end="2026-09-18"), dict(start="2026-09-21", end="2026-10-06")],
    )
    report = execute(store, st, BATCH, d, "user", roots)["document"]["result"]
    assert len(report["rows"]) == 8 and report["coverage"] == 1, report["rows"][0].get("reason")
    import pytest
    from src.projects.panel_trial import dataset

    with pytest.raises(ValueError, match="outside_strategy_universe"):
        dataset(store, st, ref, "MSFT.US")


def test_month_end_and_late(store, project):
    import json
    import pytest

    st = strategy(store, project)
    records = sample(n=24)
    ref = freeze(store, st, records)
    delayed = records + [
        dict(records[2], version="late", published="2026-09-08T21:00Z", received="2026-09-11T14:00Z", value=91.0)
    ]
    newer = freeze(store, st, delayed)
    rows = resolve(store, st, newer)[1]
    assert rows[1]["surprise"] == 5 and rows[4]["surprise"] == -4 and rows[4]["pre_estimate"] == 95
    assert resolve(store, st, ref)[1][4]["surprise"] == 5
    revision = put(store, st, "panel-rule", panel=ref, text="月末 超预期 > 0 且 事件 >= 1", weight=0.3)
    decisions = json.loads(store.get_revision(revision).content)["result"]["rows"]
    assert all(not r["target"] for r in decisions if r["day"] < "2026-10-01")
    assert next(r["target"] for r in decisions if r["day"] == "2026-10-01") == 0.3
    with pytest.raises(ValueError, match="unparsed"):
        put(store, st, "panel-rule", panel=ref, text="event > 0 and bad > 0", weight=0.3)


def test_decimal_bar_secret_rescan_keeps_price_and_protects_other_fields(store, project):
    import json
    import pytest
    from src.projects.store import ProjectRefused

    st = strategy(store, project)
    bar = dict(sample()[-1], open=283.1136843820565, high=286.40220175284054,
               low=271.91267191712046, close=282.11712646484375)
    rev = put(store, st, "panel-part", records=[bar])
    assert json.loads(store.get_revision(rev).content)["input"]["records"] == [bar]
    for fields in (dict(source="4111111111111111"), dict(volume=4111111111111111),
                   dict(high=4111111111111111.0), dict(source="password=secret-value")):
        with pytest.raises(ProjectRefused):
            put(store, st, "panel-part", records=[dict(bar, **fields)])


def test_separate_market_calendar(store, project):
    """Owner can reuse a verified probe without admitting the other panel's securities."""
    import pytest

    st = strategy(store, project)
    records = sample()
    import json
    from src.tools.project_tool import ProjectTool

    metric = "operating_cash_flow_ytd"
    records.append(dict(records[2], version="flow", metric=metric, value=53.0))
    base = freeze(store, st, records, metrics={metric: "USD"})
    index = json.loads(ProjectTool(store).execute(action="research", id=st.idea_id, query="index"))
    pin = next(d for d in index["documents"] if d["revision"] == base)
    assert pin["fields"]["metrics"] == {metric: "USD"}
    assert "panel-rule/v1" in index["editable_rule"]
    daily = [r for r in records if r["kind"] == "bar"]
    spy = [dict(r, security="SPY", symbol="SPY.US") for r in daily]
    probe = freeze(store, st, spy + [dict(r, security="ALT", symbol="ALT.US") for r in daily])
    rule = put(store, st, "panel-rule", panel=base, text="member and positive operating cash", weight=0.3,
               tests=[dict(metric="member", op="eq", value=1), dict(metric=metric, op="gt", value=0)])
    roots = FileRoots.from_config(get_env_config().api)
    t = execute(store, st, TRIAL, dict(revision=rule, symbol="DEMO.US", cash=10000.0), "user", roots)
    assert t["document"]["result"]["probe_required"]
    request = dict(trial=t["revision"], through=daily[-2]["day"])
    with pytest.raises(ValueError, match="SPY.US"):
        execute(store, st, PAPER, request, "user", roots)
    with pytest.raises(ValueError, match="coverage"):
        execute(store, st, PAPER, dict(request, probe_panel=freeze(store, st, spy[:5])), "user", roots)
    first = execute(store, st, PAPER, dict(request, probe_panel=probe), "user", roots)
    request.update(previous=first["revision"], through=daily[-1]["day"])
    with pytest.raises(ValueError, match="original market"):
        execute(store, st, PAPER, dict(request, probe_panel=base), "user", roots)
    final = execute(store, st, PAPER, request, "user", roots)["document"]["result"]
    assert final["account"] == first["document"]["result"]["account"]
    assert final["probe_panel"] == probe and final["panel"] == base
    assert final["compared"] > 0 and not final["first"]
    assert all(set(r["target"]) == {"DEMO.US"} for r in final["rows"])


def test_restatement_does_not_replace_newer_period(store, project):
    st = strategy(store, project)
    records = sample()
    base = next(r for r in records if r["kind"] == "fundamental")
    for metric, amount in (("revenue", 100), ("gross_profit", 40)):
        if metric == "gross_profit":
            records.append(dict(base, metric=metric, value=amount))
        for day, period, change in (("09", "2026-03-31", -12), ("10", "2026-06-30", -3)):
            at = f"2026-09-{day}T14:00Z"
            records.append(dict(base, metric=metric, value=amount + change, period=period,
                                day=at[:10], published=at, received=at, version=day))
    ref = freeze(store, st, records, metrics={"gross_profit": "USD"})
    _, rows = resolve(store, st, ref)
    by_day = {r["day"]: (r["fundamental"], r["gross_profit"], r["pre_estimate"]) for r in rows}
    assert by_day["2026-09-09"] == (100, 40, 95)
    assert by_day["2026-09-10"] == (97, 37, 95)


def test_panel_price_features_share_session_and_membership(store, project):
    from src.projects.panel import adapt
    from src.projects.updates import theme
    import pytest

    st = strategy(store, project)
    records = sample()
    bars = [r for r in records if r["kind"] == "bar"]
    records.remove(bars[3])
    ref = freeze(store, st, records)
    cfg = dict(panel=ref, symbol="DEMO.US", label="next_close_return",
               features=["close", "volume"], through="2026-09-30T23:00Z")
    materialized = adapt(store, st, cfg, "train")
    samples = materialized["samples"]
    assert len(samples) == len(bars) - 3  # No label across a missing session.
    assert samples[0]["values"] == [bars[0]["close"], bars[0]["volume"]]
    assert samples[0]["label"] == pytest.approx(bars[1]["close"] / bars[0]["close"] - 1)
    with pytest.raises(ValueError, match="next_close_return"):
        adapt(store, st, dict(cfg, label="next_open_return"), "train")
    with pytest.raises(ValueError, match="features"):
        adapt(store, st, dict(cfg, features=["unpublished"]), "train")
    screen = theme(store, st, dict(panel=ref, source="saved", cutoffs=[bars[-1]["day"] + "T23:00Z"],
                                   tests=[dict(metric="close", op="ge", value=0.0)]))
    assert screen["members"] == ["DEMO.US"] and screen["rows"][0]["values"]["close"] == bars[-1]["close"]


def test_explicit_membership_reports_one_reason_without_bypassing_roster(store, project):
    from src.projects.updates import theme

    st = strategy(store, project)
    records = sample()
    member = next(r for r in records if r["kind"] == "member")
    member.update(day="2026-09-08", member=False)
    ref = freeze(store, st, records)
    cfg = dict(panel=ref, source="saved", cutoffs=["2026-09-04T21:00Z", "2026-09-08T21:00Z"])
    from src.projects.panel_trial import compile_rule
    import pytest

    factor = store.create_idea(project.project_id, kind="factor", title="Roster", source="user",
                               universe="US", instruments=["DEMO.US"])
    with pytest.raises(ValueError, match="theme/v1"):
        compile_rule(store, factor, dict(panel=ref, text="member=1", weight=1))
    unknown, excluded = theme(store, st, dict(cfg, tests=[dict(metric="member", op="eq", value=1)]))["rows"]
    assert unknown["missing"] == ["member"] and unknown["status"] == "missing"
    assert excluded["failed"] == ["member"] and excluded["status"] == "excluded"
    # A user predicate may narrow the selection but cannot admit a non-member.
    assert not theme(store, st, dict(cfg, tests=[dict(metric="member", op="eq", value=0)]))["members"]


def test_model_from_panel_reconstructs_identical_training_inputs(store, project):
    from src.projects.trained import train, load
    import pytest

    idea = strategy(store, project)
    records = sample()
    for j, row in enumerate(records):
        if row["kind"] == "bar":
            row["volume"] += j * 100
    ref = freeze(store, idea, records)
    point = dict(at="2026-10-01T20:00Z", values=[101., 200800.])
    training = dict(panel=ref, symbol="DEMO.US", label="next_close_return", features=["close", "volume"],
                    through="2026-09-30T23:00Z", start="2026-10-01T00:00Z", end="2026-11-01T00:00Z",
                    name="panel model", penalty=1., predict=[point])
    result = write(store, idea, dict(schema="trained-model/v1", input=training), "user")
    saved = load(store, idea, result["revision"])
    assert saved["model"]["panel_input"]
    args = dict(revision=result["revision"], features=training["features"], predict=[point])
    assert train(store, idea, args)["rows"] == result["document"]["result"]["rows"]
    with pytest.raises(ValueError, match="feature_order"):
        train(store, idea, dict(args, features=["volume", "close"]))



def test_period_revision_clock_audit_does_not_change_decision(store, project):
    from src.projects.panel import slice_rows

    st = strategy(store, project)
    rows = sample(3, 6)
    first = next(r for r in rows if r["kind"] == "fundamental")
    # A newer quarter supersedes the revised quarter for decisions.
    rows.extend([
        dict(first, day="2026-09-09", published="2026-09-09T15:10Z", received="2026-09-09T15:10Z",
             value=120, version="newer", period="2026-08-31"),
        dict(first, day="2026-09-09", published="2026-09-09T21:10Z", received="2026-09-11T15:00Z",
             value=90, version="restated")
    ])
    ref = freeze(store, st, rows)
    frozen, resolved = resolve(store, st, ref)
    [audit] = [v for v in frozen["result"]["edition_changes"] if v["kind"] == "fundamental"]
    assert (audit["day"], audit["value"], audit["local_value"]) == ("2026-09-10", 90, 100)
    assert audit["version"] == "restated" and audit["local_version"] == first["version"]
    assert {r["fundamental"] for r in resolved if r["symbol"] == "DEMO.US" and r["day"] >= "2026-09-10"} == {120}
    view = slice_rows(store, st, ref, symbol="DEMO.US")
    assert view["rows"] == [r for r in resolved if r["symbol"] == "DEMO.US"]
    assert "received-time view" in view["edition_clock"]
    assert "no duration" in view["edition_clock"]


def test_market_part_index_is_bounded_and_identifies_content(store, project):
    from src.tools.research_fields import research_pin

    idea = store.create_idea(project.project_id, kind="factor", title="Screen", source="user", universe="US")
    part = put(store, idea, "panel-part", records=sample(10))
    pin = research_pin(store.get_revision(part))
    assert pin["symbol_count"] == 10 and len(pin["symbols"]) == 8
    assert "member" in pin["kinds"] and "bar" in pin["kinds"]
    assert "records" not in pin
