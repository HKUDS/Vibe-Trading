"""Durable routing and lease-fenced delivery in the existing task inbox."""

import json
import math
import random
import time
from uuid import uuid4

from src.config.accessor import get_env_config
from src.notifications.contracts import identity, record
from src.notifications.policy import Rule, bind, category, deadline, recipient_key, resolve
from src.scheduling.inbox import _db

_JOIN = """SELECT d.*,e.source,e.kind,e.resource,e.occurred,e.detail
           FROM notification_deliveries d JOIN notification_events e ON e.id=d.event"""


def configure(rule: Rule):
    """Save an explicit operator choice, bound to current destination addresses.

    Args:
        rule: Category or resource override.
    """
    spec = rule.model_dump()
    if rule.scope.startswith("scheduled:"):
        from src.scheduled_research.store import ScheduledResearchJobStore

        job = ScheduledResearchJobStore().get(rule.scope.partition(":")[2])
        if job is None:
            raise ValueError("Choose an existing scheduled task")
        spec["created"] = job.created_at
    destinations = [resolve(ref) for ref in rule.targets]
    spec["bindings"] = {target.ref: [target.channel, bind(target)] for target in destinations}
    if len({recipient_key(t) for t in destinations}) != len(destinations):
        raise ValueError("Duplicate destination")
    with _db(True) as db:
        previous = db.execute("SELECT spec,since FROM notification_rules WHERE scope=?", (rule.scope,)).fetchone()
        now = time.time()
        grants = {}
        old = json.loads(previous["spec"]) if previous else None
        if old and "created" in spec and not _matches_job(old, previous["since"], spec["created"]):
            old = None
        # Saving the default must not reset the cutoff for category deliveries.
        if rule.mode == "inherit" and (not old or old["mode"] == "inherit"):
            return
        if old:
            prior = old.pop("granted", {})
            if old == spec:
                return
            # A recipient-only edit preserves the previous subscription for
            # unchanged destinations, including on upgrade from a shared clock.
            same_policy = all(old.get(k) == spec.get(k) for k in ("mode", "language", "timezone", "hour", "created"))
            for ref, binding in old["bindings"].items():
                if ref in spec["bindings"] and spec["bindings"][ref] != binding:
                    raise ValueError("Remove the changed destination before selecting it again")
                if same_policy and ref in spec["bindings"]:
                    grants[ref] = prior.get(ref, previous["since"])
                else:
                    _revoke_unsent(db, ref, now, rule.scope)
        # An explicit task policy supersedes pending category deliveries even
        # while the channel is offline. Leave in-flight and briefing rows alone.
        if ":" in rule.scope and rule.mode != "inherit":
            source, _, resource = rule.scope.partition(":")
            db.execute(
                """UPDATE notification_deliveries SET state='revoked',error='revoked',
                          updated=?,lease=NULL,expires=NULL
                   WHERE state IN ('pending','claimed') AND scope IN ('research','attention','settlement')
                   AND event IN (SELECT id FROM notification_events WHERE source=? AND resource=?)""",
                (now, source, resource),
            )
        spec["granted"] = {ref: grants.get(ref, now) for ref in rule.targets}
        db.execute("INSERT OR REPLACE INTO notification_rules VALUES(?,?,?)", (rule.scope, json.dumps(spec), now))


def _revoke_unsent(db, ref, now, scope=None):
    # Once sending has begun, preserve the actual outcome or uncertainty.
    db.execute(
        """UPDATE notification_deliveries SET state='revoked',error='revoked',updated=?,lease=NULL,expires=NULL
           WHERE ref=? AND state IN ('pending','claimed') AND (? IS NULL OR scope=?)""",
        (now, ref, scope, scope),
    )


