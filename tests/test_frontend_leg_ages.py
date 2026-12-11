"""D8: trust each price before placing it.

Each leg shows when its price was read (`stakes[].fetched_at`, or the re-check
that re-read it), a re-check's `errors` and `stale_prices` are shown instead of
ignored so a partial re-check no longer looks clean, and the row badge says
"re-checked ✓" instead of "live ✓". The pure helpers are lifted out of the
shipped `app.js` and run in node with a fixed clock.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
CATALOG = (ROOT / "frontend/js/i18n.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on this machine")

NOW = 1_800_000_000_000  # a fixed clock, ms

_STUBS = f"""
const NOW = {NOW};
Date.now = () => NOW;
let currentMode = 'prematch';
const VERIFY_FRESH_SECONDS = {{ prematch: 120, live: 30 }};
function tr(text, vars) {{
    return String(text).replace(/\\{{(\\w+)\\}}/g, (whole, name) => (vars && name in vars ? String(vars[name]) : whole));
}}
function escapeHtml(value) {{
    return String(value == null ? '' : value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}}
function bookName(id) {{ return String(id).toUpperCase(); }}
"""

_FUNCTIONS = (
    "parseKickoff",
    "formatAgo",
    "trWithMarkup",
    "legPriceReadAt",
    "oldestLegReadMs",
    "legAgeHtml",
    "legChangedHtml",
    "currentStakes",
    "verifyIssues",
    "verifyIsPartial",
    "verifyIssuesHtml",
    "verifyIsFresh",
    "verifyShortLabel",
)


def _run(body: str) -> Any:
    script = "\n".join([_STUBS, *(_js_function(JS, name) for name in _FUNCTIONS), body])
    result = subprocess.run(
        [str(NODE)], input=script, capture_output=True, text=True,
        encoding="utf-8", check=True, timeout=30,
    )
    return json.loads(result.stdout)


def _iso(seconds_ago: float) -> str:
    """A naive-UTC ISO string `seconds_ago` before NOW, as the API sends it."""
    moment = datetime.fromtimestamp((NOW - seconds_ago * 1000) / 1000, UTC)
    return moment.replace(tzinfo=None).isoformat()


_LEGS = [
    {"bookmaker": "mozzartbet", "outcome_label": "1", "odds": 2.1, "fetched_at": _iso(90)},
    {"bookmaker": "betole", "outcome_label": "X", "odds": 3.4, "fetched_at": _iso(400)},
]


@needs_node
def test_a_leg_age_comes_from_its_own_fetch_time():
    out = _run(f"""
        const legs = {json.dumps(_LEGS)};
        process.stdout.write(JSON.stringify({{
            first: legPriceReadAt(legs[0], null),
            oldest: oldestLegReadMs(legs),
            missing: legPriceReadAt({{ bookmaker: 'wwin', outcome_label: '2' }}, null),
            oneMissing: oldestLegReadMs([legs[0], {{ bookmaker: 'wwin', outcome_label: '2' }}]),
        }}));
    """)
    assert out["first"] == {"ms": NOW - 90_000, "source": "scan"}
    assert out["oldest"] == NOW - 400_000
    # No timestamp is an unknown age, never a fresh one.
    assert out["missing"] is None
    assert out["oneMissing"] is None


@needs_node
def test_a_re_check_that_read_the_same_book_dates_the_leg_from_when_it_was_sent():
    out = _run(f"""
        const legs = {json.dumps(_LEGS)};
        const check = {{
            state: 'ok', at: new Date(NOW - 2000), sentAt: new Date(NOW - 9000),
            data: {{ drift: {{
                '1': {{ new_odds: 2.1, new_bookmaker: 'mozzartbet', changed: false }},
                'X': {{ new_odds: 3.5, new_bookmaker: 'wwin', changed: true }},
            }} }},
        }};
        process.stdout.write(JSON.stringify({{
            same: legPriceReadAt(legs[0], check),
            movedAway: legPriceReadAt(legs[1], check),
            unknownCheck: legPriceReadAt(legs[0], {{ state: 'unknown', sentAt: new Date(NOW), data: check.data }}),
        }}));
    """)
    assert out["same"] == {"ms": NOW - 9000, "source": "recheck"}
    # The best price moved to another book: this leg's own price was not re-read.
    assert out["movedAway"] == {"ms": NOW - 400_000, "source": "scan"}
    assert out["unknownCheck"] == {"ms": NOW - 90_000, "source": "scan"}


@needs_node
def test_the_slip_age_ticks_and_flags_a_price_past_the_budget():
    out = _run(f"""
        const legs = {json.dumps(_LEGS)};
        process.stdout.write(JSON.stringify({{
            fresh: legAgeHtml(legPriceReadAt(legs[0], null), 300, NOW),
            old: legAgeHtml(legPriceReadAt(legs[1], null), 300, NOW),
            unknown: legAgeHtml(null, 300, NOW),
        }}));
    """)
    assert f'data-ago="{NOW - 90_000}">1m ago</span>' in out["fresh"]
    assert "(scan)" in out["fresh"]
    assert 'class="leg-age"' in out["fresh"]
    assert 'class="leg-age leg-age-old"' in out["old"]
    assert "read time unknown" in out["unknown"]


@needs_node
def test_the_slip_shows_when_the_book_last_changed_the_price():
    """B1: MaxBet's own change time is shown, never marked old or refused."""
    leg = {**_LEGS[0], "price_changed_at": _iso(66 * 60)}
    sb = {"id": "s", "stakes": [leg]}
    out = _run(f"""
        const leg = {json.dumps(leg)};
        const sb = {json.dumps(sb)};
        const moved = {{ state: 'ok', data: {{ drift: {{ '1': {{ changed: true, new_odds: 2.2, new_bookmaker: 'mozzartbet' }} }} }} }};
        process.stdout.write(JSON.stringify({{
            shown: legChangedHtml(leg),
            none: legChangedHtml({json.dumps(_LEGS[1])}),
            afterMove: currentStakes(sb, moved)[0].price_changed_at,
            unmoved: currentStakes(sb, null)[0].price_changed_at,
        }}));
    """)
    assert f'data-ago="{NOW - 66 * 60_000}">' in out["shown"]
    assert "price last changed" in out["shown"]
    assert "leg-age-old" not in out["shown"]
    assert out["none"] == ""
    # A re-check that moved the price makes the scan's change time wrong.
    assert out["afterMove"] is None
    assert out["unmoved"] == leg["price_changed_at"]


def test_the_change_time_is_translated_and_in_the_slip():
    assert '"price last changed {ago}": "kvota posljednji put promijenjena {ago}"' in CATALOG
    assert "+ legChangedHtml(leg)" in _js_function(JS, "renderSlip")


_SB = {
    "id": "s1",
    "market_type": "1x2",
    "stakes": [
        {"bookmaker": "mozzartbet", "outcome_label": "1"},
        {"bookmaker": "betole", "outcome_label": "X"},
    ],
}


@needs_node
def test_re_check_errors_and_frozen_legs_make_it_partial():
    data = {
        "errors": ["betole: adapter deadline 20s exceeded"],
        "stale_prices": [
            {"bookmaker": "mozzartbet", "market": "1x2", "label": "1", "price": 2.1},
            {"bookmaker": "mozzartbet", "market": "btts", "label": "GG", "price": 1.8},
            {"bookmaker": "wwin", "market": "1x2", "label": "1", "price": 2.2},
        ],
    }
    out = _run(f"""
        const sb = {json.dumps(_SB)};
        const issues = verifyIssues({json.dumps(data)}, sb);
        process.stdout.write(JSON.stringify({{
            issues,
            html: verifyIssuesHtml(issues),
            clean: verifyIssues({{ errors: [], stale_prices: [] }}, sb),
            otherOnly: verifyIssues({{ stale_prices: [{json.dumps(data["stale_prices"][1])}] }}, sb),
            absent: verifyIssues({{}}, sb),
        }}));
    """)
    assert out["issues"] == {
        "errors": ["betole: adapter deadline 20s exceeded"],
        "stale": [{"bookmaker": "mozzartbet", "label": "1", "price": 2.1}],
        "otherStale": 2,
        "partial": True,
    }
    assert "Not re-read: betole: adapter deadline 20s exceeded" in out["html"]
    assert "MOZZARTBET 1 at 2.10: price frozen, refused" in out["html"]
    assert "2 frozen price(s) elsewhere in this match refused" in out["html"]
    assert out["clean"]["partial"] is False
    # A refused row on another market of the match does not touch this bet.
    assert out["otherOnly"]["partial"] is False
    assert out["otherOnly"]["otherStale"] == 1
    assert out["absent"] == {"errors": [], "stale": [], "otherStale": 0, "partial": False}


@needs_node
def test_the_badge_says_re_checked_and_never_clean_when_partial():
    out = _run("""
        const fresh = { state: 'ok', at: new Date(NOW - 5000) };
        process.stdout.write(JSON.stringify({
            clean: verifyShortLabel(fresh),
            partial: verifyShortLabel({ ...fresh, issues: { partial: true } }),
            stale: verifyShortLabel({ state: 'ok', at: new Date(NOW - 600000), issues: { partial: true } }),
        }));
    """)
    assert out == {"clean": "re-checked ✓", "partial": "partial", "stale": "stale"}


def test_the_old_live_badge_is_gone_in_every_language():
    assert "tr('live ✓')" not in JS
    assert '"live ✓"' not in CATALOG
    assert '"re-checked ✓": "ponovno provjereno ✓"' in CATALOG


def test_the_banner_and_row_show_partial_re_checks():
    banner = _js_function(JS, "renderVerifyBanner")
    assert "fresh && !partial ? 'verify-ok' : 'verify-stale'" in banner
    assert banner.count("${issues}") == 3
    row = _js_function(JS, "buildSurebetRow")
    assert "verifyIsPartial(check) ? 'unknown' : check?.state" in row
    assert "${oddsAge}" in row
    verify = _js_function(JS, "verifySurebet")
    assert "result.issues = verifyIssues(result.data, sb)" in verify
    assert "result.sentAt = sentAt" in verify
    # The once-a-second check must not repaint a partial fresh slip every tick.
    assert "verifyIsFresh(check) && !verifyIsPartial(check)" in _js_function(JS, "tickAges")
    slip = _js_function(JS, "renderSlip")
    assert "legAgeHtml(legPriceReadAt(leg, check), freshnessSnapshot?.ttl_sec, Date.now())" in slip
