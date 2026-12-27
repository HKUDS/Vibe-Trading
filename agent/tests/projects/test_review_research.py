"""Exercise project revision guards with real training and local file imports."""

import base64
from io import BytesIO
import json
from pathlib import Path

import pytest
from src.projects.store import now_iso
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


def test_project_write_research_tool(store, idea):
    from src.tools.project_tool import ProjectWriteTool

    from src.tools.path_utils import FileRoots
    from src.config.accessor import get_env_config

    tool = ProjectWriteTool(roots=FileRoots.from_config(get_env_config().api), store=store)
    response = json.loads(tool.execute(action="research", id=idea.idea_id, config=sample("news")))
    assert response["status"] == "ok", response
    assert store.get_revision(response["revision"]).idea_id == idea.idea_id


def test_digest_display_keeps_all_digits_without_card_collision():
    from src.memory.store import find_sensitive
    from src.projects.market_input import _receipt_label

    digest = "6bdb86169be7c39963820414161addd74bfbc70a019f27e6a6bca5fa0b02cc2f"
    assert find_sensitive(digest) == "card number"
    label = _receipt_label(digest)
    assert not find_sensitive(label) and label.replace(":", "") == digest
    assert find_sensitive(label + " 4111 1111 1111 1111") == "card number"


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
