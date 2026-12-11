"""Scheduled scans stay off by default and never overlap a manual scan."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scrapers.breaker import breaker_for, reset_breakers
from scrapers.errors import ScrapeKind
from server import api, scheduler
from server.app import app


def test_idle_guard_claims_the_feed_once():
    status, _, _, _, _ = api._state_for("prematch")
    original = status.is_scanning
    status.is_scanning = False
    try:
        assert asyncio.run(api.start_scan_if_idle("prematch")) is True
        assert status.is_scanning is True
        assert asyncio.run(api.start_scan_if_idle("prematch")) is False
    finally:
        status.is_scanning = original


def test_idle_guard_refuses_a_feed_a_verify_holds():
    status, _, _, _, _ = api._state_for("prematch")
    original = status.is_scanning
    status.is_scanning = False
    lock = api._lock_for("prematch")
    try:
        asyncio.run(lock.acquire())
        assert asyncio.run(api.start_scan_if_idle("prematch")) is False
    finally:
        lock.release()
        status.is_scanning = original


def test_the_loop_runs_one_scan_then_cancels(monkeypatch):
    calls: list[str] = []

    async def fake_sleep(_seconds: float) -> None:
        return None

    async def fake_start(mode: str) -> bool:
        return True

    async def fake_run(mode: str, *args) -> None:
        calls.append(mode)
        raise asyncio.CancelledError

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "start_scan_if_idle", fake_start)
    monkeypatch.setattr(scheduler, "run_scan", fake_run)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler.scan_loop("prematch", lambda: 1))
    assert calls == ["prematch"]


def test_the_loop_does_nothing_when_the_feed_is_busy(monkeypatch):
    calls: list[str] = []

    async def fake_sleep(_seconds: float) -> None:
        raise asyncio.CancelledError

    async def fake_run(mode: str, *args) -> None:
        calls.append(mode)

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "run_scan", fake_run)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler.scan_loop("prematch", lambda: 1))
    assert calls == []


def test_a_busy_tick_retries_until_the_feed_is_free(monkeypatch):
    """A re-check holding the feed no longer costs a whole scheduled interval."""
    answers = iter([False, False, True])
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async def fake_start(mode: str) -> bool:
        return next(answers)

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "start_scan_if_idle", fake_start)
    assert asyncio.run(scheduler._claim_feed_for_tick("prematch", lambda: 10)) is True
    assert sleeps == [scheduler.BUSY_RETRY_SECONDS] * 2


def test_a_busy_tick_is_dropped_once_another_scan_finished(monkeypatch):
    """A manual scan that finished meanwhile already refreshed the feed."""
    starts: list[str] = []

    # The scheduler's own `scan_status` reference: another test may rebind
    # `api.scan_status` to a new object, which the scheduler never sees.
    status = scheduler.scan_status

    async def fake_sleep(_seconds: float) -> None:
        status.last_scan_time = datetime(2026, 12, 11, 12, 0)

    async def fake_start(mode: str) -> bool:
        starts.append(mode)
        return False

    monkeypatch.setattr(status, "last_scan_time", None)
    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "start_scan_if_idle", fake_start)
    assert asyncio.run(scheduler._claim_feed_for_tick("prematch", lambda: 10)) is False
    assert starts == ["prematch"]


def test_a_busy_tick_gives_up_after_its_retries(monkeypatch):
    starts: list[str] = []

    async def fake_sleep(_seconds: float) -> None:
        return None

    async def fake_start(mode: str) -> bool:
        starts.append(mode)
        return False

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "start_scan_if_idle", fake_start)
    assert asyncio.run(scheduler._claim_feed_for_tick("prematch", lambda: 10)) is False
    assert len(starts) == scheduler.BUSY_RETRY_ATTEMPTS + 1


def test_a_failure_reading_the_slate_does_not_end_the_loop(monkeypatch):
    """Reading the schedule and the verified kickoffs used to sit outside the
    loop's `try`: one exception there stopped scheduled scans until restart."""
    calls: list[str] = []
    sleeps: list[float] = []
    kickoff_reads = {"count": 0}

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def flaky_kickoffs(mode: str) -> list[datetime]:
        kickoff_reads["count"] += 1
        if kickoff_reads["count"] == 1:
            raise RuntimeError("cache row without a kickoff")
        return []

    async def fake_start(mode: str) -> bool:
        return True

    async def fake_run(mode: str, *args) -> None:
        calls.append(mode)
        raise asyncio.CancelledError

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "verified_kickoffs", flaky_kickoffs)
    monkeypatch.setattr(scheduler, "start_scan_if_idle", fake_start)
    monkeypatch.setattr(scheduler, "run_scan", fake_run)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler.scan_loop("prematch", lambda: 1))
    assert calls == ["prematch"]
    assert sleeps[0] == 60, "a failed turn waits before trying again"


