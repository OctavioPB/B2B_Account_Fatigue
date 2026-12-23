"""Runs the SQL files that existed before Alembic."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Alembic owns the transaction, so the files must not open or commit their own.
_TRANSACTION_RE = re.compile(r"^\s*(BEGIN|COMMIT)\s*;\s*$", re.IGNORECASE | re.MULTILINE)


def load_sql(relative_path: str) -> str:
    """Return a SQL file without its transaction statements."""
    text = (ROOT / relative_path).read_text(encoding="utf-8-sig")
    return _TRANSACTION_RE.sub("", text)
