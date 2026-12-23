"""Starts the MCP server: python -m mcp_server."""

from __future__ import annotations

import asyncio
import logging

import uvicorn

from mcp_server.config import McpSettings
from mcp_server.server import build_app
from storage.tenancy import create_pool

logger = logging.getLogger(__name__)


async def main() -> int:
    """Serve until the process is stopped. Returns 1 if the feature is off."""
    settings = McpSettings()
    if not (settings.feature_mcp_server and settings.feature_governor):
        logger.error("Set FEATURE_MCP_SERVER and FEATURE_GOVERNOR to true to start the server")
        return 1
    pool = await create_pool(settings.database_url, min_size=0, max_size=settings.database_pool_max)
    config = uvicorn.Config(
        build_app(pool, settings),
        host="0.0.0.0",  # noqa: S104 - runs in a container
        port=settings.mcp_port,
        log_config=None,
    )
    try:
        await uvicorn.Server(config).serve()
    finally:
        await pool.close()
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(asyncio.run(main()))
