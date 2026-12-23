"""Says whether the evidence is enough for a score, and what is missing if it is not."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from scoring.models import AccountFeatureVector

_FEW_SIGNALS = 10
_SILENT_DAYS = 30


def missing(fv: AccountFeatureVector) -> list[str]:
    """Return codes of what would make a score of this account more certain."""
    found = []
    if fv.days_since_last_signal > _SILENT_DAYS:
        found.append("NO_RECENT_SIGNALS")
    elif fv.total_signals_30d < _FEW_SIGNALS:
        found.append("FEW_SIGNALS")
    if fv.unique_members_30d < 2:
        found.append("FEW_ACTIVE_PEOPLE")
    if fv.missing_role_groups:
        found.append("ROLES_UNKNOWN")
    return found


def assess(
    fv: AccountFeatureVector, low: float, high: float, group: Callable[[float], Any]
) -> dict[str, Any]:
    """Return the range of a score and whether it supports one conclusion.

    Args:
        fv: Features of the account.
        low: Lower end of the 80% range.
        high: Upper end of the 80% range.
        group: Returns the level that a value belongs to, such as the churn risk.

    Returns:
        ``status`` is ``enough`` if the whole range is in one level. Otherwise it is
        ``insufficient`` if something is missing, or ``borderline`` if the value is just
        close to a limit.
    """
    gaps = missing(fv)
    status = "enough"
    if group(low) != group(high):
        status = "insufficient" if gaps else "borderline"
    return {"low": round(low, 4), "high": round(high, 4), "status": status, "missing": gaps}
