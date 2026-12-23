"""HubSpot HTTP client: OAuth tokens, CRM search and batch reads."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlencode

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://api.hubapi.com"
AUTHORIZE_URL = "https://app.hubspot.com/oauth/authorize"
_OAUTH = "/oauth/2026-03/token"
_CRM = "/crm/objects/2026-09"
_ASSOCIATIONS = "/crm/associations/2026-09"
_PROPERTIES = "/crm/v3/properties"

SCOPES = (
    "oauth",
    "crm.objects.contacts.read",
    "crm.objects.companies.read",
    "crm.objects.deals.read",
    "sales-email-read",
)
# "content" is for marketing email events. Accounts without Marketing Hub cannot grant it.
# The write scopes are used only if the customer turns on tasks or account status
WRITE_STATE_SCOPES = ("crm.objects.companies.write", "crm.schemas.companies.write")
# HubSpot's reference lists this scope for creating tasks
WRITE_TASK_SCOPES = ("crm.objects.contacts.write",)
OPTIONAL_SCOPES = ("content", *WRITE_STATE_SCOPES, *WRITE_TASK_SCOPES)

PAGE_SIZE = 200
_BATCH = 100
_ATTEMPTS = 5
_SEARCH_INTERVAL = 0.25  # HubSpot allows 5 searches per second
_SIGNATURE_MAX_AGE_MS = 300_000


class HubSpotError(RuntimeError):
    """HubSpot refused a request or did not answer."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class Tokens:
    """An OAuth grant."""

    access_token: str
    refresh_token: str
    expires_at: datetime
    hub_id: str
    scopes: tuple[str, ...]


def authorize_url(client_id: str, redirect_uri: str, state: str) -> str:
    """Return the page where a HubSpot administrator approves the connection."""
    query = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(SCOPES),
        "optional_scope": " ".join(OPTIONAL_SCOPES),
        "state": state,
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


class HubSpotOAuth:
    """Exchanges codes and refreshes tokens."""

    def __init__(
        self, http: httpx.AsyncClient, client_id: str, client_secret: str, redirect_uri: str
    ) -> None:
        self._http = http
        self._app = {
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
        }

    async def exchange(self, code: str) -> Tokens:
        """Exchange an authorization code."""
        return await self._token({"grant_type": "authorization_code", "code": code})

    async def refresh(self, refresh_token: str) -> Tokens:
        """Return a new access token."""
        return await self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    async def _token(self, form: dict[str, str]) -> Tokens:
        try:
            response = await self._http.post(BASE_URL + _OAUTH, data={**self._app, **form})
        except httpx.HTTPError as exc:
            raise HubSpotError(f"HubSpot did not answer: {type(exc).__name__}") from exc
        if response.status_code != 200:
            # The body can repeat the credentials, so it is not logged
            raise HubSpotError("HubSpot refused the token request", response.status_code)
        body = response.json()
        return Tokens(
            access_token=body["access_token"],
            refresh_token=body.get("refresh_token") or form.get("refresh_token", ""),
            expires_at=datetime.now(UTC) + timedelta(seconds=int(body["expires_in"])),
            hub_id=str(body.get("hub_id") or ""),
            scopes=tuple(body.get("scopes") or ()),
        )


