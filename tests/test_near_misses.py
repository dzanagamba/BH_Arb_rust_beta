"""M10-12: `/api/results` serves the boards that just missed, separately.

The list answers "is the board alive?" on a thin day. It is display-only: no
odds, stakes or links, never inside `surebets`, never persisted. The dashboard
half is M10-14.
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from server import api
from server.app import app

ROW = {
    "event_key": "event:near-miss",
    "home_team": "Sarajevo",
    "away_team": "Zeljeznicar",
    "league": "premier_liga_bih",
    "kickoff": "2026-11-16T18:00:00",
    "sport": "football",
    "market_type": "btts",
    "line": "",
    "period": "full_time",
    "settlement": "full_time",
    "margin": 1.005,
    "bookmakers": ["mbet", "wwin"],
}


def test_results_serve_near_misses_separately(monkeypatch):
    monkeypatch.setitem(api._near_misses_by_mode, "prematch", [ROW])

    body = TestClient(app).get("/api/results?mode=prematch").json()

    assert body["near_misses"] == [ROW]
    assert ROW["event_key"] not in json.dumps(body["surebets"])


def test_results_serve_an_empty_list_before_a_scan(monkeypatch):
    monkeypatch.delitem(api._near_misses_by_mode, "prematch", raising=False)

    body = TestClient(app).get("/api/results?mode=prematch").json()

    assert body["near_misses"] == []
