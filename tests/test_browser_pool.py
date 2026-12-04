"""SR3-3: one Chromium per scan, a fresh context per book, with recycling.

A scan of the three browser books used to launch three browsers. The pool
launches one, hands every book its own context, and replaces the browser on a
page/age budget or when it reports disconnected. These tests use a fake
launcher, so no Chromium is needed and the launch count is the assertion.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from scrapers.browser_pool import BrowserPool, browser_pool, current_browser_pool
from scrapers.errors import ScrapeKind, classify_exception


class _FakePlaywright:
    def __init__(self) -> None:
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


class _FakeContext:
    def __init__(self, browser: _FakeBrowser, index: int) -> None:
        self.browser = browser
        self.index = index
        self.closed = False
        self.scripts: list[str] = []
        self.routes: list[str] = []

    async def add_init_script(self, script: str) -> None:
        self.scripts.append(script)

    async def route(self, pattern: str, handler: Any) -> None:
        self.routes.append(pattern)

    async def close(self) -> None:
        self.closed = True


class _FakeBrowser:
    def __init__(self, launch_index: int) -> None:
        self.launch_index = launch_index
        self.closed = False
        self.crashed = False
        self.contexts: list[_FakeContext] = []

    def is_connected(self) -> bool:
        return not self.crashed

    async def new_context(self, **kwargs: Any) -> _FakeContext:
        context = _FakeContext(self, len(self.contexts))
        self.contexts.append(context)
        return context

    async def close(self) -> None:
        self.closed = True


class _Launcher:
    """A fake ``launch_browser`` that records every launch."""

    def __init__(self) -> None:
        self.calls: list[tuple[_FakePlaywright, _FakeBrowser, _FakeContext]] = []

    async def __call__(self) -> tuple[_FakePlaywright, _FakeBrowser, _FakeContext]:
        playwright = _FakePlaywright()
        browser = _FakeBrowser(len(self.calls))
        context = await browser.new_context()
        self.calls.append((playwright, browser, context))
        return playwright, browser, context

    @property
    def launches(self) -> int:
        return len(self.calls)


def _pool(launcher: _Launcher, **kwargs: Any) -> BrowserPool:
    return BrowserPool(launch=launcher, **kwargs)


def test_one_browser_serves_every_book_with_a_fresh_context():
    launcher = _Launcher()
    pool = _pool(launcher)

    async def scenario():
        async with pool.context() as first:
            pass
        async with pool.context() as second:
            pass
        return first, second

    first, second = asyncio.run(scenario())

    assert launcher.launches == 1
    assert first is launcher.calls[0][2]
    assert second is not first
    assert first.closed and second.closed
    assert second.scripts and second.routes == ["**/*"]


def test_the_browser_is_recycled_after_the_page_budget():
    launcher = _Launcher()
    pool = _pool(launcher, max_pages=2)

    async def scenario():
        for _ in range(3):
            async with pool.context():
                pass
        await pool.aclose()

    asyncio.run(scenario())

    assert launcher.launches == 2
    assert launcher.calls[0][1].closed is True


def test_the_browser_is_recycled_after_the_age_budget():
    launcher = _Launcher()
    now = [0.0]
    pool = _pool(launcher, max_age_seconds=10, max_pages=100, clock=lambda: now[0])

    async def scenario():
        async with pool.context():
            pass
        now[0] = 11.0
        async with pool.context():
            pass
        await pool.aclose()

    asyncio.run(scenario())

    assert launcher.launches == 2


def test_a_crashed_browser_is_replaced_on_the_next_context():
    launcher = _Launcher()
    pool = _pool(launcher)

    async def scenario():
        async with pool.context():
            pass
        launcher.calls[0][1].crashed = True
        async with pool.context():
            pass
        await pool.aclose()

    asyncio.run(scenario())

    assert launcher.launches == 2
    assert launcher.calls[0][1].closed is True


def test_the_pool_closes_both_the_browser_and_playwright():
    launcher = _Launcher()
    pool = _pool(launcher)

    async def scenario():
        async with pool.context():
            pass
        await pool.aclose()

    asyncio.run(scenario())

    playwright, browser, _ = launcher.calls[0]
    assert browser.closed is True
    assert playwright.stopped is True


def test_the_scan_pool_is_visible_to_the_scrape_and_cleared_after():

    async def scenario() -> tuple[bool, bool]:
        async with browser_pool() as pool:
            inside = current_browser_pool() is pool
        after = current_browser_pool() is None
        return inside, after

    inside, after = asyncio.run(scenario())

    assert inside is True
    assert after is True


def test_a_browser_crash_is_a_transport_failure_not_an_ok_scrape():
    assert classify_exception(PlaywrightError("Target closed")) is ScrapeKind.TRANSPORT


def test_a_context_close_failure_does_not_break_the_pool():
    class ExplodingContext(_FakeContext):
        async def close(self) -> None:
            raise RuntimeError("already gone")

    class ExplodingLauncher:
        async def __call__(self):
            browser = _FakeBrowser(0)
            return _FakePlaywright(), browser, ExplodingContext(browser, 0)

    pool = BrowserPool(launch=ExplodingLauncher())

    async def scenario():
        async with pool.context():
            pass
        await pool.aclose()

    asyncio.run(scenario())


class _SlowLauncher(_Launcher):
    """A launcher that yields to the loop, as a real Chromium start does."""

    async def __call__(self) -> tuple[_FakePlaywright, _FakeBrowser, _FakeContext]:
        await asyncio.sleep(0.01)
        return await super().__call__()


def test_concurrent_first_acquisitions_launch_one_browser():
    # SR10-1: the three browser books acquire together at scan start. Each used
    # to see no browser, launch its own, and leak all but the last one.
    launcher = _SlowLauncher()
    pool = _pool(launcher)

    async def book() -> _FakeContext:
        async with pool.context() as context:
            await asyncio.sleep(0.01)
            return context

    async def scenario() -> list[_FakeContext]:
        contexts = await asyncio.gather(book(), book(), book())
        await pool.aclose()
        return list(contexts)

    contexts = asyncio.run(scenario())

    assert launcher.launches == 1
    assert len({id(context) for context in contexts}) == 3
    assert launcher.calls[0][1].closed is True


def test_a_page_budget_never_closes_the_browser_under_an_open_context():
    launcher = _Launcher()
    pool = _pool(launcher, max_pages=1)

    async def scenario() -> bool:
        async with pool.context():
            # The budget is spent, but this context is still in use.
            async with pool.context():
                pass
            still_open = launcher.calls[0][1].closed is False
        # Idle now: the next acquisition recycles.
        async with pool.context():
            pass
        await pool.aclose()
        return still_open

    assert asyncio.run(scenario()) is True
    assert launcher.launches == 2


def test_launch_browser_closes_chromium_when_the_first_context_fails(monkeypatch):
    # SR10-1: launch_browser used to leak the browser and the driver when
    # new_context raised; the caller never received them, so nobody closed them.
    import pytest

    import scrapers.base as base

    browser = _FakeBrowser(0)
    driver = _FakePlaywright()

    class _Chromium:
        async def launch(self, **kwargs: Any) -> _FakeBrowser:
            return browser

    class _Driver(_FakePlaywright):
        chromium = _Chromium()

        async def stop(self) -> None:
            driver.stopped = True

    class _Starter:
        async def start(self) -> _Driver:
            return _Driver()

    async def broken_context(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("context failed")

    monkeypatch.setattr(base, "async_playwright", lambda: _Starter())
    monkeypatch.setattr(base, "new_context", broken_context)

    with pytest.raises(RuntimeError):
        asyncio.run(base.launch_browser())

    assert browser.closed is True
    assert driver.stopped is True


_MISSING = (
    "BrowserType.launch: Executable doesn't exist at /x/chrome-headless-shell\n"
    "╔════════════════════════════════════════════════════════════╗\n"
    "║ Looks like Playwright was just installed or updated.       ║\n"
    "╚════════════════════════════════════════════════════════════╝"
)


class _MissingChromium:
    """A launcher that fails like Playwright does when Chromium is absent."""

    def __init__(self, message: str = _MISSING) -> None:
        self.calls = 0
        self.message = message

    async def __call__(self):
        self.calls += 1
        raise PlaywrightError(self.message)


def test_a_failed_launch_is_tried_once_per_pool():
    """SR11-5: three browser books, one launch attempt, one short message."""
    from scrapers.errors import LocalSetupError, ScrapeError

    launcher = _MissingChromium()
    pool = BrowserPool(launch=launcher)
    messages: list[str] = []

    async def scenario() -> None:
        for _ in range(3):
            with pytest.raises(ScrapeError) as caught:
                async with pool.context():
                    pass
            assert caught.value.kind is ScrapeKind.TRANSPORT
            # SR11-6: the type tells the integrity stage no request was made.
            assert isinstance(caught.value, LocalSetupError)
            messages.append(str(caught.value))
        await pool.aclose()

    asyncio.run(scenario())
    assert launcher.calls == 1
    assert len(set(messages)) == 1
    assert "\n" not in messages[0] and "╔" not in messages[0]
    assert "playwright install chromium" in messages[0]
    assert "PLAYWRIGHT_BROWSERS_PATH" in messages[0]
    assert "Executable doesn't exist at /x/chrome-headless-shell" in messages[0]


def test_another_launch_error_keeps_its_own_text():
    from scrapers.errors import ScrapeError

    pool = BrowserPool(launch=_MissingChromium("BrowserType.launch: Target closed\nlog"))

    async def scenario() -> str:
        with pytest.raises(ScrapeError) as caught:
            async with pool.context():
                pass
        return str(caught.value)

    message = asyncio.run(scenario())
    assert message == "browser launch failed: BrowserType.launch: Target closed"
    assert "playwright install" not in message


def test_a_new_pool_tries_to_launch_again():
    """The remembered failure lives as long as one scan's pool, not the process."""
    from scrapers.errors import ScrapeError

    launcher = _MissingChromium()

    async def scenario() -> None:
        for _ in range(2):
            pool = BrowserPool(launch=launcher)
            with pytest.raises(ScrapeError):
                async with pool.context():
                    pass
            await pool.aclose()

    asyncio.run(scenario())
    assert launcher.calls == 2
