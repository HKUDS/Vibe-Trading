"""Research project tools: ``project`` reads, ``project_write`` changes.

They replace the hypothesis, strategy-store, strategy-discovery and
research-artifact tools (#2518). A project holds ideas (hypotheses,
strategies and factors), versioned notes and the links between them and the
runs, theses and goals they rest on. Every rule lives in ``src.projects``;
these classes only parse arguments and shape the replies.
"""

from __future__ import annotations


import json
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from src.tools.tool_errors import status_error as _error
from src.agent.tools import BaseTool, FileBoundTool
from src.tools.path_utils import FileRoots, safe_run_dir

_IDEA_FIELDS = ("thesis", "universe", "signal_definition", "stage")
_DEFINITION_FIELDS = (
    "entry_rules", "exit_rules", "position_sizing", "source_paper", "source_url",
    "formula_latex", "theme", "columns_required", "decay_horizon", "signal_engine_path",
)
_GOVERNANCE_KEYS = (
    "developer", "owner", "validator", "approver", "model_version", "artifact_version",
    "model_tier", "intended_use", "limitations", "validation_status", "validation_date",
)
_RULE_FIELDS = ("entry_rules", "exit_rules", "position_sizing")
_MAX_PATH_CHARS = 500


def _ok(**payload: Any) -> str:
    return json.dumps({"status": "ok", **payload}, ensure_ascii=False, default=str)


def _text(kwargs: dict[str, Any], name: str) -> str | None:
    value = kwargs.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value.strip()


def _int(kwargs: dict[str, Any], name: str, default: int | None = None) -> int | None:
    value = kwargs.get(name, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(f"{name} must be an integer")
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"{name} must be an integer") from None


def _bool(kwargs: dict[str, Any], name: str, default: bool) -> bool:
    from src.tools._arguments import boolean_argument

    value = kwargs.get(name)
    return default if value is None else boolean_argument(value, field=name)


def _strings(value: Any, name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"{name} must be a list of strings")
    return [item.strip() for item in value if item.strip()]


def _session_id(default: str | None) -> str | None:
    from src.providers.session_context import current_llm_session_id

    return current_llm_session_id() or default or None


def _turn() -> Any:
    """The current turn's session project, or None outside a session turn."""
    from src.projects.session import current

    return current()


def _turn_id() -> str | None:
    turn = _turn()
    return turn.turn_id if turn is not None else None


def _governance_readout(idea: Any) -> dict[str, Any]:
    """Model-governance findings reported on every strategy and factor."""
    registered = any(getattr(idea, f) for f in ("developer", "owner", "validator", "approver",
                                                 "intended_use", "limitations"))
    from src.projects.sdm_models import is_four_eyes_violation

    four_eyes = is_four_eyes_violation(idea)
    readout: dict[str, Any] = {"registered": registered, "four_eyes_violation": four_eyes}
    if not registered:
        readout["note"] = ("no owner, validator, approver, intended use or limitations recorded: "
                           "this is an unregistered model under any model-risk policy")
    elif four_eyes:
        readout["note"] = (f"developer and approver are the same person ({idea.developer!r}); "
                           "the approval carries no independent review")
    return readout


class _ProjectStoreAccess:
    _store: Any

    @property
    def store(self) -> Any:
        """The project store.

        Returns:
            The injected store, else the shared one.
        """
        if self._store is not None:
            return self._store
        from src.projects.shared import get_store

        return get_store()


