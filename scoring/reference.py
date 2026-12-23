"""Generate docs/SCORING.md from the values the code uses.

Run ``python -m scoring.reference`` after changing a weight, threshold or
duration. A test fails if the file no longer matches the code.
"""

from __future__ import annotations

from pathlib import Path

from identity.models import ROLE_WEIGHTS
from scoring.churn.model import CHURN_RISK_THRESHOLDS
from scoring.fatigue.cooldown import COOLDOWN_TTL_SECONDS
from scoring.fatigue.engine import _DEFAULT_WEIGHTS, _SEGMENT_WEIGHTS, _SEVERITY_THRESHOLDS
from scoring.models import FEATURE_NAMES, FatigueSeverity

DOC_PATH = Path(__file__).resolve().parent.parent / "docs" / "SCORING.md"

_COMPONENT_MEANING = {
    "outreach_frequency": "Messages sent in the last 7 days, relative to the segment baseline",
    "negative_signal": "Unsubscribes, spam reports and bounces. They fade from day 7 to day 30",
    "engagement_decay": "Falling engagement, or no response to sustained outreach",
    "contact_concentration": "Outreach focused on few members of the known committee",
    "recency": "How long outreach continued without a meaningful reply",
}


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def render() -> str:
    """Return the full Markdown document."""
    segments = {"Default": _DEFAULT_WEIGHTS, **_SEGMENT_WEIGHTS}
    weights = _table(
        ["Component", *segments, "What it measures"],
        [
            [name, *(f"{w[name]:.0%}" for w in segments.values()), _COMPONENT_MEANING[name]]
            for name in _DEFAULT_WEIGHTS
        ],
    )

    severity_rows = []
    upper = "100"
    for lower, severity in _SEVERITY_THRESHOLDS:
        pause = (
            f"{COOLDOWN_TTL_SECONDS[severity] // 86_400} days"
            if severity in (FatigueSeverity.HIGH, FatigueSeverity.CRITICAL)
            else "None"
        )
        severity_rows.append([severity.value, f"{lower:.0f} to {upper}", pause])
        upper = f"below {lower:.0f}"
    severities = _table(["Severity", "Score", "Outreach pause"], severity_rows[::-1])

    churn_rows = []
    churn_lower = 0.0
    for level, limit in CHURN_RISK_THRESHOLDS.items():
        is_last = limit > 1.0
        churn_range = f"{churn_lower:.2f} to " + ("1.00" if is_last else f"below {limit:.2f}")
        churn_rows.append([level.value, churn_range])
        churn_lower = limit
    churn = _table(["Risk level", "Probability"], churn_rows)

    roles = _table(
        ["Seniority", "Weight"],
        [[level.value, f"{weight:.2f}"] for level, weight in ROLE_WEIGHTS.items()],
    )
    features = "\n".join(f"- `{name}`" for name in FEATURE_NAMES)

    return f"""# Scoring Reference

> Generated from the code by `python -m scoring.reference`. Do not edit by hand.

## Fatigue score (0–100)

The score is the weighted sum of five components, each scored 0–100.

{weights}

{severities}

A pause runs for its full duration, even if the score falls sooner.
A CRITICAL score replaces a HIGH pause.

## Churn risk

{churn}

## Role weights

{roles}

## Model features

The intent and churn models use the same features:

{features}
"""


def main() -> None:
    """Write docs/SCORING.md."""
    DOC_PATH.write_text(render(), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
