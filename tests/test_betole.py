"""Betole's event adapter keeps the kickoff and the Betradar match id."""

from __future__ import annotations

import asyncio
import json
from typing import Any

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


# ─── D3: prices come only from the full-offer (by-ids) row ──────────────────


class _Body:
    def __init__(self, payload) -> None:
        self.content = json.dumps(payload).encode("utf-8")


def _row(event_id: int, odds: dict, **flags) -> dict:
    return {"id": event_id, "odds": odds, **flags}


def _scrape(monkeypatch, desk_events: list[dict], rows: list[dict], *, scraper=None):
    """Run the real scrape: one desk page, then the by-ids rows that exist."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_transport(book, mode):
        assert book == "betole"
        yield object()

    async def fake_fetch(client, url, headers=None, params=None, **kwargs):
        if url == betole.API_URL:
            return _Body({"esMatches": desk_events})
        assert url == betole.BULK_URL
        wanted = set(params["matchIdsToken"].split(","))
        return _Body([row for row in rows if str(row["id"]) in wanted])

    monkeypatch.setattr(betole, "transport_client", fake_transport)
    monkeypatch.setattr(betole, "fetch_with_retry", fake_fetch)
    scraper = scraper or betole.BetoleScraper()
    return asyncio.run(scraper.scrape()), scraper


FULL_ODDS = {**_event()["odds"], "7": 1.3, "8": 1.25, "9": 1.8}


def test_an_event_the_full_offer_omits_is_not_priced_from_the_desk(monkeypatch):
    """The desk's smaller odds map is never served in place of the full offer."""
    priced = _event(id=1001)
    omitted = _event(id=1002, home="Omitted", away="Event")

    matches, scraper = _scrape(monkeypatch, [priced, omitted], [_row(1001, FULL_ODDS)])

    assert [match.event_id for match in matches] == ["1001"]
    assert "double_chance" in {m.market_type.value for m in matches[0].markets}
    assert scraper.last_scrape_note == (
        "1 event(s) unpriced: no row in the full-offer response"
    )


def test_an_empty_full_offer_row_is_not_filled_from_the_desk(monkeypatch):
    """An empty ``odds`` map in the row is the book's answer, not a gap to fill."""
    matches, scraper = _scrape(monkeypatch, [_event(id=1001)], [_row(1001, {})])

    assert matches == []
    assert scraper.last_scrape_note is None


@pytest.mark.parametrize("flags", [{"live": True}, {"blocked": True}])
def test_the_full_offer_rows_newer_flags_win(monkeypatch, flags):
    """An event that went in-play or was blocked since the desk page is dropped."""
    matches, _scraper = _scrape(
        monkeypatch, [_event(id=1001)], [_row(1001, FULL_ODDS, **flags)]
    )

    assert matches == []


# ─── C2: a failed by-ids batch leaves only its own events unpriced ──────────


def _batch_scrape(monkeypatch, event_count: int, fails):
    """Run the real scrape over ``event_count`` desk events.

    ``fails(index)`` returns an exception for the ``index``-th by-ids request
    (in send order) or ``None`` for a readable batch. Returns the outcome (the
    matches or the raised ScrapeError), the scraper and the by-ids request
    count.
    """
    from contextlib import asynccontextmanager

    events = [
        _event(id=5000 + index, home=f"Home {index}", away=f"Away {index}")
        for index in range(event_count)
    ]
    sent = {"by_ids": 0}

    @asynccontextmanager
    async def fake_transport(book, mode):
        yield object()

    async def fake_fetch(client, url, headers=None, params=None, **kwargs):
        if url == betole.API_URL:
            return _Body({"esMatches": events})
        index = sent["by_ids"]
        sent["by_ids"] += 1
        error = fails(index)
        if error is not None:
            raise error
        wanted = params["matchIdsToken"].split(",")
        return _Body([_row(int(event_id), FULL_ODDS) for event_id in wanted])

    monkeypatch.setattr(betole, "transport_client", fake_transport)
    monkeypatch.setattr(betole, "fetch_with_retry", fake_fetch)
    scraper = betole.BetoleScraper()
    outcome: Any
    try:
        outcome = asyncio.run(scraper.scrape())
    except ScrapeError as exc:
        outcome = exc
    return outcome, scraper, sent["by_ids"]


