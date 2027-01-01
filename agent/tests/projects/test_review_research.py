"""Exercise project revision guards with real training and local file imports."""

import base64
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path

import pytest
from src.projects.store import ProjectStore, now_iso
from src.projects.thesis_case import write, research
from src.portfolio.service import PortfolioService


def sample(name):
    return json.loads(
        (Path(__file__).parents[3] / "frontend/src/components/projects/examples" / (name + ".json")).read_text()
    )


@pytest.fixture
def strategy(store, project):
    return store.create_idea(
        project.project_id, kind="strategy", title="Local models", universe="US", source="user", instruments=["DEMO.US"]
    )


@pytest.fixture
def idea(store, project):
    return store.create_idea(
        project.project_id, kind="hypothesis", title="Margins", instruments=["DEMO"], source="user"
    )


def save(s, i, name, **changes):
    d = sample(name)
    d["input"].update(changes)
    return write(s, i, d, "user")


def test_guidance_and_consensus(store, idea):
    rec = save(store, idea, "guidance")
    r = rec["document"]["result"]
    assert r["rows"][1]["reason"] == "question"
    assert r["rows"][1]["bounds"] is None
    assert r["rows"][-1]["change"] and r["rows"][-1]["revision"] == "v2"
    passages = sample("guidance")["input"]["passages"]
    passages[-1]["excerpt"] = ""
    assert (
        save(store, idea, "guidance", passages=passages)["document"]["result"]["rows"][-1]["reason"] == "missing_quote"
    )
    c = save(store, idea, "consensus")["document"]["result"]
    assert [row["observed"]["value"] for row in c["rows"]] == [4, 4, 4.5, 3.8]
    assert c["rows"][1]["reconstruction"]["value"] == 4.5
    with pytest.raises(ValueError, match="retrieved"):
        save(store, idea, "consensus", rows=[dict(vintage="1", observed=20, received=now_iso(), published="unknown")])
    unavailable = save(store, idea, "consensus", rows=[dict(vintage="1", value=20, retrieved=now_iso(), published="unknown")])
    assert unavailable["document"]["result"]["selected"] is None
    assert save(store, idea, "recall", as_of=now_iso())["document"]["result"]["samples"] >= 1
    assert (
        PortfolioService().review(dict(research=dict(idea=idea.idea_id, revision=rec["revision"])))["research"]["rows"][
            0
        ]["latest"]
        == r["latest"]
    )


def test_training_restart_order_cutoff_and_recovery(store, strategy):
    first = save(store, strategy, "model-a")
    src = first["document"]["input"]
    query = dict(revision=first["revision"], features=src["features"], predict=src["predict"])

    def predict(**kw):
        with closing(ProjectStore()) as s:
            return write(s, strategy, dict(schema="trained-model/v1", input={**query, **kw}), "user")["document"][
                "result"
            ]

    assert predict()["rows"] == first["document"]["result"]["rows"]
    with pytest.raises(ValueError, match="feature_order"):
        predict(features=list(reversed(query["features"])))
    with pytest.raises(ValueError, match="outside_window"):
        predict(predict=[dict(at=src["end"], values=[1, 2])])
    with pytest.raises(ValueError, match="future_label"):
        save(store, strategy, "model-a", through=src["samples"][0]["label_at"])
    samples = [dict(s, values=[1, 1]) for s in src["samples"]]
    failed = save(store, strategy, "model-a", previous=first["revision"], through="2025-12-31T23:00Z", samples=samples)
    assert failed["document"]["result"]["version"] == first["document"]["result"]["version"]
    assert failed["document"]["result"]["status"] == "failed"
    assert predict()["rows"] == first["document"]["result"]["rows"]


def test_model_paper_comparison(store, strategy):
    refs = [save(store, strategy, k)["revision"] for k in ("model-a", "model-b")]
    r = save(store, strategy, "pair", models=refs)["document"]["result"]
    a, b = r["rows"]
    assert a["fees"] > 0 and a["total_return"] != b["total_return"]
    assert a["rows"][-1]["state"] == "timeout"
    days = sample("pair")["input"]["days"]
    days[0]["outcomes"] = {refs[0]: "abstain", refs[1]: "late"}
    a, b = save(store, strategy, "pair", models=refs, days=days)["document"]["result"]["rows"]
    assert a["rows"][0]["quantity"] == 0 and not b["eligible"] and b["total_return"] is None
    with pytest.raises(ValueError, match="same_model"):
        save(store, strategy, "pair", models=refs[:1] * 2)


