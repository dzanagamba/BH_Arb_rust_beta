"""D6 frontend: surebets grouped by match, with shared-leg hints.

`groupSurebetsByMatch` and `sharedLegIndex` are lifted out of the shipped
app.js and run in node, the way `tests/test_frontend_scan_sync.py` drives its
pure functions. Grouping is a presentation pass over the already filtered
and sorted list: it never hides, drops or re-prices a surebet.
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
I18N = (ROOT / "frontend/js/i18n.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")

KICKOFF = "2026-12-12T18:00:00"


def _sb(id_, home="Boluspor", away="Istanbulspor", market="1x2", profit=5.21,
        event_key="betradar:42", kickoff=KICKOFF, stakes=None):
    if stakes is None:
        stakes = [
            {"bookmaker": "sportplus", "outcome_label": "2", "odds": 2.30},
            {"bookmaker": "mbet", "outcome_label": "1", "odds": 2.10},
        ]
    return {
        "id": id_, "sport": "football", "home_team": home, "away_team": away,
        "league": "TR 1. Lig", "kickoff": kickoff, "market_type": market,
        "profit_percent": profit, "event_key": event_key, "stakes": stakes,
    }


def _run(surebets) -> dict:
    script = "\n".join([
        _js_function(JS, "surebetMatchKey"),
        _js_function(JS, "groupSurebetsByMatch"),
        _js_function(JS, "sharedLegIndex"),
        f"const input = {json.dumps(surebets)};",
        "const before = input.map(sb => sb.id);",
        "const groups = groupSurebetsByMatch(input);",
        "const shared = sharedLegIndex(input);",
        "process.stdout.write(JSON.stringify({"
        " groups: groups.map(g => ({ key: g.key, ids: g.items.map(sb => sb.id) })),"
        " flat: groups.flatMap(g => g.items.map(sb => sb.id)),"
        " shared: shared.map(e => ({ matchKey: e.matchKey, bookmaker: e.bookmaker,"
        " outcome_label: e.outcome_label, odds: e.odds, ids: e.ids })),"
        " inputAfter: input.map(sb => sb.id), before,"
        " keys: input.map(sb => surebetMatchKey(sb)),"
        " sameFirst: groups.length && input.length ? groups[0].items[0] === input[0] : null"
        "}));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30,
    )
    return json.loads(result.stdout)


def test_same_event_key_groups_together_and_a_lone_match_stays_plain():
    out = _run([
        _sb("a1"),
        _sb("b1", home="Sarajevo", away="Zeljeznicar", event_key="betradar:7"),
        _sb("a2", market="double_chance", profit=4.05),
    ])

    assert [g["ids"] for g in out["groups"]] == [["a1", "a2"], ["b1"]]
    assert out["groups"][0]["key"] == "event:betradar:42"


def test_groups_keep_first_appearance_order_and_every_surebet_once():
    # Profit-sorted input interleaves the matches; grouping clusters by match
    # at the position where the match first appears, so the top row stays top.
    out = _run([
        _sb("a1", profit=9.0),
        _sb("b1", home="Sarajevo", away="Zeljeznicar", event_key="betradar:7", profit=8.0),
        _sb("a2", profit=3.0),
        _sb("c1", home="Velez", away="Borac", event_key="betradar:9", profit=2.0),
        _sb("b2", home="Sarajevo", away="Zeljeznicar", event_key="betradar:7", profit=1.0),
    ])

    assert [g["ids"] for g in out["groups"]] == [["a1", "a2"], ["b1", "b2"], ["c1"]]
    assert sorted(out["flat"]) == ["a1", "a2", "b1", "b2", "c1"]
    assert len(out["flat"]) == len(set(out["flat"])) == 5
    assert out["sameFirst"] is True


def test_the_input_list_is_not_mutated():
    out = _run([_sb("a1"), _sb("b1", event_key="betradar:7"), _sb("a2")])

    assert out["inputAfter"] == out["before"] == ["a1", "b1", "a2"]


def test_an_empty_or_missing_list_groups_to_nothing():
    assert _run([])["groups"] == []
    script = "\n".join([
        _js_function(JS, "surebetMatchKey"),
        _js_function(JS, "groupSurebetsByMatch"),
        _js_function(JS, "sharedLegIndex"),
        "process.stdout.write(JSON.stringify({"
        " a: groupSurebetsByMatch(null), b: groupSurebetsByMatch(undefined),"
        " c: sharedLegIndex(null), d: surebetMatchKey(null) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30,
    )
    assert json.loads(result.stdout) == {"a": [], "b": [], "c": [], "d": ""}


def test_without_an_event_key_the_teams_and_kickoff_are_the_key():
    out = _run([
        _sb("a1", event_key=""),
        _sb("a2", event_key="", market="double_chance"),
        _sb("a3", event_key="", kickoff="2026-12-13T18:00:00"),
    ])

    assert [g["ids"] for g in out["groups"]] == [["a1", "a2"], ["a3"]]
    assert out["keys"][0] == out["keys"][1] != out["keys"][2]


def test_without_an_event_key_or_kickoff_matches_never_merge():
    out = _run([
        _sb("a1", event_key="", kickoff=""),
        _sb("a2", event_key="", kickoff=""),
    ])

    assert [g["ids"] for g in out["groups"]] == [["a1"], ["a2"]]


def test_a_leg_shared_between_two_ways_of_one_match_is_indexed():
    out = _run([
        _sb("a1", market="1x2", profit=5.21),
        _sb("a2", market="double_chance", profit=4.05, stakes=[
            {"bookmaker": "sportplus", "outcome_label": "2", "odds": 2.30},
            {"bookmaker": "mbet", "outcome_label": "12", "odds": 1.35},
        ]),
    ])

    assert out["shared"] == [{
        "matchKey": "event:betradar:42", "bookmaker": "sportplus",
        "outcome_label": "2", "odds": 2.3, "ids": ["a1", "a2"],
    }]


def test_the_same_leg_on_different_matches_is_not_one_mispricing():
    out = _run([
        _sb("a1"),
        _sb("b1", home="Sarajevo", away="Zeljeznicar", event_key="betradar:7"),
    ])

    assert out["shared"] == []


def test_a_leg_at_a_different_price_is_not_shared():
    out = _run([
        _sb("a1"),
        _sb("a2", stakes=[
            {"bookmaker": "sportplus", "outcome_label": "2", "odds": 2.45},
            {"bookmaker": "mbet", "outcome_label": "1", "odds": 2.10},
        ]),
    ])

    # Only the identically priced mbet leg is shared.
    assert [e["bookmaker"] for e in out["shared"]] == ["mbet"]


def test_the_render_clusters_rows_under_headers_and_hides_nothing():
    body = _js_function(JS, "renderSurebets")

    assert "groupSurebetsByMatch(surebets)" in body
    assert "sharedLegIndex(surebets)" in body
    assert "buildSurebetGroupHeader(group, shared)" in body
    # Each surebet is still appended exactly once, from its group.
    assert body.count("buildSurebetRow(sb)") == 1
    assert "surebets.forEach(sb => grid.appendChild(buildSurebetRow(sb)))" not in body


def test_the_group_header_escapes_every_server_string():
    body = _js_function(JS, "buildSurebetGroupHeader")

    assert "escapeHtml(formatTeamName(first.home_team))" in body
    assert "escapeHtml(formatTeamName(first.away_team))" in body
    assert "escapeHtml(bookName(entry.bookmaker))" in body
    assert "escapeHtml(entry.outcome_label)" in body
    assert "escapeHtml(when)" in body
    assert "sb-group-header" in body
    assert "sb-group-shared" in body


def test_the_catalog_translates_the_grouping_words():
    assert '"{count} surebets on this match": "{count} sigurnih dobitaka na ovoj utakmici"' in I18N
    assert '"same leg {book} {pick} @ {odds}: {ways}": "ista noga {book} {pick} @ {odds}: {ways}"' in I18N
    assert '"or": "ili"' in I18N


def test_the_group_header_renders_hostile_strings_as_text():
    hostile = 'A <img src=x onerror=alert(1)> B'
    script = "\n".join([
        _js_function(JS, "escapeHtml"),
        _js_function(JS, "capitalizeWords"),
        _js_function(JS, "formatTeamName"),
        _js_function(JS, "parseKickoff"),
        "function formatKickoff() { return '<b>18:00</b>'; }",
        f"function bookName() {{ return {json.dumps(hostile)}; }}",
        "function marketLabel(m) { return m; }",
        "function tr(text, vars) { return vars ? text.replace(/\\{(\\w+)\\}/g,"
        " (w, n) => (n in vars ? String(vars[n]) : w)) : text; }",
        "const document = { createElement: () => ({ setAttribute() {}, innerHTML: '' }) };",
        _js_function(JS, "buildSurebetGroupHeader"),
        "const sb1 = { id: 'a1', home_team: " + json.dumps(hostile) + ","
        " away_team: 'Away', kickoff: '2026-12-12T18:00:00',"
        " market_type: '1x2', profit_percent: 5.21 };",
        "const sb2 = { ...sb1, id: 'a2', market_type: 'double_chance', profit_percent: 4.05 };",
        "const group = { key: 'event:x', items: [sb1, sb2] };",
        "const shared = [{ matchKey: 'event:x', bookmaker: 'b',"
        " outcome_label: " + json.dumps(hostile) + ", odds: 2.3, ids: ['a1', 'a2'] }];",
        "process.stdout.write(buildSurebetGroupHeader(group, shared).innerHTML);",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30,
    )

    assert "<img" not in result.stdout.lower()
    assert "&lt;img" in result.stdout.lower()
    assert "<b>18:00</b>" not in result.stdout
    assert "&lt;b&gt;18:00&lt;/b&gt;" in result.stdout
    assert "2 surebets on this match" in result.stdout


def test_the_group_header_uses_existing_css_tokens_only():
    assert ".sb-group-header" in CSS
    assert ".sb-group-shared" in CSS
    rule = CSS.split(".sb-group-header")[1].split("}")[0]
    assert "var(--" in rule
    assert "#" not in rule  # no new hex value


def test_no_new_json_stringify_call():
    # Display-only grouping adds no fetch/storage serialisation (pinned at 10
    # in tests/test_frontend_xss.py; counted again here so this row's diff is
    # self-evident).
    assert JS.count("JSON.stringify") == 10
