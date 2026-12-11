"""D5: the slip warns when a leg's price stands far above the market.

The badge is display only: it reads ``consensus_odds`` (stamped server-side
from the other books' de-vigged median) and warns at 1.5x or more. The pure
formatter is lifted out of the shipped ``app.js`` and run in node.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
CATALOG = (ROOT / "frontend/js/i18n.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on this machine")

_STUBS = """
function tr(text, vars) {
    return String(text).replace(/\\{(\\w+)\\}/g, (whole, name) => (vars && name in vars ? String(vars[name]) : whole));
}
function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
"""

_FUNCTIONS = ("legConsensusHtml", "currentStakes")


def _run(body: str) -> Any:
    script = "\n".join([_STUBS, *(_js_function(JS, name) for name in _FUNCTIONS), body])
    result = subprocess.run(
        [str(NODE)], input=script, capture_output=True, text=True,
        encoding="utf-8", check=True, timeout=30,
    )
    return json.loads(result.stdout)


@needs_node
def test_a_leg_far_above_consensus_is_flagged_likely_error():
    out = _run("""
        process.stdout.write(JSON.stringify({
            flagged: legConsensusHtml({ bookmaker: 'evlbet', outcome_label: 'GG', odds: 4.10, consensus_odds: 2.3 }),
            ordinary: legConsensusHtml({ bookmaker: 'evlbet', outcome_label: 'GG', odds: 2.5, consensus_odds: 2.3 }),
            low: legConsensusHtml({ bookmaker: 'evlbet', outcome_label: 'GG', odds: 1.9, consensus_odds: 2.3 }),
            unknown: legConsensusHtml({ bookmaker: 'evlbet', outcome_label: 'GG', odds: 4.10, consensus_odds: null }),
            absent: legConsensusHtml({ bookmaker: 'evlbet', outcome_label: 'GG', odds: 4.10 }),
        }));
    """)
    assert "market ≈ 2.30: likely error" in out["flagged"]
    assert "leg-drift-bad" in out["flagged"]
    assert out["ordinary"] == ""
    assert out["low"] == ""
    assert out["unknown"] == ""
    assert out["absent"] == ""


@needs_node
def test_a_moved_price_drops_the_scans_consensus():
    leg = {"bookmaker": "evlbet", "outcome_label": "GG", "odds": 4.10, "consensus_odds": 2.3}
    sb = {"id": "s", "stakes": [leg]}
    out = _run(f"""
        const sb = {json.dumps(sb)};
        const moved = {{ state: 'ok', data: {{ drift: {{ 'GG': {{ changed: true, new_odds: 2.2, new_bookmaker: 'evlbet' }} }} }} }};
        process.stdout.write(JSON.stringify({{
            afterMove: currentStakes(sb, moved)[0].consensus_odds,
            unmoved: currentStakes(sb, null)[0].consensus_odds,
        }}));
    """)
    assert out["afterMove"] is None
    assert out["unmoved"] == 2.3


def test_the_badge_is_translated_and_in_the_slip():
    assert '"market ≈ {odds}: likely error": "tržište ≈ {odds}: vjerovatna greška"' in CATALOG
    assert "+ legConsensusHtml(leg)" in _js_function(JS, "renderSlip")
