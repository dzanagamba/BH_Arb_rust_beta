"""SR3-3: one Chromium per scan, a fresh context per book.

Every browser-backed scrape used to start its own Playwright and Chromium. A
scan of the three browser books therefore launched three browsers, and wwin's
two code paths each launched one. This module owns a per-scan pool instead:

* the first ``context()`` launches Playwright + Chromium through
  ``launch_browser()`` (the same stealth configuration as before);
* every book gets a **fresh context** on that browser, so cookies and cache
  never cross books;
* the browser is recycled after ``BROWSER_MAX_PAGES`` contexts or
  ``BROWSER_MAX_AGE_SECONDS``; a browser that reports disconnected is replaced
  at the next acquisition. A hung browser that still reports connected is
  replaced when the age limit is reached.

``run_scan`` opens the pool around the scraping gather, so a scan shares one
browser. A standalone ``scrape()`` (a probe, a capture script, a test) has no
active pool and gets a private one-shot pool from ``browser_session()``.

The deep-link verifier does not use the scan pool: it calls ``launch_browser()``
directly, keeping its own isolated context so a scraper session can never
influence a link check.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import partial
from typing import Any

from playwright.async_api import Error as PlaywrightError

from config.settings import BROWSER_MAX_AGE_SECONDS, BROWSER_MAX_PAGES
from scrapers.errors import LocalSetupError, ScrapeKind
from server.observability import metrics

logger = logging.getLogger(__name__)

Launch = Callable[[], Awaitable[tuple[Any, Any, Any]]]

_ACTIVE: ContextVar[BrowserPool | None] = ContextVar("bh_browser_pool", default=None)


class BrowserPool:
    """A lazily launched Chromium, recycled on a page/age budget.

    ``launch`` and ``clock`` are seams for tests: the default launcher is
    ``scrapers.base.launch_browser`` and the default clock is
    ``time.monotonic``. The pool never raises from ``aclose()``; a close
    failure is logged because the scan is already ending.
    """

    def __init__(
        self,
        *,
        max_pages: int | None = None,
        max_age_seconds: float | None = None,
        launch: Launch | None = None,
        clock: Callable[[], float] = time.monotonic,
        record_har_path: str | None = None,
        har_path: str | None = None,
    ) -> None:
        self._max_pages = BROWSER_MAX_PAGES if max_pages is None else max_pages
        self._max_age = (
            BROWSER_MAX_AGE_SECONDS if max_age_seconds is None else max_age_seconds
        )
        self._launch = launch
        self._clock = clock
        # SR4-8: the capture script records one book's HAR through the pool; a
        # replay test serves one from a committed HAR. A scan leaves both None.
        self._record_har_path = record_har_path
        self._har_path = har_path
        self._playwright: Any | None = None
        self._browser: Any | None = None
        self._first_context: Any | None = None
        self._started = 0.0
        self._pages = 0
        # SR10-1: the three browser books acquire at the same moment. Without a
        # lock each saw `_browser is None`, each launched its own Chromium, and
        # only the last one was ever closed. The lock covers the recycle/launch
        # decision and the context creation; the scrape itself runs outside it.
        self._lock = asyncio.Lock()
        self._open_contexts = 0
        # SR11-5: a launch that failed (Chromium not installed, a broken
        # install) is remembered for this pool's life — one scan — so the other
        # browser books fail with the same one-line reason instead of each
        # retrying the launch and logging Playwright's install banner.
        self._launch_error: str | None = None

    async def _start(self) -> None:
        launch: Launch
        if self._launch is None:
            from scrapers.base import launch_browser

            # A scan calls the launcher exactly as before; only a capture run
            # passes the recording path (SR4-8).
            launch = (
                launch_browser
                if self._record_har_path is None
                else partial(launch_browser, record_har_path=self._record_har_path)
            )
        else:
            launch = self._launch
        self._playwright, self._browser, self._first_context = await launch()
        self._started = self._clock()
        self._pages = 0

    async def _stop(self) -> None:
        browser, playwright = self._browser, self._playwright
        self._browser = self._playwright = self._first_context = None
        if browser is not None:
            try:
                await browser.close()
            except Exception as exc:  # noqa: BLE001 - the scan is ending
                logger.warning("browser close failed: %s", exc)
        if playwright is not None:
            try:
                await playwright.stop()
            except Exception as exc:  # noqa: BLE001 - the scan is ending
                logger.warning("playwright stop failed: %s", exc)

    def _recycle_reason(self) -> str | None:
        """Why the current browser should be replaced, if it should be."""
        if self._browser is None:
            return None
        connected = getattr(self._browser, "is_connected", None)
        if callable(connected) and not connected():
            return "crash"
        if self._pages >= self._max_pages:
            return "pages"
        if self._clock() - self._started >= self._max_age:
            return "age"
        return None

    @asynccontextmanager
    async def context(self) -> AsyncIterator[Any]:
        """A fresh context; the pool's browser is launched or recycled first."""
        async with self._lock:
            reason = self._recycle_reason()
            # A page/age budget never closes the browser under another book's
            # open context (SR10-1); it is applied at the next acquisition that
            # finds the pool idle. A crashed browser is replaced at once.
            if reason is not None and (reason == "crash" or self._open_contexts == 0):
                logger.info(
                    "browser pool recycled (%s) after %d context(s), %.0fs",
                    reason,
                    self._pages,
                    self._clock() - self._started,
                )
                metrics.inc("bh_browser_recycles_total", 1, reason=reason)
                await self._stop()
            if self._launch_error is not None:
                raise LocalSetupError(ScrapeKind.TRANSPORT, self._launch_error)
            if self._browser is None:
                try:
                    await self._start()
                except PlaywrightError as exc:
                    self._launch_error = launch_failure_text(exc)
                    logger.error("%s", self._launch_error)
                    raise LocalSetupError(
                        ScrapeKind.TRANSPORT, self._launch_error
                    ) from exc
            assert self._browser is not None
            if self._first_context is not None:
                context = self._first_context
                self._first_context = None
            else:
                from scrapers.base import new_context

                context = await new_context(
                    self._browser, record_har_path=self._record_har_path
                )
            if self._har_path is not None:
                # SR4-8: every request comes from the HAR; anything missing is
                # aborted, so a replay can never touch the network.
                await context.route_from_har(self._har_path, not_found="abort")
            self._pages += 1
            self._open_contexts += 1
        try:
            yield context
        finally:
            self._open_contexts -= 1
            close = getattr(context, "close", None)
            if close is not None:
                try:
                    await close()
                except Exception as exc:  # noqa: BLE001 - the book already ended
                    logger.warning("browser context close failed: %s", exc)

    async def aclose(self) -> None:
        await self._stop()


