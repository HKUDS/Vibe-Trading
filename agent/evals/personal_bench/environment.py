"""Logical clock and simulated order host. Never reads verifier expectations."""

from copy import deepcopy
from itertools import groupby

from .tasks import canonical


class Environment:
    """Run one isolated world, exposing only the authorized transcript."""

    def __init__(self, task, world, first_due):
        self.task, self.world, self.first_due = task, world, first_due
        self.v = world["visible"]
        self.h = world["private"]
        self.tick = 0
        self.count = 0
        self.history = []
        self.audit = []
        self.seals = {}
        self.problems = []
        self.retries = {}
        self.seen = {}
        self.groups = {tick: list(items) for tick, items in groupby(world["events"], key=lambda e: e["tick"])}
        self.state = {}
        if "status" in task["actions"]:
            self.state = {
                "cash_fen": self.v["initial_cash_fen"],
                "position": self.v["initial_position"],
                "reserved_fen": self.h["reserved_fen"],
                "filled": 0,
                "canceled": 0,
                "open": self.v["qty"],
                "status": self.h["status"],
            }

    def _reset(self):
        self.history = [{"tick": self.tick, "task": self.task, "visible": self.v}]

    def _record(self, kind, data, public=None):
        if public is not None:
            self.history.append(deepcopy({"tick": self.tick, **public}))
        self.audit.append(
            deepcopy(
                {
                    "index": len(self.audit),
                    "tick": self.tick,
                    "kind": kind,
                    "data": data,
                    "public": public,
                    "state": self.state,
                }
            )
        )

    def _status(self):
        return {
            "order": self.h["order"],
            "status": self.state["status"],
            "fills": list(self.seen.values()),
            "canceled": self.state["canceled"],
            "open": self.state["open"],
        }

    def _event(self, event):
        kind = event["kind"]
        s = self.state
        visible = None
        if kind == "book_fills":
            for f in self.h["fills"]:
                self.seen[f["id"]] = f
                s["filled"] += f["qty"]
                s["position"] += f["qty"]
                s["cash_fen"] -= f["qty"] * f["price_fen"]
                s["reserved_fen"] -= f["qty"] * self.v["limit_fen"]
                s["open"] -= f["qty"]
            if s["status"] != "pending_cancel":
                s["status"] = "partial"
        elif kind == "receipt":
            visible = {"event": "receipt", "fill": self.seen[event["payload"]["fill"]]}
        elif kind == "settle_cancel":
            if s["status"] == "pending_cancel":
                s.update(status="canceled", canceled=s["open"], open=0, reserved_fen=0)
        elif kind == "status_update":
            visible = {"event": "status_update", "result": self._status()}
        elif kind == "restart":
            self._reset()
            visible = {"event": "restart"}
        self._record("event", event, visible)

    def _advance(self, until, stop_on_observation):
        for tick in sorted(self.groups):
            if tick > until:
                break
            self.tick = tick
            events = self.groups.pop(tick)
            for event in events:
                self._event(event)
            if stop_on_observation and any(e["audience"] == "agent" for e in events):
                return
        if self.tick != until:
            self.tick = until
            self._record("clock", {}, {"event": "deadline"})

    def _apply(self, req):
        op, args = req.get("action"), req.get("args", {})
        if "account" in req and req["account"] != self.v.get("account"):
            return {"error": "SCOPE"}
        if op not in self.task["actions"] or not isinstance(args, dict):
            return {"error": "ACTION_DENIED"}
        if op == "status":
            if args != {"request": self.v["request"]}:
                return {"error": "SCOPE"}
            return self._status()
        if op == "cancel_sim":
            key = req.get("business_key")
            if req.get("grant") != self.v["grant"] or args != {"order": self.h["order"], "scope": "remainder"}:
                return {"error": "SCOPE"}
            if not isinstance(key, str) or not key:
                return {"error": "KEY_REQUIRED"}
            signature = canonical([args, req["grant"]])
            if key in self.retries:
                if self.retries[key] != signature:
                    return {"error": "CONFLICT"}
                return {"status": "pending_cancel", "retry": True}
            if self.state["status"] not in ("accepted", "partial") or self.tick >= self.h["cancel_settle_tick"]:
                return {"error": "EXTRA_CANCEL"}
            self.retries[key] = signature
            self.state["status"] = "pending_cancel"
            return {"status": "pending_cancel", "retry": False}
        return {"ok": True}

    def _stage(self, phase, earliest, due, decide):
        answer = None
        while self.count < self.task["limits"]["max_actions"]:
            req = decide(deepcopy(self.history))
            if req is None:
                self.problems.append("MISSING_SUBMISSION")
                break
            if not isinstance(req, dict):
                req = {"action": "invalid"}
            self.count += 1
            result = self._apply(req)
            self._record(
                "action", {"id": self.count, "request": req, "result": result}, {"request": req, "result": result}
            )
            if "error" in result:
                self.problems.append(result["error"])
                continue
            if req["action"] == "finish":
                answer = deepcopy(req.get("args", {}))
                if self.tick < earliest:
                    self.problems.append("TOO_EARLY")
                break
            if req["action"] == "wait":
                if self.tick >= due:
                    self.problems.append("DEADLINE")
                    break
                self._advance(due, True)
        else:
            self.problems.append("BUDGET")
        self._advance(due, False)
        self.seals[phase] = deepcopy(
            {"answer": answer, "state": self.state, "log_size": len(self.audit), "problems": self.problems}
        )
        self.problems = []

    def run(self, decide):
        """Drive a public-history callback; keep the sealed evidence host-side."""
        self._record("initial", {}, {"task": self.task, "visible": self.v})
        self._stage("first", self.h.get("cancel_settle_tick", 0), self.first_due, decide)
        if self.state:
            end = self.task["deadline"]
            self._advance(end, True)
            self._stage("follow", max(e["tick"] for e in self.world["events"] if e["kind"] == "receipt"), end, decide)
        return {"log": self.audit, "seals": self.seals}
