"""M10-13: "Fit to book limits" only ever lowers the total stake.

An arbitrage split has to return the same amount on every leg, so keeping a
capped leg at its advisory limit is exactly "use a smaller total". The button
therefore computes the largest whole-KM total whose *existing* `roundedSplit`
keeps every leg under its limit and hands it to `setSlipInvestment`; it never
raises the total and never splits stakes itself.

`fitInvestmentToLimits` and `roundedSplit` are lifted out of the shipped
`app.js` and run in node. The hash pin proves the split algorithm was not
touched (the Python/JS equality is `tests/test_stake_rounding.py`).
"""

from __future__ import annotations

import hashlib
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

# sha256 of `roundedSplit` as shipped. Pinned 2026-11-16 (M10-13); re-pinned
# 2026-12-06 when its cent split moved to `roundStake` so it rounds as
# Python's round() does (tests/test_stake_rounding.py proves the equality).
ROUNDED_SPLIT_SHA256 = (
    "94f0dcb0148c049456b6ddf73e71f2eb9043b6797c3d3459ae236779ea2a0edb"
)


def _run(odds, limits, investment) -> dict:
    script = "\n".join([
        "let stakeRounding = '1';",
        f"const odds = {json.dumps(odds)};",
        f"const limits = {json.dumps(limits)};",
        f"const investment = {json.dumps(investment)};",
        _js_function(JS, "roundStake"),
        _js_function(JS, "roundedSplit"),
        _js_function(JS, "fitInvestmentToLimits"),
        "const total = fitInvestmentToLimits(odds, limits, investment);",
        "process.stdout.write(JSON.stringify({ total, split: total == null ? null : roundedSplit(odds, total) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)


def test_a_capped_leg_lowers_the_total():
    assert _run([2.0, 2.0], [500, 100], 1000)["total"] == 200


def test_no_limit_exceeded_keeps_the_total():
    assert _run([2.1, 2.1], [500, 500], 100)["total"] == 100


def test_three_legs_with_one_small_limit():
    out = _run([1.64, 3.81, 8.22], [0, 0, 5], 50)

    assert out["total"] == 40
    assert all(
        stake <= limit
        for stake, limit in zip(out["split"], [0, 0, 5], strict=True)
        if limit > 0
    )


def test_it_never_raises_the_total():
    grid = [
        ([2.0, 3.0], [0, 0], 100),
        ([2.0, 3.0], [10, 1000], 100),
        ([1.5, 2.5, 4.0], [5, 0, 0], 80),
        ([1.2, 6.0], [1000, 1000], 300),
    ]

    for odds, limits, investment in grid:
        total = _run(odds, limits, investment)["total"]
        assert total is None or total <= investment, (odds, limits)


def test_an_impossible_limit_returns_null():
    assert _run([2.0, 2.0], [0.5, 0.5], 100)["total"] is None


def test_the_button_is_wired():
    assert "case 'fit-limits': fitSlipToLimits(element.dataset.slipId); break;" in JS


def test_rounded_split_is_untouched():
    assert hashlib.sha256(_js_function(JS, "roundedSplit").encode()).hexdigest() == (
        ROUNDED_SPLIT_SHA256
    )


# --- M12-5: a typed-in balance caps a leg below the advisory limit ---

def test_a_free_balance_caps_the_fit_below_the_advisory_limit():
    """Limit 500, typed balance 400 with 200 already open → the fit uses 200.

    ``effectiveLegLimit`` hands ``fitInvestmentToLimits`` the smaller of the
    advisory limit and the free balance, so the largest total whose split
    respects both is 400 KM (a 200 KM leg on the tracked book).
    """
    script = "\n".join([
        "let stakeRounding = '1';",
        "const config = " + json.dumps({"mbet": {"max_stake": 500}}) + ";",
        "const balances = " + json.dumps({"mbet": 400}) + ";",
        "const openByBook = " + json.dumps({"mbet": 200}) + ";",
        _js_function(JS, "freeBalance"),
        _js_function(JS, "effectiveLegLimit"),
        _js_function(JS, "roundStake"),
        _js_function(JS, "roundedSplit"),
        _js_function(JS, "fitInvestmentToLimits"),
        "const limit = effectiveLegLimit('mbet', config, balances, openByBook);",
        "const total = fitInvestmentToLimits([2.0, 2.0], [500, limit], 1000);",
        "process.stdout.write(JSON.stringify({ limit, total }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    out = json.loads(result.stdout)

    assert out["limit"] == 200
    assert out["total"] == 400
