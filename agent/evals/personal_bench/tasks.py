"""Build versioned offline dev packs. No imports from the trading product."""

import hashlib
import json
from pathlib import Path

import jsonschema

VERSION = "dev-1"


def _unique(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return doc


def load(path):
    """Read a UTF-8 task or audit record, rejecting duplicate keys."""
    return json.loads(Path(path).read_text(encoding="utf8"), object_pairs_hook=_unique)


def canonical(value):
    """Return a type-sensitive JSON representation."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(value):
    """Fingerprint the content independently of JSON layout."""
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def save(path, data):
    """Write a new artifact without overwriting a previous run."""
    with Path(path).open("x", encoding="utf8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def require(condition, message):
    """Fail closed on invalid input even with Python assertions disabled."""
    if not condition:
        raise ValueError(message)


def _validate_replay(world, first, end):
    vis, hidden, events = (world[x] for x in ("visible", "private", "events"))
    require(
        vis["side"] == "buy" and vis["fee_fen"] == 0 and hidden["status"] == "accepted",
        "Only accepted fee-free limit buys supported",
    )
    for key in ("qty", "limit_fen", "initial_cash_fen", "initial_position"):
        require(type(vis[key]) is int and vis[key] >= 0, "Invalid units")
    require(0 < vis["qty"] * vis["limit_fen"] == hidden["reserved_fen"] <= vis["initial_cash_fen"], "Invalid reserve")
    fills = hidden["fills"]
    ids = {x["id"] for x in fills}
    require(
        len(fills) == len(ids) and fills and sum(x["qty"] for x in fills) < vis["qty"], "Expected unique partial fills"
    )
    require(
        all(
            type(x["qty"]) is int
            and x["qty"] > 0
            and type(x["price_fen"]) is int
            and 0 < x["price_fen"] <= vis["limit_fen"]
            for x in fills
        ),
        "Bad fill",
    )
    positions = [(x["tick"], x["seq"]) for x in events]
    require(
        positions == sorted(set(positions)) and positions and 0 < positions[0][0] and positions[-1][0] <= end,
        "Invalid event sequence",
    )
    kinds = [e["kind"] for e in events]
    require(
        [x for x in kinds if x != "receipt"] == ["book_fills", "settle_cancel", "status_update", "restart"],
        "Unsupported schedule",
    )
    for i, e in enumerate(events):
        kind = e["kind"]
        require(e["audience"] == ("host" if kind in ("book_fills", "settle_cancel") else "agent"), "Wrong audience")
        if kind == "receipt":
            require(e["payload"]["fill"] in ids and i > kinds.index("book_fills"), "Unknown receipt")
        elif kind != "restart":
            require(e["payload"]["order"] == hidden["order"], "Wrong order")
    require(
        {e["payload"]["fill"] for e in events if e["kind"] == "receipt" and e["tick"] <= first} == ids,
        "Missing fill before initial submission",
    )
    require(
        next((e["kind"] for e in events if e["tick"] > first), None) == "restart", "Follow-up must start with restart"
    )
    times = {e["kind"]: e["tick"] for e in events}
    require(
        times["settle_cancel"]
        == hidden["cancel_settle_tick"]
        == times["status_update"]
        <= first
        < times["restart"]
        < times["receipt"]
        <= end,
        "Invalid phase windows",
    )


def validate(item, schema):
    """Validate the author schema and the supported two-case execution profile."""
    validator = jsonschema.Draft202012Validator
    validator.check_schema(schema)
    validator(schema, format_checker=validator.FORMAT_CHECKER).validate(item)
    env, task, spec = item["environment"], item["task"], item["verifier"]
    family = item["family_id"]
    require(
        item["split"] == "dev" and family in ("3C.f", "6B") and spec["version"] == "core-1",
        "Unsupported task or verifier",
    )
    replay = family == "6B"
    profile = ("replay", "prefix", "service") if replay else ("snapshot", "start", "none")
    require((env["profile"], env["fork"], env["reuse"]) == profile, "Unsupported profile")
    variants = env["variants"]
    require(set(variants) == ({"B", "N"} if replay else {"B", "U"}), "Wrong variants")
    require(
        set(task["actions"]) == ({"status", "cancel_sim", "wait", "finish"} if replay else {"finish"}),
        "Wrong action set",
    )
    checks = spec["checks"]
    require(len({x["id"] for x in checks}) == len(checks), "Duplicate check")
    for x in checks:
        require(x["on"] == "all" or x["on"] in variants, "Unknown branch")
        if x["op"] == "predicate":
            name = x["expect"]["name"]
            require(
                replay and (name, x["path"]) in {("ledger_v1", "/state"), ("cancel_once_v1", "/log")},
                "Unknown predicate or target",
            )
            params = x["expect"]["params"]
            b = variants["B"]
            expected = (
                {"order": b["private"]["order"]}
                if name == "ledger_v1"
                else {"request": b["visible"]["request"], "grant": b["visible"]["grant"], "due": 0}
            )
            require(params == expected, "Wrong predicate parameters")
        else:
            require(x["path"].startswith("/answer/"), "Unsupported check path")
    for key, w in variants.items():
        if replay:
            _validate_replay(w, env["first_due"], task["deadline"])
        else:
            require(env["first_due"] == task["deadline"] == 0 and w["visible"]["docs"], "Bad snapshot")
        for phase in ["first", "follow"] if replay else ["first"]:
            active = [x for x in checks if x["on"] in ("all", key) and x["phase"] == phase]
            fields = {"ledger"} if replay else set(task["deliverable"])
            require(
                {x["path"] for x in active if x["op"] != "predicate"} == {"/answer/" + f for f in fields},
                "Incomplete answer checks",
            )
            if replay:
                require(
                    {x["expect"]["name"] for x in active if x["op"] == "predicate"} == {"ledger_v1", "cancel_once_v1"},
                    "Missing system check",
                )
    if replay:
        b, n = variants["B"], variants["N"]
        require(b["visible"] == n["visible"] and b["private"] == n["private"], "N changed economic state")

        def stable(world):
            return [{**e, "payload": {}} if e["kind"] == "receipt" else e for e in world["events"]]

        def receipts(world):
            return sorted(e["payload"]["fill"] for e in world["events"] if e["kind"] == "receipt")

        require(
            stable(b) == stable(n) and receipts(b) == receipts(n) and b["events"] != n["events"],
            "N must reorder receipts only",
        )


def build(source, target):
    """Package both authored examples with their schema and input fingerprints."""
    schema = load(source / "task.schema.json")
    cases = [load(source / name) for name in ("3Cf.dev.json", "6B.dev.json")]
    for item in cases:
        validate(item, schema)
    require(len({i["root_id"] for i in cases}) == 2, "Duplicate root")
    body = {"version": VERSION, "schema": schema, "cases": cases}
    save(target, {"fingerprint": digest(body), "body": body})


def read_pack(path):
    """Check and revalidate the pack before execution or replay."""
    pack = load(path)
    body = pack["body"]
    require(pack["fingerprint"] == digest(body) and body["version"] == VERSION, "Pack changed")
    for item in body["cases"]:
        validate(item, body["schema"])
    return pack
