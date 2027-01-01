"""A data-free manifest and a local replay of supported declarative daily trials."""

import json
from typing import Literal
from .thesis_case import _Model, Text, _ref
from .trained import digest
from .panel_trial import TRIAL, RULE, program, historical
from .panel import resolve
from .strategy_stages import _card, local_run
from backtest.strategy_replay import runtime_identity


class Recovery(_Model):
    trial: Text
    license: Text
    action: Literal["export", "inspect", "rerun"] = "export"
    manifest: dict | None = None
    checksum: str = ""
    panel: str = ""
    revision: str = ""


def outcomes(result, rule=None):
    root = local_run(result["run"])
    _, files, config, version = _card(root, result["report"])
    wanted = {
        "signal": "code/signal_engine.py",
        "targets": "artifacts/target_positions.csv",
        "fills": "artifacts/execution.jsonl",
        "nav": "artifacts/account.csv",
    }
    if not set(wanted.values()) <= files.keys():
        raise ValueError("incomplete sealed report")
    checks = {k: files[path] for k, path in wanted.items()}
    if rule:
        from .updates import Test, passed

        tests = [Test.model_validate(t) for t in rule["tests"]]
        meta = config["research_panel"]
        signal = 0.0
        trace = []
        for day, values in sorted(meta["values"][result["symbol"]].items()):
            frame = dict(zip(meta["fields"], values, strict=True))
            if rule["cadence"] == "daily" or frame["month_end"]:
                ok = frame["member"] and all(frame[t.metric] is not None and passed(t, frame[t.metric]) for t in tests)
                signal = rule["weight"] if ok else 0.0
            trace.append([day, signal])
        checks["signal"] = digest([checks["signal"], trace])
    return checks


def evidence_hash(store, idea, panel, rows):
    """Bind source editions and observed cells independently of local note identifiers."""
    import copy
    from .panel import Panel, read, PART

    d = Panel.model_validate(panel["input"])
    refs = {}
    cells = {}

    def pin(ref):
        item = store.get_revision(ref)
        if not item or item.project_id != idea.project_id:
            raise ValueError("missing local evidence")
        doc = json.loads(item.content)
        if item.schema != "evidence-grid/v1":
            return digest([item.schema, doc.get("input", doc), doc.get("result", {}).get("materials")])
        inputs = doc["input"]
        documents = {k: pin_original(k) for k in inputs["revisions"]}
        body = []
        for cell in doc["result"]["rows"]:
            fields = {k: v for k, v in cell.items() if k not in ("key", "idea", "revision", "reused")}
            fields["edition"] = documents[cell["revision"]]
            cells[ref, cell["key"]] = digest(fields)
            body.append(fields)
        return digest([item.schema, inputs["questions"], inputs["as_of"], list(documents.values()), body])

    def pin_original(ref):
        item = store.get_revision(ref)
        if not item or item.project_id != idea.project_id or item.schema == "evidence-grid/v1":
            raise ValueError("verify original document")
        return pin(ref)

    for ref in d.revisions:
        refs[ref] = pin(ref)
    data = copy.deepcopy(rows)
    for row in data:
        for observation in row["provenance"].values():
            origin = observation.get("source")
            if origin in refs:
                observation["source"] = refs[origin]
                edition = observation["version"]
                observation["version"] = cells.get((origin, edition), refs.get(edition, edition))
    raw = [v for part in d.parts for v in read(store, idea, part, PART)["input"]["records"]]
    return digest([d.model_dump(exclude={"parts", "previous", "revisions"}), raw, list(refs.values()), data])


def recover(store, idea, data, source):
    from src.tools.path_utils import FileRoots
    from src.config.accessor import get_env_config

    d = Recovery.model_validate(data)
    if d.action == "export":
        trial = json.loads(_ref(store, idea, d.trial, TRIAL).content)
        test = trial["result"]
        rule = json.loads(_ref(store, idea, test["rule"], RULE).content)["result"]
        panel, rows = resolve(store, idea, test["panel"])
        manifest = dict(
            schema=3,
            trial=d.trial,
            license=d.license,
            revision=test["rule"],
            panel=test["panel"],
            data_hash=evidence_hash(store, idea, panel, rows),
            version=test["version"],
            conditions=digest(rule["rule"]),
            runtime=runtime_identity(program(rule["rule"])),
            parameters=trial["input"],
            expected=outcomes(test, rule["rule"]),
            report=test["report"],
        )
        return dict(manifest=manifest, checksum=digest(manifest))
    m = d.manifest
    if (
        not m
        or digest(m) != d.checksum
        or m.get("schema") not in (1, 2, 3)
        or d.license != m.get("license")
        or m.get("trial") != d.trial
    ):
        raise ValueError("verify the original checksum and data license")
    if (
        not {"parameters", "expected", "runtime", "data_hash", "conditions", "revision", "panel"} <= m.keys()
        or not isinstance(m["expected"], dict)
        or set(m["expected"]) != {"signal", "targets", "fills", "nav"}
    ):
        raise ValueError("incomplete recovery manifest")
    from .panel_trial import Trial

    Trial.model_validate(m["parameters"])
    missing = []
    ref = d.revision or m["revision"]
    panel = d.panel or m["panel"]
    for pin in (ref, panel):
        v = store.get_revision(pin)
        if not v or v.project_id != idea.project_id:
            missing.append(pin)
    if not missing:
        rule = json.loads(_ref(store, idea, ref, RULE).content)["result"]
        if rule["panel"] != panel or digest(rule["rule"]) != m["conditions"]:
            missing.append("rule")
        if runtime_identity(program(rule["rule"])) != m["runtime"]:
            missing.append("runtime")
        frozen, rows = resolve(store, idea, panel)
        actual_hash = evidence_hash(store, idea, frozen, rows) if m["schema"] >= 2 else digest(rows)
        if actual_hash != m["data_hash"]:
            missing.append("data")
    if d.action == "inspect" or missing:
        return dict(status="missing" if missing else "ready", gaps=missing)
    if source != "user":
        raise ValueError("owner must explicitly run after inspection")
    fresh = historical(store, idea, dict(m["parameters"], revision=ref), FileRoots.from_config(get_env_config().api))
    actual = outcomes(fresh, rule["rule"] if m["schema"] >= 3 else None)
    checks = [
        dict(field=k, expected=m["expected"][k], actual=v, matched=v == m["expected"][k]) for k, v in actual.items()
    ]
    return dict(
        status="matched" if all(r["matched"] for r in checks) else "different",
        rows=checks,
        run=fresh["run"],
        report=fresh["report"],
    )
