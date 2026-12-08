"""Agent tool for validated, versioned structured financial research."""

from __future__ import annotations

from typing import Any

from src.agent.tools import BaseTool
from src.research_artifacts.financial_facts import encode_financial_facts
from src.research_artifacts.store import ResearchArtifactStore
from src.tools.research_artifact_tool import _error, _ok


class SaveFinancialResearchArtifactTool(BaseTool):
    """Validate a financial facts object before creating an immutable revision."""

    name = "save_financial_research_artifact"
    description = (
        "Save issuer financial statement facts (opt-in financial-facts/v1) as an "
        "immutable versioned research artifact. Pass document as a JSON object, not "
        "a JSON string. Give derived values their formula and operands when available. "
        "Use partial or unavailable when evidence is insufficient. A verified label "
        "asserts cited evidence; it is NOT independent audit or source verification. "
        "To correct, pass artifact_id to append a linked revision. Narrative research "
        "uses save_research_artifact."
    )
    catalog_summary = "Save issuer financial-statement facts as an immutable versioned artifact; narrative notes use save_research_artifact."
    is_readonly = False
    repeatable = True
    parameters = {
        "type": "object",
        "properties": {
            "document": {
                "type": "object",
                "description": "Financial facts envelope. Mark requested missing metrics unavailable/null, never omit them silently.",
                "properties": {
                    "schema_version": {
                        "type": "string",
                        "enum": ["financial-facts/v1"],
                    },
                    "subject": {"type": "string", "description": "Issuer, e.g. Apple Inc. (AAPL)"},
                    "sources": {
                        "description": "Cited documents",
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "ID facts cite as source_id"},
                                "url": {"type": "string", "description": "Document URL"},
                            },
                            "required": ["id", "url"],
                        },
                    },
                    "facts": {
                        "description": "One per metric and period",
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "metric": {"type": "string", "description": "e.g. revenue, diluted_eps"},
                                "period_kind": {
                                    "type": "string",
                                    "enum": ["duration", "instant"],
                                },
                                "period_start": {
                                    "type": ["string", "null"],
                                    "format": "date",
                                    "description": "ISO YYYY-MM-DD for duration facts; otherwise omit or null",
                                },
                                "period_end": {
                                    "type": ["string", "null"],
                                    "format": "date",
                                    "description": "ISO YYYY-MM-DD for duration facts; otherwise omit or null",
                                },
                                "as_of_date": {
                                    "type": ["string", "null"],
                                    "format": "date",
                                    "description": "ISO YYYY-MM-DD for instant facts; otherwise omit or null",
                                },
                                "scope": {"type": "string", "description": "Accounting scope, e.g. consolidated GAAP"},
                                "definition": {
                                    "type": "string",
                                    "description": "Reported definition or derived formula and operands",
                                },
                                "value": {"type": ["number", "null"], "description": "Null when unavailable"},
                                "currency": {"type": ["string", "null"], "description": "ISO code; null if non-monetary"},
                                "unit": {"type": ["string", "null"], "description": "e.g. millions, shares, percent"},
                                "source_id": {"type": ["string", "null"], "description": "ID of the cited source"},
                                "source_section": {"type": ["string", "null"], "description": "Section or table holding the value"},
                                "source_page": {"type": ["string", "integer", "null"], "description": "Page, when paginated"},
                                "verification_status": {
                                    "type": "string",
                                    "enum": ["verified", "partial", "unavailable"],
                                },
                            },
                            "required": [
                                "metric",
                                "period_kind",
                                "scope",
                                "definition",
                                "value",
                                "currency",
                                "unit",
                                "source_id",
                                "source_section",
                                "verification_status",
                            ],
                            "allOf": [
                                {
                                    "if": {
                                        "properties": {
                                            "period_kind": {"const": "duration"}
                                        },
                                        "required": ["period_kind"],
                                    },
                                    "then": {
                                        "required": ["period_start", "period_end"],
                                        "properties": {
                                            "period_start": {
                                                "type": "string",
                                                "format": "date",
                                            },
                                            "period_end": {
                                                "type": "string",
                                                "format": "date",
                                            },
                                            "as_of_date": {"type": "null"},
                                        },
                                    },
                                },
                                {
                                    "if": {
                                        "properties": {
                                            "period_kind": {"const": "instant"}
                                        },
                                        "required": ["period_kind"],
                                    },
                                    "then": {
                                        "required": ["as_of_date"],
                                        "properties": {
                                            "as_of_date": {
                                                "type": "string",
                                                "format": "date",
                                            },
                                            "period_start": {"type": "null"},
                                            "period_end": {"type": "null"},
                                        },
                                    },
                                },
                            ],
                        },
                    },
                },
                "required": ["schema_version", "subject", "sources", "facts"],
            },
            "data_as_of": {
                "type": "string",
                "description": "Date or timestamp of the researched data",
            },
            "artifact_id": {
                "type": "string",
                "description": "Existing artifact series to revise",
            },
            "universe": {
                "type": "string",
                "description": "Optional market or asset universe",
            },
            "evidence": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Optional additional references; fact sources are linked automatically",
            },
            "verification_status": {
                "type": "string",
                "description": "Artifact revision status, independent of fact-level statuses; defaults to unverified",
            },
            "completeness": {
                "type": "string",
                "description": "Revision completeness state",
            },
            "hypothesis_id": {"type": "string", "description": "Hypothesis to link"},
            "goal_id": {"type": "string", "description": "Research goal to link"},
            "session_id": {"type": "string", "description": "Producing session"},
            "run_id": {"type": "string", "description": "Producing run"},
        },
        "required": ["document", "data_as_of"],
        "additionalProperties": False,
    }

    def execute(self, **kwargs: Any) -> str:
        try:
            document = kwargs["document"]
            content = encode_financial_facts(document)
            subject = document["subject"].strip()  # Normalized by the encoder
            # Link validated fact sources to revision-level evidence.
            # References do not independently verify the cited documents.
            supplied_evidence = kwargs.get("evidence")
            if supplied_evidence is not None and (
                not isinstance(supplied_evidence, list)
                or any(not isinstance(item, dict) for item in supplied_evidence)
            ):
                raise ValueError("evidence must be a list of objects")
            evidence = [
                {"source_id": source["id"], "url": source["url"]}
                for source in document["sources"]
            ]
            for item in supplied_evidence or []:
                if item not in evidence:
                    evidence.append(item)
            store = ResearchArtifactStore()
            try:
                result = store.save(
                    artifact_id=kwargs.get("artifact_id"),
                    subject=subject,
                    universe=kwargs.get("universe"),
                    content=content,
                    data_as_of=kwargs["data_as_of"],
                    evidence=evidence,
                    verification_status=kwargs.get("verification_status"),
                    completeness=kwargs.get("completeness"),
                    hypothesis_id=kwargs.get("hypothesis_id"),
                    goal_id=kwargs.get("goal_id"),
                    session_id=kwargs.get("session_id"),
                    run_id=kwargs.get("run_id"),
                )
                return _ok(result.to_dict())
            finally:
                store.close()
        except Exception as exc:
            return _error(exc)
