"""ActionCooldownEngine — Redis-backed outreach cooldown management.

Cooldowns are enforced at two granularities:
  - Account level: all outreach to the account is paused.
  - Member level:  only outreach to a specific committee member is paused.

Redis key schema:
  cooldown:account:{account_id}   → severity value (e.g. "HIGH")
  cooldown:member:{member_id}     → severity value (e.g. "CRITICAL")

TTL is set at write time and drives the key expiry:
  LOW       24 hours   (86 400 s)
  MEDIUM    72 hours   (259 200 s)
  HIGH       7 days    (604 800 s)
  CRITICAL  30 days    (2 592 000 s)

A lock runs for its full duration. A falling score does not end it early,
because fatigue drops as soon as outreach stops and the account would otherwise
be contacted again within days. A more severe score replaces a weaker lock.
The NBA orchestrator reads the same lock, so the COOLDOWN action ends with it.

Redis failure policy:
  - Writes (set/clear): raise — a silent write failure would allow over-contact,
    which is a product safety violation.
  - Reads (is_on_cooldown, get_cooldown_info): default to True / return sentinel
    on Redis failure — fail safe: assume cooldown is active rather than allow
    spurious outreach during a Redis outage.
"""

from __future__ import annotations

import logging
from typing import Any

from scoring.models import CooldownEntry, FatigueSeverity

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# TTL mapping
# ---------------------------------------------------------------------------

COOLDOWN_TTL_SECONDS: dict[FatigueSeverity, int] = {
    FatigueSeverity.LOW: 86_400,  # 24 h
    FatigueSeverity.MEDIUM: 259_200,  # 72 h
    FatigueSeverity.HIGH: 604_800,  # 7 d
    FatigueSeverity.CRITICAL: 2_592_000,  # 30 d
}

# ---------------------------------------------------------------------------
# Key helpers
# ---------------------------------------------------------------------------

_PREFIX_ACCOUNT = "cooldown:account:"
_PREFIX_MEMBER = "cooldown:member:"


def _account_key(account_id: str) -> str:
    return f"{_PREFIX_ACCOUNT}{account_id}"


def _member_key(member_id: str) -> str:
    return f"{_PREFIX_MEMBER}{member_id}"


class _NamespacedRedis:
    """Adds a tenant prefix to every key."""

    def __init__(self, client: Any, namespace: str) -> None:
        self._client = client
        self._prefix = f"{namespace}:"

    def set(self, key: str, value: str, ex: int) -> Any:
        return self._client.set(self._prefix + key, value, ex=ex)

    def get(self, key: str) -> Any:
        return self._client.get(self._prefix + key)

    def delete(self, key: str) -> Any:
        return self._client.delete(self._prefix + key)

    def ttl(self, key: str) -> Any:
        return self._client.ttl(self._prefix + key)


# ---------------------------------------------------------------------------
# ActionCooldownEngine
# ---------------------------------------------------------------------------


