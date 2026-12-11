"""M9-10: small hardening leftovers around the scan's own state.

WHAT THESE TESTS PROVE
----------------------
* A failure while the scan sets itself up cannot leave the feed stuck as
  "scanning". `is_scanning` is set inside the `try` that has the `finally` which
  clears it, so the next scan can claim the feed again.
* `_load_cache` validates the two row lists **before** assigning them. A corrupt
  cache file used to be copied into the live feed first, so every later reader
  had to defend against a dict, a string or a list of strings.
* The per-client rate-limit windows are capped like `server.auth.FailureLimiter`,
  so a long-running server cannot keep one dict entry per address it has seen.

Item 4 of the row (a stale comment about the mode lock) is documentation only
and is not testable; the comment now says what actually holds the feed.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_metrics import isolated_scan as _isolated_scan  # noqa: F401 - pytest fixture

from server import api

# ─── item 1: a failed setup still clears the scanning flag ──────────────────


@pytest.mark.usefixtures("_isolated_scan")
def test_a_setup_failure_does_not_leave_the_feed_scanning(monkeypatch, caplog):
    calls = {"n": 0}

    def flaky_reset():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("health cache reset failed")

    monkeypatch.setattr(api, "_reset_health_cache", flaky_reset)

    with caplog.at_level(logging.ERROR):
        asyncio.run(api.run_scan("prematch"))

    assert api.scan_status.is_scanning is False
    assert calls["n"] >= 2, "the finally must still run its own reset"
    assert any(
        str(error).startswith("Scan error: health cache reset failed")
        for error in api.scan_status.errors
    ), api.scan_status.errors


@pytest.mark.usefixtures("_isolated_scan")
def test_the_feed_can_be_claimed_again_after_a_failed_scan(monkeypatch):
    calls = {"n": 0}

    def flaky_reset():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")

    monkeypatch.setattr(api, "_reset_health_cache", flaky_reset)
    asyncio.run(api.run_scan("prematch"))

    assert asyncio.run(api.start_scan_if_idle("prematch")) is True
    api.scan_status.is_scanning = False


# ─── item 2: a corrupt cache is not copied into the feed ────────────────────

@pytest.fixture
def cache_files(monkeypatch, tmp_path):
    """Point both cache files at tmp_path and silence the other loaders."""
    for loader in (
        "_load_opportunity_metrics",
        "_load_feed_integrity",
        "_load_coverage_budget",
        "_load_scan_cost",
    ):
        monkeypatch.setattr(api, loader, lambda *a, **k: None)
    prematch = tmp_path / "prematch.json"
    live = tmp_path / "live.json"
    monkeypatch.setattr(api, "_PREMATCH_CACHE_FILE", str(prematch))
    monkeypatch.setattr(api, "_LIVE_CACHE_FILE", str(live))
    snapshot = {
        "surebets": list(api.cached_surebets),
        "matches": list(api.cached_matches),
        "report": list(api.cached_match_groups_report),
        "status": api.scan_status.model_dump(),
    }
    yield {"prematch": prematch, "live": live, "snapshot": snapshot}
    api.cached_surebets[:] = snapshot["surebets"]
    api.cached_matches[:] = snapshot["matches"]
    api.cached_match_groups_report[:] = snapshot["report"]
    for key, value in snapshot["status"].items():
        setattr(api.scan_status, key, value)


def _write_cache(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_a_cache_with_a_non_list_payload_is_ignored(cache_files, caplog):
    _write_cache(cache_files["prematch"], {"surebets": {"bad": 1}, "matches": []})

    with caplog.at_level(logging.WARNING):
        api._load_cache()

    assert api.cached_surebets == []
    assert any("is not a list" in record.getMessage() for record in caplog.records)


def test_a_cache_with_a_non_object_row_is_ignored(cache_files, caplog):
    _write_cache(
        cache_files["prematch"],
        {"surebets": [], "matches": ["not-a-row"]},
    )

    with caplog.at_level(logging.WARNING):
        api._load_cache()

    assert api.cached_matches == []
    assert any("is not an object" in record.getMessage() for record in caplog.records)


def test_a_valid_cache_is_still_restored(cache_files):
    # Inside the 30-minute TTL: a fixed clock would make this test fail the
    # moment the wall clock moves past it.
    fresh = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5)
    _write_cache(
        cache_files["prematch"],
        {
            "scan_time": fresh.isoformat(),
            "surebets": [{"id": "sb-1"}],
            "matches": [{"bookmaker": "mbet"}],
            "match_groups": [],
        },
    )

    api._load_cache()

    assert api.cached_surebets == [{"id": "sb-1"}]
    assert api.cached_matches == [{"bookmaker": "mbet"}]
    assert api.scan_status.total_matches == 1


def test_a_pre_purge_cache_rows_are_not_restored(cache_files):
    """Basketball/tennis rows and purged market types never come back."""
    fresh = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5)
    _write_cache(
        cache_files["prematch"],
        {
            "scan_time": fresh.isoformat(),
            "surebets": [
                {"id": "sb-football", "sport": "football", "market_type": "1x2"},
                {"id": "sb-basketball", "sport": "basketball", "market_type": "moneyline"},
                {"id": "sb-moneyline", "sport": "football", "market_type": "total"},
            ],
            "matches": [
                {"bookmaker": "mbet", "sport": "football",
                 "markets": [{"market_type": "1x2"}, {"market_type": "moneyline"}]},
                {"bookmaker": "wwin", "sport": "tennis", "markets": []},
            ],
            "match_groups": [],
        },
    )

    api._load_cache()

    assert [row["id"] for row in api.cached_surebets] == ["sb-football"]
    assert [row["bookmaker"] for row in api.cached_matches] == ["mbet"]
    assert [m["market_type"] for m in api.cached_matches[0]["markets"]] == ["1x2"]


@pytest.mark.parametrize("scan_time", [None, "", "not-a-time", 12345])
def test_a_cache_whose_age_cannot_be_read_is_refused(cache_files, scan_time):
    """The 30-minute replay guard needs the scan time; without it the cache
    used to be restored with no age limit at all."""
    api.cached_surebets[:] = []
    api.cached_matches[:] = []
    payload = {
        "surebets": [{"id": "sb-old"}],
        "matches": [{"bookmaker": "mbet"}],
        "match_groups": [],
    }
    if scan_time is not None:
        payload["scan_time"] = scan_time
    _write_cache(cache_files["prematch"], payload)

    api._load_cache()

    assert api.cached_surebets == []
    assert api.cached_matches == []


# ─── item 3: the per-client windows are capped ─────────────────────────────


def _request(host: str) -> SimpleNamespace:
    return SimpleNamespace(
        state=SimpleNamespace(api_key_id=""),
        client=SimpleNamespace(host=host),
    )


def test_the_client_windows_are_capped(monkeypatch):
    monkeypatch.setattr(api, "_RATE_WINDOW_MAX_CLIENTS", 4)
    bucket: dict[str, list[float]] = {}

    for index in range(20):
        api._enforce_sliding_window(_request(f"10.0.0.{index}"), bucket, 100, "scans")

    assert len(bucket) <= 4
    assert "10.0.0.19" in bucket, "the newest client must survive the trim"


def test_capping_never_blocks_a_client(monkeypatch):
    """A dropped entry is a fresh window, not a lock-out."""
    monkeypatch.setattr(api, "_RATE_WINDOW_MAX_CLIENTS", 2)
    bucket: dict[str, list[float]] = {"10.0.0.1": [1.0]}

    api._enforce_sliding_window(_request("10.0.0.2"), bucket, 1, "scans")
    api._enforce_sliding_window(_request("10.0.0.3"), bucket, 1, "scans")
    # 10.0.0.1 may have been trimmed; either way it gets a fresh window.
    api._enforce_sliding_window(_request("10.0.0.1"), bucket, 1, "scans")

    assert len(bucket) <= 2
