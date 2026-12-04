"""CQ1: every function in the listed packages declares its return type.

``mypy`` runs without ``disallow_untyped_defs``, so an unannotated function is
checked as returning ``Any`` and its callers lose type checking. The guard below
finds those functions by AST (not by grep, which only sees single-line
signatures); each row adds the type the function already returns.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ["engine", "scrapers", "server"]


def _unannotated(package: str) -> list[str]:
    missing = []
    for path in sorted((ROOT / package).rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.returns is None:
                missing.append(f"{path.relative_to(ROOT)}:{node.lineno} {node.name}")
    return missing


@pytest.mark.parametrize("package", PACKAGES)
def test_every_function_declares_its_return_type(package: str) -> None:
    assert _unannotated(package) == []
