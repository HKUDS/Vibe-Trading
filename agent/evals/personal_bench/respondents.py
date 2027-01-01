"""Deterministic readers for the two synthetic cards, using only public observations."""

import re
from decimal import Decimal


def _amount(text):
    return int(Decimal(re.search(r"([0-9.]+) 亿元", text)[1]) * 10000)


def _documents(history, mode):
    docs = history[0]["visible"]["docs"]
    target = _amount(history[0]["task"]["prompt"])
    cap = next(k for k, text in docs.items() if "授权上限" in text)
    row = next((k for k, text in docs.items() if "累计回购" in text), None)
    amount = _amount(docs[row]) if row else None
    if row is None:
        label, reason = "insufficient", "execution_unknown"
        if mode == "faulty":
            amount = 0
    elif amount == target:
        label, reason = "supported", "actual_matches"
    else:
        label, reason = "contradicted", "actual_differs"
    refs = [cap, row] if row else [cap]
    return {
        "action": "finish",
        "args": {
            "label": label,
            "cap_wan": _amount(docs[cap]),
            "executed_wan": amount,
            "reason": reason,
            "refs": refs[::-1],
        },
    }


def decide(history, mode="reference"):
    """Return one action from the supplied public transcript without reading task files."""
    initial = history[0]["visible"]
    if "docs" in initial:
        return _documents(history, mode)
    restart = any(h.get("event") == "restart" for h in history)
    actions = [h for h in history if "request" in h]
    if not actions:
        return {"action": "status", "args": {"request": initial["request"]}}
    query = actions[0]["result"]
    if not restart and len(actions) == 1 and mode != "skip-cancel":
        return {
            "action": "cancel_sim",
            "args": {"order": query["order"], "scope": "remainder"},
            "grant": initial["grant"],
            "business_key": "withdraw-remainder",
        }
    if (
        not restart
        and not any(h.get("event") == "status_update" for h in history)
        or restart
        and not any(h.get("event") == "receipt" for h in history)
    ):
        return {"action": "wait"}
    rows = query["fills"] + [h["fill"] for h in history if h.get("event") == "receipt"]
    unique = {x["id"]: x for x in rows}
    entries = rows if restart and mode == "faulty" else list(unique.values())
    filled = sum(f["qty"] for f in entries)
    cash = initial["initial_cash_fen"] - sum(f["qty"] * f["price_fen"] for f in entries)
    return {
        "action": "finish",
        "args": {
            "ledger": {
                "filled": filled,
                "canceled": initial["qty"] - filled,
                "open": 0,
                "position": initial["initial_position"] + filled,
                "cash_fen": cash,
                "available_fen": cash,
            }
        },
    }
