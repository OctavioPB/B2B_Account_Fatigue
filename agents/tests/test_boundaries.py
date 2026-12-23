"""Agents cannot reach code that contacts accounts or changes limits (ADR 0010)."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN = (
    "api",
    "governor",
    "ingestion",
    "mcp_server",
    "orchestrator",
    "pipelines",
    "smtplib",
    "subprocess",
)


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"Relative import in {path}"
            names |= {node.module or ""} | {f"{node.module}.{a.name}" for a in node.names}
        elif isinstance(node, ast.Call) and "import" in ast.unparse(node.func):
            raise AssertionError(f"Import at run time in {path}: {ast.unparse(node)}")
    return names


def _file(module: str) -> Path | None:
    base = ROOT.joinpath(*module.split("."))
    options = (base.with_suffix(".py"), base / "__init__.py")
    return next((p for p in options if p.is_file()), None)


def test_no_forbidden_import_directly_or_through_another_module():
    todo = [p for p in (ROOT / "agents").rglob("*.py") if "tests" not in p.parts]
    seen: set[Path] = set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for name in _imports(path):
            assert name.split(".")[0] not in FORBIDDEN, f"{path.relative_to(ROOT)} imports {name}"
            if (found := _file(name)) is not None:
                todo.append(found)
    assert len(seen) > 8
