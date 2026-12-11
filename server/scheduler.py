"""Unattended scan loop.

Off by default. The FastAPI lifespan always starts the prematch loop, which
scans only while `AUTO_SCAN_PREMATCH_MINUTES` or the dashboard schedule is
positive (M12-6). Live matches were removed (2026-12), so no live loop starts.
A loop never overlaps a manual scan: it asks `start_scan_if_idle` first; a
tick that finds the feed busy retries briefly and is dropped once another scan
has finished. Exceptions are logged and the
loop continues; a scheduler that dies on one bad scrape is worse than no
scheduler.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from config.settings import (
    AUTO_SCAN_FAR_MULTIPLIER,
    AUTO_SCAN_NEAR_WINDOW_HOURS,
    MAINTENANCE_ENABLED,
    MAINTENANCE_INTERVAL_HOURS,
    MAINTENANCE_STARTUP_DELAY_SECONDS,
)
from server.api import (
    live_status,
    run_scan,
    scan_status,
    start_scan_if_idle,
    verified_kickoffs,
)
from server.maintenance import run_maintenance
from server.timeutil import utcnow

logger = logging.getLogger(__name__)


def next_delay_seconds(
    kickoffs: list[datetime],
    now: datetime,
    *,
    base_minutes: int,
    far_multiplier: int,
    near_window_hours: float,
) -> float:
    """Base delay, or base × multiplier when no known kickoff is near.

    M10-11: opt-in and one-directional. An unknown or empty slate, a multiplier
    of 1 and every live feed keep the configured interval; only a prematch loop
    with a known far slate waits a whole multiple of it, so the schedule can
    never scan more often than the operator configured.
    """
    base = base_minutes * 60.0
    if far_multiplier <= 1 or not kickoffs:
        return base            # unknown slate: never slower than configured
    horizon = now + timedelta(hours=near_window_hours)
    if any(now <= kickoff <= horizon for kickoff in kickoffs):
        return base
    return base * far_multiplier


BUSY_RETRY_SECONDS = 30.0
BUSY_RETRY_ATTEMPTS = 4


async def _claim_feed_for_tick(mode: str, minutes_source: Callable[[], int]) -> bool:
    """Claim the feed for a scheduled scan, retrying briefly while it is busy.

    A tick that found the feed held by a re-check (`/api/verify` holds the
    mode lock for tens of seconds) used to be dropped for a whole interval, so
    a 30-minute schedule could go an hour without a scan. The tick now retries
    every `BUSY_RETRY_SECONDS`, a few times. It gives up as soon as a scan has
    finished since the tick (a manual scan already refreshed the feed) or the
    schedule was switched off, so it never scans more often than configured.
    """
    before = scan_status.last_scan_time
    for attempt in range(BUSY_RETRY_ATTEMPTS + 1):
        if await start_scan_if_idle(mode):
            return True
        if attempt == BUSY_RETRY_ATTEMPTS:
            break
        await asyncio.sleep(BUSY_RETRY_SECONDS)
        if scan_status.last_scan_time != before or minutes_source() <= 0:
            return False
    return False


async def scan_loop(mode: str, minutes_source: Callable[[], int]) -> None:
    """Scan on a schedule the operator can change while the loop runs.

    M12-6: the prematch loop is always started, reading its interval through
    ``minutes_source`` each turn, so the dashboard can switch it on and off
    without a restart. ``<= 0`` is a one-minute wait, not an exit; after the
    delay sleep the source is read again, and a value switched off during the
    sleep skips that scan. The live feed keeps its `.env`-only constant.
    """
    while True:
        # The whole turn is guarded: reading the schedule or the slate used to
        # sit outside the `try`, so one exception there ended the loop until a
        # restart, and the error surfaced only when shutdown awaited the task.
        try:
            minutes = minutes_source()
            if minutes <= 0:
                await asyncio.sleep(60)
                continue
            await asyncio.sleep(
                next_delay_seconds(
                    verified_kickoffs(mode),
                    utcnow(),
                    base_minutes=minutes,
                    far_multiplier=AUTO_SCAN_FAR_MULTIPLIER if mode == "prematch" else 1,
                    near_window_hours=AUTO_SCAN_NEAR_WINDOW_HOURS,
                )
            )
            if minutes_source() <= 0:
                continue
            if await _claim_feed_for_tick(mode, minutes_source):
                await run_scan(mode, True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduled %s scan failed; the loop will try again", mode)
            # A failure before the delay sleep must not spin; waiting only ever
            # spaces scans out, never adds one.
            await asyncio.sleep(60)


async def maintenance_loop(
    *,
    interval_hours: float | None = None,
    startup_delay_seconds: float | None = None,
) -> None:
    """Run bounded retention once a day, off the scan path.

    The loop skips a tick while either feed is scanning, and the runner itself
    refuses to overlap a scan write through the process-wide guard. A failure
    is logged and retried on the next tick: maintenance must never stop the
    scheduler or a scan.
    """
    if not MAINTENANCE_ENABLED:
        return
    interval = (
        MAINTENANCE_INTERVAL_HOURS if interval_hours is None else interval_hours
    )
    if interval <= 0:
        return
    delay = (
        MAINTENANCE_STARTUP_DELAY_SECONDS
        if startup_delay_seconds is None
        else startup_delay_seconds
    )
    await asyncio.sleep(max(0.0, delay))
    while True:
        try:
            busy = scan_status.is_scanning or live_status.is_scanning
            if not busy:
                report = await asyncio.to_thread(
                    run_maintenance,
                    vacuum=True,
                    scan_active=lambda: (
                        scan_status.is_scanning or live_status.is_scanning
                    ),
                )
                if report.get("ok"):
                    logger.info(
                        "Maintenance finished: pruned=%s paper=%s vacuumed=%s",
                        report.get("pruned"),
                        report.get("paper"),
                        report.get("vacuumed"),
                    )
                else:
                    logger.info("Maintenance skipped: %s", report.get("skipped"))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Maintenance failed; the loop will try again")
        await asyncio.sleep(interval * 3600)
