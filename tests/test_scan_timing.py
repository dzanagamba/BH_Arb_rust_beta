"""M10-8: a scan reports its stages, its real duration and its event-loop lag.

The books run concurrently, so the sum of their seconds is not a duration; a
scraper that parses on the event loop delays the browser books, which only a lag
probe can see. These tests drive the real `run_scan` with fake adapters.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

import pytest
from test_metrics import isolated_scan as _isolated_scan  # noqa: F401 - pytest fixture

from models.schemas import Market, MarketType, Match, OddsValue
from server import api

STAGES = {"scrape", "learn", "group", "skin", "report", "pricing", "persist", "total"}


def _match(book: str, kickoff=None) -> Match:
    return Match(
        bookmaker=book,
        home_team="Sarajevo",
        away_team="Zeljeznicar",
        league="BiH - Premier Liga",
        kickoff=kickoff or datetime.now(UTC).replace(tzinfo=None),
        event_id=f"{book}-1",
        markets=[
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=[OddsValue(label="1", value=2.1), OddsValue(label="X", value=3.3),
                      OddsValue(label="2", value=3.4)],
            )
        ],
    )


def _install(monkeypatch, behaviour):
    """Point the two enabled books at adapters with `behaviour(book)`.

    The review queue is stubbed too: these tests are about timing, and a real
    candidate build would leave entries in the process-wide queue for whatever
    test module runs next.
    """
    async def no_candidates(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(api, "_collect_candidates", no_candidates)

    class FakeScraper:
        def __init__(self, book):
            self.book = book

        async def scrape(self, live=False, scan_time=None, sports_wanted=None):
            return await behaviour(self.book)

    for book in ("mbet", "mdshop"):
        monkeypatch.setitem(api.SCRAPERS, book, lambda b=book: FakeScraper(b))
    for book in api.BOOKMAKERS:
        api._bookmaker_enabled[book] = book in ("mbet", "mdshop")


def test_a_scan_records_every_stage_and_its_total(monkeypatch):
    async def quick(book):
        return [_match(book)]

    _install(monkeypatch, quick)
    asyncio.run(api.run_scan("prematch"))

    stages = api.scan_status.stage_seconds
    assert STAGES <= set(stages), sorted(stages)
    assert all(value >= 0.0 for value in stages.values()), stages
    assert stages["total"] >= stages["persist"]


def test_two_concurrent_books_elapse_less_than_their_seconds_sum(monkeypatch):
    async def slow(book):
        await asyncio.sleep(0.3)
        return [_match(book)]

    _install(monkeypatch, slow)
    asyncio.run(api.run_scan("prematch"))

    totals = api._scan_cost["prematch"]["totals"]
    assert totals["book_seconds_sum"] >= 0.6
    assert totals["elapsed_seconds"] < 0.6
    assert totals["elapsed_seconds"] > 0.0


def test_a_blocking_adapter_shows_up_in_the_loop_lag(monkeypatch):
    async def blocking(book):
        time.sleep(0.6)  # a parser running on the event loop
        return [_match(book)]

    _install(monkeypatch, blocking)
    asyncio.run(api.run_scan("prematch"))

    lag = api._scan_cost["prematch"]["totals"]["loop_lag_max_seconds"]
    assert lag is not None
    assert lag >= 0.5, lag


@pytest.mark.parametrize("stage", sorted(STAGES))
def test_each_stage_has_a_gauge_name(stage):
    """The dashboard reads `bh_scan_stage_seconds{mode,stage}`; keep the names."""
    assert stage.isidentifier()
