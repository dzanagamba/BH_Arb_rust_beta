"""UX2-8: put a surebet aside ("Hide").

Long-lived surebets head the list scan after scan. The slip's Hide button
remembers "not this one" by its stable id until a day after kickoff (a week
when the kickoff is unknown). A bet in progress cannot be hidden, and "Show
all" under the list brings every hidden one back.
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

NOW_MS = 1_800_000_000_000
DAY_MS = 86_400_000


def _node(script: str) -> object:
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["value"]


def _run(expression: str) -> object:
    return _node("\n".join([
        _js_function(JS, "hiddenUntil"),
        _js_function(JS, "pruneHidden"),
        f"process.stdout.write(JSON.stringify({{ value: {expression} }}));",
    ]))


def test_hidden_until_a_day_after_kickoff() -> None:
    kickoff = NOW_MS + 3 * DAY_MS
    assert _run(f"hiddenUntil({kickoff}, {NOW_MS})") == kickoff + DAY_MS
    assert _run(f"hiddenUntil(NaN, {NOW_MS})") == NOW_MS + 7 * DAY_MS


def test_expired_entries_are_pruned() -> None:
    assert _run(f"pruneHidden({{a: {NOW_MS - 1}, b: {NOW_MS + 1}, c: 'x'}}, {NOW_MS})") == {"b": NOW_MS + 1}


def _hide(placed: dict) -> object:
    return _node("\n".join([
        "let hiddenSurebets = {};",
        "const toasts = [];",
        "const calls = [];",
        "const allSurebets = [{ id: 'fd4b6efa37f2', kickoff: '2027-01-15T15:00:00' }];",
        f"function slipFor() {{ return {{ placed: {json.dumps(placed)} }}; }}",
        "function tr(text) { return text; }",
        "function showToast(message) { toasts.push(message); }",
        "function savePrefs() { calls.push('save'); }",
        "function closeSlip() { calls.push('close'); }",
        "function applyFilters() { calls.push('filter'); }",
        _js_function(JS, "parseKickoff"),
        _js_function(JS, "hiddenUntil"),
        _js_function(JS, "hideSurebet"),
        "hideSurebet('fd4b6efa37f2');",
        "process.stdout.write(JSON.stringify({ value: { hiddenSurebets, toasts, calls } }));",
    ]))


def test_a_slip_with_a_placed_leg_is_not_hidden() -> None:
    result = _hide({"1": {}})
    assert isinstance(result, dict)
    assert result["hiddenSurebets"] == {}
    assert result["calls"] == []
    assert result["toasts"] == ["Undo the placed legs first — a bet in progress cannot be hidden."]


def test_an_untouched_slip_is_hidden_until_a_day_after_kickoff() -> None:
    result = _hide({})
    assert isinstance(result, dict)
    kickoff = 1_800_025_200_000  # 2027-01-15T15:00:00Z
    assert result["hiddenSurebets"] == {"fd4b6efa37f2": kickoff + DAY_MS}
    assert result["calls"] == ["save", "close", "filter"]
    assert len(result["toasts"]) == 1


def test_reset_brings_everything_back() -> None:
    assert "hiddenSurebets = {}" in _js_function(JS, "resetFilters")


def test_hidden_surebets_are_filtered_by_id_and_the_button_is_wired() -> None:
    assert "if (hiddenSurebets[sb.id]) return false;" in _js_function(JS, "applyFilters")
    assert "case 'hide-surebet': hideSurebet(element.dataset.slipId); break;" in JS
    assert 'data-action="hide-surebet"' in _js_function(JS, "renderSlip")
