"""Exercise Desk's offline calibration with a sealed synthetic run."""

import json

from decimal import Decimal

from evals.desk_verify_replay import _mutation, replay
from src.desk.lead import _ledger

from .test_ledger import _record


def test_replay_requires_delivery_and_calibrates_against_unrelated_evidence(tmp_path):
    original = (
        "Close was 100.00 USD [E1].\n\n"
        "The change from 100.00 USD to 120.00 USD is not reported here [E1].\n\n"
        "High was 55.00 USD [E3]."
    )
    (tmp_path / "lead.json").write_text('{"as_of": null}', encoding="utf-8")
    (tmp_path / "lead-report.md").write_text("The previously published text.", encoding="utf-8")
    ledger = _ledger(tmp_path, None)
    ledger.publish(tuple(
        _record(key, value={"close": value}, unit="USD", visibility={"lead"})
        for key, value in (("E1", 100), ("E2", 120), ("E3", 55))
    ), parent_snapshot_id=None)
    assert replay(tmp_path)["status"] == "not_evaluable"

    (tmp_path / "lead-verification.json").write_text(json.dumps({
        "raw_report": original, "presented": {"E1": [["close"]], "E2": [["close"]]},
        "decision_sections": [],
    }), encoding="utf-8")
    result = replay(tmp_path, sample_size=50, seed=7)
    assert result["status"] == "replayed"
    assert result["unverified"] == 3  # Unrelated 120 plus an unread number and citation.
    assert result["blocks"][0]["text"] == "Close was 100.00 USD [E1]."
    calibration = result["calibration"]
    assert calibration["verified_sites"] == 2
    assert calibration["drift"]["tried"] == 2
    assert calibration["drift"]["accepted"] == 0
    assert calibration["foreign"]["tried"] == 2
    assert calibration["foreign"]["accepted"] == 0
    assert {row["other_evidence"] for row in calibration["foreign"]["items"]} == {"E2"}


def test_mutation_preserves_grouped_measurement_syntax():
    changed, measurement = _mutation("34,400,850", Decimal(37_118_517))
    assert changed == "37,118,517"
    assert measurement.number == Decimal(37_118_517)
