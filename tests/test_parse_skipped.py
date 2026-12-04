"""M10-16: listings a parser drops are counted, and MDShop fails closed.

Dropping a listing that raises while parsing is right (fail closed), but it
used to be invisible: the book stayed ``ok`` with part of its offer. The count
now travels on the scan-cost record, the scan totals and the book-health row,
and a book that drops more than 5 % gets one scan note.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
import respx

from scrapers import cost
from scrapers.errors import ScrapeError
from server.book_health import build_book_health
from tests.test_transport_adapters import (
    _capture,
    _install_quiet_policy,
    _offset_page_event,
    _scraper,
)


def test_the_note_starts_above_five_percent():
    assert cost.parse_skip_note("MBet", 6, 94) == "MBet: 6 listings could not be read (6%)"
    assert cost.parse_skip_note("MBet", 4, 96) is None
    assert cost.parse_skip_note("MBet", 0, 0) is None
    assert cost.parse_skip_note("MBet", 3, 0) == "MBet: 3 listings could not be read (100%)"


def test_the_count_reaches_the_record_and_the_totals():
    from datetime import datetime

    async def scenario() -> dict:
        token = cost.begin_book("mbet", "prematch")
        try:
            await asyncio.sleep(0)
            cost.note_parse_skip()
            cost.note_parse_skip()
            assert cost.current_parse_skipped() == 2
            record = cost.finish_book("success", matches=10)
        finally:
            cost._current.reset(token)
        assert record is not None
        return record

    record = asyncio.run(scenario())
    assert record["parse_skipped"] == 2
    report = cost.build_scan_report("prematch", datetime(2026, 11, 17), {"mbet": record})
    assert report["totals"]["parse_skipped"] == 2
    assert cost.current_parse_skipped() == 0


def test_an_mbet_event_that_raises_is_counted_and_the_rest_parse(monkeypatch):
    import scrapers.mbet as mbet_module

    _install_quiet_policy(monkeypatch, "mbet")
    capture = _capture("mbet")
    page = {"events": [_offset_page_event(capture, i) for i in range(4)]}
    real_parse = mbet_module.MBetScraper._parse_event

    def parse(self, e, *args, **kwargs):
        if e.get("id", "").endswith("0002"):
            raise KeyError("broken row")
        return real_parse(self, e, *args, **kwargs)

    monkeypatch.setattr(mbet_module.MBetScraper, "_parse_event", parse)

    async def scenario() -> tuple[int, int]:
        token = cost.begin_book("mbet", "prematch")
        try:
            with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
                mock.get(url__startswith="https://api.mbet.ba/events_cached").mock(
                    return_value=httpx.Response(200, json=page)
                )
                matches = await _scraper("mbet").scrape()
            return len(matches), cost.current_parse_skipped()
        finally:
            cost._current.reset(token)

    assert asyncio.run(scenario()) == (3, 1)


def test_mdshop_a_failed_second_sport_fails_the_book(monkeypatch):
    import scrapers.mdshop as mdshop

    class _Page:
        def json(self):
            return {"events": []}

    calls: list[str] = []

    async def fake_fetch(client, url, headers=None, params=None, **_kwargs):
        calls.append(url)
        if len(calls) == 2:
            raise KeyError("second sport broke")
        return _Page()

    monkeypatch.setattr(mdshop, "fetch_with_retry", fake_fetch)
    with pytest.raises(ScrapeError):
        asyncio.run(
            mdshop.MDShopScraper().scrape(sports_wanted=["football", "basketball"])
        )
    assert len(calls) == 2


def test_book_health_carries_the_count():
    health = build_book_health(
        "prematch",
        bookmakers={"mbet": {"enabled": True}},
        enabled={"mbet": True},
        breakers={},
        scan_cost={"books": {"mbet": {"kind": "ok", "matches": 90, "parse_skipped": 7}}},
        failure_rates={},
    )
    assert health["mbet"]["parse_skipped"] == 7