class _FakeClock:
    def __init__(self) -> None:
        self.value = 1000.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def test_the_breaker_skips_a_book_after_the_consecutive_failures(monkeypatch):
    monkeypatch.setattr(api, "BOOK_BACKOFF_AFTER_FAILURES", 3)
    monkeypatch.setattr(api, "AUTO_SCAN_PREMATCH_MINUTES", 10)
    reset_breakers()
    clock = _FakeClock()
    try:
        breaker_for("prematch", "mbet", clock=clock, open_seconds=600.0)
        for _ in range(2):
            api._record_book_result("prematch", "mbet", ScrapeKind.TIMEOUT)
        assert api._breaker("prematch", "mbet").allow() is True
        api._record_book_result("prematch", "mbet", ScrapeKind.TIMEOUT)
        assert api._breaker("prematch", "mbet").allow() is False
        api._record_book_result("prematch", "mbet", ScrapeKind.OK)
        assert api._breaker("prematch", "mbet").allow() is True
        assert api._breaker("prematch", "mbet").snapshot()["consecutive_failures"] == 0
    finally:
        reset_breakers()


def test_the_breaker_cooldown_uses_the_configured_cap(monkeypatch):
    monkeypatch.setattr(api, "BOOK_BACKOFF_AFTER_FAILURES", 1)
    monkeypatch.setattr(api, "BOOK_BACKOFF_MAX_MINUTES", 30)
    monkeypatch.setattr(api, "AUTO_SCAN_PREMATCH_MINUTES", 10)
    reset_breakers()
    clock = _FakeClock()
    try:
        breaker_for(
            "prematch", "mbet", clock=clock, open_seconds=600.0,
            max_open_seconds=30 * 60.0,
        )
        for _ in range(8):
            api._record_book_result("prematch", "mbet", ScrapeKind.TIMEOUT)
            clock.advance(10_000)
            api._breaker("prematch", "mbet").allow()
        api._record_book_result("prematch", "mbet", ScrapeKind.TIMEOUT)
        remaining = api._breaker("prematch", "mbet").snapshot()[
            "cooldown_remaining_seconds"
        ]
        assert 0 < remaining <= 30 * 60.0
    finally:
        reset_breakers()


def test_the_breaker_cooldown_follows_the_dashboard_schedule(monkeypatch):
    """The base cooldown is the effective schedule, not the env value.

    With the env at 0 and a 30-minute dashboard schedule the cooldown used to
    be the 5-minute fallback, so an open breaker closed long before the next
    scheduled scan. A breaker created earlier picks the new base up too.
    """
    monkeypatch.setattr(api, "AUTO_SCAN_PREMATCH_MINUTES", 0)
    monkeypatch.setattr(api, "_schedule_override", None)
    reset_breakers()
    try:
        assert api._breaker("prematch", "mbet").open_seconds == 5 * 60.0
        monkeypatch.setattr(api, "_schedule_override", 30)
        assert api._book_backoff_interval("prematch") == 30
        assert api._breaker("prematch", "mbet").open_seconds == 30 * 60.0
    finally:
        reset_breakers()


# --- M10-11: the opt-in far-slate multiplier (never faster) ---

NOW = datetime(2026, 11, 16, 12, 0)


def _kickoff(hours: float) -> datetime:
    return NOW + timedelta(hours=hours)


def _delay(kickoffs, *, base_minutes=30, far_multiplier=1, near_window_hours=3.0):
    return scheduler.next_delay_seconds(
        kickoffs,
        NOW,
        base_minutes=base_minutes,
        far_multiplier=far_multiplier,
        near_window_hours=near_window_hours,
    )


