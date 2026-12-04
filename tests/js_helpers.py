"""Extract from the shipped dashboard source in the frontend tests.

Nine frontend test files used to carry their own copy of ``_js_function`` and two
files carried ``_dotted_name`` / ``_string_literals``. They read a JavaScript or
Python-AST snippet out of a source string; none of them asserts anything.
"""

from __future__ import annotations

import ast


def js_function(source: str, name: str) -> str:
    """Return the text of ``function <name>(...) {...}`` from ``source``."""
    start = source.index(f"function {name}(")
    opening = source.index("{", start)
    depth = 0
    for index in range(opening, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start : index + 1]
    raise AssertionError(f"unbalanced function {name}")


def dotted_name(node: ast.AST) -> str | None:
    """``os.path.join`` for an attribute chain, ``None`` for anything else."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return None


def string_literals(node: ast.AST) -> set[str]:
    """Every string constant reachable from ``node`` through calls and containers."""
    if isinstance(node, ast.Constant):
        return {node.value} if isinstance(node.value, str) else set()
    if isinstance(node, ast.Set | ast.List | ast.Tuple):
        return set().union(*(string_literals(element) for element in node.elts))
    if isinstance(node, ast.Call):
        return set().union(*(string_literals(argument) for argument in node.args))
    if isinstance(node, ast.BoolOp):
        return set().union(*(string_literals(value) for value in node.values))
    if isinstance(node, ast.IfExp):
        return string_literals(node.body) | string_literals(node.orelse)
    return set()
