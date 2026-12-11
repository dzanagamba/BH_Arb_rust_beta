"""Live (in-play) matches were removed from the app (2026-12).

Only prematch (upcoming) matches are scraped, priced and shown. These tests pin
every entry point that used to reach the live feed: the scan endpoint, the
scan claim the scheduler uses, `run_scan` itself, the link checks, the startup
restore of state files written before the removal, the server schedule and the
dashboard's mode tabs.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import api
from server import app as app_module
from server.app import app
from server.auth import ApiKeyStore

ROOT = Path(__file__).resolve().parents[1]


def _client(monkeypatch, tmp_path) -> TestClient:
    monkeypatch.setattr(
        api, "api_key_store", ApiKeyStore(str(tmp_path / "api_keys.json"))
    )
    monkeypatch.setattr(api, "API_KEY", "")
    monkeypatch.setattr(api, "maintenance_running", lambda: False)
    monkeypatch.setattr(api, "_scan_request_times", {})
    return TestClient(app)


def test_a_live_scan_request_is_refused_and_starts_nothing(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    started: list[str] = []

    async def fake_start(mode: str) -> bool:
        started.append(mode)
        return True

    monkeypatch.setattr(api, "start_scan_if_idle", fake_start)

    response = client.post("/api/scan?mode=live")

    assert response.status_code == 400
    assert response.json()["detail"] == "mode must be 'prematch'"
    assert started == []


def test_the_scheduler_claim_never_starts_a_live_scan(monkeypatch):
    monkeypatch.setattr(api, "maintenance_running", lambda: False)
    assert asyncio.run(api.start_scan_if_idle("live")) is False
    assert api.scan_status.is_scanning is False


def test_run_scan_refuses_any_mode_but_prematch():
    with pytest.raises(ValueError, match="prematch"):
        asyncio.run(api.run_scan("live"))


def test_feed_query_parameters_accept_only_prematch(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    assert client.get("/api/status?mode=prematch").status_code == 200
    assert client.get("/api/status?mode=live").status_code == 422
    assert client.get("/api/results?mode=live").status_code == 422


def test_live_link_checks_are_refused(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    for path in ("/api/surebets/abc/check-links?mode=live", "/api/verify-links?bookmaker=mozzartbet&mode=live"):
        response = client.post(path)
        assert response.status_code == 400, path
        assert response.json()["detail"] == "mode must be 'prematch'", path


def test_only_the_prematch_scan_loop_starts(monkeypatch):
    modes: list[str] = []

    async def fake_loop(mode, _interval):
        modes.append(mode)
        await asyncio.sleep(3600)

    monkeypatch.setattr(app_module, "scan_loop", fake_loop)
    with TestClient(app) as client:
        assert modes == ["prematch"]
        health = client.get("/api/health")
        assert health.status_code == 200
        body = health.json()
        assert "live_minutes" not in body["scheduler"]
        assert "live" not in body
        assert all(key.startswith("prematch/") for key in body["scheduler"]["breakers"])


def test_a_leftover_live_cache_is_not_served_after_restart(monkeypatch):
    leftover = Path(api._PREMATCH_CACHE_FILE).parent / "last_live_scan.json"
    leftover.write_text(
        json.dumps({"surebets": [{"id": "old-live"}], "matches": []}), encoding="utf-8"
    )
    monkeypatch.setattr(api, "cached_surebets", [])
    with TestClient(app):
        assert all(row.get("id") != "old-live" for row in api.cached_surebets)


def test_state_files_written_before_the_removal_still_load():
    """A persisted file with a "live" key restores its prematch half only."""
    Path(api._FEED_INTEGRITY_FILE).write_text(
        json.dumps({
            "prematch": {"mbet": {"state": "healthy"}},
            "live": {"wwin": {"state": "quarantined"}},
        }),
        encoding="utf-8",
    )
    Path(api._STALE_PRICE_FILE).write_text(
        json.dumps({
            "stores": {"prematch": {"k": {"bookmaker": "mbet"}}, "live": {"x": {}}},
            "evidence": {"prematch": [], "live": [{"bookmaker": "wwin"}]},
            "checked_at": {"prematch": "2026-12-01T10:00:00", "live": "2026-12-01T09:00:00"},
        }),
        encoding="utf-8",
    )
    Path(api._COVERAGE_BUDGET_FILE).write_text(
        json.dumps({
            "last": {"prematch": {"flag_count": 0}, "live": {"flag_count": 3}},
            "history": {"prematch": [{"mbet": 4}], "live": [{"wwin": 2}]},
            "streaks": {"prematch": {}, "live": {"stale_data": 2}},
        }),
        encoding="utf-8",
    )
    Path(api._OPPORTUNITY_METRICS_FILE).write_text(
        json.dumps({
            "last": {"prematch": {"surebets": 1}, "live": {"surebets": 9}},
            "lifetimes": {"prematch": {}, "live": {"k": {}}},
            "first_seen": {"prematch": {}, "live": {"k": {}}},
            "history": [],
        }),
        encoding="utf-8",
    )
    Path(api._SCAN_COST_FILE).write_text(
        json.dumps({"last": {"prematch": {}, "live": {"books": {}}}, "history": []}),
        encoding="utf-8",
    )

    api._load_feed_integrity()
    api._load_stale_price_state()
    api._load_coverage_budget()
    api._load_opportunity_metrics()
    api._load_scan_cost()

    assert api._feed_integrity == {"prematch": {"mbet": {"state": "healthy"}}}
    assert set(api._stale_price_store) == {"prematch"}
    assert api._stale_price_evidence == {"prematch": []}
    assert api._stale_price_checked_at == {"prematch": "2026-12-01T10:00:00"}
    assert set(api._coverage_budget) == {"prematch"}
    assert api._coverage_history == {"prematch": [{"mbet": 4}]}
    assert api._zero_result_streaks == {"prematch": {}}
    assert api._opportunity_by_mode == {"prematch": {"surebets": 1}}
    assert set(api._crossing_lifetimes) == {"prematch"}
    assert set(api._first_seen) == {"prematch"}
    assert set(api._scan_cost) == {"prematch"}


def test_the_dashboard_offers_no_live_feed():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'id="mode-live"' not in html
    assert 'data-mode="live"' not in html
    assert '<option value="live"' not in html
    assert "mode=live" not in js