def test_factor_feedback_resume_and_seal(store, strategy):
    start = save(store, strategy, "search")

    def resume(previous, **terms):
        with closing(ProjectStore()) as s:
            return write(s, strategy, dict(schema="factor-search/v1", input=dict(resume=previous, **terms)), "user")

    next_step = resume(start["revision"], budget=2)
    attempts = next_step["document"]["result"]["attempts"]
    assert len(attempts) == 7 and attempts[1]["status"] == "duplicate"
    assert attempts[-1]["parent"] and attempts[-1]["params"]
    with pytest.raises(ValueError, match="stale_head"):
        resume(start["revision"], budget=1)
    final = resume(next_step["revision"], finalize=True)
    assert final["document"]["result"]["holdout"]["status"] == "measured"
    with pytest.raises(ValueError, match="stale_head"):
        resume(next_step["revision"], finalize=True)


def test_news_impact_and_form4(store, idea):
    rec = save(store, idea, "news")
    a, b, c = rec["document"]["result"]["rows"]
    assert a["observed"]["version"] == b["observed"]["version"] == "v1"
    assert b["reconstruction"]["version"] == c["observed"]["version"] == "v2"
    d = sample("impact")
    d["input"].update(revisions=[rec["revision"]] * 2, as_of=now_iso())
    preview = write(store, idea, d, "user")["preview"]
    assert preview["status"] == "pending_review" and len(preview["rows"]) == 2
    d.update(confirm=True, digest=preview["key"])
    assert write(store, idea, d, "user")["created"]
    assert not write(store, idea, d, "user")["created"]
    original = sample("ownership")["input"]["filings"]
    assert save(store, idea, "ownership", filings=original[:1])["document"]["result"]["buys"] == 100
    amended = save(store, idea, "ownership", filings=original[1:])["document"]["result"]
    assert amended["buys"] == 90 and amended["sells"] == 0
    assert sum(r["eligible"] for r in amended["rows"]) == 4


def test_theme_watch_and_costs(store, strategy):
    rec = save(store, strategy, "theme")
    assert rec["document"]["result"]["members"] == ["TEST.US"]
    watch = dict(schema="research-watch/v1", input=dict(rule="Review", theme=rec["revision"]))
    preview = write(store, strategy, watch, "user")
    assert preview["members"] == ["TEST.US"]
    write(store, strategy, dict(watch, input=preview, confirm=True), "user")
    changed = save(store, strategy, "theme", tests=[dict(metric="growth", op="ge", value=0.05)])
    assert len(changed["document"]["result"]["members"]) == 2
    assert write(store, strategy, watch, "user")["members"] == ["TEST.US"]
    b = save(store, strategy, "borrow")["document"]["result"]
    assert b["rows"][0]["shares"] == pytest.approx(30) and b["rows"][1]["fee"] > b["rows"][0]["fee"]
    assert b["rows"][2]["shares"] == 0 and b["rows"][3]["shares"] is None
    pause = sample("pause")["input"]["days"]
    a = save(store, strategy, "pause", days=pause[:3])
    with closing(ProjectStore()) as s:
        r = save(s, strategy, "pause", days=pause[3:], resume=a["revision"])["document"]["result"]
    assert len(r["rows"][0]["reasons"]) == 3 and r["rows"][0]["allowed"] == 0
    assert r["rows"][1]["allowed"] == 10
    assert research(store, strategy)["documents"]


