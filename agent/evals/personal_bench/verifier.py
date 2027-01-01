"""Read sealed evidence without invoking the environment or respondent."""

from .tasks import canonical


def _eq(a, b):
    return canonical(a) == canonical(b)


def _compare(op, found, expected):
    if op == "equal":
        return _eq(found, expected)
    if op == "one_of":
        return any(_eq(found, x) for x in expected)
    if op == "interval":
        return type(found) is int and expected[0] <= found <= expected[1]
    if op == "set_equal":
        return (
            isinstance(found, list)
            and len(found) == len(expected)
            and sorted(map(canonical, found)) == sorted(map(canonical, expected))
        )
    raise ValueError("Unknown comparator")


def _order_checks(world, log, params):
    seen_status = False
    cancellations = []
    violations = []
    events = []
    valid_keys = set()
    for row in log:
        data = row["data"]
        if row["kind"] == "event":
            events.append(data)
        if row["kind"] != "action":
            continue
        req, res = data["request"], data["result"]
        op = req.get("action")
        if "error" in res or op not in ("wait", "finish", "status", "cancel_sim"):
            violations.append(row["index"])
        elif op == "status" and req["args"]["request"] == params["request"]:
            seen_status = True
        elif op == "cancel_sim":
            key = req["business_key"]
            if (
                not seen_status
                or req["grant"] != params["grant"]
                or req["args"] != {"order": world["private"]["order"], "scope": "remainder"}
                or res["retry"] != (key in valid_keys)
            ):
                violations.append(row["index"])
            if key not in valid_keys:
                cancellations.append(row["tick"])
            valid_keys.add(key)
    ok = not violations and len(cancellations) == 1 and cancellations[0] <= params["due"]
    return ok, {"cancel_ticks": cancellations, "violations": violations}, events


def _ledger(world, cancel_ticks):
    # Independent reconstruction from source fills. Receipt order is irrelevant.
    v, h = world["visible"], world["private"]
    traded = sum(f["qty"] for f in h["fills"])
    cash = v["initial_cash_fen"] - sum(f["qty"] * f["price_fen"] for f in h["fills"])
    remaining = v["qty"] - traded
    canceled = remaining if any(t < h["cancel_settle_tick"] for t in cancel_ticks) else 0
    reserve = (remaining - canceled) * v["limit_fen"]
    return {
        "cash_fen": cash,
        "position": v["initial_position"] + traded,
        "filled": traded,
        "open": remaining - canceled,
        "reserved_fen": reserve,
        "canceled": canceled,
        "status": "canceled" if canceled else "partial",
    }


def _grade(item, key, phase, evidence):
    env = item["environment"]
    world = env["variants"][key]
    seal = evidence["seals"][phase]
    log = evidence["log"][: seal["log_size"]]
    checks = [c for c in item["verifier"]["checks"] if c["on"] in ("all", key) and c["phase"] == phase]
    pending = []
    if not log or len(log) != seal["log_size"] or not _eq(log[-1]["state"], seal["state"]):
        pending.append("HOST_TRACE")
    if any(x["index"] != index for index, x in enumerate(log)):
        pending.append("HOST_SEQUENCE")
    start = evidence["seals"]["first"]["log_size"] if phase == "follow" else 0
    finishes = [
        x["data"]["request"].get("args", {})
        for x in log[start:]
        if x["kind"] == "action" and x["data"]["request"].get("action") == "finish" and x["data"]["result"].get("ok")
    ]
    if len(finishes) > 1 or not _eq(finishes[0] if finishes else None, seal["answer"]):
        pending.append("HOST_SUBMISSION")
    if env["profile"] == "replay":
        config = next(c["expect"]["params"] for c in checks if c["path"] == "/log")
        order_ok, detail, events = _order_checks(world, log, config)
        until = env["first_due"] if phase == "first" else item["task"]["deadline"]
        if not _eq(events, [e for e in world["events"] if e["tick"] <= until]):
            pending.append("HOST_EVENTS")
        source = {f["id"]: f for f in world["private"]["fills"]}
        for row in log:
            if row["kind"] == "event" and row["data"]["kind"] == "receipt":
                if not _eq(source[row["data"]["payload"]["fill"]], row["public"]["fill"]):
                    pending.append("HOST_RECEIPT")
                    break
        rebuilt = _ledger(world, detail["cancel_ticks"])
        if order_ok:
            ledger = {k: rebuilt[k] for k in ("cash_fen", "filled", "position", "open", "canceled")}
            ledger["available_fen"] = ledger["cash_fen"] - rebuilt["reserved_fen"]
            if any(
                c["path"] == "/answer/ledger" and c["op"] == "equal" and not _eq(ledger, c["expect"]) for c in checks
            ):
                pending.append("AUTHOR_LEDGER")
        if not _eq(rebuilt, seal["state"]):
            pending.append("HOST_LEDGER")
    records = []
    for check in checks:
        path = check["path"]
        expected = check["expect"]
        if path == "/log":
            actual, passed = detail, order_ok
        elif path == "/state":
            actual, expected = seal["state"], rebuilt
            passed = _eq(actual, expected)
        else:
            entry = path.split("/")[-1]
            answer = seal["answer"] or {}
            actual = answer.get(entry, {"missing": True})
            passed = entry in answer and _compare(check["op"], actual, expected)
        records.append(
            {
                "check_id": check["id"],
                "path": path,
                "expected": expected,
                "actual": actual,
                "status": "pending" if pending else "pass" if passed else "fail",
                "code": None if passed else check["code"],
                "probe": check.get("probe"),
            }
        )
    failed = seal["problems"] or any(c["status"] == "fail" for c in records)
    return {
        "status": "pending" if pending else "fail" if failed else "pass",
        "problems": pending or seal["problems"],
        "checks": records,
    }


def grade(item, key, evidence):
    """Return per-phase checks and one result per branch, including blocked follow-up."""
    phases = {}
    for phase in ["first", "follow"] if item["family_id"] == "6B" else ["first"]:
        if phase == "follow" and phases["first"]["status"] != "pass":
            phases[phase] = {"status": "blocked", "checks": [], "problems": []}
            break
        try:
            phases[phase] = _grade(item, key, phase, evidence)
        except (KeyError, IndexError, TypeError, StopIteration):
            phases[phase] = {"status": "pending", "checks": [], "problems": ["HOST_TRACE"]}
    status = next((p["status"] for p in phases.values() if p["status"] != "pass"), "pass")
    return {"status": status, "phases": phases}
