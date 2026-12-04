import asyncio

from scrapers.base import fetch_pages


def _run(coro):
    return asyncio.run(coro)


def _pages(total_items: int, size: int, calls: list):
    async def fetch_page(i: int):
        calls.append(i)
        chunk = list(range(i * size, min((i + 1) * size, total_items)))
        return chunk

    return fetch_page


def test_matches_sequential_walk_and_stops_on_short_page():
    calls: list[int] = []
    out = _run(fetch_pages(_pages(250, 100, calls), page_size=100, max_pages=50))
    assert out == list(range(250))


def test_exact_multiple_ends_on_empty_page():
    out = _run(fetch_pages(_pages(200, 100, []), page_size=100, max_pages=50))
    assert out == list(range(200))


def test_failed_page_keeps_earlier_pages_only():
    async def fetch_page(i):
        return None if i == 2 else [i] * 10

    out = _run(fetch_pages(fetch_page, page_size=10, max_pages=10, batch=4))
    assert out == [0] * 10 + [1] * 10


def test_max_pages_cap_and_first_page_offset():
    calls: list[int] = []
    out = _run(fetch_pages(_pages(10_000, 10, calls), page_size=10, max_pages=5, first_page=1))
    assert sorted(calls) == [1, 2, 3, 4, 5]
    assert len(out) == 50


def test_a_feed_that_is_down_costs_one_page_not_a_batch():
    # SR10-3: every page fails; only the first one is ever requested.
    calls: list[int] = []

    async def fetch_page(i):
        calls.append(i)
        return None

    out = _run(fetch_pages(fetch_page, page_size=10, max_pages=10, batch=4))
    assert out == []
    assert calls == [0]


def test_a_raising_page_cancels_its_siblings():
    started: list[int] = []
    finished: list[int] = []

    async def fetch_page(i):
        started.append(i)
        if i == 0:
            return [0] * 10
        if i == 1:
            raise RuntimeError("page 1 broke")
        await asyncio.sleep(0.05)
        finished.append(i)
        return [i] * 10

    async def scenario():
        try:
            await fetch_pages(fetch_page, page_size=10, max_pages=10, batch=4)
        except RuntimeError:
            pass
        await asyncio.sleep(0.1)

    _run(scenario())
    assert started == [0, 1, 2, 3, 4]
    assert finished == []
