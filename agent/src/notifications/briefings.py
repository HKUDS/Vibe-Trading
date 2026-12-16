"""Transfer one scheduled firing without copying an assistant reply or raw address."""

from hashlib import sha256

from src.channels.delivery import DeliveryFailure
from src.channels.targets import DeliveryTarget
from src.notifications.contracts import identity, record
from src.notifications.policy import bind
from src.scheduled_research.models import DeliveryStatus, JobStatus
from src.scheduling.inbox import _db

_PREFIX = "outbox:"


def prepare(job, result):
    """Detach channel delivery only when the terminal result is being committed.

    Args:
        job: CAS-protected job snapshot.
        result: Original terminal status and first reply.

    Returns:
        Arguments to append to the source journal in that same transaction.
    """
    state, text = result
    delivery = job.delivery
    session = delivery.session_id
    version = identity(str(job.created_at), session or str(job.last_run_at))
    detail = {"created": job.created_at, "session": session}
    if (
        state == "completed"
        and job.delivery_channel
        and delivery.status in (DeliveryStatus.PENDING, DeliveryStatus.SENDING)
    ):
        detail["briefing"] = {
            "channel": job.delivery_channel,
            "ref": job.delivery_target_ref or "",
            "binding": identity(job.delivery_channel, job.delivery_target or ""),
            "digest": delivery.briefing_sha256 or sha256(text.encode()).hexdigest(),
            "format": job.delivery_format,
            "protected": job.protect_pdf,
            "revision": job.delivery_revision,
            "unknown": delivery.status == DeliveryStatus.SENDING or delivery.attempts > 0,
        }
        # A pre-V2 reader must never see PENDING after the transfer.
        delivery.key = _PREFIX + identity("scheduled", job.id, version, state)
        delivery.status = DeliveryStatus.NONE
        delivery.error = None
    elif state != "completed" and delivery.status in (DeliveryStatus.PENDING, DeliveryStatus.SENDING):
        delivery.status, delivery.error = DeliveryStatus.FAILED, "No completed briefing"
    if state in ("cancelled", "canceled"):
        return None
    if state not in ("completed", "failed", "interrupted"):
        state = "failed"
    return version, state, detail


def append(db, job, notification):
    """Write the event only after the scheduled row's CAS succeeds.

    Args:
        db: Scheduled store transaction.
        job: Winning snapshot.
        notification: Prepared event arguments.
    """
    version, state, detail = notification
    record(db, "scheduled", job.id, version, state, **detail)


def projection(job):
    """Read the latest firing for legacy API and tool consumers.

    Args:
        job: Stored scheduled job.

    Returns:
        Public delivery fields with the delegated receipt projected.
    """
    data = job.delivery.to_dict()
    if not (job.delivery.key or "").startswith(_PREFIX):
        return data
    with _db() as db:
        row = db.execute(
            """SELECT state,attempts,error,provider_id,updated FROM notification_deliveries
                            WHERE event=? AND scope='briefing'""",
            (job.delivery.key[len(_PREFIX) :],),
        ).fetchone()
    if row:
        data.update(
            status="pending" if row["state"] == "claimed" else row["state"],
            attempts=row["attempts"],
            provider_message_id=row["provider_id"],
            error=row["error"],
            updated_at=int(row["updated"] * 1000),
        )
    else:
        data["status"] = "pending"
    return data


def resolve_job(row, detail):
    """Require the original job and the same target, even across later firings.

    Args:
        row: Joined delivery.
        detail: Frozen routing decision.

    Returns:
        Original destination and pause state for a full briefing, or None for status only.
    """
    from src.scheduled_research.store import ScheduledResearchJobStore

    job = ScheduledResearchJobStore().get(row["resource"])
    if job is None or job.created_at != detail["created"] or job.status.value == "cancelled":
        raise DeliveryFailure("revoked")
    if "briefing" not in detail:
        return None
    if job.paused and job.status == JobStatus.EXPIRED:
        raise DeliveryFailure("revoked")
    b = detail["briefing"]
    target = DeliveryTarget(job.delivery_target_ref or "", "", job.delivery_channel or "", job.delivery_target or "")
    if (
        job.delivery_revision != b.get("revision", 0)
        or bind(target) != b["binding"]
        or target.ref != b["ref"]
        or job.delivery_format != b["format"]
        or job.protect_pdf != b["protected"]
    ):
        raise DeliveryFailure("revoked")
    return target, job.paused


def read_text(detail, reader):
    """Replay only the exact original briefing.

    Args:
        detail: Recorded firing.
        reader: First-turn reader.

    Returns:
        Verified briefing text.
    """
    try:
        result = reader(detail["session"])
    except (OSError, ValueError) as exc:
        # No outbound request has started. Use the bounded retry policy and
        # release the channel so a damaged session cannot block other mail.
        raise DeliveryFailure("source_unavailable") from exc
    if not result or result[0] != "completed" or sha256(result[1].encode()).hexdigest() != detail["briefing"]["digest"]:
        raise DeliveryFailure("content_changed")
    return result[1]


def active(job):
    """Protect a job edit while any of its full briefings is in flight.

    Args:
        job: Current stored job.

    Returns:
        True for either legacy sending or an independent active delivery.
    """
    if job.delivery.status == DeliveryStatus.SENDING:
        return True
    if not job.delivery_channel:
        return False
    with _db() as db:
        return bool(
            db.execute(
                """SELECT 1 FROM notification_deliveries d
              JOIN notification_events e ON e.id=d.event
              WHERE d.scope='briefing' AND d.state IN ('claimed','sending')
              AND e.resource=? AND json_extract(e.detail,'$.created')=? LIMIT 1""",
                (job.id, job.created_at),
            ).fetchone()
        )
