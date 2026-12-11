"""UX2-5: a browser notification for a new surebet, at a threshold you choose.

`enableNotifications` asked for the permission but nothing ever raised a
notification, and the chime fired at a literal 3.0 % written into
`loadResults`. A new surebet at or above `alertThreshold` (1/2/3/5 %) now
chimes and notifies, at most three per result load, never on page load,
never for a signature the page already knows, and never asks for permission.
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
SW = (ROOT / "frontend/sw.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")

_STUBS = """
function tr(text, vars) {
    return String(text).replace(/\\{(\\w+)\\}/g, (whole, name) => (vars && name in vars ? String(vars[name]) : whole));
}
function bookName(id) { return String(id).toUpperCase(); }
function marketLabel(type) { return type; }
function formatTeamName(name) { return name; }
"""


def _sb(sid: str, profit: float, books: tuple[str, ...] = ("betole", "mozzartbet")) -> dict:
    return {
        "id": sid,
        "home_team": "Brighton",
        "away_team": "Universitatea",
        "market_type": "btts",
        "profit_percent": profit,
        "stakes": [
            {"bookmaker": book, "outcome_label": f"o{i}", "odds": 2.1 + profit + i}
            for i, book in enumerate(books)
        ],
    }


def _run(expression: str, data: dict) -> object:
    script = "\n".join([
        _STUBS,
        _js_function(JS, "surebetSignature"),
        _js_function(JS, "newAlertableSurebets"),
        _js_function(JS, "surebetAlertText"),
        f"const data = {json.dumps(data)};",
        f"process.stdout.write(JSON.stringify({{ value: {expression} }}));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["value"]


_THREE = {"list": [_sb("a", 4.2), _sb("b", 2.5), _sb("c", 3.4)]}
_KNOWN_C = "new Set([surebetSignature(data.list[2])])"


def test_only_new_surebets_at_the_threshold_alert() -> None:
    ids = f"newAlertableSurebets(data.list, {_KNOWN_C}, {{t}}).map(sb => sb.id)"
    assert _run(ids.replace("{t}", "3"), _THREE) == ["a"]
    assert _run(ids.replace("{t}", "2"), _THREE) == ["a", "b"]


def test_the_best_comes_first() -> None:
    data = {"list": [_sb("low", 1.5), _sb("high", 6.0), _sb("mid", 3.1)]}
    assert _run("newAlertableSurebets(data.list, new Set(), 1).map(sb => sb.id)", data) == [
        "high",
        "mid",
        "low",
    ]


def test_alert_text_names_the_match_market_and_books() -> None:
    data = {"sb": _sb("fd4b6efa37f2", 4.22)}
    assert _run("surebetAlertText(data.sb)", data) == {
        "title": "4.22% · Brighton – Universitatea",
        "body": "btts · BETOLE, MOZZARTBET",
        "tag": "bh-arb-fd4b6efa37f2",
    }


def test_no_literal_threshold_is_left() -> None:
    assert "profit_percent >= 3.0" not in JS


def test_notifications_never_ask_for_permission() -> None:
    body = _js_function(JS, "notifyNewSurebets")
    assert "requestPermission" not in body
    assert "slice(0, 3)" in body


def test_load_results_notifies_only_when_not_silent() -> None:
    body = _js_function(JS, "loadResults")
    # D3: the threshold resolves through effectiveAlertThreshold ('min' = the list's Min filter).
    assert "effectiveAlertThreshold(alertThreshold, document.getElementById('filter-profit')?.value)" in body
    assert "silent ? [] : newAlertableSurebets(allSurebets, knownSurebetSignatures, threshold)" in body
    assert "notifyNewSurebets(fresh);" in body


def test_the_worker_handles_a_click() -> None:
    assert "notificationclick" in SW
