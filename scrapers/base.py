"""
Shared scraper plumbing: the stealth Playwright launcher, the navigation
measurement and the pagination helper.
"""

import asyncio
import contextvars
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from config.settings import HEADLESS, USER_AGENT
from scrapers.cost import record_browser_seconds, record_parse_timing, record_request
from scrapers.errors import ScrapeKind

logger = logging.getLogger(__name__)


async def new_context(
    browser: Browser, *, record_har_path: str | None = None
) -> BrowserContext:
    """A fresh stealth context on an existing browser (one per book).

    Every context gets its own cookies and cache; a book cannot see another
    book's session. The route and init script are the same ones the one-shot
    launcher uses.

    SR4-8: ``record_har_path`` turns on Playwright's HAR recording for the
    context (bodies embedded), which is how the scrubbed browser-book fixtures
    are captured. It is used by the capture script only; a scan never sets it.
    """
    context = await browser.new_context(
        user_agent=USER_AGENT,
        viewport={"width": 1920, "height": 1080},
        locale="bs-BA",
        timezone_id="Europe/Sarajevo",
        java_script_enabled=True,
        extra_http_headers={
            "Accept-Language": "bs-BA,bs;q=0.9,hr;q=0.8,en-US;q=0.7,en;q=0.6",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
        record_har_path=record_har_path,
        record_har_content="embed" if record_har_path else None,
    )
    await context.add_init_script("""
        Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
        Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
        Object.defineProperty(navigator, 'languages', {get: () => ['bs-BA', 'hr', 'en-US']});
        window.chrome = {runtime: {}, loadTimes: function(){}, csi: function(){}, app: {}};
    """)
    # Odds come from JSON endpoints; images, fonts and media only slow the
    # page load that establishes the session.
    await context.route(
        "**/*",
        lambda route: route.abort()
        if route.request.resource_type in _BLOCKED_RESOURCES
        else route.continue_(),
    )
    return context


async def launch_browser(
    *, record_har_path: str | None = None
) -> tuple[Playwright, Browser, BrowserContext]:
    """
    Launch a stealth-configured Chromium browser + context (anti-bot flags,
    Bosnian locale/timezone, custom UA). Used by the deep-link verifier, the
    leg-link check and the capture scripts.
    ``record_har_path`` is the SR4-8 capture seam (HAR recording, bodies
    embedded); a scan never passes it.
    Caller is responsible for closing the browser and stopping Playwright.
    """
    started = time.perf_counter()
    playwright = await async_playwright().start()
    try:
        browser = await playwright.chromium.launch(
            headless=HEADLESS,
            args=[
                "--no-sandbox",
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--disable-infobars",
                "--window-size=1920,1080",
                "--start-maximized",
            ],
        )
    except BaseException:
        await playwright.stop()
        raise
    try:
        context = await new_context(browser, record_har_path=record_har_path)
    except BaseException:
        # SR10-1: the caller only owns what is returned. A failed first
        # context must not leave a Chromium and a Playwright driver running.
        try:
            await browser.close()
        finally:
            await playwright.stop()
        raise
    record_browser_seconds(time.perf_counter() - started)
    return playwright, browser, context


_BLOCKED_RESOURCES = frozenset({"image", "media", "font"})


async def goto(page, url: str, **kwargs) -> Any:
    """Navigate a page and count the navigation as one measured request."""
    response = await page.goto(url, **kwargs)
    body = None
    if response is not None:
        try:
            body = await response.body()
        except Exception:  # noqa: BLE001 - size is best effort
            body = None
    record_request(len(body) if body is not None else None)
    return response


_T = TypeVar("_T")

# SR11-2: one worker for every adapter's decode/validate/parse. The work is pure
# Python and C under the GIL, so more threads add no throughput; they only make
# the event loop wait longer for the lock between its I/O callbacks.
_PARSE_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bh-parse")


async def offload(fn: Callable[..., _T], /, *args: Any) -> _T:
    """Run CPU-only parse work off the event loop, in this task's context.

    Like ``asyncio.to_thread`` it copies the context variables (the per-book
    scan-cost record resolves inside ``fn``), but every caller shares one
    worker. Never pass it a Playwright call: those belong to the loop.
    """
    loop = asyncio.get_running_loop()
    context = contextvars.copy_context()
    submitted = time.perf_counter()
    started: list[float] = []

    def timed() -> _T:
        started.append(time.perf_counter())
        return context.run(fn, *args)

    try:
        return await loop.run_in_executor(_PARSE_POOL, timed)
    finally:
        # Recorded on the loop, not in the worker: the book's cost record is
        # only ever written from its own task. A parse that never started
        # (cancelled while queued) counts as wait only.
        finished = time.perf_counter()
        if started:
            record_parse_timing(started[0] - submitted, finished - started[0])
        else:
            record_parse_timing(finished - submitted, 0.0)


async def settle(page, max_ms: int) -> ScrapeKind:
    """
    Wait for the page's network to go idle, but never longer than `max_ms`.
    Replaces fixed `wait_for_timeout` sleeps: returns as soon as the session
    cookies / initial requests have finished, with the old sleep as the cap.

    Returns the shared ``ScrapeKind``. A timeout or a navigation error is
    reported as such (and logged), never silently treated as a settled page.
    """
    try:
        await page.wait_for_load_state("networkidle", timeout=max_ms)
    except PlaywrightTimeoutError:
        logger.warning("Page did not reach networkidle within %d ms", max_ms)
        return ScrapeKind.TIMEOUT
    except Exception as exc:  # noqa: BLE001 - classified for the caller
        logger.warning("Page failed while waiting for networkidle: %s", exc)
        return ScrapeKind.TRANSPORT
    return ScrapeKind.OK


async def gather_or_cancel(aws: Iterable[Awaitable[_T]]) -> list[_T]:
    """Await these concurrently; the first one that raises cancels the rest.

    Results come back in argument order, as with ``asyncio.gather``. Plain
    ``gather`` propagates the first exception but leaves the siblings running,
    so they keep sending requests (and retries) to a book the scrape has
    already declared failed, then fail on a closed client as "Task exception
    was never retrieved". Here every sibling is cancelled and awaited before
    the exception propagates, so a request still queued behind a semaphore or
    the book's limiter never goes out (SR10-3, M10-19). The one cancel-siblings
    loop for every adapter's concurrent requests.
    """
    tasks = [asyncio.ensure_future(aw) for aw in aws]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def fetch_pages(
    fetch_page: Callable[[int], Awaitable[list | None]],
    page_size: int,
    max_pages: int,
    batch: int = 4,
    first_page: int = 0,
) -> list:
    """
    Fetch offset-paginated pages `batch` at a time instead of one by one.

    `fetch_page(i)` returns that page's items, or None on failure. Results are
    concatenated in page order and collection stops at the first failed, empty
    or short page, so the output equals a sequential walk (a batch may request
    a few pages past the end; those come back empty and are dropped).
    """
    items: list = []
    page = first_page
    while page < first_page + max_pages:
        # SR10-3: the first page goes alone. A feed that is down then costs one
        # page's retry budget instead of `batch` of them, and a one-page offer
        # costs one request instead of `batch`.
        width = 1 if page == first_page else batch
        end = min(page + width, first_page + max_pages)
        # A raising page fails the walk; its siblings must not keep hitting
        # the book after the scrape has been declared failed.
        results = await gather_or_cancel(fetch_page(i) for i in range(page, end))
        for chunk in results:
            if not chunk:
                return items
            items.extend(chunk)
            if len(chunk) < page_size:
                return items
        page = end
    return items
