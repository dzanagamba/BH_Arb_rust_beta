"""M12-1 frontend: the "new" / "seen for {age}" marks and the newest sort.

`firstSeenInfo` is lifted out of the shipped app.js and run in node, the way
`tests/test_frontend_scan_sync.py` drives its pure functions.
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
HTML = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
I18N = (ROOT / "frontend/js/i18n.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _run(first, found) -> dict | None:
    script = "\n".join([
        _js_function(JS, "parseKickoff"),
        _js_function(JS, "firstSeenInfo"),
        "process.stdout.write(JSON.stringify("
        f"firstSeenInfo({json.dumps(first)}, {json.dumps(found)})));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)


def test_equal_times_read_as_new():
    stamp = "2026-11-20T12:00:00"

    assert _run(stamp, stamp) == {"isNew": True, "seconds": 0}


def test_twenty_six_hours_apart_read_as_seen():
    first = "2026-11-19T10:00:00"
    found = "2026-11-20T12:00:00"

    assert _run(first, found) == {"isNew": False, "seconds": 93600}


def test_a_missing_or_unparseable_time_says_nothing():
    stamp = "2026-11-20T12:00:00"

    assert _run(None, stamp) is None
    assert _run(stamp, None) is None
    assert _run("not a date", stamp) is None
    assert _run(stamp, "not a date") is None


def test_the_row_uses_first_seen_and_escapes_the_new_label():
    body = _js_function(JS, "buildSurebetRow")

    assert "firstSeenInfo(sb.first_seen_at, sb.found_at)" in body
    # One escape call wraps both labels; the "new" text goes through it.
    assert "escapeHtml(seen.isNew ? tr('new') : tr('seen for {age}'" in body
    assert "row-seen-new" in body


def test_the_slip_names_the_first_seen_time_when_it_is_not_new():
    body = _js_function(JS, "renderSlip")

    assert "tr('First seen {when}'," in body


def test_newest_is_a_saved_sort_and_an_option():
    body = _js_function(JS, "applyFilters")

    assert "PREF_SORTS = ['profit', 'kickoff', 'league', 'newest']" in JS
    assert "sortMode === 'newest'" in body
    assert '<option value="newest" data-i18n="Newest first">Newest first</option>' in HTML


def test_the_catalog_translates_the_new_marks():
    for key in (
        '"new": "novo"',
        '"seen for {age}": "viđeno {age}"',
        '"First seen {when}": "Prvi put viđeno {when}"',
        '"Newest first": "Najnovije prvo"',
    ):
        assert key in I18N