def test_one_failed_batch_drops_only_its_own_events(monkeypatch):
    """Betole priced 0 on 2026-12-11 05:23 for one 503; now it prices the rest."""
    batches = 3
    outcome, scraper, sent = _batch_scrape(
        monkeypatch,
        betole.BULK_BATCH * batches,
        lambda index: RuntimeError("503") if index == 1 else None,
    )

    assert not isinstance(outcome, ScrapeError)
    assert len(outcome) == betole.BULK_BATCH * (batches - 1)
    assert sent == batches, "the same batches as a healthy scrape, no retry pass"
    assert scraper.last_scrape_note == (
        f"{betole.BULK_BATCH} event(s) unpriced: their full-offer batch failed"
    )


def test_a_healthy_scrape_sends_one_request_per_batch(monkeypatch):
    outcome, scraper, sent = _batch_scrape(monkeypatch, betole.BULK_BATCH * 3 + 1, lambda _i: None)

    assert not isinstance(outcome, ScrapeError)
    assert len(outcome) == betole.BULK_BATCH * 3 + 1
    assert sent == 4
    assert scraper.last_scrape_note is None


def test_every_batch_failing_fails_the_book(monkeypatch):
    outcome, _scraper, sent = _batch_scrape(
        monkeypatch, betole.BULK_BATCH * 30, lambda _i: RuntimeError("down")
    )

    assert isinstance(outcome, ScrapeError)
    # The walk stops at the limit; only the in-flight window may add to it.
    assert sent <= betole.BULK_FAILURE_LIMIT + betole.BULK_CONCURRENCY
    assert sent < 30


def test_the_walk_stops_after_consecutive_failures(monkeypatch):
    """SR10-7: a degrading endpoint costs fewer requests than a healthy one."""
    total = 30
    outcome, scraper, sent = _batch_scrape(
        monkeypatch,
        betole.BULK_BATCH * total,
        lambda index: None if index == 0 else RuntimeError("down"),
    )

    assert not isinstance(outcome, ScrapeError)
    assert [m.event_id for m in outcome] == [str(5000 + i) for i in range(betole.BULK_BATCH)]
    assert sent <= 1 + betole.BULK_FAILURE_LIMIT + betole.BULK_CONCURRENCY
    assert sent < total
    assert scraper.last_scrape_note is not None
    assert scraper.last_scrape_note.startswith(
        "full-offer endpoint degraded: stopped after "
        f"{betole.BULK_FAILURE_LIMIT} consecutive failed batches; "
        f"{betole.BULK_BATCH * (total - 1)} event(s) unpriced"
    )


@pytest.mark.parametrize("kind", ["RATE_LIMITED", "BLOCKED", "SCHEMA_DRIFT"])
def test_a_limited_blocked_or_drifted_batch_fails_the_book_at_once(monkeypatch, kind):
    from scrapers.errors import ScrapeKind

    outcome, _scraper, sent = _batch_scrape(
        monkeypatch,
        betole.BULK_BATCH * 30,
        lambda index: ScrapeError(ScrapeKind[kind], "refused") if index == 0 else None,
    )

    assert isinstance(outcome, ScrapeError)
    assert outcome.kind is ScrapeKind[kind]
    assert sent <= betole.BULK_CONCURRENCY + 1, "the queued batches are cancelled"


def test_a_refresh_still_fails_on_one_failed_batch(monkeypatch):
    """A verify re-check never reports a failed batch as "event gone"."""
    async def fake_fetch(client, url, headers=None, params=None, **kwargs):
        raise RuntimeError("503")

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_transport(book, mode):
        yield object()

    monkeypatch.setattr(betole, "transport_client", fake_transport)
    monkeypatch.setattr(betole, "fetch_with_retry", fake_fetch)
    from datetime import datetime

    with pytest.raises(ScrapeError):
        asyncio.run(betole.BetoleScraper().refresh_events(
            ["1001"], live=False, scan_time=datetime(2030, 1, 1)
        ))


def test_the_scrape_note_is_reset_by_the_next_scrape(monkeypatch):
    _matches, scraper = _scrape(monkeypatch, [_event(id=1001)], [])
    assert scraper.last_scrape_note is not None

    matches, scraper = _scrape(
        monkeypatch, [_event(id=1001)], [_row(1001, FULL_ODDS)], scraper=scraper
    )

    assert [match.event_id for match in matches] == ["1001"]
    assert scraper.last_scrape_note is None
