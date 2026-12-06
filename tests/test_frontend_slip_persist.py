"""UX1-5: the bet slip survives a page reload.

`slipState` (surebet id → investment / placed legs) used to live in memory
only, so a reload or a phone that dropped the tab forgot which legs were
already placed — mid-bet, with money down at one book. M10-1's stable ids make
the state addressable across a rescan; this row makes it addressable across a
page load, with a 48-hour cap.

The two pure functions are lifted out of the shipped `app.js` and run in node.
A verify verdict must never be persisted: it is a freshness claim.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")

NOW_MS = 1_700_000_000_000
HOUR_MS = 3600 * 1000


def _ttl_const() -> str:
    match = re.search(r"^const SLIP_STATE_TTL_MS = .*$", JS, re.M)
    assert match, "app.js must declare SLIP_STATE_TTL_MS"
    return match.group(0)


def _serialize(state: dict, now_ms: int = NOW_MS) -> str:
    script = "\n".join([
        f"const state = {json.dumps(state)};",
        f"const nowMs = {json.dumps(now_ms)};",
        _ttl_const(),
        _js_function(JS, "serializeSlipState"),
        "process.stdout.write(JSON.stringify({ text: serializeSlipState(state, nowMs) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["text"]


def _parse(text: str | None, now_ms: int = NOW_MS) -> dict:
    script = "\n".join([
        f"const text = {json.dumps(text)};",
        f"const nowMs = {json.dumps(now_ms)};",
        _ttl_const(),
        _js_function(JS, "parseSlipState"),
        "process.stdout.write(JSON.stringify({ state: parseSlipState(text, nowMs) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["state"]


def test_a_placed_leg_round_trips():
    state = {
        "sb-1": {
            "investment": 100,
            "placed": {"1": {"odds": 2.1, "stake": 50}},
            "touched": False,
        }
    }

    restored = _parse(_serialize(state))

    assert restored["sb-1"]["investment"] == 100
    assert restored["sb-1"]["placed"] == {"1": {"odds": 2.1, "stake": 50}}
    assert restored["sb-1"]["savedAt"] == NOW_MS


def test_an_untouched_empty_slip_is_not_stored():
    state = {"sb-1": {"investment": 100, "placed": {}, "touched": False}}

    assert _parse(_serialize(state)) == {}


def test_an_entry_older_than_48_hours_is_dropped():
    old = {"sb-1": {"investment": 100, "placed": {}, "touched": True, "savedAt": NOW_MS - 49 * HOUR_MS}}
    fresh = {"sb-1": {"investment": 100, "placed": {}, "touched": True, "savedAt": NOW_MS - 47 * HOUR_MS}}

    assert _parse(_serialize(old)) == {}
    assert "sb-1" in _parse(_serialize(fresh))


def test_garbage_is_an_empty_state():
    for text in (None, "", "[]", "{bad", "42"):
        assert _parse(text) == {}, text


def test_an_impossible_placed_leg_is_dropped():
    for leg in ({"odds": 1, "stake": 10}, {"odds": "x", "stake": 10},
                {"odds": 2.0, "stake": 0}, {"odds": 2.0, "stake": -2}):
        state = {"sb-1": {"investment": 100, "placed": {"1": leg}, "touched": False}}
        restored = _parse(_serialize(state))
        # The leg is dropped; the entry may still exist but must carry no leg.
        assert not (restored.get("sb-1") or {}).get("placed"), leg


def test_an_impossible_investment_is_dropped():
    for investment in (0, -5, "x"):
        state = {"sb-1": {"investment": investment, "placed": {"1": {"odds": 2, "stake": 10}}}}
        assert _parse(_serialize(state)) == {}, investment


def test_every_slip_edit_saves_and_the_page_restores():
    for name in ("markPlaced", "unmarkPlaced", "setSlipInvestment"):
        assert "saveSlipState()" in _js_function(JS, name), name
    assert "restoreSlipState();" in JS


def test_a_verify_verdict_is_never_persisted():
    assert "verifyState" not in _js_function(JS, "serializeSlipState")
    assert "linkCheckState" not in _js_function(JS, "serializeSlipState")
