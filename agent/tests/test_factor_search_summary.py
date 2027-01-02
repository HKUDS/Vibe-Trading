"""Factor derivation can inspect every saved attempt without rereading prices."""

from copy import deepcopy
import json

from src.tools.research_fields import revision_summary


def _search(attempts=5):
    trail = []
    for i in range(attempts):
        trail.append(dict(
            round=i + 1, spec={"candidate": f"alpha_{i}", "features": ["close"]},
            parent=i or None, status=("failed", "duplicate", "measured")[i % 3],
            reason="missing_training_data" if i % 3 == 0 else None,
            expression="a" * 64, formula="b" * 64, score=i / 100,
            similar=[dict(same=False, overlap=.5, rank_correlation=.6, fingerprint="d" * 64)],
            params={"coefficient": [float(i)] * 100},
        ))
    return dict(schema="factor-search/v1", revision="note_search_r1", idea_id="idea_factor", document=dict(
        input=dict(source="licensed local file", cost_bps=3, train_bars=10, holdout_bars=4, base=["local:fixed"],
                   bars=[dict(day=f"2025-01-{i:02d}", symbol=s, open=100, close=101, volume=1000)
                         for i in range(1, 25) for s in ["AAPL.US", "MSFT.US", "NVDA.US", "GOOGL.US"]]),
        result=dict(attempts=trail, independent=False, status="sealed", first="note_first_r1",
                    resume="note_prior_r1", context="c" * 64, operators={"alpha_0": "b" * 64},
                    holdout_days=["2025-01-21", "2025-01-22", "2025-01-23", "2025-01-24"],
                    lineage=[{"project": "prj_source", "idea": "idea_source", "revision": "note_source_r1", "round": 2}]),
    ))


def test_search_summary_keeps_attempts_provenance_and_holdout():
    source = _search()
    frozen = deepcopy(source)
    result = revision_summary(source)
    assert source == frozen
    body = result["document"]["result"]
    assert body["status"] == "sealed" and body["independent"] is False
    for key in ["lineage", "operators", "context", "first", "resume", "holdout_days"]:
        assert body[key] == frozen["document"]["result"][key]
    assert [a["status"] for a in body["attempts"]] == [a["status"] for a in source["document"]["result"]["attempts"]]
    assert all("params_sha256" in a and "params" not in a for a in body["attempts"])
    assert all(a["spec"] == b["spec"] and a["similar"] == b["similar"]
               for a, b in zip(body["attempts"], source["document"]["result"]["attempts"], strict=True))
    assert result["input_window"] == dict(start="2025-01-01", end="2025-01-24", rows=96,
                                          symbols=["AAPL.US", "GOOGL.US", "MSFT.US", "NVDA.US"])
    assert "bars" not in result["document"]["input"]
    assert result["document"]["input"]["bars_count"] == 96
    assert body["evaluation"] == dict(basis="saved_input_split; not a new measurement",
        attempt_scores="development_validation", training_through="2025-01-10",
        validation_start="2025-01-11", validation_end="2025-01-20",
        holdout_start="2025-01-21", holdout_end="2025-01-24")
    assert "not training performance or final holdout" in result["score_read"]
    assert body["measurement"]["baseline"] == ["local:fixed"]
    assert body["measurement"]["score"] == "delta.total_return = added.total_return - original.total_return"
    assert "not a standalone" in body["measurement"]["independent"]
    assert "flat overnight" in body["measurement"]["holding"]
    assert len(json.dumps(result)) < 6800


def test_large_attempt_trail_keeps_complete_index_and_exact_lookup(tmp_path, monkeypatch):
    from src.config.accessor import get_env_config
    from src.tools.read_file_tool import ReadFileTool
    from src.tools.path_utils import FileRoots

    source = _search(48)
    result = revision_summary(source)
    body = result["document"]["result"]
    assert body["attempts_count"] == len(body["attempt_index"]) == 48
    assert body["attempt_details_omitted"] is True
    assert len(json.dumps(result)) < 6800
    assert result["full_read"]["query"] == "full:note_search_r1"
    assert "/documents/0/document/result/attempts/{round-1}" in result["attempt_read"]
    monkeypatch.setenv("VIBE_TRADING_ALLOWED_RUN_ROOTS", str(tmp_path))
    path = tmp_path / "source.json"
    path.write_text(json.dumps({"documents": [source]}))
    response = json.loads(ReadFileTool(roots=FileRoots.from_config(get_env_config().api)).execute(
        run_dir=str(tmp_path), path=str(path), pointer="/documents/0/document/result/attempts/19"))
    assert response["status"] == "ok", response
    assert json.loads(response["content"]) == source["document"]["result"]["attempts"][19]