def remove_target(ref):
    """Drop a deleted recipient from subscriptions and unstarted deliveries.

    Args:
        ref: Operator reference already removed from the channel configuration.
    """
    with _db(True) as db:
        _revoke_unsent(db, ref, time.time())
        for row in db.execute("SELECT scope,spec FROM notification_rules").fetchall():
            spec = json.loads(row["spec"])
            if ref not in spec["bindings"]:
                continue
            del spec["bindings"][ref]
            spec["targets"].remove(ref)
            spec.get("granted", {}).pop(ref, None)
            if not spec["targets"]:
                # Never fall back to a wider category when an override empties.
                spec["mode"] = "off"
            db.execute("UPDATE notification_rules SET spec=? WHERE scope=?", (json.dumps(spec), row["scope"]))


def _matches_job(spec, since, created):
    # Pre-revision rules can only belong to a job that already existed.
    return spec["created"] == created if "created" in spec else int(since * 1000) >= created


def _rule(db, event):
    specific = event["source"] + ":" + event["resource"]
    for scope in (specific, category(event["kind"])):
        row = db.execute("SELECT spec,since FROM notification_rules WHERE scope=?", (scope,)).fetchone()
        if not row:
            continue
        spec = json.loads(row["spec"])
        if scope.startswith("scheduled:") and not _matches_job(
            spec, row["since"], json.loads(event["detail"])["created"]
        ):
            continue
        if spec["mode"] == "inherit":
            if row["since"] > event["occurred"]:
                return None
            continue
        grants = spec.get("granted", {})
        active = {}
        for ref in spec["bindings"]:
            since = grants.get(ref, row["since"])
            if since <= event["occurred"]:
                active[ref] = since
        return scope, spec, active
    return None


def _enqueue(db, event, ref, channel, binding, scope, revision, due, digest=None, state="pending"):
    db.execute(
        """INSERT INTO notification_deliveries(id,event,ref,channel,binding,scope,revision,state,due,updated,digest)
           VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event,binding) DO NOTHING""",
        (uuid4().hex, event, ref, channel, binding, scope, revision, state, due, time.time(), digest),
    )


def test_message(ref):
    """Queue only a fixed, content-free test.

    Args:
        ref: Enabled operator destination.

    Returns:
        Test event identifier.
    """
    target = resolve(ref)
    with _db(True) as db:
        now = time.time()
        event = record(db, "test", uuid4().hex, "1", "test")
        _enqueue(db, event, ref, target.channel, bind(target), "test", now, now)
        db.execute("UPDATE notification_events SET processed=1 WHERE id=?", (event,))
        return event


def route():
    """Consume a bounded set of recorded events and atomically assign destinations.

    Returns:
        Whether more events await routing before daily batches can be frozen.
    """
    with _db(True) as db:
        for event in db.execute(
            "SELECT * FROM notification_events WHERE processed=0 ORDER BY occurred LIMIT 200"
        ).fetchall():
            detail = json.loads(event["detail"])
            if "briefing" in detail:
                b = detail["briefing"]
                _enqueue(
                    db,
                    event["id"],
                    b["ref"],
                    b["channel"],
                    b["binding"],
                    "briefing",
                    0,
                    event["occurred"],
                    state="unknown" if b.get("unknown") else "pending",
                )
            elif rule := _rule(db, event):
                scope, spec, active = rule
                due = deadline(event["occurred"], spec)
                for ref, revision in active.items():
                    channel, binding = spec["bindings"][ref]
                    digest = identity(scope, str(revision), ref, str(due)) if spec["mode"] == "daily" else None
                    _enqueue(db, event["id"], ref, channel, binding, scope, revision, due, digest)
            db.execute("UPDATE notification_events SET processed=1 WHERE id=?", (event["id"],))

        return bool(db.execute("SELECT 1 FROM notification_events WHERE processed=0 LIMIT 1").fetchone())


def _expire_leases(db, now):
    db.execute(
        """UPDATE notification_deliveries SET state='pending',lease=NULL
                  WHERE state='claimed' AND expires<=?""",
        (now,),
    )
    db.execute(
        """UPDATE notification_deliveries SET state='unknown',error='unknown',lease=NULL,updated=?
                  WHERE state='sending' AND expires<=?""",
        (now, now),
    )


