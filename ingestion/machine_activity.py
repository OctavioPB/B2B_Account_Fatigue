"""Rules that recognize automated email activity.

Security scanners and privacy proxies open messages and follow links before a
person does. Counting that as engagement hides fatigue and inflates intent.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

# A person needs longer than this to receive, open and click a message.
FAST_CLICK = timedelta(seconds=10)
# Following this many different links within the window means a scanner.
LINK_SWEEP_COUNT = 3
LINK_SWEEP_WINDOW = timedelta(seconds=10)

_SCANNER_AGENTS = ("barracuda", "proofpoint", "mimecast", "headless", "spider", "crawler", "bot/")


@dataclass(frozen=True)
class Click:
    """An earlier click by the same contact in the same message."""

    event_id: str
    url: str | None
    occurred_at: datetime


@dataclass(frozen=True)
class MachineVerdict:
    """Why an event is automated, and which earlier events are part of it."""

    reason: str
    related_event_ids: tuple[str, ...] = ()


def detect_machine_activity(
    *,
    engagement_type: str,
    occurred_at: datetime,
    provider_flag: bool = False,
    user_agent: str | None = None,
    url: str | None = None,
    delivered_at: datetime | None = None,
    earlier_clicks: Sequence[Click] = (),
) -> MachineVerdict | None:
    """Return why an open or click is probably automated, or None.

    Replies and opt-outs are never treated as automated, because ignoring a real
    one costs more than counting a false one.

    Args:
        engagement_type: Canonical type, such as OPENED or CLICKED.
        occurred_at: Time of the event.
        provider_flag: True if the email provider reported it as automated.
        user_agent: Client that opened or clicked, if known.
        url: Link that was followed.
        delivered_at: When the message was sent or delivered, if known.
        earlier_clicks: Other clicks by this contact in this message.
    """
    if engagement_type not in ("OPENED", "CLICKED"):
        return None
    if provider_flag:
        return MachineVerdict("provider_flag")
    agent = (user_agent or "").lower()
    if any(name in agent for name in _SCANNER_AGENTS):
        return MachineVerdict("scanner_user_agent")
    if engagement_type == "OPENED":
        return None

    sweep = [c for c in earlier_clicks if abs(occurred_at - c.occurred_at) <= LINK_SWEEP_WINDOW]
    if len({url, *(c.url for c in sweep)} - {None}) >= LINK_SWEEP_COUNT:
        return MachineVerdict("link_sweep", tuple(c.event_id for c in sweep))
    if delivered_at is not None and timedelta(0) <= occurred_at - delivered_at < FAST_CLICK:
        return MachineVerdict("fast_click")
    return None
