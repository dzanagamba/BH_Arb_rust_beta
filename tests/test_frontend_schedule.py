"""M12-6: the server's own scan schedule, set from the dashboard.

WHAT THESE TESTS PROVE
----------------------
The Settings → Scanning select offers exactly the allowed intervals
(Off, 10, 15, 30, 60 minutes — nothing shorter), posts
``POST /api/config/schedule`` on change, and is re-read from the health
block's effective value afterwards. The hint under it names the cost, and the
live schedule is not settable anywhere (that pin lives in
``tests/test_scheduler.py``).

WHAT THESE TESTS DO NOT PROVE
-----------------------------
They do not exercise the loop itself (``tests/test_scheduler.py`` does) and
no scan is ever started from the route.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
HTML = (ROOT / "frontend/index.html").read_text(encoding="utf-8")

SELECT_BLOCK = re.search(
    r'<select class="input" id="server-schedule-select">(.*?)</select>', HTML, re.S
)
OPTION_VALUES = re.findall(r'<option value="(\d+)"', SELECT_BLOCK.group(1)) if SELECT_BLOCK else []


def test_the_select_exists_and_offers_exactly_the_allowed_intervals():
    assert SELECT_BLOCK is not None
    assert OPTION_VALUES == ["0", "10", "15", "30", "60"]


def test_no_interval_under_ten_minutes_is_offered():
    """The floor is deliberate: one prematch scan is hundreds of requests."""

    assert SELECT_BLOCK is not None
    assert '"2"' not in SELECT_BLOCK.group(1)
    assert 'value="5"' not in SELECT_BLOCK.group(1)
    for value in OPTION_VALUES:
        assert int(value) == 0 or int(value) >= 10


def test_the_change_is_saved_through_the_schedule_route():
    assert "element.id === 'server-schedule-select'" in JS
    assert "saveServerSchedule(element.value);" in JS

    save = _js_function(JS, "saveServerSchedule")
    assert "apiFetch('/api/config/schedule'" in save
    assert "method: 'POST'" in save
    assert "JSON.stringify({ prematch_minutes: minutes })" in save


def test_the_save_then_rereads_health():
    save = _js_function(JS, "saveServerSchedule")

    assert "loadHealth();" in save


def test_health_sets_the_select_to_the_effective_value():
    health = _js_function(JS, "loadHealth")

    assert "document.getElementById('server-schedule-select')" in health
    assert "String(Number(data.scheduler && data.scheduler.prematch_minutes) || 0)" in health


def test_the_hint_under_the_select_names_the_cost():
    key = ("Runs on the server, also with this page closed. Each scan reads "
           "every enabled bookmaker (about 150 requests on 2026-11-21).")
    assert f'data-i18n="{key}"' in HTML


def test_the_browser_tab_timer_is_still_there():
    """The dashboard's own rescan timer is not removed by this row."""

    assert 'id="filter-autorescan"' in HTML
