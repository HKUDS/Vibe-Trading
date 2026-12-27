"""Frozen observations, strategy compilation and native daily replay."""

from datetime import date, timedelta
from src.projects.thesis_case import write
from src.projects.panel import resolve
from src.projects.panel_trial import execute, TRIAL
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
