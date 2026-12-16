"""Opaque, channel-agnostic scheduled-delivery target registry."""

from __future__ import annotations

import re
from dataclasses import dataclass

from src.config.loader import load_agent_config
from src.config.schema import ChannelsConfig

_SAFE_REF = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


@dataclass(frozen=True)
class DeliveryTarget:
    ref: str
    label: str
    channel: str
    target: str
    send_only: bool = False

    def public_dict(self) -> dict[str, str]:
        return {"ref": self.ref, "label": self.label, "channel": self.channel}


def list_delivery_targets(*, channels: ChannelsConfig | None = None) -> list[DeliveryTarget]:
    """Load enabled operator targets without exposing raw provider ids."""
    configured = (channels if channels is not None else load_agent_config().channels).delivery_targets
    targets: list[DeliveryTarget] = []
    for ref, item in configured.items():
        if not _SAFE_REF.fullmatch(ref) or not item.enabled:
            continue
        targets.append(
            DeliveryTarget(
                ref=ref,
                label=item.label,
                channel=item.channel,
                target=item.target,
                send_only=item.send_only,
            )
        )
    return sorted(targets, key=lambda item: (item.channel, item.label, item.ref))


def resolve_delivery_target(ref: str, *, channels: ChannelsConfig | None = None) -> DeliveryTarget:
    """Resolve an opaque ref or raise a user-facing validation error."""
    for target in list_delivery_targets(channels=channels):
        if target.ref == ref:
            return target
    raise ValueError(f"unknown or disabled delivery target ref {ref!r}")
