"""Rolling previews derive labels and visible inputs from one bounded price receipt."""

from datetime import date, timedelta
from decimal import Decimal
import json

import pytest

from src.config.accessor import get_env_config
from src.config.paths import get_runtime_root
from src.paper.calendar import session
from src.product.result_artifacts import persist_calculation_result
from src.projects.market_input import rolling_materialize
from src.projects.thesis_case import write
from src.tools.path_utils import FileRoots
from src.tools.project_tool import ProjectWriteTool


@pytest.fixture()
def inputs(store, project):
    idea = store.create_idea(project.project_id, kind="strategy", title="Rolling", universe="US",
                             instruments=["AAPL.US"], source="user")
    sessions = [session("us", date(2025, 2, 20) + timedelta(days=i)) for i in range(45)]
    sessions = [s for s in sessions if s and s.scheduled]
    rows = [dict(trade_date=str(s.day) + "T00:00:00", open=float(Decimal(100)+Decimal(i)/10),
                 high=110+i, low=90+i/10, close=float(Decimal(100)+Decimal(i*i)/100), volume=1000+i*i)
            for i, s in enumerate(sessions)]
    payload = {"AAPL.US": rows, "_provenance": {"AAPL.US": dict(
        timestamp_basis="session_date", source="sina", adjustment="raw", quote_currency="USD", volume_unit=None)}}
    samples = [dict(at=sessions[i].closes.isoformat(), label_at=sessions[i+1].closes.isoformat(),
                    values=[r["close"], r["volume"]],
                    label=float(Decimal(str(rows[i+1]["close"]))-Decimal(str(r["close"]))))
               for i, r in enumerate(rows[:10])]
    original = dict(name="Prices", source="Sina raw; volume units unreported; data-only historical reconstruction",
                    label="next observed close change in USD", features=["close", "raw_source_volume"],
                    through=sessions[10].closes.isoformat(), start=sessions[11].opens.isoformat(),
                    end=sessions[12].opens.isoformat(), samples=samples, penalty=1., predict=[])
    revision = write(store, idea, dict(schema="trained-model/v1", input=original), "user")["revision"]
    roots = FileRoots.from_config(get_env_config().api)
    task = get_runtime_root() / "runs" / "roll-prices"

    def receipt(value):
        return json.loads(persist_calculation_result(json.dumps(value), task, roots=roots, export_csv=True))["_result_file"]

    artifact = receipt(payload)
    rule = dict(revision=revision, market_result=artifact["sha256"], window_size=60, drift=1., cooldown=2,
                windows=[dict(through=sessions[20].closes.isoformat(),
                              finished=(sessions[20].closes+timedelta(minutes=1)).isoformat(),
                              start=sessions[21].opens.isoformat(), end=sessions[24].closes.isoformat())],
                points=[dict(at=sessions[21].opens.isoformat(), current=0, nav=100000.)])
    return idea, payload, rows, sessions, rule, task, roots, receipt


def test_usd_labels_close_times_and_expired_fallback(store, inputs):
    idea, _, rows, sessions, rule, task, roots, _ = inputs
    data = rolling_materialize(store, idea, dict(rule=rule), str(task), roots)
    saved_rule = data["rule"]
    assert len(saved_rule["samples"]) == 10
    assert saved_rule["samples"][0] == dict(at=sessions[10].closes.isoformat(),
        label_at=sessions[11].closes.isoformat(), values=[rows[10]["close"], rows[10]["volume"]],
        label=float(Decimal(str(rows[11]["close"]))-Decimal(str(rows[10]["close"]))))
    assert saved_rule["points"][0]["values"] == [rows[20]["close"], rows[20]["volume"]]
    assert "T20:00:00" in saved_rule["samples"][-1]["label_at"]  # DST calendar, not a fixed UTC offset.
    evidence = json.loads(saved_rule["data_sources"][0])
    assert evidence["label"] == "next observed close change in USD"
    assert evidence["series"]["volume_unit"] is None
    assert evidence["decisions"][0]["input_at"] == sessions[20].closes.isoformat()
    tool = ProjectWriteTool(store=store, roots=roots)
    response = json.loads(tool.execute(action="research", id=idea.idea_id, run_dir=str(task),
        config=dict(schema="rolling-model/v1", input=dict(rule=dict(rule, restore=rule["revision"])))) )
    assert response["status"] == "ok", response
    result = response["document"]["result"]
    assert result["runs"][0]["reason"] == "missing_training_data"
    assert result["rows"][0]["status"] == "expired" and result["rows"][0]["version"] is None
    assert result["tickets"] == {} and result["status"] == "preview"


