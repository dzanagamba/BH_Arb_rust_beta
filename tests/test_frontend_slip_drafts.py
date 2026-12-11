"""A slip re-render must not wipe odds or a stake the operator typed.

`renderSlip()` rebuilds the pane on timers (the re-check going stale, the feed
TTL, a kickoff phase change) and on a bets refresh. The "Odds taken" and
"Stake accepted" inputs were re-created with their planned defaults, so a value
typed while placing a leg, before Mark placed, was lost. The two helpers that
carry the drafts across the rebuild are lifted out of the shipped `app.js` and
run in node against a minimal fake DOM.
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

_FAKE_DOM = """
function fakeInput(kind, label, defaultValue) {
    const input = {
        value: defaultValue, defaultValue, focused: false,
        dataset: { outcomeLabel: label },
        hasAttribute(name) { return name === (kind === 'odds' ? 'data-placed-odds' : 'data-placed-stake'); },
        focus() { this.focused = true; document.activeElement = this; },
    };
    return input;
}
function fakePane(inputs) {
    return {
        inputs,
        querySelectorAll() { return inputs; },
        contains(el) { return inputs.includes(el); },
    };
}
globalThis.document = { activeElement: null };
"""


def _run(body: str) -> dict:
    script = "\n".join([
        _FAKE_DOM,
        _js_function(JS, "captureSlipDrafts"),
        _js_function(JS, "restoreSlipDrafts"),
        body,
    ])
    result = subprocess.run(
        [str(NODE)], input=script, capture_output=True, text=True,
        encoding="utf-8", check=True, timeout=30,
    )
    return json.loads(result.stdout)


def test_typed_odds_and_stake_survive_a_rebuild():
    out = _run("""
        const before = [fakeInput('odds', '1', '2.10'), fakeInput('stake', '1', '48'),
                        fakeInput('odds', 'X', '3.40'), fakeInput('stake', 'X', '30')];
        before[0].value = '2.05';
        before[1].value = '40';
        before[1].focus();
        const drafts = captureSlipDrafts(fakePane(before));
        // The rebuild: fresh inputs with the planned defaults.
        const after = [fakeInput('odds', '1', '2.10'), fakeInput('stake', '1', '49'),
                       fakeInput('odds', 'X', '3.40'), fakeInput('stake', 'X', '31')];
        document.activeElement = null;
        restoreSlipDrafts(fakePane(after), drafts);
        process.stdout.write(JSON.stringify({
            values: after.map(i => i.value), focused: after.map(i => i.focused),
        }));
    """)
    # Typed values come back; untouched legs take the new plan.
    assert out["values"] == ["2.05", "40", "3.40", "31"]
    assert out["focused"] == [False, True, False, False]


def test_untouched_inputs_follow_the_new_plan():
    out = _run("""
        const before = [fakeInput('odds', '1', '2.10'), fakeInput('stake', '1', '48')];
        const drafts = captureSlipDrafts(fakePane(before));
        const after = [fakeInput('odds', '1', '2.12'), fakeInput('stake', '1', '47')];
        restoreSlipDrafts(fakePane(after), drafts);
        process.stdout.write(JSON.stringify({ values: after.map(i => i.value) }));
    """)
    assert out["values"] == ["2.12", "47"]


def test_render_slip_carries_drafts_only_within_the_same_surebet():
    body = _js_function(JS, "renderSlip")
    assert "pane.dataset.slipId === String(sb.id) ? captureSlipDrafts(pane) : null" in body
    assert "restoreSlipDrafts(pane, drafts)" in body
    assert "data-placed-odds data-outcome-label=" in body
    assert "data-placed-stake data-outcome-label=" in body
