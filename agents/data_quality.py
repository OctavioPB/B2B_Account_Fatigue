"""Data Quality: why signals stopped or an import failed, and what corrects it.

Fixed rules, no model: the causes are few and known, and the answer must be exact.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from agents.evidence import Evidence, Item
from agents.proposals import FixContent, Kind, Proposal
from agents.runs import Run
from storage.tenancy import TenantDatabase

WORKFLOW = "DATA_QUALITY"
VERSION = "data-quality-1"
_WEEK = timedelta(days=7)
#: Below this weekly average, a quiet week is normal
_MIN_WEEKLY = 20
_DROP = 0.5
_MARKETING = "marketing_emails"
_TABLES = {
    "email": "raw_email_engagements",
    "web": "raw_web_pageviews",
    "webinar": "raw_webinar_attendances",
    "crm": "raw_crm_contact_activities",
}
_IMPORTED = ("crm", "email")


async def find(
    db: TenantDatabase, now: datetime | None = None
) -> tuple[dict[str, Any], list[str], Evidence]:
    """Return the findings, the object types to import again, and the evidence."""
    now = now or datetime.now(UTC)
    items: list[Item] = []
    findings: list[dict[str, Any]] = []

    def _add(text: str, at: datetime, source: str) -> str:
        items.append(Item(f"E{len(items) + 1}", text, at.date().isoformat(), source, []))
        return items[-1].id

    async with db.transaction() as conn:
        await conn.execute("SET TRANSACTION READ ONLY")
        imports = await conn.fetch(
            "SELECT object_type, status, error, updated_at FROM import_progress "
            "WHERE source = 'HUBSPOT' ORDER BY object_type"
        )
        counts = {}
        for source, table in _TABLES.items():
            counts[source] = await conn.fetchrow(
                f"""
                SELECT COUNT(*) FILTER (WHERE occurred_at > $1::timestamptz - $2::interval) AS week,
                       COUNT(*) FILTER (WHERE occurred_at <= $1::timestamptz - $2::interval) / 4.0
                           AS before,
                       MAX(occurred_at) AS last
                FROM {table}
                WHERE occurred_at > $1::timestamptz - 5 * $2::interval AND occurred_at <= $1
                """,  # noqa: S608
                now,
                _WEEK,
            )
        pending = await conn.fetchval(
            "SELECT COUNT(*) FROM resolution_quarantine WHERE status = 'PENDING' "
            "AND created_at > $1::timestamptz - $2::interval",
            now,
            _WEEK,
        )

    failed = [r for r in imports if r["status"] == "FAILED" and r["object_type"] != _MARKETING]
    for row in failed:
        name = row["object_type"].replace("_", " ")
        ref = _add(f"HubSpot import of {name} failed: {row['error']}", row["updated_at"], "imports")
        findings.append(
            {"code": "IMPORT_FAILED", "source": name, "fix": "IMPORT_AGAIN", "evidence": [ref]}
        )
    if any(r["object_type"] == _MARKETING and r["status"] == "FAILED" for r in imports):
        ref = _add("HubSpot did not allow reading marketing emails", now, "imports")
        findings.append(
            {"code": "NO_PERMISSION", "source": "email", "fix": "RECONNECT", "evidence": [ref]}
        )

    regular = {s: c for s, c in counts.items() if c["before"] >= _MIN_WEEKLY}
    drops = {s: c for s, c in regular.items() if c["week"] < float(c["before"]) * _DROP}
    # Every source at once points to the common path, not to one source
    is_common = len(drops) > 1 and len(drops) == len(regular)
    for source, count in drops.items():
        text = (
            f"Signals from {source}: {count['week']} in the last 7 days, "
            f"{float(count['before']):.0f} per week in the 4 weeks before"
        )
        ref = _add(text, count["last"] or now, _TABLES[source])
        has_failed_import = bool(failed) and source in _IMPORTED
        fix = "CHECK_INGESTION" if is_common else "CHECK_SOURCE"
        if has_failed_import or (source in _IMPORTED and imports and not is_common):
            fix = "IMPORT_AGAIN"
        code = "STOPPED" if count["week"] == 0 else "DROPPED"
        findings.append({"code": code, "source": source, "fix": fix, "evidence": [ref]})

    total = sum(c["week"] for c in counts.values()) + pending
    if pending >= _MIN_WEEKLY and pending / total > 0.1:
        text = f"{pending} of {total} signals in 7 days could not be assigned to a company"
        ref = _add(text, now, "resolution_quarantine")
        findings.append(
            {"code": "UNASSIGNED", "source": "all", "fix": "REVIEW_ALIASES", "evidence": [ref]}
        )

    again = [r["object_type"] for r in failed]
    if not again and any(f["fix"] == "IMPORT_AGAIN" for f in findings):
        again = [r["object_type"] for r in imports if r["object_type"] != _MARKETING]
    status = "problems" if findings else "ok"
    output = {"status": status, "findings": findings}
    return output, again, Evidence(now.isoformat(), items, [])


async def execute(run: Run, db: TenantDatabase) -> dict[str, Any]:
    """Run the workflow."""

    async def _collect() -> dict[str, Any]:
        output, again, evidence = await find(db)
        return {**evidence.to_dict(), "output": output, "again": again}

    found = await run.do("collect", _collect)
    if found["again"]:
        content = FixContent(fix="IMPORT_AGAIN", object_types=found["again"])
        run.proposals.append(Proposal(Kind.DATA_FIX, content))
    return dict(found["output"])