def test_bridge_rejects_mixed_units_missing_sessions_and_manual_values(store, inputs):
    idea, payload, _, _, rule, task, roots, receipt = inputs
    for key, value in [("adjustment", "split_dividend"), ("quote_currency", "CNY"), ("volume_unit", "shares")]:
        modified = json.loads(json.dumps(payload))
        modified["_provenance"]["AAPL.US"][key] = value
        ref = receipt(modified)["sha256"]
        with pytest.raises(ValueError, match="quote basis changed"):
            rolling_materialize(store, idea, dict(rule=dict(rule, market_result=ref)), str(task), roots)
    modified = dict(payload, **{"AAPL.US":payload["AAPL.US"][:12]+payload["AAPL.US"][13:]})
    with pytest.raises(ValueError, match="Missing next exchange session"):
        rolling_materialize(store, idea, dict(rule=dict(rule, market_result=receipt(modified)["sha256"])), str(task), roots)
    with pytest.raises(ValueError, match="take only at, nav and current"):
        rolling_materialize(store, idea, dict(rule=dict(rule, points=[dict(rule["points"][0], values=[1,2])])), str(task), roots)
    with pytest.raises(ValueError, match="instead of samples"):
        rolling_materialize(store, idea, dict(rule=dict(rule, samples=[])), str(task), roots)
    with pytest.raises(ValueError, match="new read-only preview"):
        rolling_materialize(store, idea, dict(action="enable", rule=rule), str(task), roots)


def test_new_training_keeps_both_source_receipts(store, inputs):
    idea, _, _, _, rule, task, roots, _ = inputs
    data = rolling_materialize(store, idea, dict(rule=dict(rule, window_size=20)), str(task), roots)
    result = write(store, idea, dict(schema="rolling-model/v1", input=data), "user")["document"]["result"]
    assert result["runs"][0]["status"] == "trained"
    assert result["rows"][0]["status"] in {"drift", "paper"}
    model = result["runs"][0]["model"]
    # Training fingerprint binds the original source plus the new, verified receipt.
    from src.projects.store import canonical_json
    from src.projects.trained import digest, Sample

    original = json.loads(store.get_revision(rule["revision"]).content)["input"]
    window = data["rule"]["windows"][0]
    expected = dict(original, through=window["through"], start=window["start"], end=window["end"],
                    samples=(original["samples"]+[Sample.model_validate(r).model_dump() for r in data["rule"]["samples"]])[-20:],
                    predict=[], previous=rule["revision"],
                    source=canonical_json(dict(initial=original["source"], additional=data["rule"]["data_sources"])))
    assert model["training"] == digest(expected)
    assert result["rule"]["data_sources"] == data["rule"]["data_sources"]


def test_return_label_is_not_replaced_by_a_dollar_difference(store, inputs):
    idea, payload, rows, sessions, rule, task, roots, _ = inputs
    original = json.loads(store.get_revision(rule["revision"]).content)["input"]
    original["label"] = "next_close_return"
    original["source"] = json.dumps(dict(series=payload["_provenance"]))
    original["samples"] = [dict(r, label=rows[i+1]["close"]/rows[i]["close"]-1)
                            for i,r in enumerate(original["samples"])]
    ref = write(store, idea, dict(schema="trained-model/v1", input=original), "user")["revision"]
    data = rolling_materialize(store, idea, dict(rule=dict(rule, revision=ref)), str(task), roots)
    assert data["rule"]["samples"][0]["label"] == rows[11]["close"]/rows[10]["close"]-1
    assert data["rule"]["samples"][0]["label_at"] == sessions[11].closes.isoformat()
    assert json.loads(data["rule"]["data_sources"][0])["label"] == "next_close_return"
    response = write(store, idea, dict(schema="rolling-model/v1", input=data), "user")
    assert response["document"]["result"]["runs"][0]["reason"] == "missing_training_data"
