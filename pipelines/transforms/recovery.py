"""Contact load of every account: read contacts, forecast, store and set pause lengths."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from ingestion.writers import MEANINGFUL_TYPES
from pipelines.transforms.accounts import SEGMENT_BY_ARR_BAND, AccountRow, fetch_active_accounts
from scoring.fatigue.engine import FatigueScoreEngine
from scoring.models import FatigueSeverity, OutreachDaySummary
from scoring.playbook import LIMITS, Playbook, load_playbook
from scoring.recovery.evaluate import OUTCOME_DAYS
from scoring.recovery.learn import Observations, as_array
from scoring.recovery.model import (
    GRID,
    MEMORY_DAYS,
    Contact,
    Forecast,
    RecoveryModel,
    contact_units,
    relative_load,
)
from scoring.registry import active

#: The same limits as for the pause lengths in a playbook
_PAUSE_LIMITS = {
    FatigueSeverity.HIGH: LIMITS["pause_days.high"],
    FatigueSeverity.CRITICAL: LIMITS["pause_days.critical"],
}
#: First and last day of the curve that people see, from today
CURVE_DAYS = (-30, 45)
_SCORE_WINDOW = timedelta(days=60)
_OPT_OUTS = ("UNSUBSCRIBED", "SPAM_REPORTED")

_LOAD_SQL = """
    SELECT account_id::text AS account_id, channel, touch_type, direction, occurred_at
    FROM fct_outreach_touch
    WHERE occurred_at > $1 AND occurred_at <= $2
      AND ((direction = 'OUTBOUND' AND channel <> 'MEETING')
           OR touch_type IN ('UNSUBSCRIBED', 'SPAM_REPORTED'))
      AND ($3::uuid IS NULL OR account_id = $3::uuid)
    ORDER BY occurred_at
