"""UX2-2: the kickoff-window filter and the "hidden by your filters" line.

A surebet nine days out locks the stake for nine days, so the operator can
leave far kickoffs out of the list. The window is off by default, never hides
a started or unreadable kickoff, and every row a filter hides is counted in `#filter-hidden-note` (SR9-4: never hide silently).

The pure functions are lifted out of the shipped `app.js` and run in node.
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
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")

NOW_MS = 1_700_000_000_000
HOUR_MS = 3600 * 1000


def _run(expression: str) -> object:
    script = "\n".join([
        _js_function(JS, "withinKickoffWindow"),
        _js_function(JS, "hiddenByFilters"),
        f"process.stdout.write(JSON.stringify({{ value: {expression} }}));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["value"]


def _within(kickoff: str, hours: str) -> object:
    return _run(f"withinKickoffWindow({kickoff}, {NOW_MS}, {hours})")


def test_no_window_shows_everything() -> None:
    far = str(NOW_MS + 30 * 24 * HOUR_MS)
    for hours in ("0", "'0'", "NaN"):
        assert _within(far, hours) is True


def test_a_far_kickoff_is_outside_the_window() -> None:
    assert _within(str(NOW_MS + 9 * 24 * HOUR_MS), "48") is False
    assert _within(str(NOW_MS + 47 * HOUR_MS), "48") is True
    assert _within(str(NOW_MS + 48 * HOUR_MS), "48") is True


def test_a_started_or_unknown_kickoff_is_never_hidden() -> None:
    assert _within(str(NOW_MS - HOUR_MS), "24") is True
    assert _within("NaN", "24") is True


def test_hidden_count() -> None:
    assert _run("hiddenByFilters(14, 5)") == 9
    assert _run("hiddenByFilters(3, 3)") == 0
    assert _run("hiddenByFilters(2, 5)") == 0


def test_the_filter_reads_the_window_select() -> None:
    body = _js_function(JS, "applyFilters")
    lines = [line for line in body.splitlines() if "filter-window" in line]
    assert lines, "applyFilters must read #filter-window"
    # Live matches were removed, so no feed mode switches the window off.
    assert not any("'live'" in line for line in lines)


def test_reset_clears_the_window() -> None:
    assert "filter-window" in _js_function(JS, "resetFilters")


def test_the_window_defaults_to_any_kickoff() -> None:
    start = HTML.index('id="filter-window"')
    first_option = HTML[start:HTML.index("</option>", start)]
    assert 'value="0"' in first_option
    assert "Any kickoff" in first_option


def test_the_hidden_note_sits_under_the_list() -> None:
    grid = HTML.index('id="results-grid"')
    note = HTML.index('id="filter-hidden-note"')
    assert note > grid
    assert "case 'reset-filters': resetFilters(); break;" in JS


# ─── UX2-3: "My books" chips ─────────────────────────────────────────────────

def _books(expression: str) -> object:
    script = "\n".join([
        _js_function(JS, "bookChipCounts"),
        _js_function(JS, "usesHiddenBook"),
        "const one = { stakes: [{ bookmaker: 'betole' }, { bookmaker: 'mozzartbet' }] };",
        "const two = { stakes: [{ bookmaker: 'betole' }, { bookmaker: 'wwin' }, { bookmaker: 'wwin' }] };",
        f"process.stdout.write(JSON.stringify({{ value: {expression} }}));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["value"]


def test_book_counts_count_a_surebet_once_per_book() -> None:
    assert _books("bookChipCounts([one, two])") == {"betole": 2, "mozzartbet": 1, "wwin": 1}


def test_a_surebet_with_a_hidden_book_is_hidden() -> None:
    assert _books("[usesHiddenBook(one, new Set(['wwin'])), usesHiddenBook(two, new Set(['wwin']))]") == [
        False,
        True,
    ]
    assert _books("[usesHiddenBook(one, new Set()), usesHiddenBook(two, new Set())]") == [False, False]


def test_the_chip_toggles_through_a_data_action() -> None:
    assert "case 'toggle-book-filter'" in JS
    assert 'data-action="toggle-book-filter"' in _js_function(JS, "renderBookChips")


def test_the_filter_never_calls_the_server() -> None:
    body = _js_function(JS, "toggleBookFilter")
    assert "apiFetch" not in body
    assert "/api/" not in body


def test_hidden_books_are_filtered_and_reset() -> None:
    assert "usesHiddenBook(sb, hiddenBooks)" in _js_function(JS, "applyFilters")
    assert "hiddenBooks.clear()" in _js_function(JS, "resetFilters")
    assert 'id="book-chips"' in HTML
