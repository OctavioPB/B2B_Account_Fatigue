"""A second, independent client: the official TypeScript SDK."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest

from mcp_server.tests.test_server import account, sign_in, site  # noqa: F401 - fixtures

_FOLDER = Path(__file__).parent / "typescript"
_IS_INSTALLED = shutil.which("node") and (_FOLDER / "node_modules").exists()


@pytest.mark.skipif(
    not _IS_INSTALLED and not os.getenv("REQUIRE_MCP_NODE"),
    reason="Run npm ci in mcp_server/tests/typescript",
)
async def test_typescript_agent_cannot_exceed_the_limit(site, account):  # noqa: F811
    signed = await sign_in(site, account)
    process = await asyncio.create_subprocess_exec(
        "node",
        str(_FOLDER / "client.mjs"),
        f"{site.base}/mcp",
        signed.access_token,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, errors = await asyncio.wait_for(process.communicate(), 60)
    assert process.returncode == 0, errors.decode()
    result = json.loads(out)
    assert len(result["tools"]) == 5
    assert result["decisions"].count("ALLOW") == 5
    assert result["decisions"].count("DELAY") == 3