class ProjectTool(_ProjectStoreAccess, BaseTool):
    """Read research projects, ideas, notes and regime evidence."""

    name = "project"
    description = (
        "Read research projects: each holds ideas (hypotheses, strategies, factors) with their linked "
        "runs, bench history and regime evidence, plus versioned notes. search finds projects, ideas "
        "or notes; ideas are evidence-gated unless gated is false, and the gates never recommend a "
        "strategy whose regime evidence is missing or insufficient. get returns one project, idea "
        "(with per-regime evidence, decay fields and governance) or note. compare diffs two "
        "revisions of a note by number (default: previous against latest), no get needed first. export renders a note series as Markdown or JSON. decay_check recommends a "
        "lifecycle change for an idea without applying it."
    )
    catalog_summary = (
        "Find, rank hypotheses, strategies, factors by Sharpe and bull/bear evidence; decay check; read, "
        "compare, export notes."
    )
    is_readonly = True
    repeatable = True
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["search", "get", "compare", "export", "decay_check", "research"],
                       "description": "research with idea id reads DCF, operating reviews, valuation trials, feedback or staged performance"},
            "target": {"type": "string", "enum": ["projects", "ideas", "notes"],
                       "description": "What search looks for (default ideas)"},
            "id": {"type": "string", "description": "prj_, idea_ or note_ id. To get or export a filed review or investigation note, use its exact project_revision without a range."},
            "project_id": {"type": "string", "description": "Limit a search to one project"},
            "query": {"type": "string", "description": "Text matched against names, titles and note bodies"},
            "kind": {"type": "string", "enum": ["hypothesis", "strategy", "factor"], "description": "Idea kind"},
            "stage": {"type": "string", "description": "Idea stage: exploring, testing, validated, rejected, monitoring"},
            "lifecycle": {"type": "string",
                          "description": "Lifecycle: created, benching, active, monitoring, decayed, disabled"},
            "scope": {"type": "string", "enum": ["all", "ideas", "zoo"],
                      "description": "Idea search source: ideas, Alpha Zoo or both (default all)"},
            "gated": {"type": "boolean", "description": "Apply the evidence gates (default true)"},
            "regime": {"type": "string", "enum": ["bear_market", "bull_market", "structural"],
                       "description": "Regime the evidence must cover"},
            "min_sharpe": {"type": "number", "description": "Minimum Sharpe in the regime"},
            "min_evidence_quality": {"type": "string", "enum": ["adequate", "marginal", "insufficient", "any"],
                                     "description": "Evidence quality floor (default adequate)"},
            "min_trades": {"type": "integer", "description": "Minimum trades in the regime (default 10)"},
            "cost_feasible": {"type": "boolean",
                              "description": "Require a breakeven fee above costs (default true; unknown fails)"},
            "include_stale": {"type": "boolean", "description": "Keep evidence older than 180 days"},
            "universe": {"type": "string", "description": "Universe filter"},
            "subject": {"type": "string", "description": "Note subject filter"},
            "idea_id": {"type": "string", "description": "Notes linked to this idea"},
            "goal_id": {"type": "string", "description": "Notes linked to this goal"},
            "session_id": {"type": "string", "description": "Notes saved in this session"},
            "run_id": {"type": "string", "description": "Notes linked to this run id"},
            "from_identity": {"type": "string", "description": "compare: expected identity_hash of the starting revision"},
            "to_identity": {"type": "string", "description": "compare: expected identity_hash of the ending revision"},
            "from_revision": {"type": "integer", "description": "compare/export: first revision number (1 = original)"},
            "to_revision": {"type": "integer", "description": "compare/export: last revision number (default latest)"},
            "format": {"type": "string", "enum": ["json", "markdown"], "description": "Rendering format"},
            "limit": {"type": "integer", "description": "Maximum results (default 20)"},
            "offset": {"type": "integer", "description": "Results to skip"},
        },
        "required": ["action"],
    }

    def __init__(self, store: Any = None, catalog: Any = None) -> None:
        """Bind the tool to a store; the shared store when None.

        Args:
            store: Project store (tests).
            catalog: Evidence catalog (tests).
        """
        self._store = store
        self._catalog = catalog

    @property
    def catalog(self) -> Any:
        """The evidence catalog over ideas and Alpha Zoo.

        Returns:
            The injected catalog, else one over the store.
        """
        if self._catalog is not None:
            return self._catalog
        from src.projects import IdeaArtifacts
        from src.projects.catalog import StrategyCatalog
        from src.projects.evidence_store import EvidenceStore

        store = self.store
        return StrategyCatalog(evidence_store=EvidenceStore(store.root / "_evidence" / "evidence.db"),
                               sdm_store=IdeaArtifacts(store))

    def execute(self, **kwargs: Any) -> str:
        """Run one read action.

        Args:
            **kwargs: Tool arguments.

        Returns:
            JSON envelope.
        """
        handlers: dict[str, Callable[[dict[str, Any]], str]] = {
            "search": self._search, "get": self._get, "compare": self._compare,
            "research": self._research, "export": self._export, "decay_check": self._decay_check,
        }
        handler = handlers.get(str(kwargs.get("action") or ""))
        if handler is None:
            return _error(f"action must be one of {', '.join(handlers)}")
        try:
            return handler(kwargs)
        except (KeyError, ValueError) as exc:
            return _error(str(exc.args[0]) if exc.args else str(exc))

    def _research(self, kwargs):
        from src.projects.thesis_case import research

        idea = self.store.get_idea(_text(kwargs, "id") or "")
        if not idea:
            raise KeyError("idea not found")
        result = research(self.store, idea)
        if "limit" in kwargs or "offset" in kwargs:
            limit = _int(kwargs, "limit", 20) or 20
            offset = _int(kwargs, "offset", 0) or 0
            if not 1 <= limit <= 200 or offset < 0:
                raise ValueError("use 1..200 records and a nonnegative offset")
            result["total"] = len(result["documents"])
            result["documents"] = result["documents"][offset:offset + limit]
        return _ok(**result)

    # -- search ----------------------------------------------------------------

    def _search(self, kwargs: dict[str, Any]) -> str:
        target = kwargs.get("target") or "ideas"
        limit = _int(kwargs, "limit", 20) or 20
        offset = _int(kwargs, "offset", 0) or 0
        project_id = _text(kwargs, "project_id") or None
        if project_id is not None and self.store.get_project(project_id) is None:
            raise KeyError(f"project not found: {project_id}")
        query = _text(kwargs, "query") or ""
        if target == "projects":
            rows = self.store.search("projects", query=query, limit=limit, offset=offset)
            return _ok(target="projects", count=len(rows), projects=rows)
        if target == "notes":
            filters = {name: _text(kwargs, name) for name in ("subject", "universe", "idea_id", "goal_id",
                                                              "session_id", "run_id")}
            filters["project_id"] = project_id
            rows = self.store.search("notes", query=query, filters=filters, limit=limit, offset=offset)
            for row in rows:
                row["latest_revision_id"] = f"{row['note_id']}_r{row['latest_revision']}"
                row["content"] = row["content"][:500]
            return _ok(target="notes", count=len(rows), notes=rows)
        if target != "ideas":
            raise ValueError("target must be projects, ideas or notes")
        scope = kwargs.get("scope") or "all"
        if _bool(kwargs, "gated", True):
            strategy_ids = None
            if project_id is not None:
                strategy_ids = {idea.idea_id for idea in self.store.list_ideas(project_id=project_id)}
            result = self.catalog.query_strategies(
                regime=kwargs.get("regime"),
                min_sharpe=kwargs.get("min_sharpe"),
                min_evidence_quality=kwargs.get("min_evidence_quality") or "adequate",
                min_trades=_int(kwargs, "min_trades", 10),
                cost_feasible=_bool(kwargs, "cost_feasible", True),
                limit=limit,
                include_stale=_bool(kwargs, "include_stale", False),
                scope=scope,
                strategy_ids=strategy_ids,
            )
            return json.dumps({**result, "target": "ideas", "gated": True}, ensure_ascii=False, default=str)
        reply: dict[str, Any] = {"target": "ideas", "gated": False}
        if scope in ("all", "ideas"):
            filters = {"project_id": project_id, "kind": kwargs.get("kind"), "stage": kwargs.get("stage"),
                       "lifecycle": kwargs.get("lifecycle"), "universe": _text(kwargs, "universe")}
            rows = self.store.search("ideas", query=query, filters=filters, limit=limit, offset=offset)
            for row in rows:
                row.pop("text", None)
            reply["ideas"] = rows
        if scope in ("all", "zoo"):
            reply["zoo"] = self.catalog.list_strategies(limit=limit, offset=offset, source="alpha_zoo")
        return _ok(**reply)

    # -- get -------------------------------------------------------------------

    def _get(self, kwargs: dict[str, Any]) -> str:
        from src.projects import ids

        item_id = _text(kwargs, "id") or ""
        if "@" in item_id:
            return self._get_note(item_id)
        kind = ids.kind_of(item_id)
        if kind == "prj":
            return self._get_project(item_id)
        if kind == "idea":
            return self._get_idea(item_id)
        if kind == "note":
            return self._get_note(item_id)
        if item_id.startswith("alpha_zoo:"):
            return json.dumps(self.catalog.get_strategy_evidence(item_id, regime=kwargs.get("regime")),
                              ensure_ascii=False, default=str)
        raise ValueError("id must be a prj_, idea_ or note_ id, or an alpha_zoo: strategy id")

    def _get_project(self, project_id: str) -> str:
        project = self.store.get_project(project_id)
        if project is None:
            raise KeyError(f"project not found: {project_id}")
        from src.projects.store import idea_definition_sha256

        entries = self.store.list_ideas(project_id=project_id)
        ideas = [{"idea_id": i.idea_id, "kind": i.kind, "title": i.title, "stage": i.stage,
                  "lifecycle": i.lifecycle, "universe": i.universe}
                 for i in entries]
        def comparison_title(note):
            if note.schema == "desk-comparison/v1":
                pairs = json.loads(note.content)["result"].get("paired", {})
                if pairs:
                    return {"model": next(iter(pairs.values()))["single"]["model"]}
            return {}

        notes = [{"note_id": n.note_id, "subject": n.subject, "revision": n.revision_number,
                  **comparison_title(n),
                  "data_as_of": n.data_as_of, "idea_id": n.idea_id,
                  **({"investigation_revision": n.filed_reference} if n.review_links is None
                     and n.filed_reference and self.store.verify_revision(n) else {})}
                 for n in self.store.list_notes(project_id)]
        from src.projects.lifecycle import research_records

        edges = self.store.edges(project_id, include_stale=False)
        links = [e.to_dict() for e in edges if e.kind in ("thesis", "goal")]
        research = research_records(edges)
        definitions = {i.idea_id: idea_definition_sha256(i) for i in entries}
        for row in research:
            if row.get("launch_sha256") and row["entry_id"] in definitions:
                row["launch_matches"] = row["launch_sha256"] == definitions[row["entry_id"]]
        return _ok(project=asdict(project), ideas=ideas, notes=notes, links=links, research=research)

    def _get_idea(self, idea_id: str) -> str:
        idea = self.store.get_idea(idea_id)
        if idea is None:
            raise KeyError(f"idea not found: {idea_id}")
        payload: dict[str, Any] = {"idea": idea.to_dict()}
        edges = self.store.edges(idea.project_id, include_stale=False)
        from src.projects.lifecycle import idea_run_records
        from src.projects.store import idea_definition_sha256

        payload["runs"] = idea_run_records(edge for edge in edges if edge.kind == "run" and edge.src == idea_id)
        payload["links"] = [e.to_dict() for e in edges if e.kind not in ("run", "paper") and idea_id in (e.src, e.dst)]
        if idea.kind != "hypothesis":
            payload["governance"] = _governance_readout(idea)
            payload["bench_history"] = [asdict(b) for b in self.store.benches(idea_id, limit=50)]
            payload["decay_history"] = [asdict(s) for s in self.store.decay_history(idea_id, limit=20)]
            evidence = self.catalog.get_strategy_evidence(idea_id)
            payload["evidence"] = {k: v for k, v in evidence.items() if k not in ("status", "description")}
        definition = idea_definition_sha256(idea)
        for snapshot in payload.get("decay_history", []):
            digest = snapshot.get("definition_sha256")
            snapshot["definition_matches"] = digest == definition if digest else None
        for row in [*payload["runs"], *payload.get("bench_history", [])]:
            if row.get("launch_sha256"):
                row["launch_matches"] = row["launch_sha256"] == definition
            else:
                row.pop("launch_sha256", None)
        return _ok(**payload)

    def _note_selection(self, item_id: str):
        if "@" in item_id:
            return self.store.filed_revision(item_id)
        revisions = self.store.revisions(item_id)
        if not revisions:
            raise KeyError(f"note not found: {item_id}")
        return revisions[-1], revisions

    def _get_note(self, note_id: str) -> str:
        from src.projects.lifecycle import investigation_check

        selected, revisions = self._note_selection(note_id)
        extra = {}
        if revisions is None:
            extra["revision_history_incomplete"] = True
            revisions = [selected]
        investigation = investigation_check(self.store, selected)
        if investigation is not None:
            extra["investigation_check"] = investigation
        if selected.review_links:
            from src.projects.scheduled import review_checks

            extra["review_checks"] = review_checks(self.store, selected)
        return _ok(note=selected.to_dict(), **extra, revisions=[
            {"revision_id": r.revision_id, "revision_number": r.revision_number, "data_as_of": r.data_as_of,
             "verification_status": r.verification_status, "created_at": r.created_at, "identity_hash": r.identity_hash,
             **({"project_revision": r.filed_reference} if r.filed_reference else {}),
             **({"filing_kind": "investigation"} if r.filed_reference and r.review_links is None else {})}
            for r in revisions
        ])

    # -- compare / export ------------------------------------------------------

    def _revision_id(self, note_id: str, number: int | None, default: str) -> str:
        if number is None:
            return default
        return f"{note_id}_r{number}"

    def _compare(self, kwargs: dict[str, Any]) -> str:
        note_id = _text(kwargs, "id") or ""
        revisions = self.store.revisions(note_id)
        if len(revisions) < 1:
            raise KeyError(f"note not found: {note_id}")
        default_from = revisions[-2].revision_id if len(revisions) > 1 else revisions[0].revision_id
        from_id = self._revision_id(note_id, _int(kwargs, "from_revision"), default_from)
        to_id = self._revision_id(note_id, _int(kwargs, "to_revision"), revisions[-1].revision_id)
        from src.projects.note_compare import compare_revisions
        from src.projects.notes_export import render_comparison_export

        # Render exactly the two objects checked here. Reopening either file
        # after validating the selection would allow a concurrent replacement.
        by_id = {r.revision_id: r for r in revisions}
        for side, key in (("from", from_id), ("to", to_id)):
            if key not in by_id or by_id[key].note_id != note_id:
                raise KeyError(f"revision not found in note: {note_id}")
            expected = _text(kwargs, side + "_identity")
            if expected is not None and expected != by_id[key].identity_hash:
                raise ValueError("Selected revision changed. Reopen the note and compare the revisions again.")
        comparison = compare_revisions(by_id[from_id], by_id[to_id])
        if kwargs.get("format"):
            return _ok(export=render_comparison_export(comparison, kwargs["format"]).to_dict())
        return _ok(comparison=comparison)

    def _export(self, kwargs: dict[str, Any]) -> str:
        item_id = _text(kwargs, "id") or ""
        if "@" in item_id:
            from src.projects.notes_export import render_series

            if any(kwargs.get(key) is not None for key in ("from_revision", "to_revision")):
                raise ValueError("A filed review selects exactly one revision. Omit the revision range.")
            selected, _ = self._note_selection(item_id)
            exported = render_series(selected.note_id, [selected], kwargs.get("format") or "markdown",
                                     filed_reference=item_id)
            return _ok(export=exported.to_dict())
        exported = self.store.export_note(
            item_id, kwargs.get("format") or "markdown",
            from_revision=_int(kwargs, "from_revision"), to_revision=_int(kwargs, "to_revision"),
        )
        return _ok(export=exported.to_dict())

    def _decay_check(self, kwargs: dict[str, Any]) -> str:
        from src.projects.decay_scan import check

        return _ok(**check(self.store, _text(kwargs, "id") or ""))


