"""UX2-6: scan problems in plain words.

A scan with failures used to put the first three raw error strings in the red
banner: Playwright call logs, Chromium paths. The banner now names the books
that could not be read and points to Diagnostics → Book health; any other
error keeps only its first line, cut at 140 characters.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")

NAMES = ["WWIN", "Admiralbet", "Mozzartbet", "MaxBet"]
RECORDED = [
    'WWIN: Page.goto: Timeout 60000ms exceeded.\nCall log:\n  - navigating to "https://wwin.ba/kladjenje/", '
    'waiting until "domcontentloaded"',
    "Admiralbet: BrowserType.launch: Executable doesn't exist at /home/x/chromium_headless_shell-1248/chro",
    "Mozzartbet: returned no matches (feed empty, blocked or changed?)",
]

_TR = """
function tr(text, vars) {
    return String(text).replace(/\\{(\\w+)\\}/g, (whole, name) => (vars && name in vars ? String(vars[name]) : whole));
}
"""


def _run(expression: str) -> object:
    script = "\n".join([
        _TR,
        _js_function(JS, "scanProblemSummary"),
        _js_function(JS, "scanProblemText"),
        f"process.stdout.write(JSON.stringify({{ value: {expression} }}));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["value"]


def _summary(errors: list[str], names: list[str] = NAMES) -> dict:
    value = _run(f"scanProblemSummary({json.dumps(errors)}, {json.dumps(names)})")
    assert isinstance(value, dict)
    return value


def _text(errors: list[str], total: int, names: list[str] = NAMES) -> str:
    value = _run(
        f"scanProblemText(scanProblemSummary({json.dumps(errors)}, {json.dumps(names)}), {total})"
    )
    assert isinstance(value, str)
    return value


def test_book_errors_become_book_names() -> None:
    assert _summary(RECORDED) == {"books": ["WWIN", "Admiralbet", "Mozzartbet"], "others": []}


def test_a_book_is_named_once() -> None:
    assert _summary([RECORDED[0], RECORDED[0]]) == {"books": ["WWIN"], "others": []}


def test_other_errors_keep_their_first_line_only() -> None:
    assert _summary(["Mapping learning failed: boom\nTraceback (most recent call last)"]) == {
        "books": [],
        "others": ["Mapping learning failed: boom"],
    }
    long_line = "Candidate review failed: " + "x" * 275
    others = _summary([long_line])["others"]
    assert others == [long_line[:140] + "…"]


def test_a_name_must_be_followed_by_a_colon() -> None:
    assert _summary(["MaxBetter: x"], ["MaxBet"]) == {"books": [], "others": ["MaxBetter: x"]}


def test_the_text_has_no_call_log_or_path() -> None:
    text = _text(RECORDED, 9)
    assert "Call log" not in text
    assert "/home/" not in text


def test_the_text_counts_books() -> None:
    text = _text(RECORDED[:2], 9)
    assert "2 of 9 books could not be read" in text
    assert "WWIN" in text and "Admiralbet" in text
    assert "Diagnostics → Book health" in text


def test_empty_errors_give_empty_text() -> None:
    assert _text([], 9) == ""


def test_the_banner_uses_the_summary() -> None:
    body = _js_function(JS, "onScanComplete")
    assert "errors.slice(0, 3)" not in body
    assert "scanProblemText(scanProblemSummary(status.errors" in body
