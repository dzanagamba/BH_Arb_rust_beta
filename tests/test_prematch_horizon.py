"""E6: the operator's prematch kickoff horizon (2026-12-11).

Listings that kick off more than `PREMATCH_HORIZON_DAYS` after the scan are
left out right after each book's scrape, before matching and pricing, so both
engines see the same trimmed list; WWIN stops requesting day windows past it.
The suite runs with the cap off (`tests/conftest.py`); these tests switch it on.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest
from test_scan_identity import identity_scan  # noqa: F401 - pytest fixture

from config import settings
from engine.timeutil import utcnow
from models.schemas import Market, MarketType, Match, OddsValue
from scrapers import wwin
from server import api


def _listing(book: str, kickoff: datetime | None, event: str) -> Match:
    return Match(
        bookmaker=book,
        home_team="Sarajevo",
        away_team="Zeljeznicar",
        league="BiH - Premier Liga",
        kickoff=kickoff,
        event_id=f"{book}-{event}",
        markets=[
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=[
                    OddsValue(label="1", value=2.1),
                    OddsValue(label="X", value=3.3),
                    OddsValue(label="2", value=3.4),
                ],
            )
        ],
    )


def test_listings_past_the_horizon_are_dropped_and_counted(monkeypatch):
    monkeypatch.setattr(api, "PREMATCH_HORIZON_DAYS", 9)
    scan = datetime(2026, 12, 11, 5, 0)
    near = _listing("wwin", scan + timedelta(days=9), "near")
    far = _listing("wwin", scan + timedelta(days=9, minutes=1), "far")
    unknown = _listing("wwin", None, "unknown")

    kept, beyond = api._within_horizon([near, far, unknown], scan)

    assert [m.event_id for m in kept] == ["wwin-near", "wwin-unknown"]
    assert beyond == 1


def test_a_zero_horizon_keeps_everything(monkeypatch):
    monkeypatch.setattr(api, "PREMATCH_HORIZON_DAYS", 0)
    scan = datetime(2026, 12, 11, 5, 0)
    listings = [_listing("wwin", scan + timedelta(days=400), "far")]

    assert api._within_horizon(listings, scan) == (listings, 0)


@pytest.mark.usefixtures("identity_scan")
def test_a_scan_leaves_far_listings_out_with_a_note(monkeypatch):
    monkeypatch.setattr(api, "PREMATCH_HORIZON_DAYS", 9)
    soon = utcnow() + timedelta(days=2)
    later = utcnow() + timedelta(days=30)

    class FakeScraper:
        def __init__(self, book):
            self.book = book

        async def scrape(self, live=False, scan_time=None, sports_wanted=None):
            return [_listing(self.book, soon, "soon"), _listing(self.book, later, "later")]

    for book in ("mdshop", "mbet"):
        monkeypatch.setitem(api.SCRAPERS, book, lambda b=book: FakeScraper(b))
    for book in api.BOOKMAKERS:
        api._bookmaker_enabled[book] = book in ("mdshop", "mbet")

    asyncio.run(api.run_scan("prematch"))

    assert sorted(m["event_id"] for m in api.cached_matches) == ["mbet-soon", "mdshop-soon"]
    assert api.scan_status.total_matches == 2
    notes = [n for n in api.scan_status.notes if "days ahead" in n]
    assert len(notes) == 2
    assert all("1 listing(s)" in n and "9 days" in n for n in notes)


@pytest.mark.parametrize(
    ("horizon", "windows"), [(9, 10), (0, 15), (14, 15), (30, 15), (1, 2)]
)
def test_wwin_requests_only_the_day_windows_the_horizon_keeps(monkeypatch, horizon, windows):
    monkeypatch.setattr(settings, "PREMATCH_HORIZON_DAYS", horizon)

    assert wwin.prematch_day_windows() == windows


def test_the_last_wwin_window_always_reaches_the_horizon_cut():
    """Day d's window ends at today's midnight + d + 1 days + 2 h, so the
    window for day `horizon` ends after "now + horizon days" at any hour."""
    for hour in (0, 1, 12, 23):
        now = datetime(2026, 12, 11, hour, 59)
        midnight = now.replace(hour=0, minute=0)
        last_day = 9  # windows 0..9 for a 9-day horizon
        last_window_end = midnight + timedelta(days=last_day + 1, hours=2)
        assert last_window_end > now + timedelta(days=9)