class ProjectWriteTool(_ProjectStoreAccess, FileBoundTool, BaseTool):
    """Create and change research projects, ideas, notes and their links."""

    name = "project_write"
    description = (
        "Change research projects. save creates or revises a project, idea or note; with an id it "
        "changes only the fields given (a note gets a new immutable revision; financial-facts/v1 notes "
        "are validated). link ties runs under the run roots, a memory thesis or a goal to an entry. "
        "attach/detach set this session's project. adapt derives a child strategy from a parent with "
        "fresh, sufficient evidence. refresh_evidence rebuilds regime evidence from run paths. "
        "enable/disable set an idea's lifecycle. scan runs the decay scan. Act on ids directly: every "
        "action reads the current entry itself, so no get first. A new idea or note goes to project_id "
        "or the attached project; with neither, project search (target projects) or create one. "
        "Research only: nothing here trades."
    )
    catalog_summary = (
        "Start projects; save hypotheses, strategies, factors, notes, financial facts; link runs; "
        "refresh evidence; adapt; scan."
    )
    is_readonly = False
    repeatable = True
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string",
                       "enum": ["save", "link", "attach", "detach", "adapt", "refresh_evidence", "enable",
                                "disable", "scan", "research"],
                       "description": "research with idea id and config {schema, input} files financial-facts/v1 (+as_of), filing-section/v1, disclosure-comparison/v1, thesis-case/v1, thesis-review/v1, verify-report/v1, research-watch/v1 (preview), event-forecast/v1, event-outcome/v1, macro-vintages/v1, data-coverage/v1, factor-increment/v1, forward-pair/v1, desk-comparison/v1, thesis-strategy/v1 (backtest a valuation) or strategy-feedback/v1 (review a test). See research-projects."},
            "target": {"type": "string", "enum": ["project", "idea", "note"], "description": "What save writes"},
            "id": {"type": "string", "description": "Existing prj_, idea_ or note_ id; omit to create"},
            "project_id": {"type": "string",
                           "description": "Project a new idea or note goes to; default: the attached one"},
            "name": {"type": "string", "description": "Project name, or adapt's child name"},
            "question": {"type": "string", "description": "Project research question"},
            "title": {"type": "string", "description": "Idea title"},
            "kind": {"type": "string", "enum": ["hypothesis", "strategy", "factor"], "description": "Idea kind"},
            "thesis": {"type": "string", "description": "Idea thesis"},
            "universe": {"type": "string", "description": "Universe of an idea, note or adapted child"},
            "signal_definition": {"type": "string", "description": "How the signal is computed"},
            "stage": {"type": "string", "description": "Idea stage: exploring, testing, validated, rejected, monitoring"},
            "data_sources": {"type": "array", "items": {"type": "string"}, "description": "Data the idea needs"},
            "instruments": {"type": "array", "items": {"type": "string"}, "description": "Instrument tags"},
            "invalidation": {"type": "string", "description": "What would invalidate the idea"},
            "definition": {"type": "object", "description": (
                "Strategy/factor fields: entry_rules, exit_rules, position_sizing, source_paper, source_url, "
                "formula_latex, theme, columns_required, decay_horizon (integer trading days), "
                "signal_engine_path")},
            "governance": {"type": "object", "description": (
                "developer, owner, validator, approver, model_tier, intended_use, limitations, "
                "validation_status, validation_date; any one requires intended_use and limitations")},
            "subject": {"type": "string", "description": "Note subject"},
            "body": {"type": "string", "description": "Note body (Markdown)"},
            "facts": {"type": "object", "description": (
                "A financial-facts/v1 document object (fields in the financial-facts skill), validated and saved "
                "as the note body")},
            "data_as_of": {"type": "string", "description": "Date the note's data is as of (YYYY-MM-DD)"},
            "evidence": {"type": "array", "items": {"type": "object", "description": "One evidence record"},
                         "description": "Evidence: text, run_id, source_uri, artifact_path, method, caveat"},
            "verification_status": {"type": "string", "description": "Note verification status"},
            "idea_id": {"type": "string", "description": "Idea a note is about"},
            "goal_id": {"type": "string", "description": "Goal to link"},
            "runs": {"type": "array", "items": {"type": "object", "description": "One run"},
                     "description": ("link: [{run_id, report_sha256?}, {study_id, report_sha256?}, {paper_account_id, binding_id + version optional together}] or [{run_dir, metrics?, notes?}], read run_card.json when "
                                     "omitted; refresh_evidence: [{strategy_id, run_dir}]")},
            "thesis_symbol": {"type": "string", "description": "Memory thesis symbol to link"},
            "config": {"type": "object", "description": "research: {schema, input}. adapt: backtest config with source, codes, dates"},
            "position_sizing": {"type": "string", "description": "adapt: new position sizing"},
            "manifest_path": {"type": "string", "description": "Evidence manifest; give this or runs"},
            "evidence_scope": {"type": "string", "enum": ["strategies", "all"],
                               "description": "strategies replaces named rows; all rebuilds"},
            "reason": {"type": "string", "description": "Why an idea is disabled"},
            "dry_run": {"type": "boolean", "description": "Scan without applying"},
        },
        "required": ["action"],
    }

    def __init__(
        self,
        *,
        roots: FileRoots,
        default_session_id: str | None = None,
        event_callback: Callable[[str, dict[str, Any]], None] | None = None,
        store: Any = None,
        source: str = "agent",
    ) -> None:
        """Bind the tool to the host's roots and session.

        Args:
            roots: File roots the host authorizes.
            default_session_id: Session the tool writes for.
            event_callback: Host event sink (accepted like every session-bound tool; unused).
            store: Project store (tests); the shared store when None.
            source: Author of every write: ``agent`` for the model, ``user`` for
                the REST routes and the CLI, ``mcp`` for an MCP client. Only
                ``user`` may overwrite a user-owned entry.

        Raises:
            ValueError: For another source.
        """
        from src.projects.models import SOURCES

        if source not in SOURCES:
            raise ValueError(f"source must be one of {', '.join(SOURCES)}")
        super().__init__(roots=roots)
        self.source = source
        self.default_session_id = default_session_id
        self.event_callback = event_callback
        self._store = store

    def execute(self, **kwargs: Any) -> str:
        """Run one write action.

        Args:
            **kwargs: Tool arguments.

        Returns:
            JSON envelope; ``refused`` for a secret, a limit or a user-owned entry.
        """
        from src.projects import ProjectRefused

        handlers: dict[str, Callable[[dict[str, Any]], str]] = {
            "save": self._save, "link": self._link, "attach": self._attach, "detach": self._detach,
            "adapt": self._adapt,
            "refresh_evidence": self._refresh_evidence, "enable": self._enable,
            "research": self._research, "disable": self._disable, "scan": self._scan,
        }
        handler = handlers.get(str(kwargs.get("action") or ""))
        if handler is None:
            return _error(f"action must be one of {', '.join(handlers)}")
        try:
            turn = _turn()
            if turn is not None:
                turn.check_open()
            return handler(kwargs)
        except ProjectRefused as exc:
            return json.dumps({"status": "refused", "error": str(exc)}, ensure_ascii=False)
        except (KeyError, ValueError) as exc:
            return _error(str(exc.args[0]) if exc.args else str(exc))

    def _research(self, kwargs):
        from src.projects.thesis_case import write

        idea = self.store.get_idea(_text(kwargs, "id") or "")
        config = kwargs.get("config")
        if not idea or not isinstance(config, dict):
            raise ValueError("research requires idea id and config")
        self._check_target(idea.project_id)
        try:
            from src.projects.thesis_strategy import TEST, RECHECK, execute
            if config.get("schema") in (TEST, RECHECK):
                return _ok(**execute(self.store, idea, config["schema"], config.get("input"), self.source, self.roots))
            return _ok(**write(self.store, idea, config, self.source))
        except (TypeError, AttributeError, OverflowError, IndexError) as exc:
            raise ValueError("invalid research input; check field types and dates") from exc

    # -- save --------------------------------------------------------------------

    def _save(self, kwargs: dict[str, Any]) -> str:
        target = kwargs.get("target")
        handlers = {"project": self._save_project, "idea": self._save_idea, "note": self._save_note}
        if target not in handlers:
            raise ValueError("save needs target project, idea or note")
        reply, project_id = handlers[target](kwargs)
        turn = _turn()
        if turn is not None:
            change = turn.after_save(project_id)
            if change is not None:
                # First, so a reply cut by the tool-result cap still carries it.
                reply = {"session_project": self._announce(change), **reply}
        return _ok(**reply)

    def _target_project(self, kwargs: dict[str, Any]) -> str:
        """Project a new idea or note goes to: the named one, else the attached one.

        Raises:
            ValueError: When neither is given.
        """
        project_id = _text(kwargs, "project_id")
        if project_id:
            return project_id
        turn = _turn()
        if turn is not None and turn.project_id:
            return turn.project_id
        raise ValueError(
            "no project is attached to this session: pass project_id (find one with project action search), "
            "or create a project first (save target project)"
        )

    @staticmethod
    def _check_target(project_id: str) -> None:
        turn = _turn()
        if turn is not None:
            turn.check_target(project_id)

    def _announce(self, change: dict[str, Any]) -> dict[str, Any]:
        """Describe an attach change for the tool reply.

        The chat learns of it from the reply: the session stream relays a
        ``project_write`` result carrying ``session_project`` as a
        ``project.attached`` frame (``api/session_reads.py``), live and on replay.
        """
        project = self.store.get_project(change["to"]) if change.get("to") else None
        payload = {**change, "name": project.name if project is not None else None}
        payload["message"] = (f"saved to project {project.name} ({project.project_id})" if change["reason"] == "save"
                              else f"attached project {project.name}" if project is not None else "detached")
        return payload

    def _save_project(self, kwargs: dict[str, Any]) -> tuple[dict[str, Any], str]:
        item_id = _text(kwargs, "id")
        if item_id:
            self._check_target(item_id)
            project = self.store.update_project(item_id, source=self.source, name=_text(kwargs, "name"),
                                                question=_text(kwargs, "question"))
            return {"project": asdict(project), "created": False}, project.project_id
        turn = _turn()
        if turn is not None and turn.pinned:
            turn.check_target("")
        project = self.store.create_project(_text(kwargs, "name") or "", _text(kwargs, "question") or "", source=self.source,
                                            session_id=_session_id(self.default_session_id), turn_id=_turn_id())
        return {"project": asdict(project), "created": True}, project.project_id

    def _idea_values(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        from src.factors.registry import MAX_DECAY_HORIZON
        from src.projects.runrefs import to_ref

        values: dict[str, Any] = {}
        for name in _IDEA_FIELDS:
            if kwargs.get(name) is not None:
                values[name] = _text(kwargs, name)
        if kwargs.get("invalidation") is not None:
            values["invalidation_notes"] = _text(kwargs, "invalidation")
        for name in ("data_sources", "instruments"):
            if kwargs.get(name) is not None:
                values[name] = tuple(_strings(kwargs[name], name))
        definition = kwargs.get("definition") or {}
        if not isinstance(definition, dict):
            raise ValueError("definition must be an object")
        unknown = set(definition) - set(_DEFINITION_FIELDS)
        if unknown:
            raise ValueError(f"unknown definition fields: {', '.join(sorted(unknown))}")
        for name, value in definition.items():
            if value is None:
                continue
            if name in _RULE_FIELDS and isinstance(value, list):
                # An extraction step may hand rules over as a list; the record keeps one rule per line.
                value = "\n".join(str(item) for item in value) or None
            if name in ("theme", "columns_required"):
                value = tuple(_strings(value, name))
            elif name == "decay_horizon":
                try:
                    horizon = _int({"decay_horizon": value}, "decay_horizon")
                except ValueError:
                    horizon = None
                if horizon is None or not 1 <= horizon <= MAX_DECAY_HORIZON:
                    raise ValueError(f"decay_horizon must be an integer number of trading days from 1 to "
                                     f"{MAX_DECAY_HORIZON}, e.g. 5; got {value!r}")
                value = horizon
            elif name == "signal_engine_path":
                safe_run_dir(str(Path(str(value)).parent), roots=self.roots)
                values["signal_engine_ref"] = to_ref(str(value), file_roots=self.roots).to_dict()
                continue
            values[name] = value
        governance = kwargs.get("governance") or {}
        if not isinstance(governance, dict):
            raise ValueError("governance must be an object")
        unknown = set(governance) - set(_GOVERNANCE_KEYS)
        if unknown:
            raise ValueError(f"unknown governance fields: {', '.join(sorted(unknown))}")
        supplied = {k: v for k, v in governance.items() if v not in (None, "")}
        if supplied:
            missing = [f for f in ("intended_use", "limitations") if f not in supplied]
            if missing:
                raise ValueError(
                    f"model governance fields were supplied ({sorted(supplied)}), so {missing} are required too. "
                    "A model record without a stated intended use and stated limitations cannot be reviewed."
                )
            values.update(supplied)
        return values

    def _save_idea(self, kwargs: dict[str, Any]) -> tuple[dict[str, Any], str]:
        values = self._idea_values(kwargs)
        item_id = _text(kwargs, "id")
        if item_id:
            if kwargs.get("title") is not None:
                values["title"] = _text(kwargs, "title")
            self._check_target(self._owner_project(item_id))
            idea = self.store.update_idea(item_id, source=self.source, **values)
            return {"idea": idea.to_dict(), "created": False}, idea.project_id
        project_id = self._target_project(kwargs)
        self._check_target(project_id)
        kind = kwargs.get("kind") or "hypothesis"
        idea = self.store.create_idea(project_id, source=self.source, kind=kind, title=_text(kwargs, "title") or "",
                                      session_id=_session_id(self.default_session_id), turn_id=_turn_id(),
                                      **values)
        return {"idea": idea.to_dict(), "created": True}, idea.project_id

    def _save_note(self, kwargs: dict[str, Any]) -> tuple[dict[str, Any], str]:
        from src.projects.financial_facts import encode_financial_facts
        from src.projects.store import FINANCIAL_FACTS_SCHEMA

        facts = kwargs.get("facts")
        evidence = kwargs.get("evidence")
        if evidence is not None and (not isinstance(evidence, list)
                                     or any(not isinstance(item, dict) for item in evidence)):
            raise ValueError("evidence must be a list of objects")
        subject = _text(kwargs, "subject")
        schema = None
        if facts is not None:
            body = encode_financial_facts(facts)
            schema = FINANCIAL_FACTS_SCHEMA
            subject = subject or str(facts["subject"]).strip()
            # The document's sources become revision evidence; a reference does
            # not by itself verify the cited document.
            sourced = [{"source_id": s["id"], "url": s["url"]} for s in facts["sources"]]
            evidence = sourced + [item for item in (evidence or []) if item not in sourced]
        else:
            body = kwargs.get("body")
            if not isinstance(body, str):
                raise ValueError("a note needs a body (or facts for a financial-facts/v1 note)")
        note_id = _text(kwargs, "id")
        project_id = self._owner_project(note_id) if note_id else self._target_project(kwargs)
        self._check_target(project_id)
        revision, created = self.store.save_note(
            source=self.source,
            content=body,
            data_as_of=str(kwargs.get("data_as_of") or ""),
            project_id=None if note_id else project_id,
            note_id=note_id,
            subject=subject,
            universe=_text(kwargs, "universe"),
            evidence=evidence,
            verification_status=_text(kwargs, "verification_status"),
            schema=schema,
            idea_id=_text(kwargs, "idea_id"),
            goal_id=_text(kwargs, "goal_id"),
            session_id=_session_id(self.default_session_id),
            turn_id=_turn_id(),
        )
        return {"revision": revision.to_dict(), "created": created}, revision.project_id

    # -- link --------------------------------------------------------------------

    def _owner_project(self, item_id: str) -> str:
        from src.projects import ids

        kind = ids.kind_of(item_id)
        if kind == "prj":
            if self.store.get_project(item_id) is None:
                raise KeyError(f"project not found: {item_id}")
            return item_id
        if kind == "idea":
            idea = self.store.get_idea(item_id)
            if idea is None:
                raise KeyError(f"idea not found: {item_id}")
            return idea.project_id
        if kind == "note":
            project_id = self.store.note_project(item_id)
            if project_id is None:
                raise KeyError(f"note not found: {item_id}")
            return project_id
        raise ValueError("id must be a prj_, idea_ or note_ id")

    @staticmethod
    def _run_attrs(run_path: Path, spec: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
        """Metrics and validation of a run: given ones, else its ``run_card.json``.

        Args:
            run_path: Checked run directory.
            spec: The run's link entry (``metrics``, ``notes`` optional).
            warnings: Collects a note for a card without metrics.

        Returns:
            Edge attributes.

        Raises:
            ValueError: For a missing, unreadable or escaping run card when no
                metrics were given.
        """
        attrs: dict[str, Any] = {}
        if spec.get("notes"):
            attrs["notes"] = str(spec["notes"])
        if spec.get("metrics") is not None:
            if not isinstance(spec["metrics"], dict):
                raise ValueError("metrics must be an object")
            attrs["metrics"] = spec["metrics"]
            return attrs
        card_path = (run_path / "run_card.json").resolve()
        if not card_path.is_relative_to(run_path.resolve()):
            raise ValueError(f"run_card.json in {run_path} resolves outside the run directory")
        if (run_path / "run_card.json").is_symlink():
            raise ValueError("Use the original run_card.json instead of a redirected card.")
        if not card_path.is_file():
            raise ValueError(f"run_card.json not found in {run_path}; pass metrics or link a finished run")
        try:
            from hashlib import sha256

            from src.research_lab.provenance import evidence_json

            raw = card_path.read_bytes()
            card = evidence_json(raw)
            attrs["report_sha256"] = sha256(raw).hexdigest()
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"run_card.json parse error in {run_path}: {exc}") from None
        from src.research_lab.provenance import check_artifacts

        check_artifacts(run_path, card)
        metrics = card.get("metrics")
        attrs["metrics"] = metrics if isinstance(metrics, dict) else {}
        if not attrs["metrics"]:
            warnings.append(f"{run_path}: run_card.json has empty metrics")
        if isinstance(card, dict) and isinstance(card.get("validation"), dict):
            attrs["validation"] = card["validation"]
        return attrs

    def _file_investigation(self, project_id, item_id, spec):
        from src.projects.lifecycle import local_run
        from src.projects.runrefs import to_ref
        from src.scheduling.inbox import investigation_note

        if self.source != "user":
            raise ValueError("Only the owner can file an investigation from the inbox")
        if set(spec) - {"investigation_id", "receipt_sha256", "include_weight_effects"} or not item_id.startswith(("prj_", "idea_")):
            raise ValueError("Choose one investigation and a project or idea")
        if self.store.get_project(project_id).status != "active":
            raise ValueError("Choose an active project")
        note = investigation_note(
            _text(spec, "investigation_id") or "", _text(spec, "receipt_sha256"),
            include_weight_effects=spec.get("include_weight_effects", False),
        )
        reports = []
        for variant in note["evidence"][0]["variants"]:
            if "report_sha256" not in variant:
                continue  # Older receipts have no execution-time proof of report identity.
            path = safe_run_dir(str(local_run(variant["run_id"])), roots=self.roots)
            attrs = self._run_attrs(path, {}, [])
            if attrs["report_sha256"] != variant["report_sha256"]:
                raise ValueError("Investigation report changed. Restore the original report.")
            reports.append((to_ref(path, file_roots=self.roots).to_dict(), attrs))
        revision, created = self.store.save_note(
            source="user", project_id=project_id, idea_id=item_id if item_id.startswith("idea_") else None,
            verification_status="unverified", **note,
        )
        if not revision.filed_reference or not self.store.verify_revision(revision):
            raise ValueError("Cannot verify the saved investigation. Check the original note before filing.")
        for ref, attrs in reports:
            self.store.add_edge(project_id, source="user", kind="run", src=revision.note_id, dst=ref, attrs=attrs)
        return _ok(linked=[dict(kind="investigation", note_id=revision.note_id, added=created,
                                revision_id=revision.revision_id, project_revision=revision.filed_reference,
                                reports=len(reports))])

    def _link(self, kwargs: dict[str, Any]) -> str:
        from src.projects.runrefs import to_ref

        item_id = _text(kwargs, "id") or ""
        project_id = self._owner_project(item_id)
        self._check_target(project_id)
        session_id = _session_id(self.default_session_id)
        linked: list[dict[str, Any]] = []
        warnings: list[str] = []
        from src.projects.lifecycle import local_run, paper_evidence, research_records, study_evidence

        runs = kwargs.get("runs") or []
        if any(isinstance(entry, dict) and "investigation_id" in entry for entry in runs):
            if len(runs) != 1 or kwargs.get("thesis_symbol") or kwargs.get("goal_id"):
                raise ValueError("File one investigation at a time")
            return self._file_investigation(project_id, item_id, runs[0])

        for spec in runs:
            spec = spec if isinstance(spec, dict) else {"run_dir": spec}
            keys = {"run_id", "study_id", "paper_account_id"} & spec.keys()
            pinned_run = set(spec) in ({"run_id", "report_sha256"}, {"study_id", "report_sha256"})
            pinned_paper = set(spec) == {"paper_account_id", "binding_id", "version"}
            if keys and len(spec) != 1 and not (pinned_run or pinned_paper):
                raise ValueError("give one run_id, study_id or paper_account_id per link")
            if "paper_account_id" in spec:
                aid = _text(spec, "paper_account_id")
                if not aid:
                    raise ValueError("missing Paper account")
                binding = paper_evidence(aid)
                if pinned_paper and any(spec[k] != binding[k] for k in ("binding_id", "version")):
                    raise ValueError("Paper strategy changed. Reopen the account before linking it.")
                ref = to_ref(safe_run_dir(str(local_run(binding["run_id"])), roots=self.roots),
                             file_roots=self.roots).to_dict()
                reports = [e for e in self.store.edges(project_id, kind="run", include_stale=False)
                           if e.dst == ref and e.attrs.get("report_sha256")]
                if not any(r["available"] and r["kind"] == "run" and r["report_sha256"] == binding["report_sha256"]
                           for r in research_records(reports)):
                    raise ValueError("link the source report to this project first")
                edge, added = self.store.add_edge(
                    project_id, source=self.source, kind="paper", src=item_id, dst=binding["binding_id"],
                    attrs={**binding, "account_id": aid}, session_id=session_id, turn_id=_turn_id())
                linked.append({"edge_id": edge.edge_id, "kind": "paper", "added": added, **binding})
                continue
            if "study_id" in spec:
                root, attrs = study_evidence(_text(spec, "study_id") or "", self.roots)
                if pinned_run and attrs["report_sha256"] != spec["report_sha256"]:
                    raise ValueError("Study report changed. Reopen the original report before linking.")
                edge, added = self.store.add_edge(
                    project_id, source=self.source, kind="run", src=item_id,
                    dst=to_ref(root, file_roots=self.roots).to_dict(), attrs=attrs,
                    session_id=session_id, turn_id=_turn_id())
                linked.append({"edge_id": edge.edge_id, "kind": "study", "added": added, "study_id": attrs["study_id"]})
                continue
            raw = str(local_run(_text(spec, "run_id") or "")) if keys else spec.get("run_dir")
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("each run needs a run_dir")
            run_path = safe_run_dir(raw, roots=self.roots)
            attrs = self._run_attrs(run_path, spec, warnings)
            if pinned_run and attrs["report_sha256"] != spec["report_sha256"]:
                raise ValueError("Investigation report changed. Restore the original report.")
            attrs["producer_session"] = self._producer(run_path)
            edge, added = self.store.add_edge(project_id, source=self.source, kind="run", src=item_id,
                                              dst=to_ref(run_path, file_roots=self.roots).to_dict(),
                                              attrs=attrs, session_id=session_id, turn_id=_turn_id())
            linked.append({"edge_id": edge.edge_id, "kind": "run", "dst": edge.dst, "added": added,
                           "metrics": attrs.get("metrics", {}),
                           **({"validation": attrs["validation"]} if "validation" in attrs else {})})
        symbol = _text(kwargs, "thesis_symbol")
        if symbol:
            edge, added = self.store.add_edge(project_id, source=self.source, kind="thesis", src=project_id,
                                              dst=f"memory:thesis/{symbol.upper()}", session_id=session_id,
                                              turn_id=_turn_id())
            linked.append({"edge_id": edge.edge_id, "kind": "thesis", "dst": edge.dst, "added": added})
        goal_id = _text(kwargs, "goal_id")
        if goal_id:
            edge, added = self.store.add_edge(project_id, source=self.source, kind="goal", src=goal_id, dst=item_id,
                                              session_id=session_id, turn_id=_turn_id())
            linked.append({"edge_id": edge.edge_id, "kind": "goal", "src": goal_id, "added": added})
        if not linked:
            raise ValueError("link needs runs, thesis_symbol or goal_id")
        reply: dict[str, Any] = {"linked": linked}
        if warnings:
            reply["warnings"] = warnings
        return _ok(**reply)

    def _producer(self, run_path: Path) -> str | None:
        """Session that produced a run, recorded on its edge.

        Any finished run under the run roots may be linked, including one an
        earlier session or the CLI produced (owner decision 2026-12-10); the
        edge keeps who produced it so a link to another session's run stays
        visible.

        Args:
            run_path: Checked run directory.

        Returns:
            The producing session id, or None when no session produced it.
        """
        from src.projects.producers import producing_session

        return producing_session(run_path, roots=self.roots)

    # -- attach --------------------------------------------------------------

    def _attach(self, kwargs: dict[str, Any]) -> str:
        from src.projects import ProjectRefused, ids

        project_id = _text(kwargs, "id") or _text(kwargs, "project_id") or ""
        if ids.kind_of(project_id) != "prj":
            raise ValueError("attach needs a prj_ id (find one with project action search)")
        if self.store.get_project(project_id) is None:
            raise KeyError(f"project not found: {project_id}")
        turn = _turn()
        if turn is None or turn.session_id is None:
            raise ProjectRefused("attach needs a session; this run has none")
        change = turn.attach(project_id)
        return _ok(attached=project_id, **({"session_project": self._announce(change)} if change else {}))

    def _detach(self, kwargs: dict[str, Any]) -> str:
        from src.projects import ProjectRefused

        turn = _turn()
        if turn is None or turn.session_id is None:
            raise ProjectRefused("detach needs a session; this run has none")
        change = turn.detach()
        return _ok(attached=None, **({"session_project": self._announce(change)} if change else {}))

    # -- adapt / evidence ------------------------------------------------------

    def _adapt(self, kwargs: dict[str, Any]) -> str:
        from src.projects import IdeaArtifacts
        from src.projects.adaptation_workflow import prepare_adaptation

        strategy_id = _text(kwargs, "id") or ""
        if strategy_id:
            self._check_target(self._owner_project(strategy_id))
        result = prepare_adaptation(
            strategy_id=strategy_id,
            name=str(kwargs.get("name") or ""),
            universe=str(kwargs.get("universe") or ""),
            config=kwargs.get("config"),
            position_sizing=kwargs.get("position_sizing"),
            store=IdeaArtifacts(self.store, source=self.source, session_id=_session_id(self.default_session_id),
                                turn_id=_turn_id()),
            evidence_store=self._evidence_store(),
        )
        return json.dumps(result, ensure_ascii=False, default=str)

    def _refresh_evidence(self, kwargs: dict[str, Any]) -> str:
        from src.projects.evidence_refresh import idea_runs, refresh_evidence

        runs = kwargs.get("runs")
        item_id = _text(kwargs, "id")
        manifest = kwargs.get("manifest_path")
        if isinstance(manifest, str) and len(manifest) > _MAX_PATH_CHARS:
            raise ValueError(f"manifest_path is too long ({len(manifest)} chars; max {_MAX_PATH_CHARS})")
        if item_id:
            if runs is not None or kwargs.get("manifest_path") is not None:
                raise ValueError("give id, runs or manifest_path, not more than one")
            self._check_target(self._owner_project(item_id))
            runs = idea_runs(self.store, item_id, roots=self.roots)
            if not runs:
                raise ValueError(f"{item_id} has no linked runs to rebuild evidence from")
        result = refresh_evidence(
            roots=self.roots,
            manifest_path=_text(kwargs, "manifest_path"),
            runs=runs,
            project_store=self.store,
            scope=kwargs.get("evidence_scope") or ("strategies" if item_id else "all"),
            evidence_store=self._evidence_store(),
        )
        return json.dumps(result, ensure_ascii=False, default=str)

    def _evidence_store(self) -> Any:
        from src.projects.evidence_store import EvidenceStore

        return EvidenceStore(self.store.root / "_evidence" / "evidence.db")

    # -- lifecycle -----------------------------------------------------------------

    def _set_lifecycle(self, kwargs: dict[str, Any], lifecycle: str) -> str:
        idea_id = _text(kwargs, "id") or ""
        if idea_id:
            self._check_target(self._owner_project(idea_id))
        idea = self.store.set_lifecycle(idea_id, lifecycle, source=self.source, reason=_text(kwargs, "reason"))
        return _ok(idea=idea.to_dict())

    def _enable(self, kwargs: dict[str, Any]) -> str:
        return self._set_lifecycle(kwargs, "active")

    def _disable(self, kwargs: dict[str, Any]) -> str:
        return self._set_lifecycle(kwargs, "disabled")

    def _scan(self, kwargs: dict[str, Any]) -> str:
        from src.projects.decay_scan import scan

        project_id = _text(kwargs, "project_id")
        turn = _turn()
        if turn is not None and turn.pinned:
            # A pinned session scans (and records decay in) its own project only.
            project_id = project_id or turn.project_id
            self._check_target(project_id)
        result = scan(self.store, universe=_text(kwargs, "universe"), kind=kwargs.get("kind"),
                      project_id=project_id, dry_run=_bool(kwargs, "dry_run", False))
        return _ok(**result)
