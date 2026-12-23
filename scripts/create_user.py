"""Add a person to a tenant, for example its first administrator.

    python scripts/create_user.py --tenant acme --email ana@acme.com --name "Ana" --role admin

Prints a link where the person sets a password. It works once, for 7 days.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from storage.config import get_storage_settings
from storage.tenancy import TenantDirectory, create_pool
from storage.users import ROLES, UserExistsError, UserRepository


async def create(slug: str, email: str, name: str, role: str) -> str:
    """Create the user and return the one-time token."""
    pool = await create_pool(get_storage_settings().database_url, min_size=0, max_size=1)
    try:
        tenant = await TenantDirectory(pool).by_slug(slug)
        if tenant is None:
            raise SystemExit(f"Unknown or inactive tenant: {slug}")
        try:
            _, token = await UserRepository(pool).create(tenant.id, email, name, role)
        except UserExistsError as exc:
            raise SystemExit(str(exc)) from exc
        return token
    finally:
        await pool.close()


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True, help="Tenant slug")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--role", choices=ROLES, default="viewer")
    parser.add_argument("--dashboard", default="http://localhost:3000", help="Dashboard address")
    args = parser.parse_args()
    token = asyncio.run(create(args.tenant, args.email, args.name, args.role))
    print(f"{args.dashboard}/set-password#{token}")


if __name__ == "__main__":
    main()
