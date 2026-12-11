"""Live (in-play) leftovers in the scrapers: suspended NSoft prices and the
NSoft request window.

The in-play parsers were removed with live matches (2026-12); the adapter
contract no longer takes a ``live`` argument.
"""

import asyncio
from datetime import UTC, datetime, timedelta

from scrapers.common import parse_nsoft_bets


def _bet(btid, outcomes, sbv=None):
    bet = {"betTypeId": btid, "betOutcomes": [{"name": n, "odd": o} for n, o in outcomes]}
    if sbv is not None:
        bet["sbv"] = sbv
    return bet


def test_nsoft_suspended_lines_and_outcomes_are_not_read():
    """NSoft keeps a suspended line in the feed with its last price.

    On 2026-10-27 the in-play feed marked 8 of 42 match totals ``isPlayable:
    false``. A suspended line, or a suspended side of an open one, cannot be
    bet, so it must never become a surebet leg.
    """
    open_bet = _bet(135, [("1", 2.1), ("X", 3.2), ("2", 3.5)])
    assert len(parse_nsoft_bets([open_bet], bookmaker="mdshop", mode="prematch")) == 1

    for flag in ("isPlayable", "isInOffer"):
        suspended = {**open_bet, flag: False}
        assert parse_nsoft_bets([suspended], bookmaker="mdshop", mode="prematch") == [], flag

        one_side = {**open_bet, "betOutcomes": [
            {"name": "1", "odd": 2.1},
            {"name": "X", "odd": 3.2},
            {"name": "2", "odd": 3.5, flag: False},
        ]}
        assert parse_nsoft_bets([one_side], bookmaker="mdshop", mode="prematch") == [], flag


def test_nsoft_suspended_event_is_skipped():
    from scrapers import mdshop, nsoft

    event = {
        "id": 1, "name": "Home FC - Away FC", "competitionName": "Liga",
        "dateTime": "2026-10-27T00:00:00",
        "bets": [_bet(135, [("1", 2.1), ("X", 3.2), ("2", 3.5)])],
    }
    assert nsoft.event_to_match(dict(event), mdshop.FEED, "football", set()) is not None
    assert nsoft.event_to_match(
        {**event, "isPlayable": False}, mdshop.FEED, "football", set()
    ) is None


def test_nsoft_prematch_window_looks_forward():
    from scrapers.nsoft import nsoft_event_window

    now = datetime(2026, 9, 25, 17, 0, tzinfo=UTC)
    assert nsoft_event_window(now) == (now, now + timedelta(days=14))


def test_mdshop_requests_the_prematch_window(monkeypatch):
    import scrapers.mdshop as mdshop

    requested: list[str] = []

    class _Empty:
        def json(self):
            return {"events": []}

    async def fake_fetch(client, url, headers=None, params=None, **_kwargs):
        requested.append(url)
        # M10-16: an unreadable response fails the book, so the fake answers
        # with a valid empty page instead of None.
        return _Empty()

    monkeypatch.setattr(mdshop, "fetch_with_retry", fake_fetch)
    scan_time = datetime(2026, 9, 25, 17, 0)
    asyncio.run(mdshop.MDShopScraper().scrape(scan_time=scan_time))

    (url,) = requested
    assert "isLive=false" in url
    assert "dateFrom=2026-09-25T17:00:00.000&dateTo=2026-10-09T17:00:00.000" in url

