"""SR10-7 + SR12-6: a degrading Mozzartbet odds endpoint must cost fewer requests.

WHY THIS FILE EXISTS
-------------------
Mozzartbet reads its prices from the Mozzart portal's batched
``getBettingOdds`` (SR12-6): the fixture list carries no odds, so a batch that
fails costs the 50 events it would have priced. Each batch already carries the
retry budget inside ``scrapers.retry``, so when the endpoint degrades the only
lever left is to stop asking.

WHAT THESE TESTS PROVE
----------------------
* A healthy scrape makes **exactly** the declared requests: the list walk, the
  catalog, one discovery probe and one batch per 50 events — the request count
  is a property of the feed size, not of retries.
* After ``ODDS_FAILURE_LIMIT`` consecutive failed batches the scrape stops
  asking: the remaining events are simply not priced and the request count is
  the limit plus at most the in-flight window.
* One readable batch resets the counter, so failures spread over a long
  scrape never stop the offer.
* A *healthy* batch that returns fewer rows than it asked for is not a request
  failure (those events are unpriced, not the endpoint's death) and never
  trips the stop; it is reported through the scrape note.
* The scrape reports what it did: ``last_scrape_note`` reaches ``/api/status``
  as a note (M8-3), not as a book failure.

WHAT THESE TESTS DO NOT PROVE
------------------------------
* That the retry budget itself is unchanged. ``scrapers/retry.py`` is not
  touched here; ``tests/test_retry.py`` pins the attempts per failure.
* The SR11-11 republish collapse beyond its unit rule: the book listing one
  match under a second event id is a transient book-side state, so the tests
  pin the key (SR12-7), not how often it happens.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from test_metrics import isolated_scan as _isolated_scan  # noqa: F401 - pytest fixture

from scrapers import mozzartbet as mozzart_module
from scrapers.mozzartbet import (
    ODDS_BATCH_SIZE,
    ODDS_CONCURRENCY,
    ODDS_FAILURE_LIMIT,
    MozzartbetScraper,
)
from server import api

WIRE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "wire"
LIST_ROW = json.loads(
    (WIRE / "mozzart_ba_betoffer2_page.json").read_text(encoding="utf-8")
)["payload"]["matches"][0]
CATALOG = json.loads(
    (WIRE / "mozzart_ba_all_games.json").read_text(encoding="utf-8")
)["payload"]
DISCOVERY_ROW = json.loads(
    (WIRE / "mozzart_ba_odds_discovery.json").read_text(encoding="utf-8")
)["payload"][0]
BATCH_ROWS = json.loads(
    (WIRE / "mozzart_ba_odds_batch.json").read_text(encoding="utf-8")
)["payload"]


def _book_name(book: str) -> str:
    """The display name `run_scan` prefixes an adapter note with."""
    return api.BOOKMAKERS[book]["name"]


class _Response:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def json(self) -> Any:
        return self._payload


class _Client:
    pass


def _events(count: int) -> list[dict]:
    """`count` fixture rows with distinct ids, in the captured wire shape."""
    rows: list[dict] = []
    for index in range(count):
        row = json.loads(json.dumps(LIST_ROW))
        row["id"] = 300000 + index
        # Distinct kickoffs: otherwise every row is the same listing published
        # twice and the SR11-11 collapse keeps one.
        row["startTime"] = LIST_ROW["startTime"] + index * 60_000
        rows.append(row)
    return rows


def _batch(ids: list[int]) -> list[dict]:
    """A full batch response: one captured row per requested id."""
    rows = []
    for position, event_id in enumerate(ids):
        row = json.loads(json.dumps(BATCH_ROWS[position % len(BATCH_ROWS)]))
        row["id"] = event_id
        rows.append(row)
    return rows


def _run(
    monkeypatch,
    items: list[dict],
    behaviour,
) -> tuple[MozzartbetScraper, dict[str, int], list]:
    """Run the real ``fetch_and_parse`` over a scripted portal.

    ``behaviour(index)`` returns the batch payload (a readable batch) or
    raises (an unreadable one). Returns the scraper, the per-endpoint request
    counts and the matches.
    """
    counts = {"betOffer2": 0, "getAllGames": 0, "getBettingOdds": 0}

    async def fake_fetch(client, url, headers=None, params=None, *, method="GET",
                          content=None, json=None, policy=None, **kw):
        if url.endswith("/betOffer2"):
            counts["betOffer2"] += 1
            offset = json["offset"]
            return _Response({"total": len(items), "matches": items[offset:offset + 100]})
        if url.endswith("/getAllGames"):
            counts["getAllGames"] += 1
            return _Response(CATALOG)
        if url.endswith("/getBettingOdds"):
            counts["getBettingOdds"] += 1
            if len(json["matchIds"]) == 1:
                return _Response([DISCOVERY_ROW])  # the discovery probe
            # E1: batches start as their list page arrives, so the call order
            # is not the batch order; the batch is named by its first id.
            index = (json["matchIds"][0] - 300000) // ODDS_BATCH_SIZE
            result = behaviour(index)
            if result is None:
                raise RuntimeError("odds endpoint down")
            if isinstance(result, BaseException):
                raise result
            return _Response(result)
        raise AssertionError(url)

    @asynccontextmanager
    async def fake_transport(book, mode):
        yield _Client()

    monkeypatch.setattr(mozzart_module, "fetch_with_retry", fake_fetch)
    monkeypatch.setattr(mozzart_module, "transport_client", fake_transport)

    scraper = MozzartbetScraper()
    matches = asyncio.run(scraper.fetch_and_parse(live=False))
    return scraper, counts, matches


def test_a_healthy_scrape_asks_exactly_the_declared_requests(monkeypatch):
    items = _events(120)  # two list pages at 100, three batches at 50

    def behaviour(_index: int) -> list[dict]:
        return _batch([event["id"] for event in items[_index * 50:_index * 50 + 50]])

    scraper, counts, matches = _run(monkeypatch, items, behaviour)

    assert counts == {"betOffer2": 2, "getAllGames": 1, "getBettingOdds": 4}
    assert len(matches) == 120, "a healthy batch prices every event"
    assert scraper.last_scrape_note is None


def test_the_scrape_stops_asking_after_the_failure_limit(monkeypatch):
    scraper, counts, matches = _run(monkeypatch, _events(120), lambda _i: None)

    assert counts["getBettingOdds"] == 1 + ODDS_FAILURE_LIMIT
    assert matches == []  # an unpriced fixture publishes no match
    assert scraper.last_scrape_note is not None
    assert f"stopped after {ODDS_FAILURE_LIMIT} consecutive failed batches" in (
        scraper.last_scrape_note
    )


def test_one_readable_batch_resets_the_counter(monkeypatch):
    items = _events(120)  # three batches

    def behaviour(index: int):
        if index % 2 == 0:
            return _batch([event["id"] for event in items[index * 50:index * 50 + 50]])
        return None  # every second batch fails; never the limit in a row

    scraper, counts, matches = _run(monkeypatch, items, behaviour)

    assert counts["getBettingOdds"] == 1 + 3, "the counter must reset on a readable batch"
    assert len(matches) == 70, "the readable batches still priced their events"
    # SR12-7: the dropped batch is a visible gap, not a silent truncation.
    assert scraper.last_scrape_note == "50 event(s) unpriced: their odds batch failed"


def test_a_batch_with_fewer_rows_is_not_a_request_failure(monkeypatch):
    items = _events(100)  # two batches, each answered by half

    def behaviour(index: int):
        ids = [event["id"] for event in items[index * 50:index * 50 + 50]]
        return _batch(ids)[:25]

    scraper, counts, matches = _run(monkeypatch, items, behaviour)

    assert counts["getBettingOdds"] == 1 + 2, "a short batch never stops the walk"
    assert len(matches) == 50
    assert scraper.last_scrape_note is not None
    assert "fewer rows than requested" in scraper.last_scrape_note


def test_concurrency_spends_at_most_the_in_flight_window_after_the_limit(monkeypatch):
    items = _events(500)  # ten batches

    scraper, counts, _matches = _run(monkeypatch, items, lambda _i: None)

    assert counts["getBettingOdds"] <= 1 + ODDS_CONCURRENCY + ODDS_FAILURE_LIMIT
    assert counts["getBettingOdds"] - 1 < 10 // 2, "most batches are never requested"
    assert scraper.last_scrape_note is not None


def test_the_learned_ids_are_exactly_the_scanners_families(monkeypatch):
    """The discovery probe keeps only the picks the platform parser consumes."""
    items = _events(60)

    def behaviour(_index: int):
        return _batch([event["id"] for event in items])

    scraper, _counts, _matches = _run(monkeypatch, items, behaviour)

    # 20 ids: 1X2 (3) + DC (3) + BTTS (2) + totals (9: the portal has no
    # Under-5.5 subgame, so the 5.5 line exists only as Over) + first half (3)
    assert len(scraper._subgame_ids) == 20, scraper._subgame_ids
    short_names = mozzart_module.FAMILIES
    assert set(short_names) == {"ki", "ds", "ug", "tgg", "1pp", "1ug", "2ug"}
    # The half families are optional: this probe names none, which costs
    # neither another probe nor a note.
    assert mozzart_module.OPTIONAL_FAMILIES == {"1ug", "2ug"}
    assert scraper.last_scrape_note is None
    assert ODDS_BATCH_SIZE == 50


@pytest.mark.usefixtures("_isolated_scan")
def test_a_degraded_scrape_reaches_the_status_notes(monkeypatch):
    """The operator sees it in the dashboard, not only in the log."""
    note = "odds endpoint degraded: stopped after 3 consecutive failed batches"

    class NoteScraper:
        last_scrape_note = None

        async def scrape(self, live=False, scan_time=None, sports_wanted=None):
            self.last_scrape_note = note
            return []

    monkeypatch.setitem(api.SCRAPERS, "mozzartbet", lambda: NoteScraper())
    # The shared fixture only enables MBet and MDShop.
    monkeypatch.setitem(api._bookmaker_enabled, "mozzartbet", True)

    asyncio.run(api.run_scan("prematch"))

    assert any(
        entry == f"{_book_name('mozzartbet')}: {note}" for entry in api.scan_status.notes
    ), api.scan_status.notes


# --- SR12-7: audit fixes ------------------------------------------------------


_REPUBLISH_NOTE = "1 listing(s) republished under a newer event id; the older copy was left out"


def test_a_listing_published_twice_under_two_ids_is_read_once(monkeypatch):
    """SR11-11: same teams, kickoff, competition and odds under a second id."""
    items = _events(2)
    items[1]["startTime"] = items[0]["startTime"]

    def behaviour(_index: int) -> list[dict]:
        rows = _batch([event["id"] for event in items])
        rows[1]["kodds"] = rows[0]["kodds"]  # identical odds
        return rows

    scraper, _counts, matches = _run(monkeypatch, items, behaviour)

    assert [m.event_id for m in matches] == [str(items[1]["id"])]
    assert scraper.last_scrape_note == _REPUBLISH_NOTE


def test_a_republished_fixture_keeps_its_newest_id_whatever_the_odds(monkeypatch):
    """A5: the book re-lists a fixture under a higher id and retires the old one.

    On 2026-12-11 all 99 pairs had different prices; hours later only the
    higher id was still listed. The older copy's prices are the stale ones.
    """
    items = _events(2)
    items[1]["startTime"] = items[0]["startTime"]
    items[0]["id"], items[1]["id"] = items[1]["id"], items[0]["id"]  # newest first

    def behaviour(_index: int) -> list[dict]:
        return _batch([event["id"] for event in items])  # rows 0/1 differ

    scraper, _counts, matches = _run(monkeypatch, items, behaviour)

    assert [m.event_id for m in matches] == [str(max(e["id"] for e in items))]
    assert scraper.last_scrape_note == _REPUBLISH_NOTE


@pytest.mark.parametrize(
    "field, value", [("mainMatch", "NO"), ("specialType", 1), ("mainMatch", None)]
)
def test_a_listing_that_is_not_a_main_listing_is_never_collapsed(monkeypatch, field, value):
    items = _events(2)
    items[1]["startTime"] = items[0]["startTime"]
    if value is None:
        items[1].pop(field)
    else:
        items[1][field] = value

    def behaviour(_index: int) -> list[dict]:
        return _batch([event["id"] for event in items])

    scraper, _counts, matches = _run(monkeypatch, items, behaviour)

    assert len(matches) == 2
    assert scraper.last_scrape_note is None


@pytest.mark.parametrize("kind", ["RATE_LIMITED", "BLOCKED"])
def test_a_limited_or_blocked_batch_fails_the_book_at_once(monkeypatch, kind):
    from scrapers.errors import ScrapeError, ScrapeKind

    items = _events(500)  # ten batches

    def behaviour(_index: int):
        return ScrapeError(ScrapeKind[kind], "odds batch refused")

    with pytest.raises(ScrapeError) as raised:
        _run(monkeypatch, items, behaviour)

    assert raised.value.kind is ScrapeKind[kind]


def test_a_limited_batch_sends_no_further_batch(monkeypatch):
    from scrapers.errors import ScrapeError, ScrapeKind

    counts: dict[str, int] = {}
    items = _events(500)

    def behaviour(_index: int):
        return ScrapeError(ScrapeKind.RATE_LIMITED, "429")

    original = mozzart_module.MozzartbetScraper._fetch_odds_batch

    async def counting(self, client, ids, mode, **kw):
        if len(ids) > 1:
            counts["batches"] = counts.get("batches", 0) + 1
        return await original(self, client, ids, mode, **kw)

    monkeypatch.setattr(mozzart_module.MozzartbetScraper, "_fetch_odds_batch", counting)
    with pytest.raises(ScrapeError):
        _run(monkeypatch, items, behaviour)

    assert counts["batches"] <= ODDS_CONCURRENCY, "only the in-flight window"


def test_matches_are_published_in_batch_order(monkeypatch):
    """Completion order must not decide the output order."""
    items = _events(150)  # three batches

    async def slow_first(index: int, ids: list[int]):
        await asyncio.sleep(0.05 if index == 0 else 0)
        return _batch(ids)

    original = mozzart_module.MozzartbetScraper._fetch_odds_batch
    calls = {"n": 0}

    async def ordered(self, client, ids, mode, **kw):
        if len(ids) == 1:
            return await original(self, client, ids, mode, **kw)
        index = calls["n"]
        calls["n"] += 1
        rows = await slow_first(index, ids)
        return rows

    monkeypatch.setattr(mozzart_module.MozzartbetScraper, "_fetch_odds_batch", ordered)
    _scraper, _counts, matches = _run(monkeypatch, items, lambda _i: [])

    assert [m.event_id for m in matches] == [str(event["id"]) for event in items]
