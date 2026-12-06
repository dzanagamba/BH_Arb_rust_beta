"""The ticket-filler bookmarklet (frontend/js/bharb-fill.js).

It puts one surebet leg on a bookmaker's slip and types the stake; it must never
place a bet (invariant 9). These checks pin that it clicks only through its
guard, that the guard refuses submit/login/payment controls, that the leg is
handed over as validated data (never code), and that the shipped minified
build is the current source and fits Firefox's bookmark URL limit.

The node tests run the shipped ``bharb-fill.min.js`` against stub ``window`` /
``location`` / ``document`` objects; the real-page proofs are dated in
``config/bookmaker_destinations.json`` (``fill`` blocks).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import build_bookmarklet
from tests.js_helpers import js_function

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "frontend/js/bharb-fill.js").read_text(encoding="utf-8")
MINIFIED = (ROOT / "frontend/js/bharb-fill.min.js").read_text(encoding="utf-8")
APP = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _node(script: str) -> str:
    """Run ``script`` with node and return its UTF-8 stdout.

    The script goes in on stdin (``node -``), not as ``node -e`` text: with the
    minified filler inlined it is longer than Windows' 32,767-character command
    line. ``node -`` evaluates stdin exactly as ``-e`` evaluates its argument.
    """
    return subprocess.run(
        [str(NODE), "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    ).stdout


def _forbid() -> re.Pattern[str]:
    match = re.search(r"const FORBID = /(.+)/i;", SOURCE)
    assert match, "FORBID guard not found"
    return re.compile(match.group(1), re.IGNORECASE)


def test_minified_build_is_current_and_fits_firefox():
    assert build_bookmarklet.main(["--check"]) == 0
    assert len(build_bookmarklet.bookmarklet_href(MINIFIED)) <= build_bookmarklet.MAX_HREF_LENGTH


def test_only_the_guard_clicks():
    clicks = [m.start() for m in re.finditer(r"\.click\(", SOURCE)]
    assert len(clicks) == 1
    guard = SOURCE.index("const safeClick = (el) => {")
    assert guard < clicks[0] < SOURCE.index("};", guard)


@pytest.mark.parametrize(
    "pattern",
    [r"\.submit\(", r"requestSubmit", r"\beval\(", r"new Function", r"[\"']Enter[\"']", r"keydown"],
)
def test_never_submits_or_evaluates(pattern):
    assert not re.search(pattern, SOURCE), pattern


@pytest.mark.parametrize(
    "control",
    [
        "Uplati tiket", "UPLATI", "Uplata", "Uplatite", "Potvrdi", "Ispisi", "Ispiši",
        "Prijavi se", "Uloguj se & Uplati tiket", "Ekspres Tiket", "Freebet",
        "Uplati u poslovnici", "betslip-submit", "express-submit", "Place bet",
        "Odigraj", "Pošalji tiket", "Login",
    ],
)
def test_guard_refuses_submit_like_controls(control):
    assert _forbid().search(control)


@pytest.mark.parametrize(
    "control",
    [
        # What the probes actually click: odds cells, remove/clear controls,
        # the stake field and the "add whole offer" icon.
        "1 2.85", "više 2.5", "GG 1.50", "X2", "outcome", "betslip-remove-selection",
        "ticket-clear-btn", "Remove selection", "Ukloni sve stavke sa listića",
        "stake-part", "arrow-icon", "addRm", "SVE", "icon-cross", "dogTipK",
    ],
)
def test_guard_lets_the_probed_controls_through(control):
    assert not _forbid().search(control)


def _run_bookmarklet(hostname: str, window_name: str, prompt_answer: str | None = None) -> dict:
    stub = f"""
const banners = [];
let prompts = 0;
const el = () => {{
  const node = {{ children: [], attrs: {{}}, textContent: '',
    setAttribute(k, v) {{ this.attrs[k] = v; }}, append(...c) {{ this.children.push(...c); }},
    addEventListener() {{}}, remove() {{}} }};
  return node;
}};
globalThis.location = {{ hostname: {json.dumps(hostname)}, pathname: '/', search: '', hash: '' }};
globalThis.window = globalThis;
globalThis.name = {json.dumps(window_name)};
globalThis.prompt = () => {{ prompts += 1; return {json.dumps(prompt_answer)}; }};
globalThis.document = {{
  getElementById: () => null, querySelector: () => null, querySelectorAll: () => [],
  createElement: el,
  documentElement: {{ appendChild: (b) => banners.push(b.children.map(c => c.textContent).join(' | ')) }},
}};
"""
    driver = stub + MINIFIED + """