"""


async def fetch_contacts(
    conn: Any, as_of: datetime, segments: dict[str, str], account_id: str | None = None
) -> dict[str, list[Contact]]:
    """Return what added load to each account, oldest first."""
    contacts: dict[str, list[Contact]] = {}
    since = as_of - timedelta(days=MEMORY_DAYS)
    for r in await conn.fetch(_LOAD_SQL, since, as_of, account_id):
        segment = segments.get(r["account_id"], "DEFAULT")
        outbound = r["direction"] == "OUTBOUND"
        units = contact_units(r["channel"], r["touch_type"], outbound, segment)
        contacts.setdefault(r["account_id"], []).append(Contact(r["occurred_at"], units))
    return contacts


async def load_model(conn: Any) -> tuple[RecoveryModel, bool]:
    """Return the model to show, and whether it sets the length of pauses.

    Only a version that passed its acceptance test can be active. Without one, the built-in
    model is shown and the fixed lengths of the playbook stay in use.
    """
    stored = await active(conn, "RECOVERY")
    if stored is None:
        return RecoveryModel.built_in(), False
    return RecoveryModel.from_dict(stored.label, stored.parameters), True


def pause_seconds(forecast: Forecast, severity: FatigueSeverity, as_of: datetime) -> int:
    """Return the length of a pause until the expected date, within the fixed limits."""
    limits = _PAUSE_LIMITS[severity]
    days = (forecast.ready_at - as_of).total_seconds() / 86_400
    return int(min(max(days, limits["min"]), limits["max"]) * 86_400)


async def run_recovery(
    conn: Any, accounts: list[AccountRow], playbook: Playbook, as_of: datetime
) -> dict[str, Forecast]:
    """Forecast every account and store the result.

    Returns:
        The forecasts by account if the model may set pause lengths, otherwise nothing.
    """
    model, decides = await load_model(conn)
    segments = {a.account_id: a.segment for a in accounts}
    contacts = await fetch_contacts(conn, as_of, segments)
    ready = playbook.fatigue_thresholds.medium
    forecasts = {
        key: model.forecast(contacts.get(key, []), as_of, segment, ready, key)
        for key, segment in segments.items()
    }
    await conn.executemany(
        """
        INSERT INTO account_load_state (account_id, computed_at, level, level_low, level_high,
                                        half_life_days, ready_at, ready_low, ready_high,
                                        model_version)
        VALUES ($1::uuid, $2, $3::float8::numeric, $4::float8::numeric, $5::float8::numeric,
                $6::float8::numeric, $7, $8, $9, $10)
        ON CONFLICT (account_id, computed_at) DO NOTHING
        """,
        [
            (key, as_of, f.level, f.level_low, f.level_high, f.half_life_days)
            + (f.ready_at, f.ready_low, f.ready_high, model.version)
            for key, f in forecasts.items()
        ],
    )
    return forecasts if decides else {}


@dataclass(frozen=True)
class AccountRecovery:
    """The forecast of one account, computed from the contacts known now."""

    model_version: str
    sets_pauses: bool
    is_learned: bool
    ready_level: float
    current: Forecast
    curve: list[dict[str, Any]]
    #: The level at the last planned contact without the plan, and with it
    without_plan: Forecast | None = None
    with_plan: Forecast | None = None


async def account_recovery(
    conn: Any,
    account_id: str,
    arr_band: str | None,
    now: datetime,
    planned: Sequence[tuple[datetime, str]] = (),
) -> AccountRecovery:
    """Forecast one account, and optionally what planned contacts would change.

    Args:
        conn: A connection to the tenant's data.
        account_id: The account.
        arr_band: Its size as stored in the account.
        now: The current time.
        planned: Time and channel of contacts that are being considered. Nothing is stored.
    """
    segment = SEGMENT_BY_ARR_BAND.get(arr_band or "", "DEFAULT")
    model, decides = await load_model(conn)
    contacts = (await fetch_contacts(conn, now, {account_id: segment}, account_id)).get(
        account_id, []
    )
    ready = (await load_playbook(conn)).playbook.fatigue_thresholds.medium
    plan = [Contact(at, contact_units(ch, "EMAIL_SENT", True, segment)) for at, ch in planned]
    days = [now + timedelta(days=d) for d in range(CURVE_DAYS[0], CURVE_DAYS[1] + 1)]
    points = model.curve([*contacts, *plan], days, segment, account_id)
    last = max((c.at for c in plan), default=now)
    return AccountRecovery(
        model_version=model.version,
        sets_pauses=decides,
        is_learned=account_id in model.accounts,
        ready_level=ready,
        current=model.forecast(contacts, now, segment, ready, account_id),
        curve=[
            {"at": day, "level": mid, "low": low, "high": high}
            for day, (mid, low, high) in zip(days, points, strict=True)
        ],
        without_plan=model.forecast(contacts, last, segment, ready, account_id) if plan else None,
        with_plan=model.forecast(contacts, now, segment, ready, account_id, plan) if plan else None,
    )


@dataclass
class _Day:
    """The events of one account on one day."""

    first_contact: datetime | None = None
    summaries: dict[tuple[str, str], OutreachDaySummary] = field(default_factory=dict)


async def fetch_observations(conn: Any, as_of: datetime) -> Observations:
    """Return one row per account and day with a contact, with what followed it.

    The first 60 days of the tenant's history are left out, because the load before them is
    not known, and so are the last 7, because their outcome is not known yet.
    """
    accounts = await fetch_active_accounts(conn)
    engine = FatigueScoreEngine(playbook=(await load_playbook(conn)).playbook)
    by_id = {a.account_id: a for a in accounts}
    events: dict[str, list[Any]] = {}
    start = None
    for r in await conn.fetch(
        """
        SELECT account_id::text AS account_id, COALESCE(member_id::text, 'unknown') AS member_id,
               channel, direction, touch_type, is_probable_machine, occurred_at
        FROM fct_outreach_touch WHERE occurred_at <= $1 ORDER BY occurred_at
        """,
        as_of,
    ):
        start = start or r["occurred_at"]
        if r["account_id"] in by_id:
            events.setdefault(r["account_id"], []).append(r)

    rows: list[tuple[Any, ...]] = []
    if start:
        first, last = start + _SCORE_WINDOW, as_of - timedelta(days=OUTCOME_DAYS)
        for key, history in events.items():
            rows += _observe(by_id[key], history, engine, first, last, start)
    columns = list(zip(*rows, strict=True)) if rows else [()] * 7
    return Observations(
        account=as_array(columns[0]),
        segment=as_array(columns[1]),
        day=np.array(columns[2], dtype=float),
        load=np.array(columns[3], dtype=float).reshape(len(rows), len(GRID)),
        score=np.array(columns[4], dtype=float),
        replied=np.array(columns[5], dtype=bool),
        opted_out=np.array(columns[6], dtype=bool),
    )


def _observe(
    account: AccountRow,
    history: list[Any],
    engine: FatigueScoreEngine,
    first: datetime,
    last: datetime,
    start: datetime,
) -> list[tuple[Any, ...]]:
    days: dict[datetime, _Day] = {}
    contacts: list[Contact] = []
    for e in history:
        date = e["occurred_at"].replace(hour=0, minute=0, second=0, microsecond=0)
        day = days.setdefault(date, _Day())
        outbound = e["direction"] == "OUTBOUND"
        kind = e["touch_type"]
        if units := contact_units(e["channel"], kind, outbound, account.segment):
            contacts.append(Contact(e["occurred_at"], units))
            if outbound:
                day.first_contact = day.first_contact or e["occurred_at"]
        _count(day, date, e, outbound, kind)

    replies = [e["occurred_at"] for e in history if e["touch_type"] in MEANINGFUL_TYPES]
    opt_outs = [e["occurred_at"] for e in history if e["touch_type"] in _OPT_OUTS]
    horizon = timedelta(days=OUTCOME_DAYS)
    rows = []
    for date, day in days.items():
        at = day.first_contact
        if at is None or not first <= at <= last:
            continue
        window = [
            s
            for d, other in days.items()
            if date - _SCORE_WINDOW <= d < date
            for s in other.summaries.values()
        ]
        score = engine.compute(
            account.account_id,
            account.domain,
            window,
            account.segment,
            date,
            account.committee_size,
        )
        rows.append(
            (
                account.account_id,
                account.segment,
                (at - start).total_seconds() / 86_400,
                relative_load([c for c in contacts if c.at < at], at, account.segment),
                score.score,
                any(at < r <= at + horizon for r in replies),
                any(at < o <= at + horizon for o in opt_outs),
            )
        )
    return rows


def _count(day: _Day, date: datetime, event: Any, outbound: bool, kind: str) -> None:
    """Add an event to the daily summary, by the same rules as the fatigue job."""
    s = day.summaries.setdefault(
        (event["member_id"], event["channel"]),
        OutreachDaySummary(date, event["member_id"], event["channel"], 0, 0, 0, 0, 0, 0, 0, 0),
    )
    by_person = not event["is_probable_machine"]
    s.sent_count += outbound
    s.opened_count += kind == "EMAIL_OPENED" and by_person
    s.clicked_count += (
        kind in ("EMAIL_CLICKED", "WEBINAR_REGISTERED", "WEBINAR_ATTENDED") and by_person
    )
    s.replied_count += kind in MEANINGFUL_TYPES
    s.meaningful_reply_count += kind in MEANINGFUL_TYPES
    s.bounced_count += kind == "BOUNCED"
    s.unsubscribed_count += kind == "UNSUBSCRIBED"
    s.spam_reported_count += kind == "SPAM_REPORTED"
