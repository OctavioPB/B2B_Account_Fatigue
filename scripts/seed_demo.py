"""Fill a new tenant with synthetic history, to demonstrate the analytics layer.

    python scripts/seed_demo.py --tenant demo

Nothing here is a real company or person. The script invents what people and tools
would do. harmoni does the rest: each event goes through the ingestion schemas and
the event processor (without Kafka), the Governor answers each request, and the
real jobs compute scores, pauses, recommendations and results once per simulated
day. How often accounts reply is an assumption of this file, so charts of this
data are not evidence of what harmoni achieves.

Needs the development installation: pip install -e ".[dev,ingestion,scoring]"
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import math
import random
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import fastavro

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from governor.rules import OVERRIDE_REASONS, Channel, Decision, Mode, Purpose
from governor.senders import register_sender
from governor.service import Caller, ContactRequest, Governor, GovernorError
from ingestion.kafka import topics
from ingestion.service import EventProcessor
from orchestrator.decision_log import REJECTION_REASONS
from orchestrator.models import ActionType
from pipelines.jobs import JOBS
from scripts.seed_accounts import Row, seed
from storage.config import get_storage_settings
from storage.migrate import create_tenant
from storage.tenancy import TenantDatabase, TenantDirectory, create_pool

logger = logging.getLogger("seed_demo")

_SCHEMAS = Path(__file__).resolve().parent.parent / "ingestion" / "schemas"
_AVRO = {
    topic: fastavro.schema.parse_schema(
        json.loads((_SCHEMAS / f"{stem}.avsc").read_text(encoding="utf-8"))
    )
    for topic, stem in (
        (topics.EMAIL_ENGAGEMENT.name, "email_engagement"),
        (topics.CRM_CONTACT_ACTIVITY.name, "crm_contact_activity"),
        (topics.WEB_PAGEVIEW.name, "web_pageview"),
    )
}
_JOBS_AT = time(6, tzinfo=UTC)
# Without any history, every account would get the same recommendation on the first day
_WARM_UP = timedelta(days=7)
_NAMESPACE = uuid.UUID("5b0b6a0e-3f0c-4c8e-9d0e-6d656d6f0001")

_FIRST = ("Northgate", "Alder", "Quill", "Harrow", "Tamsin", "Copperfield", "Lumen", "Brackwater",
          "Ostrea", "Fennel", "Juniper", "Stonebridge")  # fmt: skip
_SECOND = {
    "Foods": "Retail",
    "Logistics": "Logistics",
    "Health": "Healthcare",
    "Systems": "Software",
    "Capital": "Financial services",
    "Works": "Manufacturing",
}
_BANDS = {"SMB": 120, "MID_MARKET": 900, "ENTERPRISE": 6_000}
_PEOPLE = (
    ("Avery", "Lindqvist", "Chief Financial Officer"),
    ("Morgan", "Oyelaran", "VP of Operations"),
    ("Riley", "Castellane", "Director of IT"),
    ("Jordan", "Petrakis", "Procurement Manager"),
    ("Casey", "Whitlock", "Operations Analyst"),
)


@dataclass(frozen=True)
class Behaviour:
    """How an account is contacted and how it answers.

    ``reply`` is a probability per contact. The others are averages per weekday.
    """

    automation: float
    agent: float
    person: float
    reply: float
    visit: float


# Assumptions, chosen to give accounts of different kinds
_BEHAVIOURS = (
    (0.40, Behaviour(automation=0.25, agent=0.10, person=0.20, reply=0.12, visit=0.25)),
    (0.35, Behaviour(automation=0.55, agent=0.35, person=0.25, reply=0.05, visit=0.12)),
    (0.25, Behaviour(automation=2.60, agent=1.20, person=0.80, reply=0.02, visit=0.05)),
)


@dataclass(frozen=True)
class Account:
    """A synthetic company."""

    domain: str
    behaviour: Behaviour
    people: tuple[tuple[str, str, str], ...]
    has_deal: bool

    def email(self, person: tuple[str, str, str]) -> str:
        """Return the address of a person. The domain is reserved and cannot receive mail."""
        return f"{person[0]}.{person[1]}@{self.domain}".lower()


@dataclass(frozen=True)
class Senders:
    """Who contacts the accounts."""

    automation: Caller
    agent: Caller
    person: Caller


def make_accounts(count: int, rng: random.Random) -> tuple[list[Row], list[Account]]:
    """Invent companies. ``.example`` is reserved, so no domain can be real."""
    names = [(a, b) for a in _FIRST for b in _SECOND]
    if not 1 <= count <= len(names):
        raise SystemExit(f"--accounts must be between 1 and {len(names)}")
    rows: list[Row] = []
    accounts = []
    for first, second in rng.sample(names, count):
        domain = f"{first}-{second}.example".lower()
        band = rng.choice(list(_BANDS))
        employees = int(_BANDS[band] * rng.uniform(0.5, 1.8))
        rows.append((domain, f"{first} {second}", _SECOND[second], band, employees))
        [behaviour] = rng.choices(
            [b for _, b in _BEHAVIOURS], weights=[share for share, _ in _BEHAVIOURS]
        )
        people = tuple(rng.sample(_PEOPLE, rng.randint(2, len(_PEOPLE))))
        accounts.append(Account(domain, behaviour, people, rng.random() < 0.6))
    return rows, accounts


class Simulation:
    """Replays the history of one tenant, one day at a time."""

    def __init__(
        self,
        db: TenantDatabase,
        processor: EventProcessor,
        accounts: list[Account],
        senders: Senders,
        seed_value: int,
        end: datetime,
    ) -> None:
        self._db = db
        self._processor = processor
        self._governor = Governor(db)
        self._accounts = accounts
        self._senders = senders
        self._seed = seed_value
        self._end = end
        self._events = 0
        self._unsubscribed: set[str] = set()

    async def run(self, first: date, enforce_from: date) -> int:
        """Replay every day up to the end. Returns the number of events.

        Args:
            first: The first day.
            enforce_from: The day that the Governor starts to enforce the limits. Until
                then it only observes.
        """
        await _change_mode(self._db, Mode.OBSERVE, datetime.combine(first, time(0), UTC))
        for account in self._accounts:
            await self._introduce(account, datetime.combine(first, time(7), UTC))
        day = first
        while (as_of := datetime.combine(day, _JOBS_AT)) <= self._end:
            if day == enforce_from:
                await _change_mode(self._db, Mode.ENFORCE, as_of)
            resting: set[str] = set()
            if day >= first + _WARM_UP:
                await self._run_jobs(as_of)
                resting = await self._respond(as_of)
            for batch in range(0, len(self._accounts), 8):
                await asyncio.gather(
                    *(
                        self._live(account, day, account.domain in resting)
                        for account in self._accounts[batch : batch + 8]
                    )
                )
            if day.day == 1 or day == first:
                logger.info("%s: %d events", day, self._events)
            day += timedelta(days=1)
        return self._events

    def _rng(self, *parts: object) -> random.Random:
        return random.Random("/".join(map(str, (self._seed, *parts))))  # noqa: S311

    async def _run_jobs(self, as_of: datetime) -> None:
        import fakeredis

        # Redis counts real time and would keep a pause for the whole replay. The jobs
        # rebuild the locks from PostgreSQL, so each day starts with an empty one
        cache = fakeredis.FakeRedis(decode_responses=True)
        for name in ("fatigue", "intent", "nba"):
            await JOBS[name](self._db, cache, as_of)

    async def _respond(self, as_of: datetime) -> set[str]:
        """People answer the new recommendations. Returns the accounts they will leave alone."""
        resting = set()
        async with self._db.transaction() as conn:
            for row in await conn.fetch(
                "SELECT action_id, account_domain, chosen_action FROM nba_decisions "
                "WHERE decided_at = $1 ORDER BY account_domain",
                as_of,
            ):
                rng = self._rng("respond", row["account_domain"], as_of)
                shown = as_of + timedelta(minutes=rng.randint(90, 240))
                if rng.random() > 0.8 or shown > self._end:
                    continue
                await self._record(conn, row["action_id"], "SHOWN", shown)
                [kind] = rng.choices(["ACCEPTED", "CHANGED", "REJECTED", ""], [55, 10, 20, 15])
                answered = shown + timedelta(minutes=rng.randint(1, 180))
                if not kind or answered > self._end:
                    continue
                others = [a.value for a in ActionType if a.value != row["chosen_action"]]
                await self._record(
                    conn,
                    row["action_id"],
                    kind,
                    answered,
                    reason=rng.choice(REJECTION_REASONS) if kind == "REJECTED" else None,
                    changed_to=rng.choice(others) if kind == "CHANGED" else None,
                )
                if kind == "ACCEPTED" and row["chosen_action"] == ActionType.COOLDOWN.value:
                    resting.add(row["account_domain"])
        return resting

    @staticmethod
    async def _record(
        conn: Any,
        action_id: uuid.UUID,
        kind: str,
        when: datetime,
        reason: str | None = None,
        changed_to: str | None = None,
    ) -> None:
        # The application always writes the current time, so a replay writes the row itself
        await conn.execute(
            """
            INSERT INTO nba_events (action_id, event_type, reason, changed_to, actor, created_at)
            VALUES ($1, $2, $3, $4, 'demo.person', $5)
            """,
            action_id,
            kind,
            reason,
            changed_to,
            when,
        )

    async def _introduce(self, account: Account, when: datetime) -> None:
        """The CRM already knows the people and, for some accounts, a deal."""
        for person in account.people:
            await self._crm(account, person, "CONTACT_CREATED", when)
        if account.has_deal:
            await self._crm(
                account, account.people[0], "DEAL_CREATED", when,
                deal_id=f"deal-{account.domain}", deal_stage="discovery", deal_result="OPEN",
                deal_value_usd=float(self._rng("deal", account.domain).randint(20, 200) * 1000),
            )  # fmt: skip

    async def _live(self, account: Account, day: date, is_resting: bool) -> None:
        """One day of an account: visits, contacts and responses."""
        rng = self._rng(account.domain, day)
        habits = account.behaviour
        start = datetime.combine(day, time(8), UTC)
        if rng.random() < habits.visit:
            await self._visit(account, rng, start + timedelta(minutes=rng.randint(0, 600)))
        if day.weekday() >= 5:
            return
        if account.has_deal and rng.random() < 0.02:
            stage = rng.choice(("evaluation", "proposal", "negotiation"))
            await self._crm(
                account, account.people[0], "DEAL_STAGE_CHANGED", start,
                deal_id=f"deal-{account.domain}", deal_stage=stage, deal_result="OPEN",
            )  # fmt: skip

        plan: list[tuple[Caller, Channel, Purpose]] = []
        for average, caller, channel, purpose in (
            (habits.automation, self._senders.automation, Channel.EMAIL, Purpose.MARKETING),
            (habits.agent, self._senders.agent, Channel.EMAIL, Purpose.PROSPECTING),
            (habits.agent / 3, self._senders.agent, Channel.LINKEDIN, Purpose.PROSPECTING),
        ):
            plan += [(caller, channel, purpose)] * (int(average) + (rng.random() < average % 1))
        rng.shuffle(plan)
        # In order of time, because the Governor counts what happened before
        minutes = sorted(rng.sample(range(340), len(plan)))
        for minute, (caller, channel, purpose) in zip(minutes, plan, strict=True):
            when = start + timedelta(minutes=minute)
            if when > self._end:
                return
            person = rng.choice(account.people)
            # Most tools remove people who unsubscribed. The Governor stops the others
            if account.email(person) in self._unsubscribed and rng.random() < 0.95:
                continue
            request = ContactRequest(account.domain, channel, purpose, account.email(person))
            await self._ask(account, rng, person, request, caller, when)

        # People do not always ask the Governor, which is why harmoni reports bypasses
        if not is_resting and rng.random() < habits.person:
            person = rng.choice(account.people)
            when = start + timedelta(minutes=rng.randint(370, 480))
            channel = rng.choice((Channel.EMAIL, Channel.EMAIL, Channel.PHONE))
            await self._contact(account, rng, person, channel, "HUMAN", when)

    async def _ask(
        self,
        account: Account,
        rng: random.Random,
        person: tuple[str, str, str],
        request: ContactRequest,
        caller: Caller,
        when: datetime,
    ) -> None:
        """A sender asks the Governor. If the answer is no, a person sometimes overrides it."""
        answer = await self._governor.reserve(caller, request, f"{account.domain}/{when}", now=when)
        sender = "AUTOMATION" if caller is self._senders.automation else "AGENT"
        if answer["decision"] != Decision.ALLOW:
            if rng.random() >= 0.08:
                return
            sender = "HUMAN"
            try:
                await self._governor.override(
                    self._senders.person, request, rng.choice(OVERRIDE_REASONS), now=when
                )
            except GovernorError:
                return  # an absolute rule, such as an opt-out
        await self._contact(account, rng, person, request.channel, sender, when)

    async def _contact(
        self,
        account: Account,
        rng: random.Random,
        person: tuple[str, str, str],
        channel: Channel,
        sender: str,
        when: datetime,
    ) -> None:
        """Send one message and, perhaps, receive an answer."""
        after = when + timedelta(minutes=rng.randint(20, 300))
        recent = await self._recent_contacts(account, when)
        # Assumption: each contact in the last week makes a reply 8 % less likely
        replies = rng.random() < account.behaviour.reply * math.exp(-0.08 * recent)
        if channel == Channel.PHONE:
            await self._crm(account, person, "CALL_LOGGED", when, sender_type=sender)
        elif channel == Channel.LINKEDIN:
            await self._crm(account, person, "SOCIAL_MESSAGE_SENT", when, sender_type=sender)
            if replies:
                await self._crm(account, person, "SOCIAL_MESSAGE_RECEIVED", after)
            return
        else:
            message = str(self._id("message", account.domain, when, sender))
            await self._email(account, person, "SENT", when, message, sender)
            if rng.random() < 0.35:
                await self._email(account, person, "OPENED", after, message)
            if rng.random() < 0.0015 * recent:
                await self._email(account, person, "UNSUBSCRIBED", after, message)
                self._unsubscribed.add(account.email(person))
                return
            if replies:
                await self._email(account, person, "REPLIED", after, message)
        if replies and rng.random() < 0.3:
            await self._crm(account, person, "MEETING_BOOKED", after + timedelta(minutes=30))

    async def _recent_contacts(self, account: Account, when: datetime) -> int:
        async with self._db.acquire() as conn:
            return int(
                await conn.fetchval(
                    "SELECT COUNT(*) FROM fct_outreach_touch WHERE account_domain = $1 "
                    "AND direction = 'OUTBOUND' AND occurred_at > $2 AND occurred_at < $3",
                    account.domain,
                    when - timedelta(days=7),
                    when,
                )
            )

    def _id(self, *parts: object) -> uuid.UUID:
        return uuid.uuid5(_NAMESPACE, "/".join(map(str, (self._seed, *parts))))

    async def _email(
        self,
        account: Account,
        person: tuple[str, str, str],
        kind: str,
        when: datetime,
        message: str,
        sender: str | None = None,
    ) -> None:
        await self._send(
            topics.EMAIL_ENGAGEMENT.name,
            account,
            when,
            contact_email=account.email(person),
            engagement_type=kind,
            message_id=message,
            is_negative=kind == "UNSUBSCRIBED",
            sender_type=sender,
            sender_system="DEMO" if sender else None,
        )

    async def _crm(
        self,
        account: Account,
        person: tuple[str, str, str],
        kind: str,
        when: datetime,
        **fields: Any,
    ) -> None:
        first, last, title = person
        await self._send(
            topics.CRM_CONTACT_ACTIVITY.name,
            account,
            when,
            contact_email=account.email(person),
            crm_contact_id=str(self._id("contact", account.email(person))),
            crm_source="CUSTOM",
            activity_type=kind,
            contact_first_name=first,
            contact_last_name=last,
            contact_title=title,
            raw_payload={},
            **fields,
        )

    async def _visit(self, account: Account, rng: random.Random, when: datetime) -> None:
        page = rng.choice(("PRICING", "PRODUCT", "BLOG", "DOCS", "CASE_STUDY"))
        await self._send(
            topics.WEB_PAGEVIEW.name,
            account,
            when,
            contact_email=account.email(rng.choice(account.people)),
            session_id=str(self._id("session", account.domain, when)),
            page_url=f"https://harmoni.example/{page.lower()}",
            page_category=page,
            time_on_page_seconds=rng.randint(10, 300),
        )

    async def _send(self, topic: str, account: Account, when: datetime, **fields: Any) -> None:
        if when > self._end:
            return
        kind = fields.get("engagement_type") or fields.get("activity_type") or "visit"
        source = (fields.get("contact_email"), fields.get("message_id"), kind)
        event = {
            "event_id": str(self._id(topic, account.domain, *source, when)),
            "account_domain": account.domain,
            "tenant_id": self._db.tenant.id,
            "occurred_at": when,
            "ingested_at": when,
            **fields,
        }
        # Encoded and decoded as Kafka would, so an invalid event fails here
        buffer = io.BytesIO()
        fastavro.schemaless_writer(buffer, _AVRO[topic], event)
        buffer.seek(0)
        decoded: Any = fastavro.schemaless_reader(buffer, _AVRO[topic], None)
        outcome = await self._processor.process(topic, decoded)
        if outcome != "stored":
            raise RuntimeError(f"A synthetic event was not stored: {outcome}")
        self._events += 1


async def _change_mode(db: TenantDatabase, mode: Mode, when: datetime) -> None:
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO governor_mode_changes (mode, changed_by, created_at) "
            "VALUES ($1, 'demo.person', $2)",
            mode.value,
            when,
        )


async def _prepare(db: TenantDatabase, first: date) -> Senders:
    """Register the senders."""
    start = datetime.combine(first, time(0), UTC)
    callers = []
    async with db.transaction() as conn:
        for name, kind, channels, purposes in (
            ("Demo sequences", "AUTOMATION", [Channel.EMAIL], [Purpose.MARKETING]),
            ("Demo agent", "AGENT", [Channel.EMAIL, Channel.LINKEDIN], [Purpose.PROSPECTING]),
        ):
            sender = await register_sender(
                conn, name, kind, channels, purposes, None, 600, "demo.person"
            )
            if sender is None:
                raise SystemExit(f"The sender {name!r} already exists")
            callers.append(Caller(name, str(sender["id"]), sender["credential_version"]))
        await conn.execute("UPDATE governor_senders SET created_at = $1", start)
    person = Caller("demo.person", user_id=str(uuid.uuid5(_NAMESPACE, "person")))
    return Senders(callers[0], callers[1], person)


async def seed_demo(
    dsn: str, slug: str, accounts: int, days: int, seed_value: int, end: datetime
) -> int:
    """Create the tenant and its history. Returns the number of events.

    Raises:
        SystemExit: If the tenant already has accounts. Nothing is deleted or mixed.
    """
    await asyncio.to_thread(create_tenant, dsn, slug, "Synthetic demonstration")
    rows, companies = make_accounts(accounts, random.Random(seed_value))  # noqa: S311
    first = (end - timedelta(days=days)).date()
    pool: asyncpg.Pool = await create_pool(dsn, min_size=0, max_size=10)
    try:
        directory = TenantDirectory(pool)
        tenant = await directory.by_slug(slug)
        if tenant is None:
            raise SystemExit(f"The tenant {slug!r} is not active")
        db = directory.database(tenant)
        async with db.acquire() as conn:
            if await conn.fetchval("SELECT EXISTS (SELECT 1 FROM accounts)"):
                raise SystemExit(f"The tenant {slug!r} already has data. Use another name")
        await seed(slug, rows, dsn)
        senders = await _prepare(db, first)
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE accounts SET created_at = $1", datetime.combine(first, time(0), UTC)
            )
        simulation = Simulation(db, EventProcessor(directory), companies, senders, seed_value, end)
        return await simulation.run(first, first + timedelta(days=days // 2))
    finally:
        await pool.close()


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", default="demo", help="Slug of a new tenant")
    parser.add_argument("--accounts", type=int, default=48)
    parser.add_argument("--days", type=int, default=150)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    logger.setLevel(logging.INFO)
    # Expected every day, because each one starts with an empty Redis
    logging.getLogger("pipelines.transforms.pauses").setLevel(logging.ERROR)

    events = asyncio.run(
        seed_demo(
            get_storage_settings().database_url,
            args.tenant,
            args.accounts,
            args.days,
            args.seed,
            datetime.now(UTC),
        )
    )
    logger.info("Done: %d events in tenant %s", events, args.tenant)


if __name__ == "__main__":
    main()
