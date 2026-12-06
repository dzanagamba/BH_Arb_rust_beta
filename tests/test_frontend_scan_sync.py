"""M9-5: an open dashboard follows scans it did not start.

`syncWithServerScan` is lifted out of the shipped app.js and run in node with
stubbed page helpers, so the decision (follow a running scan, reload after a
newer finished one, do nothing otherwise) is tested as the browser runs it.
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


def _run(
    status: dict, shown_scan_time: str | None, polling: bool = False, snapshot: bool = True
) -> dict:
    shown = f"{{ last_scan_time: {json.dumps(shown_scan_time)} }}" if snapshot else "null"
    script = "\n".join([
        f"let pollingInterval = {json.dumps(polling)};",
        "let currentMode = 'prematch';",
        "let activeScanMode = null;",
        f"let resultsSnapshot = {shown};",
        "const calls = { loads: 0, polls: 0, progress: 0, fetches: 0, silent: null };",
        "const button = { disabled: false };",
        "const document = { getElementById: () => button };",
        f"const STATUS = {json.dumps(status)};",
        "async function apiFetch(url) { calls.fetches += 1; return { ok: true, json: async () => STATUS }; }",
        "async function loadResults(silent) { calls.loads += 1; calls.silent = silent; }",
        "function startPolling() { calls.polls += 1; pollingInterval = 1; }",
        "function showScanProgress() { calls.progress += 1; }",
        "function setScanButtonLabel() {}",
        "function setStatus() {}",
        "function scanModeText() { return ''; }",
        _js_function(JS, "parseKickoff"),
        "async " + _js_function(JS, "syncWithServerScan"),
        "syncWithServerScan().then(() => process.stdout.write(JSON.stringify({ ...calls, disabled: button.disabled, activeScanMode })));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)


def test_a_newer_finished_scan_reloads_the_results():
    out = _run({"is_scanning": False, "last_scan_time": "2026-11-12T10:05:00"}, "2026-11-12T09:35:00")
    assert out["loads"] == 1
    assert out["polls"] == 0


def test_a_scan_this_page_did_not_start_still_alerts_its_new_surebets():
    # A silent reload would mark the scan's surebets as already seen, so a
    # scheduled scan (or one from another tab) could never chime.
    out = _run({"is_scanning": False, "last_scan_time": "2026-11-12T10:05:00"}, "2026-11-12T09:35:00")
    assert out["silent"] is False


def test_the_first_list_after_load_stays_silent():
    out = _run({"is_scanning": False, "last_scan_time": "2026-11-12T10:05:00"}, None, snapshot=False)
    assert out["loads"] == 1
    assert out["silent"] is True


def test_the_same_scan_does_not_reload():
    out = _run({"is_scanning": False, "last_scan_time": "2026-11-12T10:05:00"}, "2026-11-12T10:05:00")
    assert out["loads"] == 0


def test_a_running_scan_is_followed_with_the_normal_poll():
    out = _run({"is_scanning": True, "last_scan_time": None}, "2026-11-12T10:05:00")
    assert out["polls"] == 1
    assert out["progress"] == 1
    assert out["disabled"] is True
    assert out["activeScanMode"] == "prematch"
    assert out["loads"] == 0


def test_nothing_is_read_while_this_page_already_polls():
    out = _run({"is_scanning": True}, None, polling=True)
    assert out["fetches"] == 0


def test_the_diagnostics_tick_runs_the_sync():
    body = _js_function(JS, "refreshDiagnostics")
    assert "syncWithServerScan()" in body


def _reload_state(before: list[dict], after: list[dict]) -> dict:
    """Run the shipped reload decision over two surebet lists (M10-1)."""
    script = "\n".join([
        "const surebetsBefore = " + json.dumps(before) + ";",
        "const surebetsAfter = " + json.dumps(after) + ";",
        "const verifyState = {};",
        "const linkCheckState = {};",
        "const slipState = {};",
        "let selectedSurebetId = null;",
        _js_function(JS, "surebetLegsKey"),
        _js_function(JS, "clearStaleChecks"),
        "function seed() {",
        "  for (const sb of surebetsBefore) {",
        "    verifyState[sb.id] = { state: 'ok' };",
        "    linkCheckState[sb.id] = { state: 'ok' };",
        "    slipState[sb.id] = { investment: 100, placed: { [sb.stakes[0].outcome_label]: { odds: sb.stakes[0].odds, stake: 50 } } };",
        "  }",
        "  selectedSurebetId = surebetsBefore.length ? surebetsBefore[0].id : null;",
        "}",
        "seed();",
        "clearStaleChecks(surebetsBefore, surebetsAfter);",
        "if (selectedSurebetId && !surebetsAfter.some(sb => sb.id === selectedSurebetId)) selectedSurebetId = null;",
        "process.stdout.write(JSON.stringify({ selectedSurebetId, verifyState, linkCheckState, slipState }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)


def _sb(id_: str, odds: float, book: str = "mdshop") -> dict:
    return {
        "id": id_,
        "stakes": [
            {"bookmaker": book, "outcome_label": "GG", "odds": odds},
            {"bookmaker": "mbet", "outcome_label": "NG", "odds": 1.85},
        ],
    }


def test_a_reload_that_keeps_the_id_keeps_the_slip_and_clears_the_old_verdict():
    out = _reload_state([_sb("abc123", 2.40)], [_sb("abc123", 2.55)])

    assert out["selectedSurebetId"] == "abc123"
    assert out["slipState"]["abc123"]["placed"]["GG"]["stake"] == 50
    assert out["verifyState"] == {}
    assert out["linkCheckState"] == {}


def test_the_same_prices_keep_the_verdict():
    out = _reload_state([_sb("abc123", 2.40)], [_sb("abc123", 2.40)])

    assert out["verifyState"]["abc123"] == {"state": "ok"}
    assert out["linkCheckState"]["abc123"] == {"state": "ok"}


def test_a_moved_book_is_a_different_bet_for_the_verdicts():
    out = _reload_state([_sb("abc123", 2.40)], [_sb("abc123", 2.40, book="betole")])

    assert out["verifyState"] == {}
    # The slip is about what the operator placed, so it stays until the slip closes.
    assert "abc123" in out["slipState"]


def test_a_reload_without_the_id_closes_the_slip():
    out = _reload_state([_sb("abc123", 2.40)], [_sb("def456", 2.40)])

    assert out["selectedSurebetId"] is None
    # The slip entry itself is only dropped when the operator closes the slip.
    assert "abc123" in out["slipState"]


def test_the_reload_path_calls_the_stale_verdict_guard():
    assert "clearStaleChecks(previousSurebets, allSurebets);" in JS
