"""Daily event inputs preserve the complete paired market receipt and session gaps."""
import json

import pytest

from src.config.accessor import get_env_config
from src.config.paths import get_runtime_root
from src.product.result_artifacts import persist_calculation_result
from src.projects.reaction import materialize
from src.tools.path_utils import FileRoots


def test_paired_event_returns_are_materialized_with_original_provenance():
    roots = FileRoots.from_config(get_env_config().api)
    task = get_runtime_root() / "runs" / "event-receipt"
    dates = ["2025-04-28", "2025-04-29", "2025-04-30", "2025-05-01"]
    bars = {s: [dict(trade_date=d+"T00:00:00", open=c, close=c, low=c, high=c, volume=123)
                for d,c in zip(dates,closes)] for s,closes in
            [("MSFT.US",[400.0,404.0,402.0,442.2]),("SPY.US",[500.0,502.0,503.0,504.0])]}
    bars["_provenance"] = {s:dict(timestamp_basis="session_date",source="licensed file",adjustment="raw") for s in bars}

    def receipt(values, **changes):
        envelope = json.loads(persist_calculation_result(json.dumps(values),task,roots=roots,export_csv=True))
        d = dict(instrument="MSFT.US",benchmark="SPY.US",market_result=envelope["_result_file"]["sha256"],
                 clock="published",revisions=["note_earnings_r1"],as_of="2025-05-02T22:00:00Z")
        return materialize(dict(d,**changes),str(task),roots)

    output = receipt(bars)
    assert len(output["bars"]) == 3
    assert output["bars"][0]["day"] == "2025-04-29"
    assert output["bars"][-1]["asset"] == pytest.approx(.1)
    assert output["bars"][-1]["benchmark"] == pytest.approx(504/503-1)
    assert 'licensed file' in output["source"]
    assert output["revisions"] == ["note_earnings_r1"]
    with pytest.raises(ValueError, match="daily only"):
        receipt(bars,frequency="intraday")
    missing = dict(bars, **{"MSFT.US":bars["MSFT.US"][1:]})
    with pytest.raises(ValueError,match="same complete daily"):
        receipt(missing)
    gap = dict(bars, **{s:bars[s][::2] for s in ("MSFT.US","SPY.US")})
    with pytest.raises(ValueError,match="Missing exchange sessions"):
        receipt(gap)
    with pytest.raises(ValueError,match="remove source"):
        receipt(bars,source="different provider")


def test_event_discovery_distinguishes_market_receipt_from_return_series():
    from src.tools.research_fields import research_fields

    receipt, manual = research_fields("event-reaction/v1")["input_alternatives"]
    assert set(receipt["required"]) == {"instrument", "benchmark", "revisions", "as_of", "clock", "market_result"}
    assert receipt["properties"]["frequency"]["const"] == "daily"
    assert not {"source", "bars"}.intersection(receipt["properties"])
    assert {"source", "bars"} <= set(manual["required"])
    assert "market_result" not in manual["properties"]
