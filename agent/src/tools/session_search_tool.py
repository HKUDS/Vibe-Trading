"""Session search tool: FTS5 cross-session search for past conversations."""

from __future__ import annotations

import json
from typing import Any

from src.tools.tool_errors import status_error
from src.agent.tools import BaseTool


class SessionSearchTool(BaseTool):
    """Search past conversation sessions by keyword using SQLite FTS5."""

    name = "session_search"
    description = (
        "Search past conversation sessions by keyword. Returns matching sessions "
        "with context snippets. Use when the user references past work, previous "
        "strategies, or earlier conversations."
    )
    catalog_summary = "Find prior conversations by keyword."
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Search query (keywords or phrase)",
            },
            "max_results": {
                "type": "integer",
                "description": "Max sessions to return (default 3, max 10)",
                "default": 3,
            },
        },
        "required": ["query"],
    }
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        """Search past sessions.

        Args:
            **kwargs: Must include query; optionally max_results.

        Returns:
            JSON with search results or error. An absent ``max_results`` falls
            back to 3; an explicitly malformed one is an error, not a default.
        """
        query = kwargs.get("query", "")
        if not query:
            return json.dumps({"status": "error", "error": "query required"})

        raw_max = kwargs.get("max_results")
        if raw_max is None or raw_max == "":
            max_results = 3
        else:
            try:
                max_results = min(max(1, int(raw_max)), 10)
            except (TypeError, ValueError, OverflowError):
                return status_error(f"max_results must be an integer, got {raw_max!r}")

        try:
            from src.session.search import get_shared_index
            matches = get_shared_index().search(query, max_sessions=max_results)

            if not matches:
                return json.dumps(
                    {"status": "ok", "message": f"No past sessions matching '{query}'", "results": []},
                    ensure_ascii=False,
                )

            from src.config.paths import get_sessions_dir
            from src.session.store import SessionStore

            store = SessionStore(get_sessions_dir())
            results = []
            for match in matches:
                row = match.to_dict()
                if store.is_archived(match.session_id):
                    row["archived"] = True
                results.append(row)
            return json.dumps(
                {"status": "ok", "query": query, "results": results},
                ensure_ascii=False,
            )
        except Exception as exc:
            return status_error(str(exc))
