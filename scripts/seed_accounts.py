"""Add a customer's target accounts from a CSV file.

    python scripts/seed_accounts.py --tenant acme --csv accounts.csv

Columns: domain (required), display_name, industry, arr_band, employee_count.
Existing accounts keep their values where the file has none.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from identity.models import ArrBand
from identity.resolver import is_valid_domain
from storage.config import get_storage_settings
from storage.tenancy import TenantDirectory, create_pool

_BANDS = {band.value for band in ArrBand}

Row = tuple[str, str | None, str | None, str | None, int | None]


def read_rows(path: Path) -> list[Row]:
    """Read and check the file. Reports every problem at once."""
    rows: dict[str, Row] = {}
    problems = []
    with path.open(encoding="utf-8-sig", newline="") as file:
        for number, raw in enumerate(csv.DictReader(file), start=2):
            record = {k: (v or "").strip() for k, v in raw.items() if k}
            domain = record.get("domain", "").lower()
            band = record.get("arr_band", "").upper() or None
            employees = record.get("employee_count", "")
            if not is_valid_domain(domain):
                problems.append(f"line {number}: invalid domain {domain!r}")
            elif band is not None and band not in _BANDS:
                problems.append(f"line {number}: arr_band must be one of {sorted(_BANDS)}")
            elif employees and not employees.isdigit():
                problems.append(f"line {number}: employee_count must be a number")
            else:
                rows[domain] = (
                    domain,
                    record.get("display_name") or None,
                    record.get("industry") or None,
                    band,
                    int(employees) if employees else None,
                )
    if problems:
        raise SystemExit("\n".join(problems))
    return list(rows.values())


async def seed(slug: str, rows: list[Row], dsn: str) -> int:
    """Store the accounts in the tenant's schema. Returns how many."""
    pool = await create_pool(dsn, min_size=0, max_size=1)
    try:
        directory = TenantDirectory(pool)
        tenant = await directory.by_slug(slug)
        if tenant is None:
            raise SystemExit(f"Unknown or inactive tenant: {slug}")
        async with directory.database(tenant).transaction() as conn:
            await conn.executemany(
                """
                INSERT INTO accounts (domain, name, industry, arr_band, employee_count)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (domain) DO UPDATE SET
                    name = COALESCE(EXCLUDED.name, accounts.name),
                    industry = COALESCE(EXCLUDED.industry, accounts.industry),
                    arr_band = COALESCE(EXCLUDED.arr_band, accounts.arr_band),
                    employee_count = COALESCE(EXCLUDED.employee_count, accounts.employee_count)
                """,
                rows,
            )
    finally:
        await pool.close()
    return len(rows)


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True, help="Tenant slug")
    parser.add_argument("--csv", required=True, type=Path)
    args = parser.parse_args()
    count = asyncio.run(seed(args.tenant, read_rows(args.csv), get_storage_settings().database_url))
    print(f"{count} accounts stored")


if __name__ == "__main__":
    main()
