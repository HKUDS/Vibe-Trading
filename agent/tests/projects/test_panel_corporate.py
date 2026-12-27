"""Sourced native actions survive dates without fabricated daily quotes."""

import json

import pytest

from src.projects import panel
from src.projects.thesis_case import write


def put(store, idea, schema, data):
    return write(store, idea, dict(schema=schema + "/v1", input=data), "user")["revision"]


def records():
    base = dict(security="legacy-security", symbol="ATVI.US", source="unit-test", received="2026-12-27T10:00Z")
    return [
        dict(base, kind="bar", day="2023-10-12", published="2023-10-12T20:00Z", version="raw",
             open=94.48, high=94.54, low=94.31, close=94.42, volume=7323451),
        dict(base, kind="action", day="2023-10-13", published="2023-10-13T12:00Z", version="native-terms",
             action=dict(symbol="ATVI.US", day="2023-10-13", cash="95", delist=True)),
    ]


def setup(store, project, items):
    idea = store.create_idea(project.project_id, kind="strategy", title=f"Native actions {len(items)}", source="user",
                             instruments=["ATVI.US"], universe="US")
    part = put(store, idea, "panel-part", dict(records=items))
    data = dict(parts=[part], clock="published", source="unit-test", membership="historical", metric="revenue",
                units=dict(fundamental="USD", estimate="USD", event="flag"))
    return idea, put(store, idea, "history-panel", data)


def test_terminal_cash_is_not_a_bar(store, project):
    idea, ref = setup(store, project, records())
    doc, rows = panel.resolve(store, idea, ref)
    assert [row["day"] for row in rows] == ["2023-10-12"]
    [action] = doc["result"]["corporate_actions"]
    assert action["day"] == "2023-10-13" and action["cash"] == "95"
    assert action["published_visible"] is True and action["received_visible"] is False
    assert action["last_close"] == 94.42 and action["exit_return"] == pytest.approx(95 / 94.42 - 1)
    assert action["status"] == "cash_consideration"
    with pytest.raises(ValueError, match="native corporate-action replay"):
        panel.execution_compatible(doc, {"ATVI.US"})
    panel.execution_compatible(doc, {"AAPL.US"})
    from src.projects.panel_trial import dataset

    with pytest.raises(ValueError, match="native corporate-action replay"):
        dataset(store, idea, ref, "ATVI.US")


def test_action_free_version_remains_compatible(store, project):
    idea, ref = setup(store, project, records()[:1])
    doc, rows = panel.resolve(store, idea, ref)
    assert "action" not in rows[0]
    assert doc["result"]["version"] == panel.digest([doc["input"], rows])
    panel.execution_compatible(doc)


def test_retired_security_cannot_keep_trading(store, project):
    items = records()
    items.append(dict(items[0], day="2023-10-16", published="2023-10-16T20:00Z"))
    with pytest.raises(ValueError, match="activity after sourced delisting"):
        setup(store, project, items)


def test_ticker_reuse_requires_a_separate_security(store, project):
    items = records()
    items.append(dict(items[0], security="different-issuer", day="2023-10-16", published="2023-10-16T20:00Z"))
    idea, ref = setup(store, project, items)
    doc, rows = panel.resolve(store, idea, ref)
    assert len(rows) == 2 and len({row["security"] for row in rows}) == 2


def test_action_terms_are_bound_to_panel_version(store, project, monkeypatch):
    idea, ref = setup(store, project, records())
    original = panel.read

    def altered(store, idea, revision, schema):
        doc = original(store, idea, revision, schema)
        if schema == panel.PART:
            doc["input"]["records"][1]["action"]["cash"] = "96"
        return doc

    monkeypatch.setattr(panel, "read", altered)
    with pytest.raises(ValueError, match="panel changed"):
        panel.resolve(store, idea, ref)


def test_execution_audit_cannot_be_erased(store, project, monkeypatch):
    idea, ref = setup(store, project, records())
    original = panel.read

    def altered(store, idea, revision, schema):
        doc = original(store, idea, revision, schema)
        if schema == panel.PANEL:
            doc["result"]["corporate_actions"] = []
        return doc

    monkeypatch.setattr(panel, "read", altered)
    with pytest.raises(ValueError, match="audit changed"):
        panel.resolve(store, idea, ref)