def test_workbook_copy(store, idea, tmp_path):
    from openpyxl import Workbook, load_workbook

    book = Workbook()
    sheet = book.active
    sheet["A1"] = 4
    sheet["A2"] = "=A1*2"
    sheet["A3"] = "manual"
    buf = BytesIO()
    book.save(buf)
    original = buf.getvalue()
    inp = sample("guidance")["input"]
    mapping = {k: inp[k] for k in ("period_start", "period_end", "metric", "definition", "scope", "unit", "currency")}
    d = dict(
        schema="operating-sheet/v1",
        input=dict(
            workbook=base64.b64encode(original).decode(),
            sheet="Sheet",
            instrument="DEMO",
            url="https://example.org/annual",
            available_at=inp["as_of"],
            retrieved_at=inp["as_of"],
            mappings=[dict(mapping, cell="A2")],
        ),
    )
    assert write(store, idea, d, "user")["preview"]["rows"][0]["value"] is None
    from dataclasses import replace
    from src.tools.project_tool import ProjectWriteTool
    from src.tools.path_utils import FileRoots
    from src.config.accessor import get_env_config

    source = tmp_path / "local.xlsx"
    source.write_bytes(original)
    roots = replace(FileRoots.from_config(get_env_config().api), reads=str(tmp_path))
    tool = ProjectWriteTool(roots=roots, store=store)
    inputs = dict(d["input"], workbook_path=str(source))
    inputs.pop("workbook")
    def preview_file():
        return json.loads(tool.execute(action="research", id=idea.idea_id, config=dict(d, input=inputs)))
    response = preview_file()
    assert response["preview"]["rows"][0]["value"] is None
    assert not response["saved"] and "save_preview=true" in response["next"]
    inputs["workbook_path"] = str(tmp_path.parent / "other.xlsx")
    from src.product.tool_results import _is_tool_success
    rejected = preview_file()
    assert "error" in rejected and not _is_tool_success(json.dumps(rejected))
    assert source.read_bytes() == original
    d["input"]["mappings"][0]["cell"] = "A1"
    p = write(store, idea, d, "user")["preview"]
    r = write(store, idea, dict(d, confirm=True, digest=p["digest"]), "user")
    copied = load_workbook(BytesIO(base64.b64decode(r["copy"])))
    assert copied["Sheet"]["A2"].value == "=A1*2" and copied["Sheet"]["A3"].value == "manual"
    assert "Review" in copied.sheetnames and buf.getvalue() == original
    observed = save(store, idea, "guidance", facts=[r["revision"]])["document"]["result"]
    assert observed["actual"] == 4
    d["input"]["mappings"][0].update(period_start="2025-01-01", period_end="2025-03-31")
    preview = write(store, idea, d, "user")["preview"]
    quarterly = write(store, idea, dict(d, confirm=True, digest=preview["digest"]), "user")
    d["input"]["roll"] = dict(
        facts=quarterly["revision"], scope=mapping["scope"], cells=["B1", "C1", "D1", "E1"], growth=[0.1] * 4
    )
    preview = write(store, idea, d, "user")["preview"]
    assert preview["rows"][-1]["period_end"] == "2026-03-31"
    copy = write(store, idea, dict(d, confirm=True, digest=preview["digest"]), "user")
    rolled = load_workbook(BytesIO(base64.b64decode(copy["copy"])))["Sheet"]
    assert (
        rolled["A2"].value == "=A1*2"
        and rolled["A3"].value == "manual"
        and rolled["E1"].value == pytest.approx(4 * 1.1**4)
    )
    assert buf.getvalue() == original
    assert json.loads(store.get_revision(copy["revision"]).content)["result"]["confirmed"]
    saved = write(store, idea, dict(d, save_preview=True), "agent")
    record = next(row for row in research(store, idea)["documents"] if row["revision"] == saved["revision"])
    assert "workbook" not in record["document"]["input"] and "copy" not in record["document"]
    assert not record["document"]["result"]["confirmed"]
    reopened = dict(record["document"]["input"], workbook=d["input"]["workbook"], reopen=saved["revision"])
    assert write(store, idea, dict(d, input=reopened), "user")["preview"]["digest"] == preview["digest"]
    with pytest.raises(ValueError, match="original workbook"):
        write(store, idea, dict(d, input=dict(reopened, workbook=copy["copy"])), "user")
    with pytest.raises(ValueError, match="confirm the preview"):
        write(store, idea, dict(d, confirm=True, digest=preview["digest"]), "agent")
    with pytest.raises(ValueError, match="workbook preview flow"):
        store.save_note(project_id=idea.project_id, idea_id=idea.idea_id, source="agent", schema=d["schema"],
                        content="{}", subject="forged preview", data_as_of=inp["as_of"])
    scale = d["input"]["mappings"][0]
    assert scale["unit"] == "units"
    scale["unit"] = "millions"
    converted = write(store, idea, d, "user")["preview"]["rows"][0]
    assert converted["value"] == 0.000004 and converted["source_unit"] != converted["unit"]
    anchor = {k: scale[k] for k in ("metric", "scope", "period_end", "currency", "unit", "cell")}
    compact = dict(workbook=reopened["workbook"], sheet="Sheet", anchor=anchor,
                   roll={k: reopened["roll"][k] for k in ("facts", "cells", "growth")})
    assert write(store, idea, dict(d, input=compact), "agent")["preview"]["rows"][0] == converted
    with pytest.raises(ValueError, match="scope"):
        write(store, idea, dict(d, input=dict(compact, anchor=dict(anchor, scope="other"))), "agent")
    remap = dict(compact, anchor=dict(anchor, scope="Prior segment"),
                 roll=dict(compact["roll"], scope=anchor["scope"]))
    with pytest.raises(ValueError, match="confirm changed segment"):
        write(store, idea, dict(d, input=remap), "agent")
    remap["roll"]["confirm_scope"] = True
    updated = write(store, idea, dict(d, input=remap), "agent")["preview"]["rows"][0]
    assert updated["scope"] == "Prior segment" and updated["actual_scope"] == anchor["scope"]
    with pytest.raises(ValueError, match="choose one verified quarterly"):
        write(store, idea, dict(d, input=dict(remap, roll=dict(remap["roll"], scope="other"))), "agent")
    scale["definition"] += " changed"
    with pytest.raises(ValueError, match="match exactly"):
        write(store, idea, d, "user")


