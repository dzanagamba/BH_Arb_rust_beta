"""F8 + E5: lighter polling, and one scheduler when the server schedule is on.

WHAT THESE TESTS PROVE
----------------------
F8: the 30-second diagnostics tick does no network work while the page is
hidden, loads the Diagnostics (review) queue only while that tab is open, and
catches up immediately when the page becomes visible again.

E5: when the health payload says the server schedule is on
(``scheduler.prematch_minutes > 0``, already served by ``/api/health``), the
browser-tab auto-rescan timer does not run: the saved browser preference is
kept, no interval is created, and the countdown slot shows the server
schedule sentence instead. Turning the server schedule off restarts the
browser timer from the saved preference.

WHAT THESE TESTS DO NOT PROVE
-----------------------------
No real scan is started (``scanNow`` is a stub counting calls) and the server
scheduler loop itself is covered by ``tests/test_scheduler.py``.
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


def _node(script: str) -> dict:
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30,
    )
    return json.loads(result.stdout)


def _run_refresh(active_tab: str, hidden: bool) -> dict:
    script = "\n".join([
        f"let activeTab = {json.dumps(active_tab)};",
        f"const document = {{ hidden: {json.dumps(hidden)} }};",
        "const calls = { health: 0, candidates: 0, sync: 0 };",
        "async function loadHealth() { calls.health += 1; }",
        "async function loadCandidates() { calls.candidates += 1; }",
        "async function syncWithServerScan() { calls.sync += 1; }",
        "async " + _js_function(JS, "refreshDiagnostics"),
        "refreshDiagnostics().then(() => process.stdout.write(JSON.stringify(calls)));",
    ])
    return _node(script)


def test_the_diagnostics_tick_does_no_network_work_while_hidden():
    assert _run_refresh("review", True) == {"health": 0, "candidates": 0, "sync": 0}


def test_the_diagnostics_tick_skips_the_review_queue_off_its_tab():
    out = _run_refresh("surebets", False)
    assert out == {"health": 1, "candidates": 0, "sync": 1}


def test_the_diagnostics_tick_loads_the_review_queue_on_its_tab():
    out = _run_refresh("review", False)
    assert out == {"health": 1, "candidates": 1, "sync": 1}


def test_becoming_visible_catches_up_once_and_not_after_shutdown():
    script = "\n".join([
        "const state = { hidden: true, stoppedHidden: true, refreshes: 0 };",
        "const document = {",
        "  get hidden() { return state.hidden; },",
        "  getElementById: (id) => id === 'stopped-screen' ? { get hidden() { return state.stoppedHidden; } } : null,",
        "};",
        "function refreshDiagnostics() { state.refreshes += 1; }",
        _js_function(JS, "handleVisibilityChange"),
        "handleVisibilityChange();",
        "state.hidden = false;",
        "handleVisibilityChange();",
        "state.stoppedHidden = false;",
        "handleVisibilityChange();",
        "process.stdout.write(JSON.stringify({ refreshes: state.refreshes }));",
    ])
    assert _node(script) == {"refreshes": 1}


def test_the_init_registers_the_visibility_listener_on_the_same_interval():
    assert "document.addEventListener('visibilitychange', handleVisibilityChange);" in JS
    assert JS.count("setInterval(refreshDiagnostics, 30000)") == 1
    assert JS.count("setInterval(") == 4


def _run_autorescan(prematch_minutes: int, minutes: int) -> dict:
    script = "\n".join([
        "const saved = {};",
        "const localStorage = { setItem: (k, v) => { saved[k] = v; } };",
        "const countdown = { hidden: true, textContent: '' };",
        "const document = { getElementById: (id) => id === 'autorescan-countdown' ? countdown : null };",
        "function tr(text) { return text; }",
        "function serverScheduleText() { return 'SERVER-ON'; }",
        f"let healthSnapshot = {{ scheduler: {{ prematch_minutes: {prematch_minutes} }} }};",
        "let autoRescanTimer = null;",
        "let desiredAutoRescanMinutes = 0;",
        "const intervals = [];",
        "const cleared = [];",
        "let scans = 0;",
        "function scanNow() { scans += 1; }",
        "const realSetInterval = setInterval;",
        "setInterval = (fn, ms) => { const id = { fn, ms }; intervals.push(id); return id; };",
        "clearInterval = (id) => { cleared.push(id); };",
        _js_function(JS, "serverScheduleOn"),
        _js_function(JS, "clearAutoRescanTimer"),
        _js_function(JS, "startAutoRescanTimer"),
        _js_function(JS, "applyAutoRescanTimer"),
        _js_function(JS, "setAutoRescan"),
        f"setAutoRescan({minutes});",
        "const afterSet = { timer: !!autoRescanTimer, notice: countdown.textContent, noticeShown: !countdown.hidden };",
        # The health poll re-reads the schedule: server on suppresses, off revives.
        "healthSnapshot = { scheduler: { prematch_minutes: 10 } };",
        "applyAutoRescanTimer();",
        "const suppressed = { timer: !!autoRescanTimer, notice: countdown.textContent, noticeShown: !countdown.hidden };",
        "healthSnapshot = { scheduler: { prematch_minutes: 0 } };",
        "applyAutoRescanTimer();",
        "const revived = { timer: !!autoRescanTimer };",
        "if (intervals.length) { const tick = intervals[intervals.length - 1].fn; for (let i = 0; i < 120; i += 1) tick(); }",
        "process.stdout.write(JSON.stringify({ saved, afterSet, suppressed, revived, scans, desiredAutoRescanMinutes }));",
    ])
    return _node(script)


def test_the_server_schedule_suppresses_the_browser_timer_without_forgetting_it():
    out = _run_autorescan(prematch_minutes=10, minutes=2)
    assert out["saved"] == {"autoRescanMinutes": "2"}
    assert out["desiredAutoRescanMinutes"] == 2
    assert out["afterSet"] == {"timer": False, "notice": "SERVER-ON", "noticeShown": True}
    assert out["suppressed"]["timer"] is False
    assert out["revived"]["timer"] is True
    assert out["scans"] == 1


def test_without_a_server_schedule_the_browser_timer_runs_as_before():
    out = _run_autorescan(prematch_minutes=0, minutes=2)
    assert out["afterSet"]["timer"] is True
    assert out["scans"] == 1


def test_turning_the_browser_timer_off_stays_off_under_a_server_schedule():
    out = _run_autorescan(prematch_minutes=10, minutes=0)
    assert out["desiredAutoRescanMinutes"] == 0
    assert out["revived"]["timer"] is False
    assert out["scans"] == 0


def test_server_schedule_on_is_the_health_prematch_minutes():
    assert _js_function(JS, "serverScheduleOn")
    body = _js_function(JS, "loadHealth")
    assert "applyAutoRescanTimer();" in body

    script = "\n".join([
        _js_function(JS, "serverScheduleOn"),
        "process.stdout.write(JSON.stringify({",
        "  on: serverScheduleOn({ prematch_minutes: 10 }),",
        "  off: serverScheduleOn({ prematch_minutes: 0 }),",
        "  missing: serverScheduleOn(null),",
        "  absent: serverScheduleOn({}),",
        "}));",
    ])
    assert _node(script) == {"on": True, "off": False, "missing": False, "absent": False}
