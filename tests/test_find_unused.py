"""The inventory tool must classify dead, test-only and used code the same way.

`scripts/find_unused.py` is the shared answer to "does anything use this?" for
every M11 row, so its classifier is pinned here on a throw-away package rather
than on the real tree (which changes as the rows land).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.find_unused import classify, collect

PROD = '''
from fastapi import APIRouter

router = APIRouter()


def unused_helper() -> int:
    return 1


def prod_used() -> int:
    return 2


def prod_calls_prod() -> int:
    return prod_used()


def only_in_tests() -> int:
    return 3


@router.get("/api/thing")
async def route_handler() -> int:
    return 4
'''

TEST = """
from engine.mod import only_in_tests


def test_only_in_tests() -> None:
    assert only_in_tests() == 3
"""


def _tiny_repo(tmp_path: Path) -> Path:
    """A three-file package: one production module, its test, a JS asset."""
    (tmp_path / "engine").mkdir()
    (tmp_path / "engine" / "mod.py").write_text(PROD, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_mod.py").write_text(TEST, encoding="utf-8")
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "app.js").write_text("// dashboard boot\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, capture_output=True)
    return tmp_path


def _classes(root: Path) -> dict[str, str]:
    return {row["name"]: row["class"] for row in collect(root)["rows"]}


def test_classifier_separates_the_four_classes(tmp_path: Path) -> None:
    found = _classes(_tiny_repo(tmp_path))
    assert found["unused_helper"] == "dead"
    assert found["only_in_tests"] == "test_only"
    assert found["prod_used"] == "used"  # called from production code
    assert found["prod_calls_prod"] == "dead"  # its own body calls prod_used, but nothing calls it


def test_a_decorated_handler_is_never_reported(tmp_path: Path) -> None:
    found = _classes(_tiny_repo(tmp_path))
    assert found["route_handler"] == "decorated"


def test_a_name_used_from_a_frontend_asset_counts_as_used() -> None:
    assert (
        classify(decorated=False, prod=0, scripts=0, tests=0, in_text=True, from_prod=True)
        == "used"
    )


def test_scripts_only_needs_a_production_definition(tmp_path: Path) -> None:
    found = _classes(_tiny_repo(tmp_path))
    assert found["prod_used"] != "scripts_only"

    def only_scripts_call_it(from_prod: bool) -> str:
        return classify(
            decorated=False, prod=0, scripts=2, tests=0, in_text=False, from_prod=from_prod
        )

    assert only_scripts_call_it(from_prod=True) == "scripts_only"
    assert only_scripts_call_it(from_prod=False) == "used"
