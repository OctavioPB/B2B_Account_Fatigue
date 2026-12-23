"""Issue an API token for a system, such as a partner integration.

    python scripts/issue_jwt.py --tenant acme --role seller --days 30

People sign in with their own account instead. Create one with create_user.py.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.config import get_settings
from storage.tenancy import TenantDirectory, create_pool


async def issue(slug: str, role: str, days: int) -> str:
    """Return a signed token for an active tenant."""
    settings = get_settings()
    pool = await create_pool(settings.database_url, min_size=0, max_size=1)
    try:
        tenant = await TenantDirectory(pool).by_slug(slug)
    finally:
        await pool.close()
    if tenant is None:
        raise SystemExit(f"Unknown or inactive tenant: {slug}")
    now = datetime.now(UTC)
    claims = {"sub": tenant.id, "role": role, "iat": now, "exp": now + timedelta(days=days)}
    return jwt.encode(claims, settings.api_secret_key, algorithm=settings.jwt_algorithm)


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True, help="Tenant slug")
    parser.add_argument("--role", choices=["viewer", "seller", "revops"], default="viewer")
    parser.add_argument("--days", type=int, choices=range(1, 366), default=30, metavar="1-365")
    args = parser.parse_args()
    print(asyncio.run(issue(args.tenant, args.role, args.days)))


if __name__ == "__main__":
    main()
