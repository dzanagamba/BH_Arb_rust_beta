"""Read-only inventory of code nothing needs (BH_Arb, stdlib only).

Run from the repo root::

    python scripts/find_unused.py [--json out.json]

1. Definitions: every top-level function, class and constant and every method
   in ``engine/ server/ scrapers/ models/ config/ scripts/``. A name counts as
   used wherever it appears as a name, attribute, import, keyword or
   identifier-like string (``getattr``, ``monkeypatch.setattr``) in any tracked
   ``.py`` file, or as a word in a tracked ``.js/.html/.json/.yml/.toml`` file
   outside fixtures and evidence. Classes: ``dead`` (used nowhere),
   ``test_only``, ``scripts_only``, ``decorated`` (routes, validators,
   properties -- never reported), ``used``.
2. Modules: production modules the app (``main.py``, ``server.app``, and the
   adapter modules named as strings in ``config/bookmakers.py``) cannot import.
3. Scripts: where each ``scripts/*.py`` is named (CI, tests, code, docs).

The counts are conservative: a name used anywhere is "used". A hit is a
*candidate*, never proof: overrides of a base-class method (stdlib, pydantic,
Protocol) and test seams (reset/inject helpers) are false positives.

Writes nothing unless ``--json`` is given, and needs ``git`` on ``PATH``.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

GIT = ["git", "ls-files", "--cached", "--others", "--exclude-standard"]
PROD_DIRS = ("engine/", "server/", "scrapers/", "models/", "config/")
TEXT_SUFFIXES = (".js", ".html", ".json", ".yml", ".yaml", ".toml")
TEXT_EXCLUDED = ("tests/fixtures/", "docs/evidence/", "config/generated/")
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DECORATED = ("router.", "app.", "validator", "property", "runtime_checkable", "cached_property")
SKIPPED_NAMES = frozenset({"scrape", "fetch_and_parse"})
APP_ROOTS = ("main", "server.app")
REPORTED = ("dead", "test_only", "scripts_only")


def area(path: str) -> str:
    """Which pool a file's names belong to: ``tests``, ``scripts`` or ``prod``."""
    if path.startswith("tests/"):
        return "tests"
    return "scripts" if path.startswith("scripts/") else "prod"


def is_decorated(node: ast.AST) -> bool:
    """True when a decorator marks the definition as called by a framework."""
    return any(
        any(mark in ast.unparse(d) for mark in DECORATED)
        for d in getattr(node, "decorator_list", [])
    )


def classify(
    *,
    decorated: bool,
    prod: int,
    scripts: int,
    tests: int,
    in_text: bool,
    from_prod: bool,
) -> str:
    """Classify one definition from its use counts.

    ``dead``        nothing outside the definition itself names it
    ``test_only``   only tests name it
    ``scripts_only`` only operator scripts name it
    ``decorated``   a framework calls it, so never reported
    ``used``        production code names it
    """
    if decorated:
        return "decorated"
    if prod + scripts <= 0 and not in_text:
        return "dead" if tests <= 0 else "test_only"
    if prod <= 0 and from_prod and not in_text:
        return "scripts_only"
    return "used"


def git_files(root: Path) -> list[str]:
    """Tracked plus untracked-but-not-ignored paths, relative to ``root``.

    A path the index still lists but the worktree no longer has is skipped: an
    M11 batch deletes files before it stages them, and the inventory runs
    between those two moments.
    """
    done = subprocess.run(GIT, cwd=root, capture_output=True, text=True, check=True)
    return [path for path in done.stdout.split() if (root / path).is_file()]


def _definitions(tree, path):
    """Top-level functions, classes, class methods (not dunder) and constants."""
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append(
                dict(
                    file=path,
                    name=node.name,
                    cls="",
                    line=node.lineno,
                    lines=node.end_lineno - node.lineno + 1,
                    decorated=is_decorated(node),
                    const=False,
                )
            )
            if isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if sub.name.startswith("__"):
                            continue
                        out.append(
                            dict(
                                file=path,
                                name=sub.name,
                                cls=node.name,
                                line=sub.lineno,
                                lines=sub.end_lineno - sub.lineno + 1,
                                decorated=is_decorated(sub),
                                const=False,
                            )
                        )
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    out.append(
                        dict(
                            file=path,
                            name=target.id,
                            cls="",
                            line=node.lineno,
                            lines=node.end_lineno - node.lineno + 1,
                            decorated=False,
                            const=True,
                        )
                    )
    return out


def _walk_uses(tree, path):
    """Count every name use in one module and collect the modules it imports."""
    uses, found = [], set()
    kind = area(path)
    module = path[:-3].replace("/", ".")
    for node in ast.walk(tree):
        name = None
        if isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.alias):
            name = (node.asname or node.name).split(".")[-1]
            uses.append((node.name.split(".")[-1], kind))
        elif isinstance(node, ast.keyword) and node.arg:
            name = node.arg
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if IDENT.match(node.value):
                name = node.value
            if re.match(r"^(engine|server|scrapers|models|config)\.[a-z_.]+$", node.value):
                found.add(node.value)
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(module.split(".")[: -node.level] + ([base] if base else []))
            found.add(base)
            found.update(f"{base}.{a.name}" for a in node.names)
        if name:
            uses.append((name, kind))
    return uses, found