class HubSpotClient:
    """Reads and updates one HubSpot account.

    Args:
        http: Shared HTTP client.
        token: Returns a valid access token. Called with True after a 401, to
            force a new one.
    """

    def __init__(self, http: httpx.AsyncClient, token: Callable[[bool], Awaitable[str]]) -> None:
        self._http = http
        self._token = token
        self._next_search = 0.0

    async def search(
        self,
        object_type: str,
        properties: Iterable[str],
        filter_groups: list[list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        """Return up to 200 objects, by increasing id."""
        await asyncio.sleep(max(0.0, self._next_search - time.monotonic()))
        self._next_search = time.monotonic() + _SEARCH_INTERVAL
        body = await self._request(
            "POST",
            f"{_CRM}/{object_type}/search",
            json={
                "limit": PAGE_SIZE,
                "properties": list(properties),
                "sorts": [{"propertyName": "hs_object_id", "direction": "ASCENDING"}],
                "filterGroups": [{"filters": filters} for filters in filter_groups],
            },
        )
        return list(body.get("results", []))

    async def read(
        self, object_type: str, ids: Iterable[str], properties: Iterable[str]
    ) -> dict[str, dict[str, Any]]:
        """Return the properties of objects by id. Missing objects are left out."""
        found: dict[str, dict[str, Any]] = {}
        for chunk in _chunks(ids):
            body = await self._request(
                "POST",
                f"{_CRM}/{object_type}/batch/read",
                json={"properties": list(properties), "inputs": [{"id": i} for i in chunk]},
            )
            for item in body.get("results", []):
                found[str(item["id"])] = item.get("properties", {})
        return found

    async def associations(
        self, from_type: str, to_type: str, ids: Iterable[str]
    ) -> dict[str, list[str]]:
        """Return the ids of associated objects."""
        found: dict[str, list[str]] = {}
        for chunk in _chunks(ids):
            body = await self._request(
                "POST",
                f"{_ASSOCIATIONS}/{from_type}/{to_type}/batch/read",
                json={"inputs": [{"id": i} for i in chunk]},
            )
            for item in body.get("results", []):
                targets = [str(t.get("toObjectId") or t.get("id")) for t in item.get("to", [])]
                found[str(item["from"]["id"])] = list(dict.fromkeys(targets))
        return found

    async def email_events(
        self, start: datetime, end: datetime, offset: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Return a page of marketing email events and the offset of the next one."""
        params: dict[str, Any] = {
            "startTimestamp": int(start.timestamp() * 1000),
            "endTimestamp": int(end.timestamp() * 1000),
            "limit": 1000,
        }
        if offset:
            params["offset"] = offset
        body = await self._request("GET", "/email/public/v1/events", params=params)
        return list(body.get("events", [])), body.get("offset") if body.get("hasMore") else None

    async def create(
        self,
        object_type: str,
        properties: dict[str, Any],
        associations: list[dict[str, Any]],
    ) -> str:
        """Create an object and return its id.

        Not repeated after a failure, because HubSpot may have created it anyway.
        The caller must look for it before trying again.
        """
        body = await self._request(
            "POST",
            f"{_CRM}/{object_type}",
            attempts=1,
            json={"properties": properties, "associations": associations},
        )
        return str(body["id"])

    async def update(self, object_type: str, changes: dict[str, dict[str, Any]]) -> set[str]:
        """Update objects by id. Returns the ids that HubSpot confirmed."""
        done: set[str] = set()
        for chunk in _chunks(changes):
            body = await self._request(
                "POST",
                f"{_CRM}/{object_type}/batch/update",
                json={"inputs": [{"id": i, "properties": changes[i]} for i in chunk]},
            )
            done |= {str(item["id"]) for item in body.get("results", [])}
        return done

    async def ensure_properties(
        self, object_type: str, group: dict[str, Any], definitions: list[dict[str, Any]]
    ) -> None:
        """Create a property group and its properties if they do not exist."""
        base = f"{_PROPERTIES}/{object_type}"
        for path, body in [
            (f"{base}/groups", group),
            *((base, {**d, "groupName": group["name"]}) for d in definitions),
        ]:
            try:
                await self._request("GET", f"{path}/{body['name']}")
            except HubSpotError as exc:
                if exc.status != 404:
                    raise
                try:
                    await self._request("POST", path, json=body)
                except HubSpotError as conflict:
                    if conflict.status != 409:  # created by another worker
                        raise

    async def _request(
        self, method: str, path: str, attempts: int = _ATTEMPTS, **options: Any
    ) -> dict[str, Any]:
        renew = False
        status: int | None = None
        for attempt in range(attempts + 1):  # one more, for a renewed token
            if attempt == attempts and not renew:
                break
            headers = {"Authorization": f"Bearer {await self._token(renew)}"}
            try:
                response = await self._http.request(
                    method, BASE_URL + path, headers=headers, timeout=30.0, **options
                )
            except httpx.HTTPError as exc:
                logger.warning("HubSpot request failed: %s %s", path, type(exc).__name__)
                await asyncio.sleep(2**attempt)
                continue
            status = response.status_code
            if status in (200, 201, 207):  # 207: some of the objects do not exist
                body: dict[str, Any] = response.json()
                return body
            if status == 401 and not renew:
                renew = True
                continue
            if status == 429 or status >= 500:
                await asyncio.sleep(_retry_after(response) or 2**attempt)
                continue
            break
        raise HubSpotError(f"HubSpot refused {path} (status {status})", status)


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return min(float(response.headers["Retry-After"]), 60.0)
    except (KeyError, ValueError):
        return None


def _chunks(ids: Iterable[str]) -> Iterable[list[str]]:
    unique = list(dict.fromkeys(ids))
    return (unique[i : i + _BATCH] for i in range(0, len(unique), _BATCH))


def is_valid_signature(
    secret: str,
    url: str,
    body: bytes,
    timestamp: str | None,
    signature: str | None,
    method: str = "POST",
) -> bool:
    """Check a version 3 signature and that the request is under 5 minutes old."""
    if not secret or not timestamp or not signature or not timestamp.isdigit():
        return False
    if abs(time.time() * 1000 - int(timestamp)) > _SIGNATURE_MAX_AGE_MS:
        return False
    source = method.encode() + unquote(url).encode() + body + timestamp.encode()
    expected = base64.b64encode(hmac.new(secret.encode(), source, hashlib.sha256).digest())
    return hmac.compare_digest(expected, signature.encode())
