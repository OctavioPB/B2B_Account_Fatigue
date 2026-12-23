"""People who sign in to a tenant."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import asyncpg

# Each role includes the rights of the ones before it
ROLES = ("viewer", "seller", "revops", "admin")
MIN_PASSWORD_LENGTH = 12
INVITE_LIFETIME = timedelta(days=7)
MAX_FAILED_LOGINS = 5
LOCK_TIME = timedelta(minutes=5)

# OWASP minimum for scrypt: N=2^17, r=8, p=1 (128 MiB)
_SCRYPT = {"n": 2**17, "r": 8, "p": 1}


class UserExistsError(RuntimeError):
    """The email already belongs to a user."""


class LastAdminError(RuntimeError):
    """The change would leave the tenant without an administrator."""


@dataclass(frozen=True, slots=True)
class User:
    """A person with access to one tenant."""

    id: str
    tenant_id: str
    email: str
    name: str
    role: str
    session_version: int
    is_active: bool
    has_password: bool


def role_allows(role: str, needed: str) -> bool:
    """Return True if ``role`` includes the rights of ``needed``."""
    return role in ROLES and ROLES.index(role) >= ROLES.index(needed)


def hash_password(password: str) -> str:
    """Return a salted scrypt hash."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, maxmem=2**28, **_SCRYPT)
    return "$".join(["scrypt", *(base64.b64encode(part).decode() for part in (salt, digest))])


def verify_password(password: str, stored: str) -> bool:
    """Compare a password with a stored hash in constant time."""
    _, salt, digest = stored.split("$")
    actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), maxmem=2**28, **_SCRYPT)
    return hmac.compare_digest(actual, base64.b64decode(digest))


# Checked when the email is unknown, so the response takes the same time
UNKNOWN_USER_HASH = "scrypt$" + "$".join(
    base64.b64encode(b"\0" * size).decode() for size in (16, 64)
)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class UserRepository:
    """Reads and changes users in the shared schema."""

    _COLUMNS = (
        "id::text, tenant_id::text, email, name, role, session_version, is_active, "
        "password_hash IS NOT NULL AS has_password"
    )

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def by_id(self, user_id: str) -> User | None:
        """Return a user, active or not."""
        row = await self._pool.fetchrow(
            f"SELECT {self._COLUMNS} FROM public.users WHERE id::text = $1",  # noqa: S608
            user_id,
        )
        return User(**dict(row)) if row else None

    async def by_email(self, tenant_id: str, email: str) -> User | None:
        """Return an active user of a tenant."""
        row = await self._pool.fetchrow(
            f"SELECT {self._COLUMNS} FROM public.users "  # noqa: S608
            "WHERE tenant_id = $1::uuid AND email = $2 AND is_active",
            tenant_id,
            email.lower(),
        )
        return User(**dict(row)) if row else None

    async def list(self, tenant_id: str) -> list[User]:
        """Return the users of a tenant."""
        rows = await self._pool.fetch(
            f"SELECT {self._COLUMNS} FROM public.users "  # noqa: S608
            "WHERE tenant_id = $1::uuid ORDER BY is_active DESC, name",
            tenant_id,
        )
        return [User(**dict(row)) for row in rows]

    async def create(self, tenant_id: str, email: str, name: str, role: str) -> tuple[User, str]:
        """Add a user. Returns the user and a one-time token to set a password.

        Raises:
            UserExistsError: If the email is taken, in any tenant.
        """
        token = secrets.token_urlsafe(32)
        try:
            row = await self._pool.fetchrow(
                f"""
                INSERT INTO public.users
                    (tenant_id, email, name, role, invite_hash, invite_expires_at)
                VALUES ($1::uuid, $2, $3, $4, $5, NOW() + $6::interval)
                RETURNING {self._COLUMNS}
                """,  # noqa: S608
                tenant_id,
                email.lower(),
                name,
                role,
                _hash_token(token),
                INVITE_LIFETIME,
            )
        except asyncpg.UniqueViolationError as exc:
            raise UserExistsError("This email already has access to a workspace") from exc
        return User(**dict(row)), token

    async def new_invite(self, tenant_id: str, user_id: str) -> str | None:
        """Replace the one-time token, for a lost invitation or password."""
        token = secrets.token_urlsafe(32)
        found = await self._pool.fetchval(
            """
            UPDATE public.users SET invite_hash = $3, invite_expires_at = NOW() + $4::interval
            WHERE tenant_id = $1::uuid AND id::text = $2 AND is_active RETURNING TRUE
            """,
            tenant_id,
            user_id,
            _hash_token(token),
            INVITE_LIFETIME,
        )
        return token if found else None

    async def set_password(self, token: str, password_hash: str) -> bool:
        """Use a one-time token to set a password. Ends the person's sessions."""
        found = await self._pool.fetchval(
            """
            UPDATE public.users
            SET password_hash = $2, invite_hash = NULL, invite_expires_at = NULL,
                session_version = session_version + 1, failed_logins = 0, locked_until = NULL
            WHERE invite_hash = $1 AND invite_expires_at > NOW() AND is_active RETURNING TRUE
            """,
            _hash_token(token),
            password_hash,
        )
        return bool(found)

    async def update(
        self, tenant_id: str, user_id: str, role: str | None, is_active: bool | None
    ) -> User | None:
        """Change a role or the access of a user, which takes effect at once.

        Raises:
            LastAdminError: If no active administrator would remain.
        """
        async with self._pool.acquire() as conn, conn.transaction():
            admins = {
                r["id"]
                for r in await conn.fetch(
                    """
                    SELECT id::text FROM public.users
                    WHERE tenant_id = $1::uuid AND role = 'admin' AND is_active FOR UPDATE
                    """,
                    tenant_id,
                )
            }
            loses_admin = is_active is False or (role is not None and role != "admin")
            if loses_admin and admins == {user_id}:
                raise LastAdminError("The workspace needs at least one administrator")
            row = await conn.fetchrow(
                f"""
                UPDATE public.users
                SET role = COALESCE($3, role), is_active = COALESCE($4, is_active),
                    session_version = session_version + 1
                WHERE tenant_id = $1::uuid AND id::text = $2 RETURNING {self._COLUMNS}
                """,  # noqa: S608
                tenant_id,
                user_id,
                role,
                is_active,
            )
        return User(**dict(row)) if row else None

    async def begin_login(self, email: str) -> dict[str, Any] | None:
        """Count a login attempt and return what is needed to check it.

        The attempt is counted first, so parallel guesses cannot pass the limit.
        Returns None if the user is unknown, inactive or locked.
        """
        row = await self._pool.fetchrow(
            """
            UPDATE public.users u
            SET failed_logins = CASE WHEN failed_logins >= $2 THEN 1 ELSE failed_logins + 1 END,
                locked_until = CASE WHEN failed_logins + 1 = $2 THEN NOW() + $3::interval END
            FROM public.tenants t
            WHERE u.email = $1 AND t.id = u.tenant_id AND t.is_active AND u.is_active
              AND u.password_hash IS NOT NULL
              AND (u.locked_until IS NULL OR u.locked_until <= NOW())
            RETURNING u.id::text, u.password_hash
            """,
            email.lower(),
            MAX_FAILED_LOGINS,
            LOCK_TIME,
        )
        return dict(row) if row else None

    async def finish_login(self, user_id: str) -> None:
        """Record a successful login."""
        await self._pool.execute(
            """
            UPDATE public.users
            SET failed_logins = 0, locked_until = NULL, last_login_at = NOW()
            WHERE id = $1::uuid
            """,
            user_id,
        )