class ActionCooldownEngine:
    """Manage per-account and per-member outreach cooldown locks in Redis.

    Args:
        redis_client: Any Redis-compatible client exposing ``set``, ``get``,
            ``delete``, and ``ttl`` methods (redis-py or fakeredis work).
        namespace: Tenant schema name. Keeps the keys of each tenant separate.
        durations: Pause length per severity. Defaults to ``COOLDOWN_TTL_SECONDS``.
    """

    def __init__(
        self,
        redis_client: Any,
        namespace: str = "",
        durations: dict[FatigueSeverity, int] | None = None,
    ) -> None:
        self._redis = _NamespacedRedis(redis_client, namespace) if namespace else redis_client
        self._durations = durations or COOLDOWN_TTL_SECONDS

    # ------------------------------------------------------------------
    # Account-level cooldowns
    # ------------------------------------------------------------------

    def set_account_cooldown(
        self,
        account_id: str,
        severity: FatigueSeverity,
        ttl_seconds: int | None = None,
    ) -> int:
        """Set a cooldown lock for an entire account.

        Args:
            account_id: Account UUID string.
            severity:   Fatigue severity that triggered this cooldown.
            ttl_seconds: Remaining time when restoring a lock. The full duration
                for the severity if not given.

        Returns:
            TTL in seconds that was applied.

        Raises:
            Exception: Propagated from Redis — caller must handle or alert.
        """
        ttl = self._durations[severity] if ttl_seconds is None else ttl_seconds
        key = _account_key(account_id)
        self._redis.set(key, severity.value, ex=ttl)
        logger.info(
            "Account cooldown SET account=%s severity=%s ttl=%ds",
            account_id,
            severity.value,
            ttl,
        )
        return ttl

    def clear_account_cooldown(self, account_id: str) -> bool:
        """Remove an account cooldown lock.

        Returns:
            True if a lock existed and was deleted; False if none was set.

        Raises:
            Exception: Propagated from Redis.
        """
        key = _account_key(account_id)
        deleted = bool(self._redis.delete(key))
        if deleted:
            logger.info("Account cooldown CLEARED account=%s", account_id)
        return deleted

    def is_account_on_cooldown(self, account_id: str) -> bool:
        """Return True if the account has an active cooldown lock.

        Defaults to True on Redis failure (fail-safe: assume cooldown is active
        rather than risk over-contacting a fatigued account).
        """
        try:
            return self._redis.get(_account_key(account_id)) is not None
        except Exception:
            logger.error(
                "Redis read error for account cooldown check account=%s — "
                "defaulting to True (cooldown assumed active)",
                account_id,
                exc_info=True,
            )
            return True

    def read_account_cooldown(self, account_id: str) -> CooldownEntry | None:
        """Return the active lock, or None if the account is not on cooldown.

        Raises:
            Exception: Propagated from Redis, so that callers which decide on
                outreach never mistake a failed read for "no cooldown".
        """
        key = _account_key(account_id)
        value = self._redis.get(key)
        if value is None:
            return None
        ttl = self._redis.ttl(key)
        severity_str = value.decode() if isinstance(value, bytes) else value
        return CooldownEntry(
            entity_type="account",
            entity_id=account_id,
            severity=FatigueSeverity(severity_str),
            ttl_seconds=max(0, ttl),
        )

    def get_account_cooldown_info(self, account_id: str) -> CooldownEntry | None:
        """Return CooldownEntry if the account is on cooldown, else None.

        Defaults to None on Redis read failure (logged; caller should treat
        as if cooldown is unknown and err on the side of caution).
        """
        try:
            return self.read_account_cooldown(account_id)
        except Exception:
            logger.error(
                "Redis read error for account cooldown info account=%s",
                account_id,
                exc_info=True,
            )
            return None

    # ------------------------------------------------------------------
    # Member-level cooldowns
    # ------------------------------------------------------------------

    def set_member_cooldown(
        self,
        member_id: str,
        severity: FatigueSeverity,
    ) -> int:
        """Set a cooldown lock for one committee member.

        Returns:
            TTL in seconds that was applied.

        Raises:
            Exception: Propagated from Redis.
        """
        ttl = self._durations[severity]
        key = _member_key(member_id)
        self._redis.set(key, severity.value, ex=ttl)
        logger.info(
            "Member cooldown SET member=%s severity=%s ttl=%ds",
            member_id,
            severity.value,
            ttl,
        )
        return ttl

    def clear_member_cooldown(self, member_id: str) -> bool:
        """Remove a member cooldown lock.

        Returns:
            True if a lock existed and was deleted.

        Raises:
            Exception: Propagated from Redis.
        """
        key = _member_key(member_id)
        deleted = bool(self._redis.delete(key))
        if deleted:
            logger.info("Member cooldown CLEARED member=%s", member_id)
        return deleted

    def is_member_on_cooldown(self, member_id: str) -> bool:
        """Return True if the member has an active cooldown lock.

        Defaults to True on Redis failure (fail-safe).
        """
        try:
            return self._redis.get(_member_key(member_id)) is not None
        except Exception:
            logger.error(
                "Redis read error for member cooldown check member=%s — defaulting to True",
                member_id,
                exc_info=True,
            )
            return True

    def get_member_cooldown_info(self, member_id: str) -> CooldownEntry | None:
        """Return CooldownEntry if the member is on cooldown, else None."""
        try:
            key = _member_key(member_id)
            value = self._redis.get(key)
            if value is None:
                return None
            ttl = self._redis.ttl(key)
            severity_str = value.decode() if isinstance(value, bytes) else value
            return CooldownEntry(
                entity_type="member",
                entity_id=member_id,
                severity=FatigueSeverity(severity_str),
                ttl_seconds=max(0, ttl),
            )
        except Exception:
            logger.error(
                "Redis read error for member cooldown info member=%s",
                member_id,
                exc_info=True,
            )
            return None

    # ------------------------------------------------------------------
    # Batch helpers (used by the Airflow DAG)
    # ------------------------------------------------------------------

    def apply_fatigue_score(
        self,
        account_id: str,
        fatigue_score: Any,
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Start an account cooldown if a freshly computed fatigue score requires it.

        HIGH and CRITICAL scores start a lock, or replace a less severe one. An
        existing lock is never extended by a repeated score of the same severity
        and never cleared by a lower one: it ends when its duration ends.

        Args:
            account_id: Account UUID string.
            fatigue_score: The new score.
            ttl_seconds: Length of a new lock. The duration of the severity if not given.

        Returns:
            Dict with keys action ("set" | "active" | "no_change"), ttl (seconds
            remaining, or None) and severity (of the lock, or None).

        Raises:
            TypeError: If fatigue_score is not an AccountFatigueScore.
            Exception: Propagated from Redis.
        """
        from scoring.models import AccountFatigueScore

        if not isinstance(fatigue_score, AccountFatigueScore):
            raise TypeError(f"Expected AccountFatigueScore, got {type(fatigue_score)}")

        lock = self.read_account_cooldown(account_id)
        severity = fatigue_score.severity

        if fatigue_score.is_over_threshold and (
            lock is None or self._durations[severity] > self._durations[lock.severity]
        ):
            ttl = self.set_account_cooldown(account_id, severity, ttl_seconds)
            return {"action": "set", "ttl": ttl, "severity": severity.value}
        if lock is not None:
            return {"action": "active", "ttl": lock.ttl_seconds, "severity": lock.severity.value}
        return {"action": "no_change", "ttl": None, "severity": None}