_MISSING_EXECUTABLE = "BrowserType.launch: Executable doesn't exist"
INSTALL_HINT = (
    "Chromium is not installed for this user: run "
    ".venv/bin/python -m playwright install chromium "
    "(or set PLAYWRIGHT_BROWSERS_PATH to the existing install)"
)


def launch_failure_text(exc: BaseException) -> str:
    """One line for a failed browser launch (SR11-5).

    Playwright appends a boxed, multi-line install banner; only the first line
    is kept. The text match chooses the wording only — the kind stays
    ``transport`` and the taxonomy in ``scrapers.errors`` is unchanged.
    """
    first = (str(exc).strip().splitlines() or [type(exc).__name__])[0].strip()
    if first.startswith(_MISSING_EXECUTABLE):
        return f"{INSTALL_HINT} — {first}"
    return f"browser launch failed: {first}"


def current_browser_pool() -> BrowserPool | None:
    """The pool a scan installed, or ``None`` for a standalone scrape."""
    return _ACTIVE.get()


@asynccontextmanager
async def browser_pool(
    *,
    max_pages: int | None = None,
    max_age_seconds: float | None = None,
    record_har_path: str | None = None,
    har_path: str | None = None,
) -> AsyncIterator[BrowserPool]:
    """Own one browser for the duration of a scan (or a sweep)."""
    pool = BrowserPool(
        max_pages=max_pages,
        max_age_seconds=max_age_seconds,
        record_har_path=record_har_path,
        har_path=har_path,
    )
    token = _ACTIVE.set(pool)
    try:
        yield pool
    finally:
        _ACTIVE.reset(token)
        await pool.aclose()


__all__ = [
    "INSTALL_HINT",
    "BrowserPool",
    "browser_pool",
    "current_browser_pool",
    "launch_failure_text",
]