def test_default_multiplier_is_the_configured_interval():
    base = 30 * 60.0
    assert _delay([]) == base
    assert _delay([_kickoff(1)]) == base
    assert _delay([_kickoff(30)]) == base


def test_a_near_kickoff_keeps_the_base_interval():
    assert _delay([_kickoff(1)], far_multiplier=3) == 30 * 60.0


def test_a_far_slate_waits_longer():
    assert _delay([_kickoff(30)], far_multiplier=3) == 3 * 30 * 60.0


def test_no_known_kickoff_never_waits_longer():
    assert _delay([], far_multiplier=3) == 30 * 60.0


def test_the_delay_is_never_shorter_than_the_base():
    base = 30 * 60.0
    for multiplier in range(1, 7):
        for offset in (0, 1, 2, 3, 4, 30, 72):
            delay = _delay([_kickoff(offset)], far_multiplier=multiplier)
            assert delay >= base, (multiplier, offset)


def test_the_live_loop_is_never_stretched(monkeypatch):
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    async def fake_start(mode: str) -> bool:
        return True

    async def fake_run(mode: str, *args) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "start_scan_if_idle", fake_start)
    monkeypatch.setattr(scheduler, "run_scan", fake_run)
    monkeypatch.setattr(scheduler, "verified_kickoffs", lambda mode: [_kickoff(30)])
    monkeypatch.setattr(scheduler, "AUTO_SCAN_FAR_MULTIPLIER", 3)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler.scan_loop("live", lambda: 5))

    assert slept == [300.0]


# --- M12-6: the dashboard can switch the prematch loop on and off ---

def test_the_loop_waits_a_minute_while_off_and_never_scans(monkeypatch):
    """Off is a wait, not an exit: a dashboard value can switch it back on."""
    slept: list[float] = []
    calls: list[str] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        raise asyncio.CancelledError

    async def fake_run(mode: str, *args) -> None:
        calls.append(mode)

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "run_scan", fake_run)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler.scan_loop("prematch", lambda: 0))

    assert slept == [60.0]
    assert calls == []


def test_a_loop_switched_on_scans_after_the_next_delay(monkeypatch):
    slept: list[float] = []
    calls: list[str] = []
    minutes = {"value": 0}

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        if seconds == 60.0:
            minutes["value"] = 10  # switched on while the loop was waiting

    async def fake_start(mode: str) -> bool:
        return True

    async def fake_run(mode: str, *args) -> None:
        calls.append(mode)
        raise asyncio.CancelledError

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "start_scan_if_idle", fake_start)
    monkeypatch.setattr(scheduler, "run_scan", fake_run)
    monkeypatch.setattr(scheduler, "verified_kickoffs", lambda mode: [])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler.scan_loop("prematch", lambda: minutes["value"]))

    assert slept == [60.0, 600.0]
    assert calls == ["prematch"]


def test_a_loop_switched_off_during_the_sleep_skips_that_scan(monkeypatch):
    slept: list[float] = []
    calls: list[str] = []
    minutes = {"value": 10}

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        if seconds == 600.0:
            minutes["value"] = 0  # switched off while the delay was running
            return
        raise asyncio.CancelledError  # the off-wait ends the test

    async def fake_run(mode: str, *args) -> None:
        calls.append(mode)

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "run_scan", fake_run)
    monkeypatch.setattr(scheduler, "verified_kickoffs", lambda mode: [])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler.scan_loop("prematch", lambda: minutes["value"]))

    assert slept == [600.0, 60.0]
    assert calls == []


def test_the_far_slate_multiplier_applies_to_a_dashboard_value(monkeypatch):
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(scheduler, "verified_kickoffs", lambda mode: [_kickoff(30)])
    monkeypatch.setattr(scheduler, "AUTO_SCAN_FAR_MULTIPLIER", 3)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler.scan_loop("prematch", lambda: 10))

    assert slept == [3 * 10 * 60.0]


# --- M12-6: the dashboard schedule override (route, persistence, health) ---

ALLOWED_SCHEDULE_MINUTES = (0, 10, 15, 30, 60)


