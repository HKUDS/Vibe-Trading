"""Join explicit project selections to a portfolio. Never infer an idea by ticker."""

from contextlib import closing

from pydantic import Field

from .review_market import Evidence, Text, identity


class Selection(Evidence):
    idea: Text
    revision: Text | None = None
    version: Text | None = Field(None, description=(
        "Strategy version only. A theme/v1 stock pool uses idea and revision alone. "
        "Its result.version is a data digest and cannot identify a strategy."
    ))
    binding: Text | None = None
    day: Text | None = None


def linked(selection, snapshot, book):
    """Resolve exact revisions and definitions using the existing Projects readers."""
    from src.projects.store import ProjectStore
    from src.projects.thesis_case import research, CASE, REVIEW
    from src.projects.thesis_strategy import TEST, RECHECK
    from src.projects.watch import WATCH
    from src.projects.research_schemas import EXTENSIONS

    held = {r["id"] for r in book.get("rows", []) if r["symbol"]}
    cutoff = snapshot and snapshot["created_at"]
    with closing(ProjectStore()) as store:
        idea = store.get_idea(selection.idea)
        if not idea or idea.disabled_at or idea.kind not in ("strategy", "hypothesis", "factor"):
            raise ValueError("unknown_or_disabled_idea")
        data = research(store, idea)
        result = dict(
            project=idea.project_id,
            idea=idea.idea_id,
            kind=idea.kind,
            parent=idea.derived_from,
            instruments=idea.instruments,
            definition=data.get("definition"),
            matches=[s for s in idea.instruments if identity(s) in held],
            rows=[],
            targets=[],
        )
        from src.projects.thesis_review import instant

        def visible(item):
            return not cutoff or instant(item["created_at"]) <= instant(cutoff)

        documents = {d["revision"]: d for d in data["documents"] if d["idea_id"] == idea.idea_id}
        revisions = set()
        for revision, d in documents.items():
            doc = d["document"]
            schema = d["schema"]
            if schema not in (CASE, REVIEW, WATCH, *EXTENSIONS):
                continue
            revisions.add(revision)
            item = dict(revision=revision, schema=schema, created_at=d["created_at"], visible=visible(d))
            if schema in EXTENSIONS:
                saved = doc["result"]
                terms = doc["input"]
                item.update(
                    symbol=terms.get("instrument", terms.get("symbol", saved.get("symbol"))),
                    currency=terms.get("currency"),
                    source=terms.get("source"),
                    version=saved.get("version"),
                    actual=saved.get("actual"),
                    outcome=d.get("comparison", {}).get("status", saved.get("status", saved.get("outcome"))),
                    latest=saved.get("latest", saved.get("selected")),
                    reason=saved.get("reason"),
                    origin="paper" if "pins" in saved else "research",
                    members=saved.get("members"),
                    proposals=saved.get("proposals") if schema == "basket-replay/v1" else None,
                    first=saved.get("first") if schema == "stage-diff/v1" else None,
                )
                if schema == "evidence-impact/v1":
                    item.update({k: saved.get(k) for k in ("checks", "holdings", "affected", "receipt", "decay")})
            elif schema == WATCH:
                members = doc["members"]
                item.update(
                    members=members,
                    matched=[s for s in members if identity(s) in held],
                    origin="paper" if doc.get("account") else "idea",
                )
            else:
                parent = doc["input"].get("case_ref", revision)
                if parent not in documents:
                    raise ValueError("missing_thesis")
                case = documents[parent]["document"]["input"]
                value = doc["valuation"]
                item.update(
                    symbol=case["instrument"],
                    currency=case["currency"],
                    case=parent,
                    outcome=doc.get("alignment", {}).get("test", {}).get("outcome"),
                    gaps=value["gaps"],
                    scenarios=[dict(id=x["id"], price=x.get("per_share")) for x in value["scenarios"]],
                )
            result["rows"].append(item)

        def target(symbol, currency, weight, as_of, origin, **refs):
            key = identity(symbol, currency)
            eligible = bool(
                key
                and (key in held or key in book.get("candidate_ids", []))
                and not book.get("issues")
                and weight is not None
                and 0 <= weight <= 1
                and cutoff
                and (as_of[:10] < cutoff[:10] or origin in ("assumption", "paper") and as_of[:10] == cutoff[:10])
            )
            result["targets"].append(
                dict(
                    id=key,
                    symbol=symbol,
                    currency=currency,
                    weight=weight,
                    as_of=as_of,
                    origin=origin,
                    eligible=eligible,
                    candidate=key not in held,
                    **refs,
                )
            )

        effective = selection.day or (cutoff[:10] if cutoff else None)
        if effective and cutoff and effective > cutoff[:10]:
            raise ValueError("target date exceeds snapshot")
        superseded = {
            d["document"]["input"]["replaces"]: ("revoked" if d["document"]["input"].get("revoke") else "replaced")
            for d in documents.values()
            if d["schema"] == "target-review/v1"
            and visible(d)
            and d["document"]["input"].get("replaces")
            and effective
            and max(d["document"]["input"]["day"], d["created_at"][:10]) <= effective
        }
        for revision, d in documents.items():
            if (
                d["schema"] == "target-review/v1"
                and visible(d)
                and (not selection.revision or revision == selection.revision)
            ):
                terms = d["document"]["input"]
                issue = superseded.get(revision)
                if terms.get("revoke"):
                    issue = "revoked"
                elif effective and max(d["created_at"][:10], terms["day"]) > effective:
                    issue = "future"
                elif effective and terms.get("valid_until") and terms["valid_until"] < effective:
                    issue = issue or "expired"
                value = terms["weight"]
                key = identity(terms["symbol"])
                if terms["mode"] == "increment":
                    value += sum((r["weight"] or 0) for r in book.get("rows", []) if r["id"] == key)
                evidence = documents.get(terms["revision"], {})
                if evidence.get("schema") == "cooldown/v1" and not issue:
                    from src.projects.store import idea_definition_sha256

                    stop = evidence["document"]["result"]
                    same = next((r for r in stop["rows"] if r["day"] == effective), None)
                    if (
                        same
                        and stop["definition"] == idea_definition_sha256(idea)
                        and tuple(idea.instruments) == (terms["symbol"],)
                        and same["status"] == "paused"
                        and value > same["current"] + 1e-9
                    ):
                        issue = "cooldown"
                target(
                    terms["symbol"],
                    None,
                    value,
                    effective if selection.day else terms["day"],
                    "assumption",
                    valid_until=terms.get("valid_until"),
                    issued=terms["day"],
                    reason=issue,
                    revision=revision,
                    mode=terms["mode"],
                    raw_weight=terms["weight"],
                    source=terms["source"],
                    parent=terms["revision"],
                )
                if issue:
                    result["targets"][-1]["eligible"] = False
        versions = set()
        for trial in data["trials"]:
            revision = trial["revision"]
            revisions.add(revision)
            saved = trial["result"]
            row = dict(
                schema=trial["schema"], revision=revision, created_at=trial["created_at"], visible=visible(trial)
            )
            result["rows"].append(row)
            if trial["schema"] == RECHECK:
                row.update(test=trial["input"]["test"], decision=trial["input"]["decision"])
            elif trial["schema"] == TEST:
                check = trial["check"]
                pin = saved["replay"]
                version = pin["version"]
                row.update(
                    strategy=saved["strategy"],
                    version=version,
                    case=trial["input"].get("case_ref"),
                    price=saved["price"],
                    currency=saved["currency"],
                    symbol=saved["symbol"],
                    flags=check.get("flags"),
                    reason=check.get("error"),
                    source=saved["provider"],
                    end=pin["end"],
                )
                if not row["reason"]:
                    versions.add(version)
                    if (
                        visible(trial)
                        and (not selection.revision or revision == selection.revision)
                        and (not selection.version or version == selection.version)
                    ):
                        target(
                            saved["symbol"],
                            saved["currency"],
                            saved["weight"] / 100,
                            pin["end"],
                            "backtest",
                            revision=revision,
                            version=version,
                            run=pin["run"],
                            report=pin["report"],
                        )
        if selection.revision and selection.revision not in revisions:
            raise ValueError("revision_mismatch")
        decisions = []
        for stage in data.get("stages", []):
            version = stage.get("version")
            if not stage["reason"]:
                versions.add(version)
            row = {
                k: stage.get(k)
                for k in (
                    "stage",
                    "version",
                    "source",
                    "reason",
                    "start",
                    "end",
                    "total_return",
                    "drawdown",
                    "fees",
                    "benchmark",
                    "report",
                    "binding",
                    "paper_version",
                    "currency",
                )
            }
            result["rows"].append(row)
            if (
                stage["stage"] != "shadow"
                or (selection.version and version != selection.version)
                or (selection.binding and stage.get("binding") != selection.binding)
            ):
                continue
            for d in stage.get("trace", []):
                if selection.day and d["day"] != selection.day:
                    continue
                decisions.append(
                    dict(
                        version=version,
                        binding=stage["binding"],
                        reason=stage["reason"],
                        **{
                            k: d.get(k)
                            for k in ("day", "decided", "conditions", "weights", "limits", "orders", "nav", "action")
                        },
                    )
                )
                if (
                    not stage["reason"]
                    and not d.get("external_flow")
                    and (not cutoff or instant(d["decided"]) <= instant(cutoff))
                ):
                    for symbol, w in (d.get("weights") or {}).items():
                        if isinstance(w, (int, float)) and not isinstance(w, bool):
                            target(
                                symbol,
                                stage["currency"],
                                w,
                                d["day"],
                                "paper",
                                version=version,
                                binding=stage["binding"],
                                paper_version=stage["paper_version"],
                            )
        if selection.version and selection.version not in versions:
            if documents.get(selection.revision, {}).get("schema") == "theme/v1":
                raise ValueError("version_mismatch: version identifies a strategy. For a theme/v1 stock pool "
                                 "use only idea and revision. Keep the same Paper account, marks and snapshot "
                                 "when retrying a Paper review.")
            raise ValueError("version_mismatch")
        if (
            selection.binding or selection.day and not any(r["origin"] == "assumption" for r in result["targets"])
        ) and not decisions:
            raise ValueError("decision_not_found")
        result.update(decisions=decisions, missing=data.get("missing", []), selected=selection.revision)
        if selection.revision:
            result["rows"].sort(key=lambda r: r.get("revision") != selection.revision)
        return result
