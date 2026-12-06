"""UX1-7: the Diagnostics tab shows what `/api/health` already knows per book.

`book_health[mode][book]` carries a state, a reason and the last scan numbers,
but the dashboard never read it: a failed book was only raw text inside the
`#health-bar` tooltip. These tests pin the ordering (an unhealthy book must be
the first thing the operator sees), that every server state has a label, and
that the server's reason — data, not copy — is escaped.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from server.book_health import STATES
from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
HTML = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _row(book: str, state: str, **over) -> dict:
    row = {
        "bookmaker": book,
        "mode": "prematch",
        "state": state,
        "reason": "",
        "matches": 120,
        "last_scan_seconds": 3.25,
    }
    row.update(over)
    return row


def _order_const() -> str:
    match = re.search(r"^const BOOK_HEALTH_ORDER = .*$", JS, re.M)
    assert match, "app.js must declare BOOK_HEALTH_ORDER"
    return match.group(0)


def _sorted_books(health: dict) -> list[str]:
    script = "\n".join([
        f"const health = {json.dumps(health)};",
        _order_const(),
        _js_function(JS, "bookHealthRows"),
        "process.stdout.write(JSON.stringify({ books: bookHealthRows(health).map(r => r.bookmaker) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["books"]


def _row_html(row: dict) -> str:
    script = "\n".join([
        f"const row = {json.dumps(row)};",
        "function tr(s) { return s; }",
        _js_function(JS, "escapeHtml"),
        "function bookName(id) { return id; }",
        _js_function(JS, "bookHealthLabel"),
        _js_function(JS, "bookHealthRowHtml"),
        "process.stdout.write(JSON.stringify({ html: bookHealthRowHtml(row) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["html"]


def test_unhealthy_books_come_first():
    health = {
        "wwin": _row("wwin", "healthy"),
        "mbet": _row("mbet", "blocked"),
        "maxbet": _row("maxbet", "degraded"),
    }

    assert _sorted_books(health) == ["mbet", "maxbet", "wwin"]


def test_every_server_state_has_a_label():
    labels = _js_function(JS, "bookHealthLabel")

    for state in STATES:
        assert re.search(rf"\b{state}:", labels), f"no label for {state}"


def test_a_hostile_reason_is_escaped():
    html = _row_html(_row("mbet", "blocked", reason="<img src=x onerror=alert(1)>"))

    assert "&lt;img" in html
    assert "<img" not in html


def test_the_panel_has_the_health_table():
    assert 'id="book-health"' in HTML
    assert 'id="book-health-body"' in HTML


def test_the_health_renderer_reads_the_payload():
    assert "renderBookHealth(data)" in _js_function(JS, "loadHealth")


def test_the_row_shows_the_unreadable_count():
    """M10-16: listings the parser dropped get their own column."""
    html = _row_html(_row("mbet", "healthy", parse_skipped=7))
    assert '<td class="mono">7</td>' in html
    assert "Unreadable" in HTML
    assert _row_html(_row("mbet", "healthy")).count("—") >= 1
