"""D3: alerts that reach the operator.

The alert threshold offers 0.5 % and "my Min filter" (the default stays 3 %),
the page offers once to turn on the chime and browser alerts, and a click on a
surebet notification opens that surebet: the notification carries `/#sb=<id>`,
the service worker hands it to an open dashboard (or opens one there), and the
page reads the hash. The pure pieces are lifted out of the shipped `app.js` and
`sw.js` and run in node.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
SW = (ROOT / "frontend/sw.js").read_text(encoding="utf-8")
HTML = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _node(script: str) -> Any:
    result = subprocess.run(
        [str(NODE)], input=script, capture_output=True, text=True,
        encoding="utf-8", check=True, timeout=30,
    )
    return json.loads(result.stdout)


def _app(expression: str, *names: str) -> Any:
    script = "\n".join([
        *(_js_function(JS, name) for name in names),
        f"process.stdout.write(JSON.stringify({{ value: {expression} }}));",
    ])
    return _node(script)["value"]


@needs_node
def test_min_filter_threshold_follows_the_list_filter():
    calls = {
        "min_15": "effectiveAlertThreshold('min', '1.5')",
        "min_empty": "effectiveAlertThreshold('min', '')",
        "min_bad": "effectiveAlertThreshold('min', 'x')",
        "min_negative": "effectiveAlertThreshold('min', '-2')",
        "half": "effectiveAlertThreshold(0.5, '9')",
        "three": "effectiveAlertThreshold(3, '0')",
    }
    expression = "{" + ", ".join(f"{key}: {call}" for key, call in calls.items()) + "}"
    assert _app(expression, "effectiveAlertThreshold") == {
        "min_15": 1.5,
        "min_empty": 0,
        "min_bad": 0,
        "min_negative": 0,
        "half": 0.5,
        "three": 3,
    }


def test_threshold_options_keep_the_three_percent_default():
    select = HTML[HTML.index('id="alert-threshold"'):]
    select = select[: select.index("</select>")]
    assert re.findall(r'option value="([^"]+)"', select) == ["0.5", "1", "2", "3", "5", "min"]
    assert '<option value="3" selected' in select
    assert re.search(r"^let alertThreshold = 3;$", JS, re.M)
    assert "const PREF_ALERT_THRESHOLDS = [0.5, 1, 2, 3, 5, 'min'];" in JS


@needs_node
def test_the_prompt_shows_once_and_only_when_something_is_off():
    cases = {
        "fresh": "shouldPromptAlerts(false, true, 'default')",
        "seen": "shouldPromptAlerts(true, true, 'default')",
        "all_on": "shouldPromptAlerts(false, false, 'granted')",
        "denied_but_muted": "shouldPromptAlerts(false, true, 'denied')",
        "sound_on_ask_pending": "shouldPromptAlerts(false, false, 'default')",
        "no_api_sound_on": "shouldPromptAlerts(false, false, 'unsupported')",
    }
    expression = "{" + ", ".join(f"{key}: {call}" for key, call in cases.items()) + "}"
    assert _app(expression, "shouldPromptAlerts") == {
        "fresh": True,
        "seen": False,
        "all_on": False,
        "denied_but_muted": True,
        "sound_on_ask_pending": True,
        "no_api_sound_on": False,
    }


def test_the_prompt_asks_only_from_a_click_and_is_remembered():
    accept = _js_function(JS, "acceptAlertPrompt")
    assert "closeAlertPrompt();" in accept
    assert "enableNotifications()" in accept
    assert "localStorage.setItem(ALERT_PROMPT_KEY, '1')" in _js_function(JS, "closeAlertPrompt")
    # The page load only renders the offer; it never asks the browser itself.
    assert "requestPermission" not in _js_function(JS, "renderAlertPrompt")
    assert "case 'alert-prompt-accept': acceptAlertPrompt(); break;" in JS
    assert 'id="alert-prompt"' in HTML


@needs_node
def test_hash_round_trip_and_rejects_anything_else():
    names = ("surebetHash", "surebetIdFromHash")
    expression = """{
        hash: surebetHash('fd4b6efa37f2-2'),
        back: surebetIdFromHash(surebetHash('fd4b6efa37f2-2')),
        bare: surebetIdFromHash('#sb=abc123'),
        other: surebetIdFromHash('#settings'),
        script: surebetIdFromHash('#sb=<script>'),
        empty: surebetIdFromHash(''),
        missing: surebetIdFromHash(undefined),
    }"""
    assert _app(expression, *names) == {
        "hash": "/#sb=fd4b6efa37f2-2",
        "back": "fd4b6efa37f2-2",
        "bare": "abc123",
        "other": None,
        "script": None,
        "empty": None,
        "missing": None,
    }


def test_a_surebet_notification_carries_its_hash():
    body = _js_function(JS, "notifyNewSurebets")
    assert "const url = surebetHash(sb.id);" in body
    assert "data: { url }," in body
    # The page-constructor fallback opens the same surebet on click.
    assert "openSurebetFromHash(url)" in body
    assert "requestPermission" not in body


def test_the_page_follows_the_hash_and_the_worker_message():
    assert "openSurebetFromHash(window.location.hash);" in JS
    assert "window.addEventListener('hashchange'" in JS
    assert "data.type === 'open-surebet'" in JS
    opener = _js_function(JS, "openSurebetFromHash")
    assert "selectSurebet(id)" in opener
    # A surebet the filters hide is reported, not silently not opened.
    assert "filteredSurebets.some(sb => sb.id === id)" in opener


def _worker(clients: str, data: str) -> Any:
    script = "\n".join([
        "const listeners = {};",
        "const log = [];",
        f"const windows = {clients};",
        "const self = {",
        "  location: { origin: 'http://127.0.0.1:8000' },",
        "  addEventListener: (type, handler) => { listeners[type] = handler; },",
        "  skipWaiting() {},",
        "  clients: {",
        "    claim() {},",
        "    matchAll: async () => windows.map(name => ({",
        "      postMessage: message => log.push(['post', name, message]),",
        "      focus: async () => log.push(['focus', name]),",
        "    })),",
        "    openWindow: async url => log.push(['open', url]),",
        "  },",
        "};",
        "const fetch = () => Promise.resolve({});",
        "const caches = { match: async () => null, open: async () => ({ addAll: async () => {} }), keys: async () => [] };",
        SW,
        "let pending;",
        "listeners.notificationclick({",
        f"  notification: {{ data: {data}, close() {{ log.push(['close']); }} }},",
        "  waitUntil(promise) { pending = promise; },",
        "});",
        "pending.then(() => process.stdout.write(JSON.stringify({ log })));",
    ])
    return _node(script)


@needs_node
def test_a_click_with_the_dashboard_open_asks_it_to_open_the_surebet():
    out = _worker("['tab']", "{ url: '/#sb=abc123' }")
    assert out["log"] == [
        ["close"],
        ["post", "tab", {"type": "open-surebet", "url": "/#sb=abc123"}],
        ["focus", "tab"],
    ]


@needs_node
def test_a_click_with_no_dashboard_opens_one_at_the_surebet():
    out = _worker("[]", "{ url: '/#sb=abc123' }")
    assert out["log"] == [["close"], ["open", "/#sb=abc123"]]


@needs_node
def test_a_foreign_target_falls_back_to_the_dashboard():
    out = _worker("[]", "{ url: 'https://evil.example/#sb=abc' }")
    assert out["log"] == [["close"], ["open", "/"]]
    out = _worker("['tab']", "null")
    assert out["log"] == [["close"], ["focus", "tab"]]
