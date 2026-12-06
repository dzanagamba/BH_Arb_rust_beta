"""M9-7: push, half-win and half-loss settlement in the realized profit.

``min(stake × odds)`` assumes every leg settles as a full win or a full loss.
A two-way line market can also push (whole line) or half-win/half-lose (quarter
line), and then the guaranteed profit is below the decisive-outcome figure.
These tests pin the settlement table, the summary/API plumbing and that the
shipped slip computes the same numbers as Python.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import server.api as api
from engine.arbitrage import ArbitrageEngine
from engine.pricing_invariant import outcome_returns, rounding_summary
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue
from server.app import app
from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
NODE = shutil.which("node")


def _row(label: str, odds: float, stake: float, market_type: str = "", line: str = "") -> dict:
    return {
        "outcome_label": label,
        "odds": odds,
        "stake": stake,
        "market_type": market_type,
        "line": line,
    }


def _whole_handicap_rows() -> list[dict]:
    return [
        _row("1 -1", 2.00, 50.62, "asian_handicap", "-1"),
        _row("2 +1", 2.05, 49.38, "asian_handicap", "-1"),
    ]


def _quarter_handicap_rows() -> list[dict]:
    return [
        _row("1 -0.25", 2.10, 50.0, "asian_handicap", "-0.25"),
        _row("2 +0.25", 2.10, 50.0, "asian_handicap", "-0.25"),
    ]


def test_a_whole_handicap_push_is_the_worst_case():
    """Home −1 wins at +2, away +1 wins at 0, and exactly −1 refunds both."""
    rows = _whole_handicap_rows()
    returns = outcome_returns("asian_handicap", -1, rows)
    summary = rounding_summary(rows, investment=100.0, rounding="exact")

    # The push returns exactly the two stakes; every decisive result returns
    # more than that because the pair is an arbitrage.
    assert min(returns) == pytest.approx(100.0)
    assert max(returns) > 101.0
    assert summary["worst_case_return"] == pytest.approx(100.0)
    assert summary["settlement_shortfall"] == pytest.approx(1.23, abs=0.01)
    assert summary["realized_profit"] == pytest.approx(0.0, abs=0.01)
    # The exact profit is what the served margin shows; the push removes it.
    assert summary["exact_profit"] == pytest.approx(1.23, abs=0.01)


def test_a_quarter_handicap_half_result_is_about_half_the_edge():
    """At 0-0, −0.25 half-loses and +0.25 half-wins, not a clean split."""
    rows = _quarter_handicap_rows()
    returns = outcome_returns("asian_handicap", -0.25, rows)
    summary = rounding_summary(rows, investment=100.0, rounding="exact")

    assert min(returns) == pytest.approx(102.5)
    assert summary["worst_case_return"] == pytest.approx(102.5)
    assert summary["settlement_shortfall"] == pytest.approx(2.5)
    assert summary["exact_profit"] == pytest.approx(5.0)
    assert summary["realized_profit"] == pytest.approx(2.5)
    assert summary["realized_profit_percent"] == pytest.approx(2.5)


def test_a_half_total_never_pushes():
    """Over/Under 2.5 settles on 2 or 3 goals, so min(stake × odds) is right."""
    rows = [
        _row("Over 2.5", 2.10, 50.0, "over_under_2_5", "2.5"),
        _row("Under 2.5", 1.95, 50.0, "over_under_2_5", "2.5"),
    ]
    returns = outcome_returns("over_under_2_5", 2.5, rows)
    summary = rounding_summary(rows, investment=100.0, rounding="exact")

    assert min(returns) == pytest.approx(97.5)
    assert summary["worst_case_return"] == pytest.approx(97.5)
    assert summary["settlement_shortfall"] == pytest.approx(0.0)
    assert summary["realized_profit"] == pytest.approx(-2.5)


def test_a_whole_total_pushes_and_loses_the_edge():
    rows = [
        _row("Over 3", 2.00, 50.62, "over_under_3_5", "3"),
        _row("Under 3", 2.05, 49.38, "over_under_3_5", "3"),
    ]
    returns = outcome_returns("over_under_3_5", 3, rows)
    summary = rounding_summary(rows, investment=100.0, rounding="exact")

    assert min(returns) == pytest.approx(100.0)
    assert summary["worst_case_return"] == pytest.approx(100.0)
    assert summary["settlement_shortfall"] == pytest.approx(1.23, abs=0.01)
    assert summary["realized_profit"] == pytest.approx(0.0, abs=0.01)


def test_a_market_without_a_line_keeps_the_decisive_return():
    rows = [
        _row("GG", 2.0, 50.0, "btts"),
        _row("NG", 2.0, 50.0, "btts"),
    ]
    assert outcome_returns("btts", None, rows) == [100.0]
    summary = rounding_summary(rows, investment=100.0, rounding="exact")
    assert summary["worst_case_return"] == pytest.approx(100.0)
    assert summary["settlement_shortfall"] == pytest.approx(0.0)


def test_recalculate_serves_the_settlement_aware_worst_case():
    surebet = {
        "id": "sb-m9-7",
        "market_type": "asian_handicap",
        "stakes": [
            {"bookmaker": "mbet", "outcome_label": "1 -1", "odds": 2.00},
            {"bookmaker": "wwin", "outcome_label": "2 +1", "odds": 2.05},
        ],
    }
    saved = list(api.cached_surebets)
    api.cached_surebets[:] = [surebet]
    try:
        response = TestClient(app).post(
            "/api/recalculate",
            json={
                "surebet_id": "sb-m9-7",
                "investment": 100,
                "rounding": "exact",
            },
        )
    finally:
        api.cached_surebets[:] = saved

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stakes"][0]["market_type"] == "asian_handicap"
    assert body["realized"]["worst_case_return"] == pytest.approx(100.0, abs=0.01)
    assert body["realized"]["settlement_shortfall"] == pytest.approx(1.23, abs=0.01)
    assert body["realized"]["realized_profit"] == pytest.approx(0.0, abs=0.01)
    # The served margin is unchanged; only the worst-case reading is stricter.
    assert body["exact"]["profit"] == pytest.approx(1.23, abs=0.01)


def test_the_engine_records_a_whole_line_at_its_push_return():
    """The served Surebet.realized already includes the push, not just the API."""
    kickoff = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=2)
    matches = [
        Match(
            bookmaker=bookmaker,
            home_team="Sarajevo",
            away_team="Zeljeznicar",
            league="Premier Liga",
            kickoff=kickoff,
            markets=[
                Market(
                    market_type=MarketType.ASIAN_HANDICAP,
                    odds=[
                        OddsValue(label="1 -1", value=home),
                        OddsValue(label="2 +1", value=away),
                    ],
                )
            ],
        )
        for bookmaker, home, away in (
            ("mbet", 2.05, 2.00),
            ("wwin", 2.00, 2.05),
        )
    ]
    group = MatchGroup(
        status="verified",
        canonical_home="Sarajevo",
        canonical_away="Zeljeznicar",
        league="premier_liga",
        kickoff=kickoff,
        matches=matches,
    )

    surebets = ArbitrageEngine().find_surebets(
        [group], min_profit=0.1, investment=100.0
    )

    assert len(surebets) == 1
    surebet = surebets[0]
    assert {stake.market_type for stake in surebet.stakes} == {"asian_handicap"}
    # attach_destinations keeps each leg's own labelled line ("2 +1").
    assert {stake.line for stake in surebet.stakes} == {"-1", "+1"}
    assert surebet.realized is not None
    assert surebet.realized.worst_case_return == pytest.approx(100.0, abs=0.01)
    assert surebet.realized.settlement_shortfall == pytest.approx(2.5, abs=0.01)
    assert surebet.realized.realized_profit == pytest.approx(0.0, abs=0.01)


_SETTLEMENT_CASES = [
    ("asian_handicap", -1.0, [("1 -1", 2.00, 50.62), ("2 +1", 2.05, 49.38)]),
    ("asian_handicap", -0.25, [("1 -0.25", 2.10, 50.0), ("2 +0.25", 2.10, 50.0)]),
    ("asian_handicap", 1.0, [("1 +1", 2.05, 49.38), ("2 -1", 2.00, 50.62)]),
    ("over_under_2_5", 2.5, [("Over 2.5", 2.10, 50.0), ("Under 2.5", 1.95, 50.0)]),
    ("over_under_3_5", 3.0, [("Over 3", 2.00, 50.62), ("Under 3", 2.05, 49.38)]),
    ("total", 221.0, [("Over 221", 1.95, 51.0), ("Under 221", 1.95, 49.0)]),
]


# M10-18: labels without their line. The slip read an empty or missing line as
# 0 and had no "1"/"2" + line fallback, where the Python mirror uses the
# canonical line or falls back to the decisive-outcome return.
_MISSING_LINE_CASES = [
    ("total", 221.0, [("Over", 1.95, 51.0), ("Under", 1.95, 49.0)]),
    ("total", None, [("Over", 1.95, 51.0), ("Under", 1.95, 49.0)]),
    ("over_under_2_5", "", [("Over", 2.10, 50.0), ("Under", 1.95, 50.0)]),
    ("asian_handicap", -1.0, [("1", 2.00, 50.62), ("2", 2.05, 49.38)]),
    ("asian_handicap", None, [("1", 2.00, 50.62), ("2", 2.05, 49.38)]),
]


@pytest.mark.skipif(NODE is None, reason="node is not on this machine")
def test_the_slip_and_python_agree_when_a_label_omits_its_line():
    cases = [
        (market_type, line, [_row(label, odds, stake) for label, odds, stake in rows])
        for market_type, line, rows in _MISSING_LINE_CASES
    ]
    script = "\n".join([
        _js_function(JS, "outcomeReturns"),
        f"const cases = {json.dumps(cases)};",
        "const out = cases.map(([marketType, line, stakes]) => outcomeReturns(marketType, stakes, line));",
        "process.stdout.write(JSON.stringify(out));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    js_returns = json.loads(result.stdout)

    for (market_type, line, stakes), js_row in zip(cases, js_returns, strict=True):
        py_returns = outcome_returns(market_type, line, stakes)
        assert js_row == pytest.approx(py_returns, abs=1e-9), (market_type, line)


@pytest.mark.skipif(NODE is None, reason="node is not on this machine")
def test_the_slip_and_python_agree_on_every_settlement():
    py_cases = [
        (
            market_type,
            line,
            [_row(label, odds, stake) for label, odds, stake in rows],
        )
        for market_type, line, rows in _SETTLEMENT_CASES
    ]
    script = "\n".join([
        _js_function(JS, "outcomeReturns"),
        f"const cases = {json.dumps(py_cases)};",
        "const out = cases.map(([marketType, line, stakes]) => outcomeReturns(marketType, stakes, line));",
        "process.stdout.write(JSON.stringify(out));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    js_returns = json.loads(result.stdout)

    for (market_type, line, rows), js_row in zip(_SETTLEMENT_CASES, js_returns, strict=True):
        py_returns = outcome_returns(
            market_type, line, [_row(label, odds, stake) for label, odds, stake in rows]
        )
        assert len(js_row) == len(py_returns), (market_type, line)
        for js_value, py_value in zip(js_row, py_returns, strict=True):
            assert js_value == pytest.approx(py_value, abs=1e-9), (market_type, line)


@pytest.mark.skipif(NODE is None, reason="node is not on this machine")
def test_the_slip_plans_a_whole_line_at_its_push_return():
    script = "\n".join([
        "let stakeRounding = 'exact';",
        _js_function(JS, "roundStake"),
        _js_function(JS, "roundedSplit"),
        _js_function(JS, "outcomeReturns"),
        _js_function(JS, "planStakes"),
        "const stakes = [",
        "  {outcome_label: '1 -1', odds: 2.00, line: '-1', market_type: 'asian_handicap'},",
        "  {outcome_label: '2 +1', odds: 2.05, line: '-1', market_type: 'asian_handicap'},",
        "];",
        "const plan = planStakes(stakes, 100, {}, 'asian_handicap');",
        "process.stdout.write(JSON.stringify({worst: plan.worst, profit: plan.profit, shortfall: plan.settlementShortfall, stakes: plan.legs.map(l => l.plannedStake)}));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    plan = json.loads(result.stdout)

    assert plan["worst"] == pytest.approx(100.0, abs=0.01)
    assert plan["profit"] == pytest.approx(0.0, abs=0.01)
    assert plan["shortfall"] > 0
    assert len(plan["stakes"]) == 2
