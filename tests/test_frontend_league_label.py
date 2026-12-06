"""UX2-4: readable league names instead of `auto_…` ids.

A league the mapping learner made up gets an id like
`auto_engleska_liga_kup_1_8_finala`; `formatLeague` alone printed it as
"Auto Engleska Liga Kup 1 8 Finala". `leagueLabel` shows the first leg's own
league text instead, which is what the operator looks for on the book's site.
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


def _label(league: str, listings: dict, books: list[str]) -> str:
    script = "\n".join([
        _js_function(JS, "capitalizeWords"),
        _js_function(JS, "formatLeague"),
        _js_function(JS, "leagueLabel"),
        f"const out = leagueLabel({json.dumps(league)}, {json.dumps(listings)}, {json.dumps(books)});",
        "process.stdout.write(JSON.stringify({ value: out }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    value = json.loads(result.stdout)["value"]
    assert isinstance(value, str)
    return value


def test_a_mapped_league_is_unchanged() -> None:
    listings = {"betole": {"league": "Conference League - League phase"}}
    assert _label("conference_league", listings, ["betole"]) == "Conference League"


def test_an_auto_id_shows_the_first_legs_league() -> None:
    listings = {"sportplus": {"league": "ENGLESKA  LIGA KUP"}, "maxbet": {"league": "EFL Cup"}}
    assert _label("auto_engleska_liga_kup", listings, ["sportplus", "maxbet"]) == "ENGLESKA LIGA KUP"


def test_the_next_leg_is_used_when_the_first_has_no_league() -> None:
    listings = {"sportplus": {"league": ""}, "maxbet": {"league": "EFL Cup"}}
    assert _label("auto_engleska_liga_kup", listings, ["sportplus", "maxbet"]) == "EFL Cup"


def test_without_listings_the_prefix_is_dropped() -> None:
    assert _label("auto_nigerija_premier_league", {}, []) == "Nigerija Premier League"


def test_an_empty_league_stays_empty() -> None:
    assert _label("", {}, []) == ""


def test_both_call_sites_escape_the_label() -> None:
    assert JS.count("escapeHtml(leagueLabel(") == 2
    assert "leagueLabel(" in _js_function(JS, "buildSurebetRow")
    assert "leagueLabel(" in _js_function(JS, "renderSlip")
