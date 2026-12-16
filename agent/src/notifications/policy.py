"""Deterministic routing, with explicit operator consent and no model calls."""

from datetime import datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.channels.delivery import DIRECT, valid_address
from src.channels.targets import DeliveryTarget, resolve_delivery_target
from src.notifications.contracts import identity

CATEGORIES = ("research", "attention", "settlement")
LOCALES = ("en", "zh-CN", "ja", "ko", "ar", "es", "de", "pt-BR", "id", "fa", "tr")


class Rule(BaseModel):
    """One category or task override. Empty destinations disable outbound delivery."""

    model_config = ConfigDict(extra="forbid")
    scope: str = Field(
        pattern=r"^(research|attention|settlement|(inbox|paper|shadow|scheduled|desk|duplex):[A-Za-z0-9_.:-]{1,160})$"
    )
    targets: list[str] = Field(default_factory=list, max_length=16)
    mode: Literal["instant", "daily", "off", "inherit"] = "instant"
    timezone: str = Field(default="UTC", max_length=100)
    hour: int = Field(default=8, ge=0, le=23)
    language: str = "en"

    @model_validator(mode="after")
    def _validate(self):
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Invalid timezone") from exc
        if self.language not in LOCALES or self.mode == "inherit" and self.scope in CATEGORIES:
            raise ValueError("Invalid notification preference")
        if bool(self.targets) != (self.mode in ("instant", "daily")) or len(set(self.targets)) != len(self.targets):
            raise ValueError("Choose distinct enabled targets or disable delivery")
        return self


def recipient_key(target: DeliveryTarget) -> tuple[str, str]:
    """Compare recipients without changing persisted authorization fingerprints.

    Args:
        target: Resolved operator target.

    Returns:
        Channel and delivery address, preserving the case of the email local part.
    """
    address = target.target
    if target.channel == "email":
        local, sep, domain = address.rpartition("@")
        address = local + sep + domain.lower()
    return target.channel, address


def bind(target: DeliveryTarget) -> str:
    """Fingerprint a private destination.

    Args:
        target: Resolved operator target.

    Returns:
        Canonical destination key, independent of label and alias.
    """
    return identity(target.channel, target.target)


def resolve(ref: str) -> DeliveryTarget:
    """Resolve a supported configured destination.

    Args:
        ref: Opaque operator reference.

    Returns:
        Validated notification target.

    Raises:
        ValueError: Disabled, unknown or unsupported destination.
    """
    target = resolve_delivery_target(ref)
    if target.channel not in DIRECT | {"feishu"} or not valid_address(target.channel, target.target):
        raise ValueError("Unsupported notification destination")
    return target


def category(kind):
    """Map the adjudicated result to its preference category.

    Args:
        kind: Terminal or review event.

    Returns:
        One category key.
    """
    if kind in {"completed", "partial"}:
        return "research"
    return "settlement" if kind == "settled" else "attention"


def deadline(occurred, spec):
    """Calculate a daily batch boundary in the subscriber's timezone.

    Args:
        occurred: Source event epoch in seconds.
        spec: Stored rule.

    Returns:
        First delivery time at or after the event.
    """
    if spec["mode"] != "daily":
        return occurred
    zone = ZoneInfo(spec["timezone"])
    local = datetime.fromtimestamp(occurred, zone)
    cut = datetime.combine(local.date(), time(spec["hour"]), zone)
    if cut.timestamp() < occurred:
        cut += timedelta(days=1)
    return cut.timestamp()