def claim(now, limit=8, *, defer_digest=False):
    """Claim independent batches without holding a transaction over network I/O.

    Args:
        now: Claim time in seconds.
        limit: Maximum independent batches per tick.
        defer_digest: Allow backlogged events to join a digest before sending.

    Returns:
        Batches with a fresh lease token each.
    """
    batches = []
    with _db(True) as db:
        _expire_leases(db, now)
        for _ in range(limit):
            row = db.execute(
                """SELECT * FROM notification_deliveries WHERE state='pending' AND due<=?
                                AND (?=0 OR digest IS NULL OR batch IS NOT NULL)
                                AND channel NOT IN (SELECT channel FROM notification_deliveries
                                WHERE state IN ('claimed','sending')) ORDER BY due,id LIMIT 1""",
                (now, defer_digest),
            ).fetchone()
            if not row:
                break
            lease = uuid4().hex
            batch = row["batch"] or uuid4().hex
            # A retry owns its frozen members. Late arrivals for the same
            # digest slot must be claimed separately, with their own receipts.
            digest = None if row["batch"] else row["digest"]
            db.execute(
                """UPDATE notification_deliveries SET state='claimed',lease=?,batch=?,expires=?,updated=?
                   WHERE state='pending' AND (id=? OR batch=? OR (batch IS NULL AND digest=?))""",
                (lease, batch, now + 120, now, row["id"], batch, digest),
            )
            batches.append([dict(r) for r in db.execute(_JOIN + " WHERE d.lease=? ORDER BY e.id", (lease,))])
    return batches


def begin(rows, revoked=(), *, aliases=()):
    """Check policy immediately before I/O and fence stale workers.

    Args:
        rows: Leased batch.
        revoked: Members whose originating resource has been withdrawn.
        aliases: Other email bindings for the same mailbox in pre-upgrade rules.

    Returns:
        Authorized members and language, or None if the lease or authority expired.
    """
    row = rows[0]
    language = "en"
    with _db(True) as db:
        now = time.time()
        eligible = []
        for item in rows:
            allowed = item["id"] not in revoked
            if allowed and row["scope"] not in ("briefing", "test"):
                rule = _rule(db, item)
                allowed = rule and rule[0] == row["scope"] and rule[2].get(item["ref"]) == item["revision"]
                if allowed:
                    language = rule[1]["language"]
                    # A legacy rule may have queued the same mailbox under two
                    # domain spellings. Serialize this check with the send claim.
                    allowed = not any(
                        db.execute(
                            """SELECT 1 FROM notification_deliveries WHERE event=? AND binding=?
                               AND state IN ('sending','accepted','unknown','partial')""",
                            (item["event"], binding),
                        ).fetchone()
                        for binding in aliases
                    )
            if allowed:
                eligible.append(item)
            else:
                db.execute(
                    """UPDATE notification_deliveries SET state='revoked',error='revoked',
                              lease=NULL,updated=? WHERE lease=? AND id=? AND state='claimed'""",
                    (now, row["lease"], item["id"]),
                )
        changed = db.execute(
            """UPDATE notification_deliveries SET state='sending',updated=?,expires=?
                                WHERE lease=? AND state='claimed' AND expires>?""",
            (now, now + 120, row["lease"], now),
        )
        return (eligible, language) if changed.rowcount else None


