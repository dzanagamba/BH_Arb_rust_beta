"""Betole's event adapter keeps the kickoff and the Betradar match id."""

from __future__ import annotations

import asyncio

import pytest

from scrapers import betole
from scrapers.betole import _event_to_match
from scrapers.errors import ScrapeError


def _event(**overrides):
    event = {
        "id": 91356290,
        "matchCode": 36049,
        "home": "Toyama",
        "away": "Vegalta Sendai",
        "leagueName": "Japan, J2 League",
        "kickOffTime": 1793681700000,
        "brMatchId": 72151316,
        "live": False,
        "blocked": False,
        "odds": {
            "1": 2.0,
            "2": 3.4,
            "3": 3.6,
            "4": 2.1,
            "5": 3.2,
            "6": 3.3,
            "22": 1.9,
            "24": 1.9,
            "272": 1.8,
            "273": 2.0,
        },
    }
    event.update(overrides)
    return event


def test_the_event_adapter_keeps_kickoff_and_betradar_id():
    match = _event_to_match(_event(), live=False)
    assert match is not None
    assert match.bookmaker == "betole"
    assert match.home_team == "Toyama"
    assert match.kickoff is not None
    assert match.betradar_id == "72151316"
    assert {market.market_type.value for market in match.markets} >= {
        "1x2",
        "over_under_2_5",
        "btts",
        "first_half_1x2",
    }


def test_a_live_event_is_not_returned_as_prematch():
    assert _event_to_match(_event(live=True), live=False) is None


def test_a_blocked_event_is_not_returned():
    assert _event_to_match(_event(blocked=True), live=False) is None


def test_a_failed_batch_cancels_the_remaining_batches(monkeypatch):
    """M10-19 item 10: a failed batch must not keep hitting the book.

    ``return_exceptions=True`` waited for every batch before raising, so a
    blocked first batch still sent the other ~29, each with retries — the
    opposite of the reliability rule. The ``fetch_pages`` pattern (SR10-3)
    cancels the siblings as soon as one batch fails.
    """
    ids = [f"e{index}" for index in range(betole.BULK_BATCH * 30)]
    requested: list[str] = []

    async def fake_fetch(client, url, headers=None, params=None, **kwargs):
        requested.append(params["matchIdsToken"])
        if len(requested) == 1:
            raise RuntimeError("blocked")
        await asyncio.sleep(0.05)

    monkeypatch.setattr(betole, "fetch_with_retry", fake_fetch)

    with pytest.raises(ScrapeError):
        asyncio.run(betole._fetch_offer_pages(None, ids, False))

    # Only the first concurrency wave went out (plus at most one refill: the
    # failed task releases its semaphore permit while unwinding). The ~21
    # queued batches were cancelled before their request went out; before
    # the fix this was 30.
    assert len(requested) <= betole.BULK_CONCURRENCY + 1
