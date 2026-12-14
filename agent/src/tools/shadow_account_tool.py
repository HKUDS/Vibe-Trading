"""Read signals for existing legacy profiles."""

import json
from typing import Any

from src.agent.tools import BaseTool, FileBoundTool
from src.shadow_account.storage import load_profile
from src.shadow_account.scanner import scan_today_signals


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"status": "error", "error": message, **extra}, ensure_ascii=False)


def _ok(**payload: Any) -> str:
    return json.dumps({"status": "ok", **payload}, ensure_ascii=False, default=str)


def _int_arg(value: Any, field: str, default: int) -> int:
    """Resolve an optional integer argument from tool kwargs.

    Args:
        value: Raw argument value; ``None`` and ``""`` mean "not supplied".
        field: Argument name, used in the error message.
        default: Value to use when the argument was not supplied.

    Returns:
        The requested integer, or ``default`` when the argument was absent.

    Raises:
        ValueError: If the value is present but not an integer. Only an absent
            value may fall back to the default — silently replacing a malformed
            explicit value would answer a different question than was asked.
    """
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be an integer, got {value!r}") from None


class ScanShadowSignalsTool(FileBoundTool, BaseTool):
    """Scan the market for symbols matching a Shadow Account's rules (research only)."""

    name = "scan_shadow_signals"
    catalog_summary = "Research scan for legacy profiles only. Use paper_account for forward shadow results."
    description = catalog_summary
    parameters = {
        "type": "object",
        "properties": {
            "shadow_id": {"type": "string", "description": "Existing legacy Shadow Account profile ID."},
            "date": {
                "type": "string",
                "description": "ISO YYYY-MM-DD target date. Default: today.",
            },
            "per_market": {
                "type": "integer",
                "default": 3,
                "description": "Maximum matches returned per market.",
            },
        },
        "required": ["shadow_id"],
    }
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        shadow_id = kwargs.get("shadow_id")
        if not shadow_id:
            return _err("shadow_id is required")
        # Arguments are validated before the profile load so a schema error is
        # reported as such instead of being masked by a missing-profile error.
        try:
            per_market = _int_arg(kwargs.get("per_market"), "per_market", 3)
        except ValueError as exc:
            return _err(str(exc))
        try:
            profile = load_profile(shadow_id)
        except FileNotFoundError as exc:
            return _err(str(exc))

        target = kwargs.get("date") or None
        signals = scan_today_signals(profile, target_date=target, per_market=per_market)
        return _ok(
            shadow_id=profile.shadow_id,
            target_date=target or "today",
            matches=signals,
            disclaimer="Research use only - not investment advice.",
        )
