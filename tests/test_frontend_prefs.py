"""UX2-1: the operator's own view settings survive a page reload.

The default stake, minimum profit, sort order and market chip used to be saved
nowhere, and `loadConfig` wrote the server defaults over the first two on every
page load. They now live in one `localStorage` key, `prefs`, written by
`serializePrefs` and read back through `parsePrefs`, which keeps only known keys
with valid values.

The two pure functions are lifted out of the shipped `app.js` and run in node.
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


def _const(name: str) -> str:
    match = re.search(rf"^const {name} = .*$", JS, re.M)
    assert match, f"app.js must declare {name}"
    return match.group(0)


def _run(expression: str) -> object:
    script = "\n".join([
        _const("PREF_SORTS"),
        _const("PREF_WINDOWS"),
        _const("PREF_ALERT_THRESHOLDS"),
        _js_function(JS, "serializePrefs"),
        _js_function(JS, "parsePrefs"),
        f"process.stdout.write(JSON.stringify({{ value: {expression} }}));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["value"]


def _parse(raw: object) -> dict:
    value = _run(f"parsePrefs({json.dumps(json.dumps(raw))})")
    assert isinstance(value, dict)
    return value


def test_prefs_round_trip() -> None:
    prefs = {"investment": 500, "minProfit": 1.5, "sort": "kickoff", "market": "btts"}
    assert _run(f"parsePrefs(serializePrefs({json.dumps(prefs)}))") == prefs


def test_parse_prefs_drops_invalid_values() -> None:
    valid = {"minProfit": 2, "sort": "league", "market": "ou_25"}
    for bad in (0, -5, "abc", 1e9):
        assert _parse({**valid, "investment": bad}) == valid
    valid = {"investment": 250, "sort": "profit", "market": ""}
    for bad in (99, -1):
        assert _parse({**valid, "minProfit": bad}) == valid
    valid = {"investment": 250, "minProfit": 1, "market": "btts"}
    assert _parse({**valid, "sort": "x"}) == valid
    valid = {"investment": 250, "minProfit": 1, "sort": "kickoff"}
    for bad in ("<b>", "a" * 41):
        assert _parse({**valid, "market": bad}) == valid


def test_min_profit_zero_is_kept() -> None:
    assert _parse({"minProfit": 0}) == {"minProfit": 0}
    assert _parse({"minProfit": ""}) == {}
    assert _parse({"minProfit": None}) == {}


def test_parse_prefs_survives_bad_json() -> None:
    for text in ("{", "null", "[1]", "7"):
        assert _run(f"parsePrefs({json.dumps(text)})") == {}


def test_unknown_keys_are_not_written() -> None:
    text = _run('serializePrefs({investment: 100, evil: 1})')
    assert isinstance(text, str)
    assert json.loads(text) == {"investment": 100}


def test_saved_prefs_are_applied_after_the_server_defaults() -> None:
    start = JS.index("document.addEventListener('DOMContentLoaded'")
    handler = JS[start:JS.index("});", start)]
    assert "await loadConfig();" in handler
    assert "applySavedPrefs();" in handler
    assert handler.index("applySavedPrefs();") > handler.index("await loadConfig();")


def test_the_dead_run_mode_call_is_gone() -> None:
    assert "setScanRunMode" not in JS


def test_window_round_trips_and_bad_windows_are_dropped() -> None:
    assert _run("parsePrefs(serializePrefs({window: 48}))") == {"window": 48}
    assert _parse({"window": 5}) == {}
    assert _parse({"window": "abc"}) == {}


def test_hidden_books_round_trip_and_are_validated() -> None:
    assert _run("parsePrefs(serializePrefs({hiddenBooks: ['wwin', 'mbet']}))") == {
        "hiddenBooks": ["wwin", "mbet"]
    }
    assert _parse({"hiddenBooks": ["<b>", 7, "ok_1"]}) == {"hiddenBooks": ["ok_1"]}
    many = [f"book_{i}" for i in range(25)]
    assert _parse({"hiddenBooks": many}) == {"hiddenBooks": many[:20]}
    assert _parse({"hiddenBooks": "wwin"}) == {}


def test_alert_threshold_round_trips_and_bad_values_are_dropped() -> None:
    assert _run("parsePrefs(serializePrefs({alertThreshold: 2}))") == {"alertThreshold": 2}
    assert _parse({"alertThreshold": 4}) == {}
    assert _parse({"alertThreshold": "x"}) == {}


def test_alert_threshold_offers_half_a_percent_and_the_min_filter() -> None:
    # D3: 0.5 % and "my Min filter" ('min') are kept; other strings are not.
    assert _run("parsePrefs(serializePrefs({alertThreshold: 0.5}))") == {"alertThreshold": 0.5}
    assert _run("parsePrefs(serializePrefs({alertThreshold: 'min'}))") == {"alertThreshold": "min"}
    assert _parse({"alertThreshold": "0.5"}) == {"alertThreshold": 0.5}
    assert _parse({"alertThreshold": "MIN"}) == {}


def test_hidden_surebets_round_trip_and_are_validated() -> None:
    hidden = {"fd4b6efa37f2": 1800000000000, "fd4b6efa37f2-2": 1800000000000}
    assert _run(f"parsePrefs(serializePrefs({{hidden: {json.dumps(hidden)}}}))") == {"hidden": hidden}
    assert _parse({"hidden": {"<script>": 1800000000000, "abc123": "x", "abcdef": 5}}) == {
        "hidden": {"abcdef": 5}
    }
    many = {f"{i:06x}": 1800000000000 for i in range(250)}
    kept = _parse({"hidden": many})["hidden"]
    assert isinstance(kept, dict) and len(kept) == 200
    assert _parse({"hidden": ["abcdef"]}) == {}