def _schedule_client(monkeypatch) -> TestClient:
    monkeypatch.setattr(api, "_schedule_override", None)
    return TestClient(app)


def test_each_allowed_prematch_interval_is_saved_and_reported(monkeypatch):
    client = _schedule_client(monkeypatch)

    for value in ALLOWED_SCHEDULE_MINUTES:
        response = client.post("/api/config/schedule", json={"prematch_minutes": value})
        assert response.status_code == 200, value
        assert response.json() == {"prematch_minutes": value, "prematch_source": "dashboard"}

    # A dashboard value of 0 is an override too: it switches the loop off even
    # when the env had it on.
    assert client.post("/api/config/schedule", json={"prematch_minutes": 0}).status_code == 200
    assert api.prematch_schedule_minutes() == 0


def test_a_disallowed_value_is_422_and_keeps_the_old_schedule(monkeypatch):
    client = _schedule_client(monkeypatch)

    assert client.post("/api/config/schedule", json={"prematch_minutes": 15}).status_code == 200
    for bad in (5, 2, -1, "x", 120):
        response = client.post("/api/config/schedule", json={"prematch_minutes": bad})
        assert response.status_code == 422, bad

    scheduler_block = client.get("/api/health").json()["scheduler"]
    assert scheduler_block["prematch_minutes"] == 15
    assert scheduler_block["prematch_source"] == "dashboard"


def test_the_schedule_route_needs_the_key(tmp_path, monkeypatch):
    from server.auth import ApiKeyStore

    monkeypatch.setattr(api, "_schedule_override", None)
    monkeypatch.setattr(api, "api_key_store", ApiKeyStore(str(tmp_path / "keys.json")))
    monkeypatch.setattr(api, "API_KEY", "secret")
    client = TestClient(app)

    assert client.post("/api/config/schedule", json={"prematch_minutes": 10}).status_code == 401
    headers = {"X-API-Key": "secret"}
    assert client.post("/api/config/schedule", json={"prematch_minutes": 10}, headers=headers).status_code == 200


def test_the_override_survives_a_save_module_reset_and_load(monkeypatch):
    client = _schedule_client(monkeypatch)

    assert client.post("/api/config/schedule", json={"prematch_minutes": 30}).status_code == 200
    saved = json.loads(Path(api._SCHEDULE_FILE).read_text(encoding="utf-8"))
    assert saved == {"prematch_minutes": 30}

    # A restart loses the module state but not the file.
    monkeypatch.setattr(api, "_schedule_override", None)
    api._load_schedule_state()

    assert api.prematch_schedule_minutes() == 30
    assert client.get("/api/health").json()["scheduler"]["prematch_source"] == "dashboard"


def test_a_corrupt_or_unknown_schedule_file_loads_as_no_override(monkeypatch):
    monkeypatch.setattr(api, "_schedule_override", None)
    Path(api._SCHEDULE_FILE).write_text("{not json", encoding="utf-8")
    api._load_schedule_state()
    assert api._schedule_override is None

    # A value outside the allowed set is ignored too, not applied.
    Path(api._SCHEDULE_FILE).write_text(json.dumps({"prematch_minutes": 7}), encoding="utf-8")
    api._load_schedule_state()
    assert api._schedule_override is None


def test_without_an_override_health_reports_the_env_value(monkeypatch):
    client = _schedule_client(monkeypatch)

    scheduler_block = client.get("/api/health").json()["scheduler"]

    assert scheduler_block["prematch_minutes"] == api.AUTO_SCAN_PREMATCH_MINUTES
    assert scheduler_block["prematch_source"] == "env"


def test_no_route_sets_the_live_schedule():
    """Live polling stays `.env`-only: no request field, no assignment."""
    from typing import get_args

    from server import api_models

    fields = api_models.ScheduleUpdateRequest.model_fields
    assert set(fields) == {"prematch_minutes"}
    assert set(get_args(fields["prematch_minutes"].annotation)) == set(ALLOWED_SCHEDULE_MINUTES)

    server_dir = Path(__file__).resolve().parents[1] / "server"
    for path in server_dir.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "AUTO_SCAN_LIVE_MINUTES =" not in source, path
