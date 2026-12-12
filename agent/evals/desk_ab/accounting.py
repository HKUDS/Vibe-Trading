"""Convert adapter attempt outcomes into comparable usage observations."""

from collections import Counter

from src.desk.lead_receipts import _measured_usage


_COUNTS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")
_IDENTITY = ("owner", "phase", "estimated_input", "max_tokens",
             "input_upper_bound", "request_bytes", "calibration_id")


def _reserved_tokens(row):
    reserved_input = row["input_upper_bound"] if "input_upper_bound" in row else row["estimated_input"]
    return reserved_input + row["max_tokens"]


def _request_counts(receipts, unknown):
    return {"submitted": receipts + unknown, "receipts": receipts, "unknown": unknown}


def _extends_request(old, new):
    if old == new:
        return True
    if any((key in old, old.get(key)) != (key in new, new.get(key)) for key in _IDENTITY):
        return False
    if new.get("version") == 3 and new.get("status") == "settled" and new.get("token_source") == "provider":
        previous = new.get("previous")
        return (
            isinstance(previous, dict) and previous.get("status") == "unknown" and previous.get("version") == 2
            and previous.get("token_source") == "unavailable"
            and (old == previous or old.get("status") == "pending" and _extends_request(old, previous))
        )
    return (old.get("status") == "pending" and old.get("version") == 1 and new.get("version") == 2
            and new.get("status") in {"unknown", "settled"})


def _journal_counts(ledger):
    count = Counter()
    totals = Counter()
    for request_id, row in ledger.items():
        if not request_id or type(row.get("version")) is not int or (
            row["version"] != 3 and "previous" in row
        ):
            raise ValueError("Invalid request identity or version")
        status, source, version = row.get("status"), row.get("token_source"), row.get("version")
        if "input_upper_bound" in row:
            size, bound = row.get("request_bytes"), row["input_upper_bound"]
            calibration_id = row.get("calibration_id")
            if (type(size) is not int or type(bound) is not int or not 0 < size <= bound
                    or "calibration_id" not in row
                    or calibration_id is not None and (type(calibration_id) is not str or not calibration_id)):
                raise ValueError("Invalid Desk request input bound")
        if (status, source, version) == ("pending", None, 1):
            continue
        if (status, source, version) == ("unknown", "unavailable", 2):
            reserved = _reserved_tokens(row)
            if reserved <= 0 or row.get("charged_tokens") != reserved:
                raise ValueError("Invalid conservative charge")
            totals["unknown_tokens"] += reserved
        elif (status, source, version) == ("settled", "no_response", 2) and row.get("charged_tokens") == 0:
            pass
        elif (status, source, version) in {("settled", "provider", 2), ("settled", "provider", 3)}:
            if (row.get("charged_tokens") != row.get("total_tokens") or _measured_usage(row) is None
                    or any(type(row.get(key, 0)) is not int or row.get(key, 0) < 0 for key in _COUNTS)
                    or row.get("cache_read_tokens", 0) + row.get("cache_creation_tokens", 0) > row["input_tokens"]):
                raise ValueError("Invalid provider receipt")
            if version == 3:
                previous = row.get("previous")
                if (not isinstance(previous, dict) or not _extends_request(previous, row)
                        or previous.get("charged_tokens") != _reserved_tokens(row)):
                    raise ValueError("Invalid previous request version")
            totals.update({key: row.get(key, 0) for key in (*_COUNTS, "total_tokens")})
        else:
            raise ValueError("Invalid request event")
        count[source] += 1
    return count, totals


def _budget_input_audit(receipts):
    checked = historical = 0
    failures = []
    for receipt in receipts:
        usage = receipt.get("llm_usage", receipt.get("observed", {}).get("llm_usage", {}))
        for request_id, row in usage.get("request_ledger", {}).items():
            if row.get("token_source") != "provider":
                continue
            if "input_upper_bound" not in row:
                historical += 1
                continue
            checked += 1
            if row["input_tokens"] > row["input_upper_bound"] or row["output_tokens"] > row["max_tokens"]:
                failures.append({
                    "job": receipt["job"], "request_id": request_id,
                    **{key: row[key] for key in (
                        "input_tokens", "input_upper_bound", "output_tokens", "max_tokens",
                        "request_bytes", "calibration_id",
                    )},
                })
    return {"checked": checked, "historical_without_bound": historical, "violations": failures}


def _desk_usage(raw, identity, prior=None):
    """Validate a Desk journal and project measured and conservatively charged usage."""
    prior = prior or {}
    requests, unknown = raw.get("requests"), raw.get("unavailable_requests")
    known = {key: raw.get(key) for key in (*_COUNTS, "total_tokens")}
    if (type(requests) is not int or type(unknown) is not int or not 0 <= unknown <= requests
            or any(type(value) is not int or value < prior.get(key, 0) for key, value in known.items())
            or known["total_tokens"] != known["input_tokens"] + known["output_tokens"]
            or known["cache_read_tokens"] + known["cache_creation_tokens"] > known["input_tokens"]
            or requests < prior.get("calls", 0)):
        raise ValueError("Invalid cumulative Desk usage")
    old_ledger = prior.get("request_ledger", {})
    ledger = raw.get("request_ledger")
    old_unknown = prior.get("request_counts", {}).get("unknown", 0)
    retired = 0
    if ledger is None:
        # Older observations had totals only. They cannot prove a request correction.
        if old_ledger:
            raise ValueError("Missing previously observed request events")
        counts = {"submitted": None, "receipts": None, "unknown": unknown}
    else:
        for request_id, old in old_ledger.items():
            new = ledger.get(request_id)
            if new is None or not _extends_request(old, new):
                raise ValueError("Replaced or missing Desk request version")
            retired += old["status"] == "unknown" and new["status"] == "settled"
        events, totals = _journal_counts(ledger)
        if (sum(events.values()) != requests or events["unavailable"] != unknown
                or any(totals[key] != value for key, value in known.items())
                or totals["unknown_tokens"] != raw.get("unknown_tokens", 0)):
            raise ValueError("Desk journal and cumulative usage differ")
        counts = _request_counts(events["provider"], unknown)
    if unknown < old_unknown - retired:
        raise ValueError("Unknown usage decreased without a versioned correction")
    unknown_tokens = raw.get("unknown_tokens", 0)
    if (type(unknown_tokens) is not int or unknown_tokens < 0
            or raw.get("charged_tokens", known["total_tokens"] + unknown_tokens) != known["total_tokens"] + unknown_tokens):
        raise ValueError("Invalid total charged Desk usage")
    provider, model, _ = identity
    return {
        **known, "provider": provider, "model": model, "calls": requests, "request_counts": counts,
        "unknown_tokens": unknown_tokens, "charged_tokens": known["total_tokens"] + unknown_tokens,
        **({"request_ledger": ledger} if ledger is not None else {}),
    }
