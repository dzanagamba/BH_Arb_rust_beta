"""UX1-1: the dashboard has a Bets tab that lists the logged bets.

The bet log already exists server-side (`GET /api/bets?days=N`,
`docs/BET_LOG.md`) and the slip's **Log bet** writes to it, but before this row
the dashboard never showed it — the only trace was one summary sentence in
Settings. These tests pin the tab and its panel, the request path (through
`apiFetch`, never bare `fetch`), and the row rendering, which is lifted out of
the shipped `app.js` and run in node with stubbed page helpers.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
HTML = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _run(bet: dict) -> str:
    """Render one bet through the shipped `betRowHtml` and return the markup."""
    script = "\n".join([
        f"const bet = {json.dumps(bet)};",
        "function tr(text, params) {",
        "    if (!params) return text;",
        "    return String(text).replace(/\\{(\\w+)\\}/g, (m, key) => (key in params ? params[key] : m));",
        "}",
        _js_function(JS, "escapeHtml"),
        _js_function(JS, "money"),
        _js_function(JS, "capitalizeWords"),
        _js_function(JS, "formatTeamName"),
        _js_function(JS, "parseKickoff"),
        "function marketLabel(market) { return market; }",
        "function bookName(id) { return id; }",
        _settle_results_const(),
        _js_function(JS, "betLegsHtml"),
        _js_function(JS, "betRowHtml"),
        "process.stdout.write(JSON.stringify({ html: betRowHtml(bet) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["html"]


def _bet(**over) -> dict:
    bet = {
        "id": "bet-1",
        "created_at": "2026-11-16T10:00:00",
        "status": "open",
        "home_team": "sarajevo",
        "away_team": "zeljeznicar",
        "market_type": "1x2",
        "investment": 100,
        "profit": None,
        "legs": [
            {
                "bookmaker": "mbet",
                "outcome_label": "1",
                "odds": 2.1,
                "stake": 51.0,
                "accepted_odds": 2.1,
                "accepted_stake": 50.0,
                "result": "",
            },
            {
                "bookmaker": "wwin",
                "outcome_label": "2",
                "odds": 2.0,
                "stake": 49.0,
                "accepted_odds": 2.0,
                "accepted_stake": 49.0,
                "result": "",
            },
        ],
    }
    bet.update(over)
    return bet


def test_the_bets_tab_and_panel_exist():
    assert 'data-tab="bets"' in HTML
    assert 'id="bets-panel"' in HTML
    assert 'id="bets-body"' in HTML


def test_switching_to_the_tab_loads_the_log():
    assert "if (target === 'bets') loadBets();" in JS
    assert "'bets'].includes(tab)" in JS


def test_the_log_is_read_with_the_api_key_helper():
    assert "apiFetch(`/api/bets?days=${betsWindowDays()}`)" in JS
    assert "fetch('/api/bets?" not in JS.replace("apiFetch('/api/bets?", "")


def test_an_open_bet_shows_no_profit():
    html = _run(_bet())

    assert "—" in html
    assert "open" in html
    assert "100.00 KM" in html


def test_a_settled_bet_shows_a_signed_profit():
    won = _run(_bet(status="settled", profit=12.5))
    lost = _run(_bet(status="settled", profit=-3))

    assert "settled" in won
    assert "+12.50" in won
    assert "good" in won
    assert "-3.00" in lost
    assert "bad" in lost


def test_a_hostile_team_name_is_escaped():
    html = _run(_bet(home_team="<script>alert(1)</script>"))

    # formatTeamName upper-cases the letter after "<", so compare case-insensitively;
    # what must hold is that no tag survives.
    assert "&lt;script&gt;" in html.lower()
    assert "<script>" not in html


# --- UX1-2: settle a logged bet from the Bets tab ---

def _settle_results_const() -> str:
    match = re.search(r"^const SETTLE_RESULTS = .*$", JS, re.M)
    assert match, "app.js must declare SETTLE_RESULTS"
    return match.group(0)


def _settle(legs: list[dict]):
    """Run the shipped `settlementBody` over one pick list."""
    script = "\n".join([
        _settle_results_const(),
        f"const legs = {json.dumps(legs)};",
        _js_function(JS, "settlementBody"),
        "process.stdout.write(JSON.stringify({ body: settlementBody(legs) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["body"]


def test_settlement_needs_every_leg():
    assert _settle([
        {"outcome_label": "1", "result": "won"},
        {"outcome_label": "2", "result": ""},
    ]) is None


def test_settlement_rejects_an_unknown_result():
    assert _settle([{"outcome_label": "1", "result": "maybe"}]) is None


def test_a_complete_settlement_is_the_api_body():
    legs = [
        {"outcome_label": "1", "result": "won"},
        {"outcome_label": "2", "result": "lost"},
    ]
    assert _settle(legs) == {"legs": legs}


def test_an_open_bet_offers_the_five_results():
    html = _run(_bet())

    for result in ("won", "half_won", "half_lost", "lost", "void"):
        assert f'value="{result}"' in html
    assert 'data-action="settle-bet"' in html


def test_a_settled_bet_has_no_settle_control():
    html = _run(_bet(status="settled", profit=12.5, legs=[
        {
            "bookmaker": "mbet",
            "outcome_label": "1",
            "odds": 2.1,
            "stake": 51.0,
            "accepted_odds": 2.1,
            "accepted_stake": 50.0,
            "result": "won",
        },
    ]))

    assert 'data-action="settle-bet"' not in html
    assert "<select" not in html
    assert "won" in html


def test_the_settle_action_is_wired():
    assert "case 'settle-bet': settleBet(element.dataset.betId, element); break;" in JS
    body = _js_function(JS, "settleBet")
    assert "apiFetch(" in body
    assert "/settle" in body


def test_the_body_the_dashboard_sends_settles_a_bet(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from server import api
    from server.app import app
    from server.bets import BetStore

    store = BetStore(str(tmp_path / "api-bets.sqlite3"))
    store.initialize()
    monkeypatch.setattr(api, "_bet_store", store)
    client = TestClient(app)

    payload = {
        "surebet_id": "sb-1",
        "mode": "prematch",
        "home_team": "Sarajevo",
        "away_team": "Zeljeznicar",
        "market_type": "btts",
        "investment": 100.0,
        "notes": "",
        "legs": [
            {
                "bookmaker": "mbet",
                "outcome_label": "GG",
                "odds": 2.10,
                "stake": 51.0,
                "accepted_odds": 2.10,
                "accepted_stake": 50.0,
            },
            {
                "bookmaker": "wwin",
                "outcome_label": "NG",
                "odds": 1.95,
                "stake": 49.0,
                "accepted_odds": 1.95,
                "accepted_stake": 49.0,
            },
        ],
    }
    created = client.post("/api/bets", json=payload)
    assert created.status_code == 200
    bet_id = created.json()["id"]

    body = {
        "legs": [
            {"outcome_label": "GG", "result": "won"},
            {"outcome_label": "NG", "result": "lost"},
        ]
    }
    settled = client.post(f"/api/bets/{bet_id}/settle", json=body)

    assert settled.status_code == 200
    assert settled.json()["status"] == "settled"
    assert isinstance(settled.json()["profit"], (int, float))


# --- UX1-3: P/L summary, time window, CSV for that window ---

def _summary_cells(summary: dict) -> list[dict]:
    script = "\n".join([
        f"const summary = {json.dumps(summary)};",
        _js_function(JS, "money"),
        _js_function(JS, "betSummaryCells"),
        "process.stdout.write(JSON.stringify({ cells: betSummaryCells(summary) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["cells"]


def _window(value: str | None) -> int:
    script = "\n".join([
        f"const value = {json.dumps(value)};",
        "const document = { getElementById: () => (value === null ? null : { value }) };",
        _js_function(JS, "betsWindowDays"),
        "process.stdout.write(JSON.stringify({ days: betsWindowDays() }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["days"]


def _summary(**over) -> dict:
    summary = {
        "days": 30,
        "bets": 10,
        "settled_bets": 8,
        "staked": 1000.0,
        "profit": 42.5,
        "roi": 0.0425,
        "bankroll": 1042.5,
        "clv": 0.0125,
        "clv_legs": 6,
    }
    summary.update(over)
    return summary


def test_roi_without_settled_bets_is_a_dash():
    cells = {cell["label"]: cell for cell in _summary_cells(
        _summary(bets=0, settled_bets=0, staked=0.0, profit=0.0, roi=None, clv=None, clv_legs=0)
    )}

    assert cells["ROI"]["value"] == "—"
    assert cells["CLV"]["value"].startswith("—")


def test_a_loss_is_marked_bad():
    cells = {cell["label"]: cell for cell in _summary_cells(
        _summary(profit=-12.3, roi=-0.12, bankroll=987.7)
    )}

    assert cells["Profit"]["tone"] == "bad"
    assert "12.30" in cells["Profit"]["value"]


def test_the_window_defaults_to_30_days():
    assert _window(None) == 30
    assert _window("90") == 90
    assert _window("5") == 30


def test_the_export_uses_the_selected_window():
    assert "/api/bets/export.csv?days=${betsWindowDays()}" in JS


def test_the_settings_summary_still_reads_thirty_days():
    assert "apiFetch('/api/bets/summary?days=30')" in JS


def test_the_bets_panel_has_the_summary_and_window():
    assert 'id="bets-kpis"' in HTML
    assert 'id="bets-window"' in HTML


# --- UX1-4: open stake per bookmaker (advisory) ---

def _exposure(bets: list[dict]) -> list[dict]:
    script = "\n".join([
        f"const bets = {json.dumps(bets)};",
        _js_function(JS, "openExposure"),
        "process.stdout.write(JSON.stringify({ exposure: openExposure(bets) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["exposure"]


def _leg(**over) -> dict:
    leg = {
        "bookmaker": "mbet",
        "outcome_label": "1",
        "odds": 2.1,
        "stake": 50.0,
        "accepted_odds": 2.1,
        "accepted_stake": 50.0,
    }
    leg.update(over)
    return leg


def test_only_open_bets_count():
    exposure = _exposure([
        {"status": "open", "legs": [_leg()]},
        {"status": "settled", "legs": [_leg(stake=30.0, accepted_stake=30.0)]},
    ])

    assert exposure == [{"bookmaker": "mbet", "stake": 50.0, "legs": 1}]


def test_an_unplaced_leg_is_not_exposure():
    exposure = _exposure([
        {"status": "open", "legs": [_leg(accepted_odds=0, accepted_stake=0)]},
    ])

    assert exposure == []


def test_accepted_stake_wins_over_the_planned_stake():
    accepted = _exposure([{"status": "open", "legs": [_leg(stake=50.0, accepted_stake=20.0)]}])
    planned = _exposure([{"status": "open", "legs": [_leg(stake=50.0, accepted_stake=None)]}])

    assert accepted[0]["stake"] == 20.0
    assert planned[0]["stake"] == 50.0


def test_books_are_sorted_by_open_stake():
    exposure = _exposure([
        {"status": "open", "legs": [_leg(stake=10.0, accepted_stake=10.0)]},
        {"status": "open", "legs": [_leg(bookmaker="wwin", stake=30.0, accepted_stake=30.0)]},
    ])

    assert [row["bookmaker"] for row in exposure] == ["wwin", "mbet"]


def test_garbage_stakes_are_ignored():
    exposure = _exposure([
        {"status": "open", "legs": [
            _leg(accepted_stake="abc"),
            _leg(accepted_stake=float("nan")),
            _leg(accepted_stake=-5),
            _leg(accepted_stake=12.5),
        ]},
    ])

    assert exposure == [{"bookmaker": "mbet", "stake": 12.5, "legs": 1}]


def test_the_panel_has_the_exposure_table():
    assert 'id="bets-exposure"' in HTML
    assert 'id="bets-exposure-body"' in HTML


# --- M12-2: cancel a mis-logged bet, reopen a wrongly settled one ---

def test_an_open_bet_has_cancel_but_no_reopen():
    html = _run(_bet())

    assert 'data-action="cancel-bet"' in html
    assert 'data-action="reopen-bet"' not in html
    # The cancel control comes after the settle control.
    assert html.index('data-action="settle-bet"') < html.index('data-action="cancel-bet"')


def test_a_settled_bet_has_reopen_but_no_cancel():
    html = _run(_bet(status="settled", profit=12.5, legs=[
        {
            "bookmaker": "mbet",
            "outcome_label": "1",
            "odds": 2.1,
            "stake": 51.0,
            "accepted_odds": 2.1,
            "accepted_stake": 50.0,
            "result": "won",
        },
    ]))

    assert 'data-action="reopen-bet"' in html
    assert 'data-action="cancel-bet"' not in html
    assert 'data-action="settle-bet"' not in html


def test_a_cancelled_bet_shows_its_status_and_reopen():
    html = _run(_bet(status="cancelled", profit=None, legs=[
        {
            "bookmaker": "mbet",
            "outcome_label": "1",
            "odds": 2.1,
            "stake": 51.0,
            "accepted_odds": 2.1,
            "accepted_stake": 50.0,
        },
    ]))

    assert "cancelled" in html
    assert 'data-action="reopen-bet"' in html
    assert 'data-action="settle-bet"' not in html
    assert "<select" not in html
    # Like a settled one, but the leg line ends at the stake: no result text.
    assert '<div class="bet-leg">mbet · 1 · 2.10 · 50.00 KM</div>' in html
    assert " — " not in html


def test_a_hostile_status_is_escaped_not_translated():
    html = _run(_bet(status="<script>ok()</script>"))

    assert "&lt;script&gt;" in html
    assert "<script" not in html


def test_exposure_ignores_a_cancelled_bet():
    exposure = _exposure([
        {"status": "cancelled", "legs": [_leg()]},
    ])

    assert exposure == []


def test_change_bet_state_confirms_before_it_fetches():
    assert "case 'cancel-bet': changeBetState(element.dataset.betId, 'cancel'); break;" in JS
    assert "case 'reopen-bet': changeBetState(element.dataset.betId, 'reopen'); break;" in JS
    body = _js_function(JS, "changeBetState")
    assert "window.confirm(tr(" in body
    assert "apiFetch(" in body
    # The confirm guards the request, not the other way round.
    assert body.index("window.confirm(tr(") < body.index("apiFetch(")
    assert "/api/bets/${encodeURIComponent(betId)}/${verb}" in body


def test_the_dashboard_round_trips_cancel_and_reopen(tmp_path, monkeypatch):
    """The verb the frontend sends is the route the server serves."""
    from fastapi.testclient import TestClient

    from server import api
    from server.app import app
    from server.bets import BetStore

    store = BetStore(str(tmp_path / "api-bets.sqlite3"))
    store.initialize()
    monkeypatch.setattr(api, "_bet_store", store)
    client = TestClient(app)

    bet_id = client.post("/api/bets", json={
        "surebet_id": "sb-1",
        "mode": "prematch",
        "home_team": "Sarajevo",
        "away_team": "Zeljeznicar",
        "market_type": "btts",
        "investment": 100.0,
        "notes": "",
        "legs": [
            {
                "bookmaker": "mbet",
                "outcome_label": "GG",
                "odds": 2.10,
                "stake": 51.0,
                "accepted_odds": 2.10,
                "accepted_stake": 50.0,
            },
            {
                "bookmaker": "wwin",
                "outcome_label": "NG",
                "odds": 1.95,
                "stake": 49.0,
                "accepted_odds": 1.95,
                "accepted_stake": 49.0,
            },
        ],
    }).json()["id"]

    assert client.post(f"/api/bets/{bet_id}/cancel").status_code == 200
    assert client.get("/api/bets").json()["bets"][0]["status"] == "cancelled"
    assert client.post(f"/api/bets/{bet_id}/reopen").status_code == 200
    assert client.get("/api/bets").json()["bets"][0]["status"] == "open"