def test_paper_pause_and_model_integrity(store, strategy, monkeypatch):
    from types import SimpleNamespace
    from src.projects.trained import load
    from src.portfolio.review import example

    pause = save(store, strategy, "pause", days=[], simulation=example()["simulation"])
    rows = pause["document"]["result"]["rows"]
    assert rows[1]["reasons"] == {"data": 2} and rows[1]["allowed"] == 8
    assert rows[-1]["target"] == 0
    trained = save(store, strategy, "model-a")
    altered = trained["document"]
    altered["result"]["model"]["params"]["scale"][0] += 1
    monkeypatch.setattr(
        store,
        "get_revision",
        lambda ref: SimpleNamespace(
            project_id=strategy.project_id,
            idea_id=strategy.idea_id,
            schema="trained-model/v1",
            content=json.dumps(altered),
        ),
    )
    with pytest.raises(ValueError, match="model_changed"):
        load(store, strategy, trained["revision"])


def test_project_write_research_tool(store, idea):
    from src.tools.project_tool import ProjectWriteTool

    from src.tools.path_utils import FileRoots
    from src.config.accessor import get_env_config

    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api), store=store)
    response = json.loads(tool.execute(action="research", id=idea.idea_id, config=sample("news")))
    assert response["status"] == "ok", response
    assert store.get_revision(response["revision"]).idea_id == idea.idea_id


def test_real_revision_sleeves_and_changed_weight(store, project, strategy):
    from src.portfolio.review import sample_snapshot
    from src.portfolio.review_market import coverage
    from src.portfolio.review_budget import blend, Budget

    hypothesis = store.create_idea(
        project.project_id, kind="hypothesis", title="Qualified", instruments=["DEMO.US"], source="user"
    )
    sleeves = []
    for owner, revision, weight in [
        (hypothesis, save(store, hypothesis, "guidance", instrument="DEMO.US")["revision"], 0.08),
        (strategy, save(store, strategy, "model-a")["revision"], 0.06),
    ]:
        day = now_iso()[:10]
        from datetime import date, timedelta

        expiry = str(date.fromisoformat(day) + timedelta(days=90 if not sleeves else 7))
        target = save(store, owner, "recommend", day=day, valid_until=expiry, weight=weight, revision=revision)
        sleeves.append(
            dict(
                label=owner.kind,
                symbol="DEMO.US",
                share=0.5,
                mode="absolute",
                day=day,
                weight=weight,
                pin=dict(idea=owner.idea_id, revision=target["revision"]),
            )
        )
    snapshot = sample_snapshot()
    snapshot.update(created_at=now_iso(), snapshot_id="pinned")
    book = coverage(snapshot, PortfolioService._risk_xray_args(snapshot["positions"]))
    budget = Budget.model_validate(dict(sleeves=sleeves, caps={"US:DEMO": 0.1}))
    assert blend(budget, snapshot, book)["targets"]["US:DEMO"] == pytest.approx(0.07)
    assert not blend(budget, snapshot, book)["expiry_preview"]
    budget.inactive = "cash"
    forecast = blend(budget, snapshot, book)
    current, week, quarter = forecast["expiry_preview"]
    assert current["conflicts"] and current["weight"] == pytest.approx(0.07)
    assert not week["conflicts"] and week["weight"] == 0.04 and week["unused"] == 0.5
    assert quarter["weight"] == 0 and quarter["unused"] == 1
    assert forecast["targets"]["US:DEMO"] == pytest.approx(0.07)
    budget.sleeves[1].weight = 0.08
    with pytest.raises(ValueError, match="target_mismatch"):
        blend(budget, snapshot, book)


