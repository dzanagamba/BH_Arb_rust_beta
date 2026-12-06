"""M9-4: the rounded split keeps the best guaranteed return.

Rounding each leg to its nearest whole KM on its own turned thin arbitrages
into sure losses. `rounded_stakes` (Python, used by /api/recalculate) and
`roundedSplit` (the slip, frontend/js/app.js) pick the floor/ceil combination
with the best worst-case profit; these tests pin the improvement and that the
two implementations agree.
"""

from __future__ import annotations

import itertools
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import server.api as api
from engine.pricing_invariant import implied_sum, round_stake, rounded_stakes
from server.app import app
from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
NODE = shutil.which("node")


def _worst_profit(stakes: list[float], odds: list[float]) -> float:
    return min(s * o for s, o in zip(stakes, odds, strict=True)) - sum(stakes)


def test_a_thin_arbitrage_that_naive_rounding_loses_stays_positive():
    odds = [1.64, 3.81, 8.22]  # implied sum 0.9939: a 0.6 % arbitrage
    investment = 50.0
    naive = [round_stake(investment / o / implied_sum(odds), "1") for o in odds]
    best = rounded_stakes(odds, investment, "1")

    assert naive == [31.0, 13.0, 6.0]
    assert _worst_profit(naive, odds) < 0  # the old split lost 0.68 KM for sure
    assert best == [30.0, 13.0, 6.0]
    assert _worst_profit(best, odds) > 0


def test_the_search_is_never_worse_than_rounding_each_leg():
    for a, b, c in itertools.product([1.55, 1.9, 2.45], [3.1, 3.6, 4.2], [3.4, 5.0, 8.3]):
        odds = [a, b, c]
        for investment in (20.0, 50.0, 100.0, 333.0):
            for mode in ("1", "5"):
                best = rounded_stakes(odds, investment, mode)
                naive = [
                    max(1.0 if mode == "1" else 5.0, round_stake(investment / o / implied_sum(odds), mode))
                    for o in odds
                ]
                best_pct = min(s * o for s, o in zip(best, odds, strict=True)) / sum(best)
                naive_pct = min(s * o for s, o in zip(naive, odds, strict=True)) / sum(naive)
                assert best_pct >= naive_pct - 1e-12


def test_every_rounded_stake_is_on_its_grid_and_covers_its_outcome():
    for mode, step in (("1", 1.0), ("5", 5.0)):
        stakes = rounded_stakes([1.2, 9.5, 21.0], 30.0, mode)
        assert all(s >= step and s % step == 0 for s in stakes)


def test_exact_mode_keeps_the_cent_split():
    odds = [2.10, 2.05]
    stakes = rounded_stakes(odds, 100.0, "exact")
    margin = implied_sum(odds)
    assert stakes == [round(100.0 / o / margin, 2) for o in odds]


def test_recalculate_serves_the_searched_split():
    surebet = {
        "id": "sb-m9-4",
        "stakes": [
            {"bookmaker": "mbet", "outcome_label": "1", "odds": 1.64},
            {"bookmaker": "wwin", "outcome_label": "X", "odds": 3.81},
            {"bookmaker": "maxbet", "outcome_label": "2", "odds": 8.22},
        ],
    }
    saved = list(api.cached_surebets)
    api.cached_surebets[:] = [surebet]
    try:
        response = TestClient(app).post(
            "/api/recalculate",
            json={"surebet_id": "sb-m9-4", "investment": 50, "rounding": "1"},
        )
    finally:
        api.cached_surebets[:] = saved
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["stake"] for row in body["stakes"]] == [30.0, 13.0, 6.0]
    assert body["realized"]["realized_profit"] > 0


def _node(script: str) -> str:
    # On stdin (`node -`), not `node -e`: a case table can outgrow Windows'
    # 32,767-character command line.
    return subprocess.run(
        [str(NODE), "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    ).stdout


def _js_splits(cases: list) -> list:
    script = "\n".join([
        "let stakeRounding = '1';",
        _js_function(JS, "roundStake"),
        _js_function(JS, "roundedSplit"),
        f"const cases = {json.dumps(cases)};",
        "const out = cases.map(([odds, inv, mode]) => { stakeRounding = mode; return roundedSplit(odds, inv); });",
        "process.stdout.write(JSON.stringify(out));",
    ])
    return json.loads(_node(script))


@pytest.mark.skipif(NODE is None, reason="node is not on this machine")
def test_the_slip_and_the_api_choose_the_same_split():
    cases = [
        (odds, investment, mode)
        for odds in ([1.64, 3.81, 8.22], [2.10, 2.05], [1.71, 3.7, 7.31], [1.2, 9.5, 21.0])
        for investment in (20, 50, 100, 333)
        for mode in ("1", "5", "exact")
    ]
    js_splits = _js_splits(cases)
    for (odds, investment, mode), js_split in zip(cases, js_splits, strict=True):
        assert js_split == rounded_stakes(odds, float(investment), mode), (odds, investment, mode)


@pytest.mark.skipif(NODE is None, reason="node is not on this machine")
def test_the_slip_rounds_a_cent_exactly_as_python_does():
    """``round()`` is the oracle: a true half-cent tie goes to the even cent.

    100.25 KM at 2.00/2.00 is 50.125 a leg, exactly representable, so Python
    rounds it to 50.12; ``Math.round(v * 100) / 100`` gave 50.13. 123 KM at
    2.85/6.99 is no tie at all: ``v * 100`` itself rounded up onto x.5 and the
    slip showed 35.63 where /api/recalculate served 35.62.
    """
    cases = [
        ([2.0, 2.0], 100.25, "exact"),
        ([2.0, 2.0], 100.75, "exact"),
        ([4.0, 4.0, 4.0, 4.0], 100.5, "exact"),
        ([2.85, 6.99], 123.0, "exact"),
    ]
    assert rounded_stakes([2.0, 2.0], 100.25, "exact") == [50.12, 50.12]
    assert rounded_stakes([2.85, 6.99], 123.0, "exact") == [87.38, 35.62]
    js_splits = _js_splits(cases)
    for (odds, investment, mode), js_split in zip(cases, js_splits, strict=True):
        assert js_split == rounded_stakes(odds, investment, mode), (odds, investment, mode)


@pytest.mark.skipif(NODE is None, reason="node is not on this machine")
def test_the_slip_rounding_mirrors_round_stake_on_every_tie():
    """The >12-leg path and the stake display use ``roundStake`` directly."""
    values = [k / 8 for k in range(0, 4000)] + [k * 5 + 2.5 for k in range(0, 200)]
    values += [0.125, 0.375, 1.005, 1.255, 2.675, 8.345, 1234.565, 35.625]
    cases = [(value, mode) for value in values for mode in ("1", "5", "exact")]
    script = "\n".join([
        "let stakeRounding = '1';",
        _js_function(JS, "roundStake"),
        f"const cases = {json.dumps(cases)};",
        "const out = cases.map(([value, mode]) => { stakeRounding = mode; return roundStake(value); });",
        "process.stdout.write(JSON.stringify(out));",
    ])
    result = _node(script)
    js_values = json.loads(result)
    for (value, mode), js_value in zip(cases, js_values, strict=True):
        assert js_value == round_stake(value, mode), (value, mode)
