"""Live (in-play) matches were removed from the app (2026-12).

Only prematch (upcoming) matches are scraped, priced and shown. These tests pin
every entry point that used to reach the live feed: the scan endpoint, the
scan claim the scheduler uses, the link checks, the startup cache restore, the
server schedule and the dashboard's mode tabs.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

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
    assert response.json()["detail"] == api.LIVE_REMOVED_DETAIL
    assert started == []


def test_the_scheduler_claim_never_starts_a_live_scan(monkeypatch):
    monkeypatch.setattr(api, "maintenance_running", lambda: False)
    assert asyncio.run(api.start_scan_if_idle("live")) is False
    assert api.live_status.is_scanning is False


def test_live_link_checks_are_refused(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    for path in ("/api/surebets/abc/check-links?mode=live", "/api/verify-links?bookmaker=mozzartbet&mode=live"):
        response = client.post(path)
        assert response.status_code == 400, path
        assert response.json()["detail"] == api.LIVE_REMOVED_DETAIL, path


def test_no_live_scan_loop_starts_even_when_env_asks_for_one(monkeypatch):
    modes: list[str] = []

    async def fake_loop(mode, _interval):
        modes.append(mode)
        await asyncio.sleep(3600)

    from config import settings

    monkeypatch.setattr(app_module, "scan_loop", fake_loop)
    # Every copy a lifespan could read: the setting itself, the api's import
    # and the app module's (which imported it before the removal). Patching
    # only the api's copy could not catch a loop started from the setting.
    monkeypatch.setattr(settings, "AUTO_SCAN_LIVE_MINUTES", 5)
    monkeypatch.setattr(api, "AUTO_SCAN_LIVE_MINUTES", 5, raising=False)
    monkeypatch.setattr(app_module, "AUTO_SCAN_LIVE_MINUTES", 5, raising=False)
    with TestClient(app) as client:
        assert modes == ["prematch"]
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["scheduler"]["live_minutes"] == 0


def test_a_leftover_live_cache_is_not_served_after_restart(monkeypatch):
    Path(api._LIVE_CACHE_FILE).write_text(
        json.dumps({"surebets": [{"id": "old-live"}], "matches": []}), encoding="utf-8"
    )
    monkeypatch.setattr(api, "cached_live_surebets", [])
    with TestClient(app):
        assert api.cached_live_surebets == []


def test_the_dashboard_offers_no_live_feed():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'id="mode-live"' not in html
    assert 'data-mode="live"' not in html
    assert '<option value="live"' not in html
    assert "if (mode !== 'prematch') return; // live matches were removed" in js
