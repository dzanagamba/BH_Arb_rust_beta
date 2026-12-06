"""M10-14: the near-miss list is collapsed, greyed and inert.

M10-12 serves `near_misses` in `/api/results`; this row shows them under the
surebet list inside a `<details>` that is closed and labelled "not surebets".
Nothing on it is clickable: no link, no button, no slip, no KPI count.
`nearMissRowHtml` is lifted out of the shipped `app.js` and run in node.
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


def _row(**over) -> dict:
    row = {
        "event_key": "event:1",
        "home_team": "Sarajevo",
        "away_team": "Zeljeznicar",
        "league": "premier_liga_bih",
        "kickoff": "2026-11-16T18:00:00",
        "sport": "football",
        "market_type": "btts",
        "line": "",
        "period": "full_time",
        "settlement": "full_time",
        "margin": 1.0042,
        "bookmakers": ["mbet", "wwin"],
    }
    row.update(over)
    return row


def _render(row: dict) -> str:
    script = "\n".join([
        "const I18N = { bs: {} };",
        "let language = 'en';",
        f"const row = {json.dumps(row)};",
        _js_function(JS, "tr"),
        _js_function(JS, "escapeHtml"),
        _js_function(JS, "capitalizeWords"),
        _js_function(JS, "formatTeamName"),
        _js_function(JS, "parseKickoff"),
        _js_function(JS, "formatKickoff"),
        "function marketLabel(m) { return m; }",
        "function bookName(id) { return id; }",
        _js_function(JS, "nearMissRowHtml"),
        "process.stdout.write(JSON.stringify({ html: nearMissRowHtml(row) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["html"]


def test_a_near_miss_row_shows_how_far_it_is_from_a_surebet():
    html = _render(_row())

    assert "0.42" in html
    assert "Sarajevo" in html
    assert "Zeljeznicar" in html


def test_a_hostile_name_is_escaped():
    html = _render(_row(home_team="<img src=x onerror=1>"))

    # formatTeamName upper-cases the letter after "<", so compare case-insensitively.
    assert "&lt;img" in html.lower()
    assert "<img" not in html.lower()


def test_a_near_miss_row_has_no_link_and_no_button():
    html = _render(_row())

    assert "<a " not in html
    assert "<button" not in html
    assert "data-action" not in html


def test_the_list_is_collapsed_and_labelled():
    assert '<details class="near-misses" id="near-misses" hidden>' in HTML
    assert 'id="near-misses-summary"' in HTML
    assert 'id="near-misses-list"' in HTML


def test_render_is_called_on_both_paths():
    render = _js_function(JS, "renderSurebets")

    assert render.count("renderNearMisses()") >= 2
