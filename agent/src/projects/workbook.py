"""Preview local worksheets as financial facts, returning only a separate copy."""

import base64
from hashlib import sha256
from io import BytesIO
import json
import re
from zipfile import ZipFile, BadZipFile
from pydantic import Field
from .thesis_case import _Model, Text, FACTS, _ref
from .financial_facts import validate_financial_facts
from .thesis_review import instant, SCALES, _normalize
from .trained import digest


_SHEET_PROOF = object()


def _record(store, idea, source, d, fingerprint, result, confirmed=False):
    """Pin selected inputs only. Reopening requires the user's matching file and a new preview."""
    from .store import canonical_json

    body = dict(input=d.model_dump(exclude={"workbook"}),
                result=dict(result, fingerprint=fingerprint, confirmed=confirmed))
    rev, _ = store.save_note(project_id=idea.project_id, idea_id=idea.idea_id, source=source,
                             schema="operating-sheet/v1", subject="Worksheet · " + d.instrument,
                             data_as_of=d.retrieved_at, content=canonical_json(body), _sheet_proof=_SHEET_PROOF)
    return rev.revision_id


class Mapping(_Model):
    cell: str = Field(pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")
    metric: Text
    scope: Text
    definition: Text
    unit: Text
    currency: str | None
    period_start: Text
    period_end: Text


class Roll(_Model):
    facts: Text
    scope: Text
    cells: list[Text] = Field(min_length=4, max_length=4)
    growth: list[float] = Field(min_length=4, max_length=4)
    valuation: str = ""
    consensus: str = ""
    confirm_scope: bool = False


class Sheet(_Model):
    roll: Roll | None = None
    workbook: Text
    sheet: Text
    instrument: Text
    url: Text
    available_at: Text
    retrieved_at: Text
    mappings: list[Mapping] = Field(min_length=1, max_length=100)
    previous: Text | None = None


def _anchored(store, idea, data):
    """Expand a single identified quarterly fact. No time, scale or segment guessing."""
    if set(data) != {"anchor", "workbook", "sheet", "roll"}:
        raise ValueError("choose an anchor or the full mapping, not both")
    anchor = data["anchor"]
    roll = data["roll"]
    if (not isinstance(anchor, dict) or not isinstance(roll, dict)
            or set(anchor) != {"metric", "period_end", "scope", "currency", "unit", "cell"}
            or not {"facts", "cells", "growth"} <= set(roll)
            or set(roll) - set(Roll.model_fields)):
        raise ValueError("provide anchor={metric,period_end,scope,currency,unit,cell} "
                         "and roll={facts,cells,growth}")
    doc = json.loads(_ref(store, idea, roll["facts"], FACTS).content)
    reported = roll.get("scope", anchor["scope"])
    if reported != anchor["scope"] and roll.get("confirm_scope") is not True:
        raise ValueError("confirm changed segment mapping")
    basis = dict(anchor, scope=reported)
    candidates = [f for f in doc["facts"] if f["verification_status"] == "verified"
                  and f["period_kind"] == "duration"
                  and all(f.get(k) == basis[k] for k in ("metric", "scope", "period_end", "currency"))]
    if len(candidates) != 1:
        raise ValueError("choose one verified quarterly metric with exact scope, currency and period")
    fact = candidates[0]
    source = next(v for v in doc["sources"] if v["id"] == fact["source_id"])
    mapping = dict(anchor, definition=fact["definition"], period_start=fact["period_start"])
    return dict(sheet=data["sheet"], instrument=doc["subject"], workbook=data["workbook"],
                url=source["url"], available_at=source["available_at"], retrieved_at=source["retrieved_at"],
                mappings=[mapping], roll=dict(roll, scope=fact["scope"]))


def workbook(store, idea, config, source):
    """Refuse unsupported workbooks before opening. Never update an original file."""
    from openpyxl import load_workbook
    from .thesis_case import write

    data = config["input"]
    try:
        raw = base64.b64decode(data["workbook"], validate=True)
        if len(raw) > 4000000:
            raise ValueError("workbook too large")
        with ZipFile(BytesIO(raw)) as archive:
            if len(archive.namelist()) > 500 or sum(r.file_size for r in archive.infolist()) > 20000000:
                raise ValueError("expand a smaller worksheet")
            for name in archive.namelist():
                if not re.fullmatch(
                    r"(\[Content_Types\].xml|_rels/.rels|docProps/(core|app).xml|xl/(_rels/workbook.xml.rels|workbook.xml|styles.xml|sharedStrings.xml|theme/theme[0-9]+.xml|worksheets/sheet[0-9]+.xml))",
                    name,
                ):
                    raise ValueError("unsupported workbook part")
                body = archive.read(name)
                if any(
                    k in body
                    for k in (
                        b"<!DOCTYPE",
                        b"External",
                        b"<extLst",
                        b"<sheetProtection",
                        b"<workbookProtection ",
                        b"<rPr",
                        b"<dataValidations",
                        b"<conditionalFormatting",
                    )
                ):
                    raise ValueError("unsupported workbook feature")
        book = load_workbook(BytesIO(raw), keep_links=False)
    except (BadZipFile, KeyError, TypeError, IndexError) as exc:
        raise ValueError("choose a plain local xlsx") from exc
    if set(data) == {"workbook"}:
        return dict(sheets=book.sheetnames, fingerprint=sha256(raw).hexdigest())
    if "anchor" in data:
        data = _anchored(store, idea, data)
    if ref := data.get("reopen"):
        saved = json.loads(_ref(store, idea, ref, "operating-sheet/v1").content)
        if sha256(raw).hexdigest() != saved["result"]["fingerprint"]:
            raise ValueError("select the original workbook")
        data = {k: v for k, v in data.items() if k != "reopen"}
    d = Sheet.model_validate(data)
    if d.sheet not in book.sheetnames or instant(d.retrieved_at) < instant(d.available_at):
        raise ValueError("worksheet or disclosure time mismatch")
    if idea.kind != "hypothesis" or idea.instruments and d.instrument not in idea.instruments:
        raise ValueError("select the matching thesis")
    old = []
    if d.previous:
        before = json.loads(_ref(store, idea, d.previous, FACTS).content)
        if before["subject"] != d.instrument:
            raise ValueError("subject mismatch")
        old = before["facts"]
    rows = []
    facts = []
    fingerprint = sha256(raw).hexdigest()
    for m in d.mappings:
        cell = book[d.sheet][m.cell]
        if cell.column > 16384 or cell.row > 1048576:
            raise ValueError("invalid cell")
        value = cell.value if type(cell.value) in (float, int) else None
        locator = d.sheet + "!" + m.cell
        terms = m.model_dump(exclude={"cell"})
        prior = next((f["value"] for f in old if all(f.get(k) == v for k, v in terms.items())), None)
        rows.append(
            dict(
                **terms,
                locator=locator,
                value=value,
                prior=prior,
                delta=None if value is None or prior is None else value - prior,
                reason="formula_unverified" if cell.data_type == "f" else "missing" if value is None else None,
            )
        )
        if value is not None:
            facts.append(
                dict(
                    **terms,
                    period_kind="duration",
                    value=value,
                    verification_status="verified",
                    source_id="sheet",
                    source_section=locator,
                )
            )
    if d.roll:
        return rolling_copy(store, idea, d, config, source, book, rows, fingerprint)
    if "Review" in book.sheetnames:
        raise ValueError("Review worksheet already exists")
    preview = dict(
        rows=rows, sheets=book.sheetnames, digest=digest([fingerprint, d.model_dump(exclude={"workbook"}), rows])
    )
    if not config.get("confirm"):
        if config.get("save_preview") is True:
            return dict(preview=preview, revision=_record(store, idea, source, d, fingerprint, preview))
        return dict(preview=preview)
    if config.get("confirm") is not True or source != "user" or config.get("digest") != preview["digest"]:
        raise ValueError("confirm the current worksheet preview")
    if len(facts) != len(rows):
        raise ValueError("remove unverified mappings before saving")
    origin = dict(
        id="sheet",
        url=d.url,
        method="xlsx",
        available_at=d.available_at,
        retrieved_at=d.retrieved_at,
        section=d.sheet,
        excerpt="; ".join(f"{r['locator']} {r['metric']} {r['value']}" for r in rows),
        workbook_sha256=fingerprint,
    )
    record = dict(schema_version=FACTS, subject=d.instrument, sources=[origin], facts=facts)
    validate_financial_facts(record)
    page = book.create_sheet("Review")
    page.append(["Cell", "Metric", "Scope", "Value", "Previous", "Change", "Source SHA256"])
    for r in rows:
        page.append([r["locator"], r["metric"], r["scope"], r["value"], r["prior"], r["delta"], fingerprint])
        for col in (1, 2, 3):
            page.cell(page.max_row, col).data_type = "s"
    out = BytesIO()
    book.save(out)
    saved = write(store, idea, dict(schema=FACTS, input=record, as_of=d.retrieved_at, previous=d.previous), source)
    return dict(**saved, copy=base64.b64encode(out.getvalue()).decode())


def rolling_copy(store, idea, d, config, source, book, rows, fingerprint):
    from datetime import date, timedelta
    from .thesis_case import CASE, Case
    from .valuation_bridge import calculate

    p = d.roll
    fact = json.loads(_ref(store, idea, p.facts, FACTS).content)
    if len(rows) != 1 or fact["subject"] != d.instrument:
        raise ValueError("roll one verified segment at a time")
    m = d.mappings[0]
    if p.scope != m.scope and not p.confirm_scope:
        raise ValueError("confirm changed segment mapping")
    keys = dict(m.model_dump(exclude={"cell"}), scope=p.scope)
    values = [
        v
        for v in fact["facts"]
        if v["verification_status"] == "verified" and all(v.get(k) == x for k, x in keys.items())
    ]
    if len(set([*p.cells, m.cell])) != 5:
        raise ValueError("choose five distinct input cells")
    scale = 1
    if not values and m.currency and m.unit.lower() in SCALES:
        # Changing the reporting scale must not change company, segment, concept or currency.
        values = [v for v in fact["facts"] if v["verification_status"] == "verified"
                  and all(v.get(k) == x for k, x in keys.items() if k != "unit")]
        scale = SCALES[m.unit.lower()]
    if len(values) != 1:
        raise ValueError("match exactly one verified fact. Copy metric, scope (including roll.scope), "
                         "definition, currency and dates literally. For a saved forecast preview use only "
                         "config.save_preview=true with input={workbook_path,sheet,"
                         "anchor:{metric,period_end,scope,currency,unit,cell},roll:{facts,cells,growth}}. "
                         "Use unit=millions for USD millions. Never guess a scope.")
    actual = values[0]
    citation = next(v for v in fact["sources"] if v["id"] == actual["source_id"])
    from .disclosure import _xbrl_cell

    cell = _xbrl_cell(dict(actual, source=citation))
    if (not citation.get("excerpt") and not cell) or instant(citation["retrieved_at"]) > instant(d.retrieved_at):
        raise ValueError("verify original source and receipt")
    end = date.fromisoformat(m.period_end)
    if not 80 <= (end - date.fromisoformat(m.period_start)).days <= 98:
        raise ValueError("choose a quarter")
    sheet = book[d.sheet]
    value = actual["value"]
    if actual["unit"] != m.unit:
        kind, normalized = _normalize(actual)
        if kind != "money":
            raise ValueError("choose a comparable monetary unit")
        value = float(normalized / scale)
    changes = []
    for i, k in enumerate([m.cell, *p.cells]):
        if (
            not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", k)
            or sheet[k].data_type == "f"
            or type(sheet[k].value) not in (int, float, type(None))
        ):
            raise ValueError("choose numeric inputs, preserve formulas")
        if i:
            if p.growth[i - 1] <= -1:
                raise ValueError("check growth ratio")
            value *= 1 + p.growth[i - 1]
            month = end.month + 3
            end = date(end.year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
        before = sheet[k].value
        changes.append(
            dict(
                cell=k,
                period_end=str(end),
                scope=m.scope,
                actual_scope=p.scope,
                source_unit=actual["unit"],
                unit=m.unit,
                currency=m.currency,
                prior=before,
                value=value,
                delta=None if before is None else value - before,
                status="forecast" if i else "actual",
            )
        )
    if p.consensus:
        c = json.loads(_ref(store, idea, p.consensus, "consensus-history/v1").content)
        if (
            any(c["input"].get(k) != v for k, v in keys.items())
            or c["input"]["instrument"] != d.instrument
            or instant(c["input"]["as_of"]) >= instant(citation["available_at"])
        ):
            raise ValueError("check pre-release consensus basis")
        if c["result"]["selected"]:
            changes[0]["surprise"] = actual["value"] - c["result"]["selected"]["value"]
    if p.valuation:
        case = Case.model_validate(json.loads(_ref(store, idea, p.valuation, CASE).content)["input"])
        if (
            m.metric != "revenue"
            or p.scope != "consolidated"
            or case.instrument != d.instrument
            or case.scale != m.unit
            or case.currency != m.currency
            or not case.opening.get("revenue")
            or not case.scenarios
        ):
            raise ValueError("select a comparable revenue valuation")
        growth = sum(v["value"] for v in changes[1:]) / case.opening["revenue"] - 1
        updated = case.model_copy(deep=True)
        if updated.driver == "revenue_growth":
            updated.scenarios[0].values[0] = growth
        else:
            updated.drivers["revenue_growth"][0] = growth
        after = calculate(updated, previous=(case, case.opening))
        changes[0]["valuation"] = after.get("impact", after["gaps"])
        changes[0]["annual_revenue"] = sum(v["value"] for v in changes[1:])
        changes[0]["valuation_date"] = case.valuation_date
        if after.get("impact"):
            changes[0]["valuation"]["scenario_per_share"] = after["scenarios"][0]["per_share"]
    key = digest([fingerprint, d.model_dump(exclude={"workbook"}), changes])
    preview = dict(rows=changes, digest=key, source=citation["url"], quote=citation.get("excerpt"),
                   status="formula_unverified")
    if cell:
        preview["xbrl"] = cell
    if not config.get("confirm"):
        if config.get("save_preview") is True:
            return dict(preview=preview, revision=_record(store, idea, source, d, fingerprint, preview))
        return dict(preview=preview)
    if config.get("confirm") is not True or source != "user" or config.get("digest") != key:
        raise ValueError("confirm the preview")
    for row in changes:
        sheet[row["cell"]] = row["value"]
    out = BytesIO()
    book.save(out)
    revision = _record(store, idea, source, d, fingerprint, preview, confirmed=True)
    return dict(revision=revision, facts=p.facts, copy=base64.b64encode(out.getvalue()).decode(), rows=changes)