def test_local_csv_uses_native_json_terms(store, project):
    import csv
    from src.projects.panel_feed import local

    idea = store.create_idea(project.project_id, kind="hypothesis", title="Action", source="user")
    directory = store.project_dir(project.project_id) / "panel-imports"
    directory.mkdir()
    record = records()[1]
    with (directory / "actions.csv").open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(record))
        writer.writeheader()
        writer.writerow(dict(record, action=json.dumps(record["action"])))
    [row] = list(local(store, idea))
    assert row.action.delist is True and row.action.cash == 95
    base = put(store, idea, "panel-part", dict(records=records()[:1]))
    ref = put(store, idea, "history-panel", dict(parts=[base], clock="published", source="unit-test",
              membership="historical", metric="revenue", units=dict(fundamental="USD", estimate="USD", event="flag")))
    saved = write(store, idea, dict(schema="panel-feed/v1", input=dict(action="preview", rule=dict(panel=ref, directory=True))), "user")
    new = saved["document"]["result"]["panel"]
    doc, _ = panel.resolve(store, idea, new)
    assert doc["result"]["corporate_actions"][0]["cash"] == "95"


@pytest.mark.parametrize("change", [dict(action=None), dict(day="2023-10-16"), dict(kind="event", unit="flag")])
def test_invalid_native_binding_is_rejected(store, project, change):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Action", source="user")
    with pytest.raises(ValueError, match="native action"):
        put(store, idea, "panel-part", dict(records=[dict(records()[1], **change)]))


def aliases():
    base = dict(security="class-a", source="unit-test", published="2022-06-04T00:00-04:00",
                received="2026-12-27T10:00Z", version="dated source, conservative upper bound")
    result = []
    for symbol, day in [("FB.US", "2022-06-08"), ("META.US", "2022-06-09")]:
        result.extend([
            dict(base, kind="bar", symbol=symbol, day=day, published=day + "T20:00Z",
                 open=100.0, high=102.0, low=98.0, close=100.0, volume=10000),
            dict(base, kind="listing", symbol=symbol, day=day,
                 listing=dict(symbol=symbol, security="class-a", start=day, end=day, source="unit-test")),
        ])
    result.append(dict(base, kind="identity", symbol="FB.US", day="2022-06-09",
                       change=dict(kind="rename", day="2022-06-09", before="FB.US", after="META.US",
                                   ratio=1.0, cash=0.0, source="unit-test")))
    return result


def test_listing_history_is_distinct_from_membership(store, project):
    idea, ref = setup(store, project, aliases())
    doc, rows = panel.resolve(store, idea, ref)
    assert [row["symbol"] for row in rows] == ["FB.US", "META.US"]
    assert all(row["member"] is None for row in rows)
    assert all(row["provenance"]["listing"]["security"] == "class-a" for row in rows)
    assert len(doc["result"]["listings"]) == 2
    [change] = doc["result"]["identity_changes"]
    assert (change["before"], change["after"], change["ratio"]) == ("FB.US", "META.US", 1.0)
    with pytest.raises(ValueError, match="native identity-change replay"):
        panel.execution_compatible(doc, {"FB.US"})
    panel.execution_compatible(doc, {"AAPL.US"})
    view = panel.slice_rows(store, idea, ref, "META.US", 0, 1)
    assert view["total"] == 1 and view["next_offset"] is None
    assert view["version"] == doc["result"]["version"]
    assert view["rows"][0]["day"] == "2022-06-09"
    with pytest.raises(ValueError, match="choose a symbol"):
        panel.slice_rows(store, idea, ref, "UNKNOWN.US")
    with pytest.raises(ValueError, match="limit from 1"):
        panel.slice_rows(store, idea, ref, "", 0, 201)


def test_current_alias_cannot_rewrite_old_bars(store, project):
    values = aliases()
    values[0]["symbol"] = "META.US"
    with pytest.raises(ValueError, match="listing not effective"):
        setup(store, project, values)


def test_missing_rename_link_and_overlapping_reuse_are_rejected(store, project):
    with pytest.raises(ValueError, match="missing_identity_link"):
        setup(store, project, aliases()[:-1])
    values = aliases()
    values.append(dict(values[1], security="other-class",
                       listing=dict(values[1]["listing"], security="other-class")))
    with pytest.raises(ValueError, match="ambiguous listing interval"):
        setup(store, project, values)


def test_added_record_types_do_not_reserve_legacy_numeric_metrics(store, project):
    idea = store.create_idea(project.project_id, kind="hypothesis", title="Legacy metric", source="user")
    values = records()[:1] + [dict(kind="fundamental", security="legacy-security", symbol="ATVI.US",
        source="unit-test", day="2023-10-12", published="2023-10-12T14:00Z", received="2026-12-27T10:00Z",
        version="metric", metric="listing", unit="count", value=1.0)]
    part = put(store, idea, "panel-part", dict(records=values))
    ref = put(store, idea, "history-panel", dict(parts=[part], clock="published", source="unit-test",
        membership="historical", metric="revenue", metrics={"listing": "count"},
        units=dict(fundamental="USD", estimate="USD", event="flag")))
    _, rows = panel.resolve(store, idea, ref)
    assert rows[0]["listing"] == 1.0
