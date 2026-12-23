"""Audit log middleware — records every write operation to the audit_log table.

Every POST, PUT, PATCH, DELETE request that reaches the API produces one
append-only row in audit_log. Read requests (GET, HEAD, OPTIONS) are excluded.

The middleware sanitises request bodies before persisting (strips keys whose
names contain 'secret', 'password', 'token', 'key', 'credential' or 'email').

Audit rows are written fire-and-forget via asyncio.create_task so they never
add latency to the response path. A failed audit write emits a structured
ERROR log but does not fail the request.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import time
from typing import Any

import asyncpg
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

logger = logging.getLogger(__name__)

_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_NOT_AUDITED = (
    # Notifications from other systems. They change no data and are not stored
    "/v1/integrations/",
    # The Governor's own ledger already records these, with more detail (ADR 0009)
    "/v1/governor/check",
    "/v1/governor/reservations",
    "/v1/governor/overrides",
)
# Contact emails are personal data and add nothing to an audit entry
_SECRET_PATTERN = re.compile(r"(secret|password|token|key|credential|email)", re.IGNORECASE)
_MAX_BODY_BYTES = 8_192  # do not store bodies larger than 8 KB


def _sanitise_body(raw: bytes) -> dict[str, Any] | None:
    """Parse JSON body and strip sensitive keys; return None on parse failure."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(parsed, dict):
            return None
        redacted: dict[str, Any] = _redact(parsed)
        return redacted
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: "***REDACTED***" if _SECRET_PATTERN.search(str(k)) else _redact(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _resource_info(path: str) -> tuple[str | None, str | None]:
    """Extract resource_type and resource_id from a /v1/{type}/{id} path."""
    parts = [p for p in path.split("/") if p and p != "v1"]
    resource_type = parts[0] if parts else None
    resource_id = parts[1] if len(parts) > 1 else None
    return resource_type, resource_id


_INSERT_SQL = """
    INSERT INTO public.audit_log (
        tenant_id, request_id, actor_jwt_sub, http_method, path, resource_type, resource_id,
        request_body, response_status, client_ip, user_agent, duration_ms, user_id
    ) VALUES ($1::uuid, $2, $3, $4::public.http_method, $5, $6, $7, $8::jsonb, $9, $10::inet,
              $11, $12, $13::uuid)
"""


async def _write_audit_row(pool: asyncpg.Pool | None, row: dict[str, Any]) -> None:
    """Store an audit row. If that fails, the row goes to the error log instead."""
    try:
        if pool is None:
            raise RuntimeError("No database pool")
        body = row["request_body"]
        await pool.execute(
            _INSERT_SQL,
            row["tenant_id"],
            row["request_id"],
            row["actor_jwt_sub"],
            row["http_method"],
            row["path"],
            row["resource_type"],
            row["resource_id"],
            None if body is None else json.dumps(body, default=str),
            row["response_status"],
            row["client_ip"],
            row["user_agent"],
            row["duration_ms"],
            row["user_id"],
        )
    except Exception as exc:  # noqa: BLE001 - the response was already sent
        logger.error(
            json.dumps(
                {"event": "audit_write_failed", "error": type(exc).__name__, **row}, default=str
            )
        )


class AuditLogMiddleware(BaseHTTPMiddleware):
    """Appends one audit row per write request without delaying the response."""

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)
        # asyncio only keeps weak references, so an unreferenced task can disappear
        self._tasks: set[asyncio.Task[None]] = set()

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.method not in _WRITE_METHODS or request.url.path.startswith(_NOT_AUDITED):
            return await call_next(request)

        # Read and buffer body so both middleware and route handler can access it
        raw_body = await request.body()
        if len(raw_body) <= _MAX_BODY_BYTES:
            sanitised = _sanitise_body(raw_body)
        else:
            sanitised = {"_note": f"body too large to audit ({len(raw_body)} bytes)"}

        started = time.perf_counter()
        response: Response = await call_next(request)
        duration_ms = round((time.perf_counter() - started) * 1000, 2)

        request_id = getattr(request.state, "request_id", None)
        # Set by the auth dependency. Missing for admin and rejected requests
        tenant_id = getattr(request.state, "tenant_id", None)
        actor = getattr(request.state, "actor", None) or tenant_id or "unauthenticated"

        resource_type, resource_id = _resource_info(request.url.path)

        row = {
            "tenant_id": tenant_id,
            "user_id": getattr(request.state, "user_id", None),
            "request_id": request_id,
            "actor_jwt_sub": actor,
            "http_method": request.method,
            "path": request.url.path,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "request_body": sanitised,
            "response_status": response.status_code,
            "client_ip": _get_client_ip(request),
            "user_agent": request.headers.get("User-Agent"),
            "duration_ms": duration_ms,
        }

        pool = getattr(request.app.state, "pool", None)
        task = asyncio.create_task(_write_audit_row(pool, row))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

        return response


def _get_client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("X-Forwarded-For")
    candidate = forwarded.split(",")[0].strip() if forwarded else None
    if candidate is None and request.client:
        candidate = request.client.host
    try:
        return str(ipaddress.ip_address(candidate or ""))
    except ValueError:
        return None  # the header can contain anything