setTimeout(() => process.stdout.write(JSON.stringify({
  banners, prompts, last: globalThis.__bharbLastFill || null })), 300);
"""
    return json.loads(_node(driver))


def _encode(leg: dict) -> str:
    """The code exactly as the dashboard builds it (app.js encodeFillLeg)."""
    script = "\n".join([
        "const FILL_PREFIX = 'bharb1:';",
        js_function(APP, "encodeFillLeg"),
        f"process.stdout.write(encodeFillLeg({json.dumps(leg)}));",
    ])
    return _node(script)


LEG = {
    "book": "maxbet", "mode": "prematch", "url": "https://www.maxbet.ba/ba/sportsbook/match/1",
    "event_id": "1", "home": "Željezničar", "away": "Sarajevo", "market_type": "1x2",
    "label": "1", "odds": 2.1, "stake": 10.0, "outcome_id": None, "source_id": "1",
    "source_context": {}, "surebet_id": "sb-1",
}


@needs_node
def test_unsupported_page_says_so_and_asks_for_nothing():
    out = _run_bookmarklet("example.com", _encode(LEG))
    assert out["prompts"] == 0
    assert "not a supported bookmaker page" in out["banners"][-1]


@needs_node
def test_dashboard_code_round_trips_into_the_filler():
    # The leg lacks MaxBet's outcome id, so the filler refuses at once: proof
    # that the data arrived intact (UTF-8 team name included) and that a
    # refusal is shown as "NOT filled".
    out = _run_bookmarklet("www.maxbet.ba", _encode(LEG))
    assert out["prompts"] == 0
    assert out["last"]["book"] == "maxbet"
    assert "Željezničar" in out["banners"][0]
    assert "NOT filled" in out["banners"][-1]
    assert "outcome_id" in out["last"]["result"]["message"]


@needs_node
@pytest.mark.parametrize(
    "bad",
    [
        {**LEG, "code": "alert(1)"},  # an unknown key
        {**LEG, "home": {"x": 1}},  # a non-primitive value
        {**LEG, "source_context": {"x": [1]}},  # a nested container
        {**LEG, "book": "somebook"},  # not a known book
    ],
)
def test_a_leg_that_is_not_plain_known_data_is_refused(bad):
    out = _run_bookmarklet("www.maxbet.ba", _encode(bad))
    assert out["prompts"] == 1  # it asks for a valid code instead
    assert out["last"] is None  # and no filler ran


@needs_node
def test_a_leg_for_another_book_never_runs_here():
    out = _run_bookmarklet("www.maxbet.ba", _encode({**LEG, "book": "wwin"}))
    assert out["prompts"] == 1
    assert out["last"] is None


@needs_node
def test_fill_leg_adds_the_slip_stake_and_odds():
    script = "\n".join([
        js_function(APP, "fillLegFor"),
        "const leg = { destination: { fill: { url: 'https://x', leg: { book: 'wwin', label: '1', odds: 2 } } },",
        "  takenOdds: 2.05, plannedStake: 12.345 };",
        "process.stdout.write(JSON.stringify([fillLegFor({ id: 's1' }, leg), fillLegFor({ id: 's1' }, { destination: {} })]));",
    ])
    out = json.loads(_node(script))
    assert out[0] == {"book": "wwin", "label": "1", "odds": 2.05, "stake": 12.35, "surebet_id": "s1"}
    assert out[1] is None


@needs_node
def test_fill_button_respects_stale_feed_placed_legs_and_stake_support():
    def run(stale: bool, placed: bool, stake_supported: bool) -> str:
        script = "\n".join([
            "const tr = (s, v) => s.replace(/\\{(\\w+)\\}/g, (_, k) => (v || {})[k]);",
            "const bookName = (b) => b;",
            f"const staleFeed = () => {json.dumps(stale)};",
            js_function(APP, "escapeHtml"),
            js_function(APP, "fillButtonHtml"),
            "const leg = { bookmaker: 'wwin', outcome_label: 'Over \"2.5\"', placed: " + json.dumps(placed) + ",",
            "  destination: { fill: { url: 'https://x', stake_supported: " + json.dumps(stake_supported) + ", leg: {} } } };",
            "process.stdout.write(fillButtonHtml({ id: 's1' }, leg));",
        ])
        return _node(script)

    fresh = run(False, False, True)
    assert 'data-action="fill-ticket"' in fresh and "disabled" not in fresh
    assert "Fill ticket" in fresh and "&quot;2.5&quot;" in fresh
    assert "disabled" in run(True, False, True)
    assert run(False, True, True) == ""
    assert "Fill pick" in run(False, False, False)