def _reach(roots, modules, imports):
    """Every module reachable from ``roots`` through the import graph."""
    seen = set()
    stack = list(roots)
    while stack:
        m = stack.pop()
        if m in seen or m not in modules:
            continue
        seen.add(m)
        stack.extend(imports.get(m, ()))
        parts = m.split(".")
        stack.extend(".".join(parts[:i]) for i in range(1, len(parts)))
    return seen


def collect(root):
    """Measure the tree under ``root``; returns the report the printer reads."""
    files = git_files(root)
    py = [f for f in files if f.endswith(".py")]
    text = [f for f in files if f.endswith(TEXT_SUFFIXES) and not f.startswith(TEXT_EXCLUDED)]
    modules = {f[:-3].replace("/", ".").removesuffix(".__init__"): f for f in py}

    counts = defaultdict(lambda: defaultdict(int))
    defs = []
    imports = {}
    for f in py:
        tree = ast.parse((root / f).read_text(encoding="utf-8"))
        module = f[:-3].replace("/", ".")
        if f.startswith(PROD_DIRS + ("scripts/",)):
            defs.extend(_definitions(tree, f))
        uses, found = _walk_uses(tree, f)
        for name, kind in uses:
            counts[name][kind] += 1
        imports[module.removesuffix(".__init__")] = {m for m in found if m in modules}

    blob = "\n".join((root / f).read_text(encoding="utf-8", errors="ignore") for f in text)
    rows = _rows(defs, counts, blob)
    app = _reach(APP_ROOTS, modules, imports)
    unreachable = sorted(
        m for m in modules if m.startswith(tuple(d[:-1] + "." for d in PROD_DIRS)) and m not in app
    )
    return dict(files=files, py=py, modules=modules, imports=imports, rows=rows, unreachable=unreachable)


def _rows(defs, counts, blob):
    """Attach a class and the three use counts to every collected definition."""
    rows = []
    for d in defs:
        if d["name"].startswith("__") or d["name"] in SKIPPED_NAMES:
            continue
        used = counts.get(d["name"], {})
        own = 1 if d["const"] else 0  # an assignment target counts as its own name
        prod = used.get("prod", 0) - (own if area(d["file"]) == "prod" else 0)
        scripts = used.get("scripts", 0) - (own if area(d["file"]) == "scripts" else 0)
        tests = used.get("tests", 0)
        in_text = re.search(r"\b" + re.escape(d["name"]) + r"\b", blob) is not None
        cls = classify(
            decorated=d["decorated"],
            prod=prod,
            scripts=scripts,
            tests=tests,
            in_text=in_text,
            from_prod=area(d["file"]) == "prod",
        )
        rows.append({**d, "class": cls, "prod": prod, "scripts": scripts, "tests": tests})
    return rows


def _line_count(root, path):
    return sum(1 for _ in (root / path).open(encoding="utf-8"))


def report(root):
    """Print the three sections; returns the row list for ``--json``."""
    data = collect(root)
    files, rows = data["files"], data["rows"]
    print("== definitions")
    for cls in REPORTED:
        sel = [r for r in rows if r["class"] == cls]
        print(f"{cls}: {len(sel)} definitions, {sum(r['lines'] for r in sel)} lines")
        for r in sorted(sel, key=lambda r: (r["file"], r["line"])):
            owner = f"{r['cls']}." if r["cls"] else ""
            print(
                f"  {r['file']}:{r['line']}  {owner}{r['name']}  "
                f"({r['lines']} lines, tests={r['tests']}, scripts={r['scripts']})"
            )
    print("== production modules the app cannot import")
    for m in data["unreachable"]:
        where = data["modules"][m]
        importers = sorted(k for k, v in data["imports"].items() if m in v)
        print(f"  {where}  ({_line_count(root, where)} lines)  imported by: {', '.join(importers) or 'nothing'}")
    print("== scripts and where they are named")
    docs = [f for f in files if f.endswith(".md") and not f.startswith(("docs/archive/", "docs/evidence/"))]
    ci = [f for f in files if f.startswith((".github/", "deploy/"))]
    test_files = [f for f in data["py"] if f.startswith("tests/")]
    code_files = [f for f in data["py"] if not f.startswith("tests/")]
    for f in sorted(x for x in data["py"] if x.startswith("scripts/") and not x.endswith("__init__.py")):
        pat = re.compile(r"\b" + re.escape(Path(f).stem) + r"\b")

        def named(candidates, script=f, pat=pat):
            return [
                x
                for x in candidates
                if x != script and pat.search((root / x).read_text(encoding="utf-8", errors="ignore"))
            ]

        print(
            f"  {f:40} {_line_count(root, f):5} lines  ci={len(named(ci))} "
            f"tests={len(named(test_files))} "
            f"code={len(named(code_files))} docs={','.join(Path(x).name for x in named(docs)) or '-'}"
        )
    return rows


def main(argv: list[str]) -> int:
    """Entry point: print the report and optionally dump the rows as JSON."""
    rows = report(Path.cwd())
    if "--json" in argv:
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
