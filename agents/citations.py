"""Checks a brief against its evidence. Code does this, not a model."""

from __future__ import annotations

import re
from collections.abc import Iterable

from agents.evidence import Evidence, Item

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_CONTACT = re.compile(r"@|https?:|www\.|\b[\w-]+\.(?:com|net|org|io|co)\b", re.IGNORECASE)
_REFERENCE = re.compile(r"\bE\d+\b")
MAX_CLAIM = 300


def numbers(text: str) -> set[str]:
    """Return the numbers in a text in one form, so 1,000 and 1000.0 are equal."""
    found = set()
    for raw in _NUMBER.findall(text):
        value = float(raw.replace(",", ""))
        found.add(f"{value:g}" if value != int(value) else str(int(value)))
    return found


def _text(items: Iterable[Item]) -> str:
    return " ".join(f"{i.text} {i.at}" for i in items)


def claim_problem(text: str, cited: list[str], evidence: Evidence) -> str | None:
    """Return why a claim is not supported, or None.

    Checks that every cited item exists and that every number is in a cited item. It
    cannot judge the meaning. The evaluation measures that.
    """
    known = {i.id: i for i in evidence.items}
    if not cited:
        return "cites no evidence"
    if unknown := [c for c in cited if c not in known]:
        return f"cites evidence that does not exist: {', '.join(unknown)}"
    if len(text) > MAX_CLAIM:
        return f"is longer than {MAX_CLAIM} characters"
    if _CONTACT.search(text):
        return "contains an address"
    if extra := numbers(_REFERENCE.sub("", text)) - numbers(_text(known[c] for c in cited)):
        return f"has numbers that the cited evidence does not have: {', '.join(sorted(extra))}"
    return None


def question_problem(text: str, evidence: Evidence) -> str | None:
    """Return why an open question cannot be shown, or None."""
    if not text.strip().endswith("?"):
        return "is not a question"
    if len(text) > MAX_CLAIM:
        return f"is longer than {MAX_CLAIM} characters"
    if _CONTACT.search(text):
        return "contains an address"
    if extra := numbers(text) - numbers(_text(evidence.items)):
        return f"has numbers that are not in the evidence: {', '.join(sorted(extra))}"
    return None
