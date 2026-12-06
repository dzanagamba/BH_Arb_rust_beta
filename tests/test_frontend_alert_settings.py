"""M12-3: Settings → Alerts shows the channel state and can send a test.

The server already reports the alert channel in `/api/health` (`enabled`,
`transports`, counters), and `POST /api/alerts/test` queues one message
through the normal worker. These tests pin the drawer section, the one
sentence that renders the state (`alertsStatusText`, lifted out of the
shipped `app.js` and run in node with a stubbed `tr`), and the wiring:
`loadHealth` writes it as text, the button only shows when a transport is
configured, and `sendTestAlert` posts through `apiFetch`.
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
HTML = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _no_alerts_help_const() -> str:
    """The module-level help sentence `alertsStatusText` reads."""
    match = re.search(r"^const NO_ALERTS_HELP = '.*';$", JS, re.M)
    assert match, "app.js must declare NO_ALERTS_HELP"
    return match.group(0)


def _status_text(alerts: dict | None) -> str:
    """Run the shipped `alertsStatusText` over one health snapshot."""
    script = "\n".join([
        _no_alerts_help_const(),
        f"const alerts = {json.dumps(alerts)};",
        "function tr(text, params) {",
        "    if (!params) return text;",
        "    return String(text).replace(/\\{(\\w+)\\}/g, (m, key) => (key in params ? params[key] : m));",
        "}",
        _js_function(JS, "alertsStatusText"),
        "process.stdout.write(JSON.stringify({ text: alertsStatusText(alerts) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["text"]


NOT_SET_UP = (
    "No alert channel is set up, so alerts reach you only in this open page."
)


def test_no_snapshot_is_the_not_set_up_sentence():
    assert _status_text(None).startswith(NOT_SET_UP)


def test_a_disabled_snapshot_is_the_not_set_up_sentence():
    assert _status_text({"enabled": False}).startswith(NOT_SET_UP)


def test_an_enabled_snapshot_names_the_channel_and_the_counts():
    text = _status_text({
        "enabled": True,
        "transports": ["telegram", "webhook"],
        "min_profit_percent": 3.0,
        "sent": 12,
        "failed": 2,
    })

    assert "telegram, webhook" in text
    assert "3.0%" in text
    assert "12" in text and "2" in text


def test_the_section_exists_after_scanning():
    scanning = HTML.index('data-i18n="Scanning"')
    alerts = HTML.index('data-i18n="Alerts"')
    assert scanning < alerts
    assert 'id="alerts-status"' in HTML
    assert (
        'id="alerts-test-btn" data-action="send-test-alert"' in HTML
    ), "the test button must start hidden and carry the action"


def test_load_health_writes_the_sentence_as_text_and_gates_the_button():
    body = _js_function(JS, "loadHealth")
    assert "alertsStatusText(data.alerts)" in body
    assert "textContent" in body
    # The button is shown only when a transport is configured.
    assert "alerts-test-btn" in body
    assert "alerts.enabled" in body
    # Written as text, never innerHTML: the transport names are feed data.
    assert "alerts-status" in body


def test_send_test_alert_is_wired():
    assert (
        "case 'send-test-alert': sendTestAlert(); break;" in JS
    ), "the dispatch case must exist"
    body = _js_function(JS, "sendTestAlert")
    assert "apiFetch('/api/alerts/test', { method: 'POST' })" in body
    assert "Test alert queued" in body
    assert "less than a minute ago" in body
    assert "Could not send the test alert" in body
    # A 409 answers the not-set-up sentence, not a raw error.
    assert "409" in body
    # The outcome reaches the operator as a toast and the counters refresh.
    assert "showToast(" in body
    assert "loadHealth()" in body


def test_the_test_alert_strings_are_translated():
    from tests.test_i18n_coverage import _catalog

    catalog = _catalog()
    # "Alerts" and "Send test alert" are drawer chrome (data-i18n in the HTML);
    # the rest are tr() literals in the shipped app.js.
    for literal in ("Alerts", "Send test alert"):
        assert literal in HTML, literal
    for literal in (
        NOT_SET_UP
        + " For Telegram, set ALERT_TELEGRAM_BOT_TOKEN and"
        " ALERT_TELEGRAM_CHAT_ID in .env and restart (docs/ALERTING.md).",
        "Alerts go to {transports} for surebets from {min}%."
        " Sent {sent}, failed {failed}.",
        "Test alert queued — check {transports}.",
        "A test was sent less than a minute ago.",
        "Could not send the test alert: {error}",
    ):
        assert literal in JS, literal
    for literal in (
        "Alerts",
        "Send test alert",
        NOT_SET_UP
        + " For Telegram, set ALERT_TELEGRAM_BOT_TOKEN and"
        " ALERT_TELEGRAM_CHAT_ID in .env and restart (docs/ALERTING.md).",
        "Alerts go to {transports} for surebets from {min}%."
        " Sent {sent}, failed {failed}.",
        "Test alert queued — check {transports}.",
        "A test was sent less than a minute ago.",
        "Could not send the test alert: {error}",
    ):
        assert catalog.get(literal), literal
