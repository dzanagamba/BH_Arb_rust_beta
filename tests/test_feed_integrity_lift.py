"""SR12-10: the operator can end a book's SR11-6 recovery by hand.

WHAT THESE TESTS PROVE
----------------------
* A recovering book (quarantined only by the streak) is lifted to healthy,
  and the next healthy scan keeps it healthy.
* A book quarantined for a current fault is not liftable (``None`` / 409).
* After a lift, a faulty scan quarantines the book again: the guard is not
  switched off, only the streak is shortened.
* The route needs the ``admin`` scope when keys are configured.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from test_feed_integrity import _group, _match, _now, _score

from engine.feed_integrity import is_recovering, lift_recovery
from server import api
from server.app import app
from server.auth import ApiKeyStore


def _recovering() -> dict[str, dict]:
    healthy = _match("mbet", 1.90, 1.90)
    previous = {
        "mbet": {
            "state": "quarantined",
            "consecutive_healthy_scans": 0,
            "consecutive_unhealthy_scans": 1,
        }
    }
    scorecard = _score([healthy], [_group([healthy])], previous=previous)
    assert scorecard["mbet"]["reasons"][0] == "recovering"
    return scorecard


def test_a_recovering_book_is_lifted_and_stays_healthy_on_a_clean_scan():
    scorecard = _recovering()

    lifted = lift_recovery(scorecard["mbet"], _now())

    assert lifted is not None
    assert lifted["state"] == "healthy"
    assert lifted["reasons"] == []
    assert lifted["lifted_at"]
    assert lifted["history"][-1]["reasons"] == ["manual_lift"]

    healthy = _match("mbet", 1.90, 1.90)
    after = _score(
        [healthy], [_group([healthy])], previous={"mbet": lifted},
        now=_now() + timedelta(minutes=1),
    )
    assert after["mbet"]["state"] == "healthy"


def test_a_current_fault_cannot_be_lifted():
    stale = _match("mbet", 2.10, 1.90, fetched_at=_now() - timedelta(minutes=30))
    scorecard = _score([stale], [_group([stale])])
    assert scorecard["mbet"]["state"] == "quarantined"
    assert not is_recovering(scorecard["mbet"])

    assert lift_recovery(scorecard["mbet"], _now()) is None


def test_a_fault_after_a_lift_quarantines_again():
    lifted = lift_recovery(_recovering()["mbet"], _now())
    stale = _match("mbet", 2.10, 1.90, fetched_at=_now() - timedelta(minutes=30))

    after = _score([stale], [_group([stale])], previous={"mbet": lifted})

    assert after["mbet"]["state"] == "quarantined"
    assert "stale_prices" in after["mbet"]["reasons"]


@pytest.fixture
def feed(monkeypatch):
    """A prematch scorecard with one recovering and one faulty book."""
    recovering = _recovering()["mbet"]
    faulty = {"state": "quarantined", "reasons": ["stale_prices"], "reason": "stale_prices"}
    monkeypatch.setattr(
        api, "_feed_integrity", {"prematch": {"mbet": recovering, "wwin": faulty}, "live": {}}
    )
    saves: list[int] = []
    monkeypatch.setattr(api, "_save_feed_integrity", lambda: saves.append(1))
    monkeypatch.setattr(api, "API_KEY", "")
    return saves


def test_the_route_lifts_a_recovering_book_and_persists(feed):
    client = TestClient(app)

    response = client.post("/api/feed-integrity/prematch/mbet/lift")

    assert response.status_code == 200
    assert api._feed_integrity["prematch"]["mbet"]["state"] == "healthy"
    assert feed == [1]
    results = client.get("/api/results?mode=prematch").json()
    assert "mbet" not in results["feed_integrity"]["quarantined"]
    assert results["feed_integrity"]["recovery_scans"] >= 1


def test_the_route_refuses_a_current_fault_and_unknown_books(feed):
    client = TestClient(app)

    assert client.post("/api/feed-integrity/prematch/wwin/lift").status_code == 409
    assert api._feed_integrity["prematch"]["wwin"]["state"] == "quarantined"
    assert client.post("/api/feed-integrity/prematch/nobook/lift").status_code == 404
    assert client.post("/api/feed-integrity/sideways/mbet/lift").status_code == 404
    assert feed == []


def test_the_route_refuses_while_a_scan_runs(feed, monkeypatch):
    """The finishing scan rewrites the scorecard from its own snapshot, so a
    lift accepted mid-scan would be lost while the route said "ok"."""
    monkeypatch.setattr(api.scan_status, "is_scanning", True)
    client = TestClient(app)

    response = client.post("/api/feed-integrity/prematch/mbet/lift")

    assert response.status_code == 409
    assert "scan is running" in response.json()["detail"]
    assert api._feed_integrity["prematch"]["mbet"]["state"] != "healthy"
    assert feed == []


def test_the_route_refuses_the_removed_live_feed(feed):
    client = TestClient(app)
    response = client.post("/api/feed-integrity/live/mbet/lift")
    assert response.status_code == 400
    assert response.json()["detail"] == api.LIVE_REMOVED_DETAIL


def test_the_route_needs_the_admin_scope(feed, tmp_path, monkeypatch):
    store = ApiKeyStore(str(tmp_path / "api_keys.json"))
    token, _ = store.create("dashboard", ["read", "scan"])
    monkeypatch.setattr(api, "api_key_store", store)
    client = TestClient(app)

    response = client.post(
        "/api/feed-integrity/prematch/mbet/lift", headers={"X-API-Key": token}
    )

    assert response.status_code == 403
    assert api._feed_integrity["prematch"]["mbet"]["state"] == "quarantined"