def test_consensus_model_and_recall_cutoff(store, idea, strategy):
    d = save(store, idea, "consensus")
    src = sample("model-a")["input"]
    feature = "consensus:DEMO:eps:2025-12-31"
    point = {"at": "2026-02-01T13:00:00Z", "values": [1], "consensus": d["revision"]}
    del src["name"]
    src["features"][-1] = feature
    src.update(predict=[point], end="2026-03-01T00:00:00Z")
    assert save(store, strategy, "model-a", **src)["document"]["result"]["rows"][0]["value"] is not None
    point["at"] = "2026-01-07T12:00:00Z"
    with pytest.raises(ValueError, match="consensus_not_visible"):
        save(store, strategy, "model-a", **src)
    ref = save(store, idea, "guidance")["revision"]
    recall = dict(schema="claim-recall/v1", input=dict(revision=ref, as_of="now", query="revenue"))
    resolved = write(store, idea, recall, "user")["document"]
    assert resolved["input"]["basis"] == ref and resolved["result"]["samples"] == 1
    with pytest.raises(ValueError, match="visible"):
        write(store, idea, dict(recall, input=dict(recall["input"], as_of="2026-01-01T00:00Z")), "user")
    assert save(store, idea, "recall", as_of="2026-01-01T00:00:00Z")["document"]["result"]["samples"] == 0
    assert save(store, idea, "recall", as_of=now_iso())["document"]["result"]["samples"] == 1


