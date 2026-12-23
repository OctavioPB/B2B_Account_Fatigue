"""Shows, activates and rolls back the learned models of a tenant.

    python -m pipelines.models list --tenant acme
    python -m pipelines.models activate RECOVERY 3 --tenant acme --actor "Ana" --note "..."
    python -m pipelines.models rollback RECOVERY --tenant acme --actor "Ana" --note "..."

``python -m pipelines.jobs learn --tenant acme`` trains new versions.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any

from scoring import registry
from storage.config import get_storage_settings
from storage.tenancy import TenantDatabase, TenantDirectory, create_pool


async def run(db: TenantDatabase, args: argparse.Namespace) -> Any:
    """Carry out a command and return what to print."""
    async with db.transaction() as conn:
        if args.command == "activate":
            await registry.activate(conn, args.model, args.version, args.actor, args.note)
        elif args.command == "rollback":
            await registry.rollback(conn, args.model, args.actor, args.note)
        drift = await conn.fetch(
            "SELECT DISTINCT ON (model) model, version, computed_at, highest "
            "FROM model_drift ORDER BY model, computed_at DESC"
        )
        return {
            "versions": await registry.history(conn),
            "drift": [dict(r) for r in drift],
        }


async def _main(args: argparse.Namespace) -> Any:
    pool = await create_pool(get_storage_settings().database_url, min_size=0, max_size=1)
    try:
        directory = TenantDirectory(pool)
        tenant = await directory.by_slug(args.tenant)
        if tenant is None:
            raise SystemExit(f"Unknown or inactive tenant: {args.tenant}")
        return await run(directory.database(tenant), args)
    except registry.RegistryError as exc:
        raise SystemExit(str(exc)) from exc
    finally:
        await pool.close()


def parser() -> argparse.ArgumentParser:
    """Return the command-line options."""
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    for name in ("list", "activate", "rollback"):
        command = commands.add_parser(name)
        command.add_argument("--tenant", required=True)
        if name == "list":
            continue
        command.add_argument("model", choices=registry.MODELS)
        if name == "activate":
            command.add_argument("version", type=int, help="0 is the built-in model")
        command.add_argument("--actor", required=True, help="Who decides")
        command.add_argument("--note", required=True, help="Why")
    return result


def main() -> None:
    """Command-line entry point."""
    print(json.dumps(asyncio.run(_main(parser().parse_args())), indent=2, default=str))


if __name__ == "__main__":
    main()
