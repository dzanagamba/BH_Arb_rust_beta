"""UX1-6: kickoff warnings on the list row and on the slip.

A prematch kickoff inside the hour was already flagged in the list, but a
kickoff that had **passed** fell through to a plain time and the slip said
nothing at all — a prematch price after kickoff is closed or has become a live
price, which is exactly what the operator must know before opening a book.

`kickoffPhase` is lifted out of the shipped `app.js` and run in node with a
fixed clock; the rendering pins are read from the same source. SR9-4 still
holds: nothing here hides or reorders a surebet.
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
CSS = (ROOT / "frontend/css/style.css").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")

NOW_MS = 1_000_000_000_000
MINUTE_MS = 60 * 1000


def _phase(kickoff_ms) -> str:
    script = "\n".join([
        f"const kickoffMs = {json.dumps(kickoff_ms)};",
        f"const nowMs = {NOW_MS};",
        _js_function(JS, "kickoffPhase"),
        "process.stdout.write(JSON.stringify({ phase: kickoffPhase(kickoffMs, nowMs) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["phase"]


def test_the_phase_table():
    assert _phase(NOW_MS - 1) == "started"
    assert _phase(NOW_MS + 9 * MINUTE_MS) == "closing"
    assert _phase(NOW_MS + 10 * MINUTE_MS) == "soon"
    assert _phase(NOW_MS + 59 * MINUTE_MS) == "soon"
    assert _phase(NOW_MS + 60 * MINUTE_MS) == "later"
    assert _phase(float("nan")) == "unknown"


def test_there_is_no_live_phase_left():
    """Live matches were removed: a passed kickoff is always "started"."""
    assert "'live'" not in _js_function(JS, "kickoffPhase")
    assert ".row-when.live" not in CSS


def test_a_started_kickoff_is_flagged_in_the_list():
    row = _js_function(JS, "buildSurebetRow")
    assert "tr('started')" in row
    assert "kickoffPhase(" in row


def test_the_slip_warns_on_started_and_closing():
    slip = _js_function(JS, "renderSlip")
    assert 'data-kickoff-phase="started"' in slip
    assert 'data-kickoff-phase="closing"' in slip


def test_the_ticker_repaints_when_the_phase_changes():
    tick = _js_function(JS, "tickAges")
    assert "kickoffPhase(" in tick
    assert "renderSlip()" in tick


def test_a_started_row_is_red():
    assert ".row-when.started" in CSS