def test_saved_daily_result_supplies_training_and_cross_section(store, strategy):
    from src.config.accessor import get_env_config
    from src.config.paths import get_runtime_root
    from src.tools.path_utils import FileRoots
    from src.product.result_artifacts import persist_calculation_result
    from src.tools.project_tool import ProjectWriteTool

    roots = FileRoots.from_config(get_env_config().api)
    tool = ProjectWriteTool(roots=roots, store=store)
    task = get_runtime_root() / "runs" / "prices"
    days = ["02", "03", "06", "07", "08", "10", "13", "14", "15", "16", "17", "21"]
    quote = 282.11712646484375
    prices = {s: [dict(trade_date=f"2025-01-{day}T00:00:00", open=quote+i, close=quote+i+k,
                       low=quote-1+i, high=quote+3+i, volume=888+i+k) for i, day in enumerate(days)]
              for k, s in enumerate(["AAPL.US", "MSFT.US"])}
    prices["_provenance"] = {s: dict(timestamp_basis="session_date", source="file", adjustment="raw") for s in prices}

    def call(kind, args):
        result = json.loads(persist_calculation_result(json.dumps(prices), task, roots=roots, export_csv=True))
        ref = result["_result_file"]["sha256"]
        saved = json.loads(tool.execute(action="research", id=strategy.idea_id, run_dir=str(task),
                          config=dict(schema=kind+"/v1", input=dict(args, market_result=ref))))
        if saved.get("revision"):
            # The tool returns a bounded view; verify the complete persisted input.
            saved["document"] = json.loads(store.get_revision(saved["revision"]).content)
        return saved

    t = dict(name="AAPL", symbol="AAPL.US", features=["close", "volume"], through="2025-01-16T21:00Z",
             start="2025-01-17T00:00Z", end="2025-02-01T00:00Z", penalty=1)
    theme = call("theme", dict(tests=[dict(metric="close", op="gt", value=quote)],
                               cutoffs=["2025-01-02T21:00:00Z"]))
    assert "document" in theme, theme
    raw_screen = theme["document"]["input"]
    assert raw_screen["rows"][0]["values"]["close"] == quote
    from src.projects.store import ProjectRefused
    with pytest.raises(ProjectRefused, match="card number"):
        write(store, strategy, dict(schema="theme/v1", input=dict(raw_screen, source="4111 1111 1111 1111")), "user")
    assert theme["document"]["result"]["members"] == ["MSFT.US"]
    assert len(theme["document"]["input"]["rows"]) == 24
    mixed = call("trained-model", dict(t, source="yahoo"))
    assert mixed["status"] == "error" and "remove source" in mixed["error"]
    model = call("trained-model", dict(t, prediction_dates=["2025-01-21"]))
    assert model["document"]["input"]["predict"] == [
        dict(at="2025-01-21T14:30:00+00:00", values=[quote+10, 898])
    ]
    assert call("trained-model", dict(t, prediction_dates=["2025-01-20"]))["status"] == "error"
    replay = json.loads(tool.execute(action="research", id=strategy.idea_id,
        config=dict(schema="trained-model/v1", input=dict(revision=model["revision"], repeat_predictions=True))))
    assert replay["document"]["result"]["rows"] == model["document"]["result"]["rows"]
    assert replay["document"]["result"]["version"] == model["document"]["result"]["version"]
    assert model.get("schema") == "trained-model/v1", model
    rows = model["document"]["input"]["samples"]
    assert len(rows) == 9 and rows[0]["values"][0] == quote and rows[-1]["label_at"].startswith("2025-01-16")
    assert call("trained-model", dict(t, name="4111 1111 1111 1111"))["status"] == "refused"
    f = dict(base=["alpha101_101"], candidates=["alpha101_002"], train_bars=5, holdout_bars=2,
             budget=1, cost_bps=2)
    assert call("factor-search", dict(f, candidates=["4111 1111 1111 1111"]))["status"] == "refused"
    search = call("factor-search", f)
    assert search.get("schema") == "factor-search/v1", search
    assert len(search["document"]["input"]["bars"]) == 24
    prices["_request_window"] = dict(analysis_start="2025-01-06", analysis_end="2025-01-17",
                                     warmup_start_date="2025-01-02")
    bars = call("factor-search", f)["document"]["input"]["bars"]
    assert min(b["day"] for b in bars) == "2025-01-06"
    assert max(b["day"] for b in bars) == "2025-01-17"
    del prices["_request_window"]
    with_units = prices["_provenance"]
    assert call("panel-part", {})["status"] == "error"
    for meta in with_units.values():
        meta.update(quote_currency="USD", volume_unit="shares")
    part = call("panel-part", {"securities": {"AAPL.US": "apple"}})
    assert part["document"]["result"]["count"] == 24
    assert call("panel-part", {"records": []})["status"] == "error"
    saved = json.loads(store.get_revision(part["revision"]).content)["input"]["records"]
    from src.tools.project_tool import ProjectTool

    reader = ProjectTool(store=store)
    note = part["revision"].split("_r")[0]
    compact = json.loads(reader.execute(action="get", id=note, run_dir=str(task)))
    assert compact["research"]["summary_only"] and "content" not in compact["note"]
    original = json.loads(reader.execute(**compact["research"]["full_read"], run_dir=str(task)))
    assert original["documents"][0]["document"]["input"]["records"] == saved
    assert saved[0]["published"] == "2025-01-02T21:00:00+00:00"
    assert saved[0]["received"] > saved[0]["published"] and saved[0]["security"] == "apple"
    assert {r["kind"] for r in saved} == {"bar"}
    prices["AAPL.US"].append(prices["AAPL.US"][0])
    assert "one daily observation" in call("factor-search", f)["error"]
    prices["AAPL.US"] = dict(data=prices["AAPL.US"], truncated=True)
    assert "unsampled" in call("factor-search", f)["error"]


def test_discover_research_fields_and_read_selected_revision(store, idea, project):
    from src.tools.project_tool import ProjectTool
    from src.tools.research_fields import research_fields

    reader = ProjectTool(store=store)

    def read(query, **args):
        return json.loads(reader.execute(action="research", query=query, **args))

    schemas = read("list")["schemas"]
    assert read("list", id=idea.idea_id)["schemas"] == schemas
    assert read("schema:history-panel/v1", id=idea.idea_id) == read("history-panel/v1")
    assert "local_value=null" in read("history-panel/v1")["usage"]
    assert "binding ID" in read("forward-pair/v1")["usage"]
    assert read("schema:../foreign", id=idea.idea_id)["status"] == "error"
    assert all(research_fields(s)["schema"] == s for s in schemas)
    assert "sec_accession" in read("ownership/v1")["input_alternatives"][0]["required"]
    assert read("evidence-workflow")["wrapper"]["action"] == "preview"
    assert read("../foreign")["status"] == "error"
    assert not store.list_notes(project.project_id)
    note = save(store, idea, "news")
    index = read("index", id=idea.idea_id)
    assert index["index"] and "document" not in index["documents"][0]
    selected = read(note["revision"], id=idea.idea_id)
    assert selected["documents"][0]["document"] == note["document"]
    assert read("full", id=idea.idea_id)["documents"] == selected["documents"]
    assert read("note_nonexistent_r1", id=idea.idea_id)["status"] == "error"


