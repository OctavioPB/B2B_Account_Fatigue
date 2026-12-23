"""Versions of the models of one tenant (ADR 0011).

A trained model does nothing until a person activates it. Activations are only added, so
the history shows which model made a score, and a rollback is one more activation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

MODELS = ("RECOVERY", "CHURN", "INTENT", "TIME_TO_LOSS")
BUILT_IN = "built-in"


class RegistryError(RuntimeError):
    """The change is not possible."""


@dataclass(frozen=True)
class StoredModel:
    """One version."""

    id: str
    model: str
    version: int
    data_source: str
    parameters: dict[str, Any]
    metrics: dict[str, Any]
    is_accepted: bool

    @property
    def label(self) -> str:
        """The name that is stored with each score."""
        return f"tenant-{self.version}"


async def register(
    conn: Any,
    model: str,
    data_source: str,
    parameters: dict[str, Any],
    metrics: dict[str, Any],
    is_accepted: bool,
    trained_until: datetime,
) -> int:
    """Store a new version and return its number. Must run in a transaction."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema() || $1))", model)
    version: int = await conn.fetchval(
        """
        INSERT INTO model_registry (model, version, data_source, parameters, metrics,
                                    is_accepted, trained_until)
        SELECT $1, COALESCE(MAX(version), 0) + 1, $2, $3::jsonb, $4::jsonb, $5, $6
        FROM model_registry WHERE model = $1
        RETURNING version
        """,
        model,
        data_source,
        json.dumps(parameters),
        json.dumps(metrics),
        is_accepted,
        trained_until,
    )
    return version


async def active(conn: Any, model: str) -> StoredModel | None:
    """Return the active version, or None for the built-in model."""
    row = await conn.fetchrow(
        """
        SELECT r.id::text, r.model, r.version, r.data_source, r.parameters::text AS parameters,
               r.metrics::text AS metrics, r.is_accepted
        FROM (SELECT version FROM model_activations WHERE model = $1 ORDER BY id DESC LIMIT 1) a
        JOIN model_registry r ON r.model = $1 AND r.version = a.version
        """,
        model,
    )
    if row is None:
        return None
    return StoredModel(
        **{
            **row,
            "parameters": json.loads(row["parameters"]),
            "metrics": json.loads(row["metrics"]),
        }
    )


async def activate(conn: Any, model: str, version: int, actor: str, note: str) -> None:
    """Use a version from the next run on. 0 is the built-in model.

    Raises:
        RegistryError: If the version is unknown or did not pass its acceptance test.
    """
    if model not in MODELS:
        raise RegistryError(f"Unknown model: {model}")
    if version:
        is_accepted = await conn.fetchval(
            "SELECT is_accepted FROM model_registry WHERE model = $1 AND version = $2",
            model,
            version,
        )
        if is_accepted is None:
            raise RegistryError(f"{model} has no version {version}")
        if not is_accepted:
            raise RegistryError(f"{model} version {version} did not pass its acceptance test")
    await conn.execute(
        "INSERT INTO model_activations (model, version, actor, note) VALUES ($1, $2, $3, $4)",
        model,
        version,
        actor,
        note,
    )


async def rollback(conn: Any, model: str, actor: str, note: str) -> int:
    """Return to the version that was active before the current one. Returns its number."""
    current = await active(conn, model)
    if current is None:
        raise RegistryError(f"{model} already uses the built-in model")
    # The latest activation of another version, before the current one began
    previous: int = (
        await conn.fetchval(
            """
        SELECT version FROM model_activations
        WHERE model = $1 AND version <> $2 AND id < (
            SELECT MIN(id) FROM model_activations WHERE model = $1 AND version = $2)
        ORDER BY id DESC LIMIT 1
        """,
            model,
            current.version,
        )
        or 0
    )
    await activate(conn, model, previous, actor, note)
    return previous


async def history(conn: Any) -> list[dict[str, Any]]:
    """Return every version without its parameters, newest first."""
    rows = await conn.fetch(
        """
        SELECT r.model, r.version, r.data_source, r.is_accepted, r.metrics::text AS metrics,
               r.trained_until, r.created_at,
               r.version = (SELECT version FROM model_activations a WHERE a.model = r.model
                            ORDER BY id DESC LIMIT 1) IS TRUE AS is_active
        FROM model_registry r ORDER BY r.model, r.version DESC
        """
    )
    return [{**r, "metrics": json.loads(r["metrics"])} for r in rows]