def finish(row, *, receipt=None, error=None, preparing=False):
    """Apply evidence to the current lease only. Ambiguous sends never auto-retry.

    Args:
        row: First batch member.
        receipt: Affirmative channel evidence.
        error: Classified failure.
        preparing: A local check failed before crossing the send boundary.

    Returns:
        True only if affirmative evidence was committed under the active lease.
    """
    if preparing and (receipt is not None or error is None):
        raise ValueError("Only a failed check may end a claim before sending")
    expected = "claimed" if preparing else "sending"
    now = time.time()
    attempts = row["attempts"]
    due, provider, code, confirmed = now, None, None, 0
    if receipt is not None and (
        (row["channel"] == "email" and receipt.status == "accepted")
        or (receipt.status == "sent" and receipt.provider_message_id)
    ):
        state, provider = receipt.status, receipt.provider_message_id
        attempts += 1
    else:
        code = error.code if error else "unknown"
        state = code if code in ("unknown", "partial", "revoked") else "failed"
        if error:
            confirmed = error.confirmed
        tuning = get_env_config().agent_tuning
        base = tuning.vibe_trading_scheduler_retry_base_delay_ms / 1000
        if code == "not_ready":
            state, due = "pending", now + base
        else:
            attempts += 1
            if (
                code in {"rate_limited", "unreachable", "temporary", "source_unavailable"}
                and attempts < tuning.vibe_trading_scheduler_max_consecutive_failures
            ):
                delay = min(
                    base * 2 ** min(attempts - 1, 20) * random.uniform(1, 1.2),
                    tuning.vibe_trading_scheduler_retry_max_delay_ms / 1000,
                )
                state, due = "pending", now + max(delay, error.delay if math.isfinite(error.delay) else 0)
    with _db(True) as db:
        # A late acknowledgement cannot certify a lease even if another
        # worker has not yet started its next claim pass.
        _expire_leases(db, time.time())
        changed = db.execute(
            """UPDATE notification_deliveries SET state=?,provider_id=?,error=?,attempts=?,confirmed=?,
                      due=?,updated=?,lease=NULL,expires=NULL WHERE lease=? AND state=?""",
            (state, provider, code, attempts, confirmed, due, now, row["lease"], expected),
        )
        return changed.rowcount > 0 and state in {"accepted", "sent"}


def retry(key, confirm=False):
    """Requeue an unsuccessful batch without re-running its originating work.

    Args:
        key: Delivery identifier.
        confirm: User acknowledged a possible duplicate.

    Raises:
        ValueError: Stale action or missing explicit acknowledgement.
    """
    with _db(True) as db:
        row = db.execute("SELECT state,batch FROM notification_deliveries WHERE id=?", (key,)).fetchone()
        allowed = ("failed", "unknown", "partial") if confirm else ("failed",)
        if not row or row["state"] not in allowed:
            raise ValueError("Delivery unavailable or duplicate confirmation required")
        now = time.time()
        db.execute(
            """UPDATE notification_deliveries SET state='pending',due=?,updated=?,error=NULL
                      WHERE (id=? OR batch=?) AND state=?""",
            (now, now, key, row["batch"], row["state"]),
        )


def snapshot(limit=30, offset=0):
    """Read bounded receipts without addresses, report bodies or provider errors.

    Args:
        limit: Result page size.
        offset: Number of events to skip.

    Returns:
        Preferences, pending count and recent event outcomes.
    """
    with _db() as db:
        db.execute("BEGIN")
        rules = []
        scheduled = None
        for row in db.execute("SELECT spec,since FROM notification_rules"):
            spec = json.loads(row["spec"])
            if spec["scope"].startswith("scheduled:"):
                if scheduled is None:
                    from src.scheduled_research.store import ScheduledResearchJobStore

                    scheduled = ScheduledResearchJobStore().load()
                job = scheduled.get(spec["scope"].partition(":")[2])
                if not job or not _matches_job(spec, row["since"], job.created_at):
                    continue
                spec.pop("created", None)
            spec.pop("bindings")
            spec.pop("granted", None)
            rules.append(spec)
        items = []
        has_more = False
        for row in db.execute(
            """SELECT id,source,resource,kind,occurred,processed FROM notification_events
                                 ORDER BY occurred DESC,id LIMIT ? OFFSET ?""",
            (limit + 1, offset),
        ):
            if len(items) == limit:
                has_more = True
                break
            deliveries = db.execute(
                """SELECT id,ref,channel,state,attempts,error,confirmed,due,updated
                                       FROM notification_deliveries WHERE event=?""",
                (row["id"],),
            )
            items.append(dict(row, processed=bool(row["processed"]), deliveries=[dict(d) for d in deliveries]))
        pending, oldest = db.execute("""SELECT count(*),min(e.occurred) FROM notification_deliveries d
            JOIN notification_events e ON e.id=d.event WHERE d.state IN ('pending','claimed','sending')""").fetchone()
    return dict(rules=rules, items=items, pending=pending, oldest=oldest, has_more=has_more)