def test_review_discovery_only_exposes_selected_section():
    from src.tools.portfolio_tool import PortfolioSummaryTool

    def discover(**payload):
        return json.loads(PortfolioSummaryTool().execute(review=payload, run_dir="/tmp/current"))

    assert "plan" in discover(fields="list")["schema"]["fields"]
    fields = discover(fields="transfers")
    assert fields["read_only"] and "Transfer" in fields["schema"]["$defs"]
    assert "Calendar" not in fields["schema"]["$defs"]
    assert discover(fields="plan", example=True)["status"] == "error"
    assert discover(fields=["income"]) == discover(fields="income")
    assert discover(fields=["income", "transfers"])["status"] == "error"
    assert discover(fields=[["income"]])["status"] == "error"
    assert discover(fields=[])["status"] == "error"



def test_history_index_pins_input_parts_and_preserves_web_history(store, strategy, idea):
    from src.tools.project_tool import ProjectTool

    part = dict(records=[dict(kind="member", symbol="AAPL.US", security="AAPL", day="2025-01-02",
                              member=True, sector="Tech", source="file", version="first",
                              published="2025-01-02T12:00Z", received="2025-01-02T12:01Z")])
    pin = write(store, strategy, dict(schema="panel-part/v1", input=part), "user")["revision"]
    tool = ProjectTool(store=store)

    def read(parent=strategy, **kwargs):
        return json.loads(tool.execute(action="research", id=parent.idea_id, **kwargs))

    assert read(query="index")["documents"][0]["revision"] == pin
    assert read(query=pin)["documents"][0]["document"]["input"] == part
    assert read(idea, query=pin)["status"] == "error"
    assert read(query="panel-feed/v1")["wrapper"]["action"] == "preview"
    assert read()["documents"] == read(query="full")["documents"] == []
    assert json.loads(tool.execute(action="get", id=pin))["note"]["revision_id"] == pin



def test_digest_display_keeps_all_digits_without_card_collision():
    from src.memory.store import find_sensitive
    from src.projects.market_input import _receipt_label

    digest = "6bdb86169be7c39963820414161addd74bfbc70a019f27e6a6bca5fa0b02cc2f"
    assert find_sensitive(digest) == "card number"
    label = _receipt_label(digest)
    assert not find_sensitive(label) and label.replace(":", "") == digest
    assert find_sensitive(label + " 4111 1111 1111 1111") == "card number"


def test_agent_review_receipts_discoverable_without_changing_api_contract():
    from src.portfolio.review import Review
    from src.tools.research_fields import portfolio_fields

    for section in ("relative", "simulation"):
        name = section.title()
        advertised = portfolio_fields(section)["$defs"][name]
        fields = advertised["properties"]
        assert fields["market_result"]["pattern"] == "^[a-f0-9]{64}$"
        if section == "simulation":
            assert "detail_day" in fields and "detail_result" in fields
            assert "bars" not in advertised["required"]
            assert {"required": ["source", "bars"]} in advertised["oneOf"]
        assert "market_result" not in Review.model_json_schema()["$defs"][name]["properties"]


def test_sheet_secret_scanner_preserves_user_fields_and_storage_precision():
    from src.projects.observations import scan_input

    measurement = 53.90461234567891
    original = dict(
        input=dict(sheet="prior", mappings=[dict(scope="4111 1111 1111 1111")]),
        result=dict(rows=[dict(value=measurement, prior=measurement, status="forecast",
                               valuation=dict(note="4111 1111 1111 1111", raw=4111111111111111))]),
    )
    scanned = scan_input("operating-sheet/v1", original)
    row = scanned["result"]["rows"][0]
    assert row["value"] == round(measurement, 8)
    assert original["result"]["rows"][0]["value"] == row["prior"] == measurement
    assert scanned["input"] == original["input"]
    assert row["valuation"] == original["result"]["rows"][0]["valuation"]
