"""SR10-4: a failed page fails the book for the adapters that walk a feed.

The HTTP adapters' cases live in ``test_transport_adapters.py``. These need
fakes at the request seam: Mozzartbet walks the Mozzart portal's fixture list
page by page (SR12-6), and Admiralbet reads one sport at a time. Both used to
catch any error and return the pages/sports read so far, which the scan
recorded as a successful, shorter scrape.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scrapers import admiralbet as admiralbet_module
from scrapers import errors
from scrapers import mozzartbet as mozzart_module
from scrapers import nsoft as nsoft_module
from scrapers.transport import POLICIES, policy_for

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "markets"


def _capture(book: str, mode: str = "prematch") -> dict[str, Any]:
    path = FIXTURE_DIR / f"{book}_{mode}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _install_quiet_policy(monkeypatch, book: str, mode: str = "prematch") -> None:
    active = policy_for(book, mode)
    quiet = replace(active, retry_backoff_base=0.0, requests_per_second=None)
    monkeypatch.setitem(POLICIES, (book, mode), quiet)


class _FakeResponse:
    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, payload: Any) -> None:
        self._payload = payload
        # The adapters decode ``content`` (scrapers.common.response_json), so
        # the body bytes must be the payload, as on a real response.
        self.content = json.dumps(payload).encode("utf-8")

    def json(self) -> Any:
        return self._payload


def test_admiralbet_a_failed_request_fails_the_book(monkeypatch):
    """SR10-4: a failed request must not return a shorter scrape as success."""
    _install_quiet_policy(monkeypatch, "admiralbet")

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_transport(book, mode):
        assert book == "admiralbet"
        yield object()

    async def fake_fetch_with_retry(client, url, headers=None, **kwargs):
        raise RuntimeError("football feed broke")

    monkeypatch.setattr(nsoft_module, "transport_client", fake_transport)
    monkeypatch.setattr(
        admiralbet_module, "fetch_with_retry", fake_fetch_with_retry
    )

    async def scenario() -> None:
        with pytest.raises(errors.ScrapeError) as caught:
            await admiralbet_module.AdmiralbetScraper().scrape(
                sports_wanted=["football"]
            )
        assert caught.value.kind is errors.ScrapeKind.PARSE_ERROR

    asyncio.run(scenario())


# ─── Sport is a hard identity gate: Admiralbet never guesses it ─────────────


def _admiralbet_event(capture: dict[str, Any], sport_id: Any) -> dict[str, Any]:
    event = {
        "id": 6917979,
        "name": "Home FC - Away FC",
        "dateTime": "2030-01-01T18:00:00",
        "competitionName": "Test League",
        "regionName": "Test Region",
        "isInOffer": True,
        "bets": capture["bets"],
    }
    if sport_id is not None:
        event["sportId"] = sport_id
    return event


def _admiralbet_scrape(monkeypatch, events_by_sport: dict[int, list[dict]], wanted: list[str]):
    """Run the real scrape; each sportId=N request answers ``events_by_sport[N]``."""
    from contextlib import asynccontextmanager

    from scrapers import cost

    _install_quiet_policy(monkeypatch, "admiralbet")

    @asynccontextmanager
    async def fake_transport(book, mode):
        yield object()

    async def fake_fetch_with_retry(client, url, headers=None, **kwargs):
        sport_id = int(url.split("sportId=")[1].split("&")[0])
        return _FakeResponse({"events": events_by_sport.get(sport_id, [])})

    monkeypatch.setattr(nsoft_module, "transport_client", fake_transport)
    monkeypatch.setattr(admiralbet_module, "fetch_with_retry", fake_fetch_with_retry)

    async def scenario():
        token = cost.begin_book("admiralbet", "prematch")
        try:
            matches = await admiralbet_module.AdmiralbetScraper().scrape(sports_wanted=wanted)
            return matches, cost.current_parse_skipped()
        finally:
            cost._current.reset(token)

    return asyncio.run(scenario())


@pytest.mark.parametrize(
    "sport_id", [None, 99, 2], ids=["missing", "unknown", "basketball-in-football"]
)
def test_admiralbet_drops_an_event_whose_sport_is_not_the_requested_one(monkeypatch, sport_id):
    """D4: a missing, unknown or different ``sportId`` is dropped, never football.

    The football request's event used to be labelled football whatever its
    ``sportId`` said (``.get(..., "football")``). The drop is counted as a
    parse skip, so a feed that stops sending the field shows up in the scan.
    """
    capture = _capture("admiralbet")

    matches, skipped = _admiralbet_scrape(
        monkeypatch, {1: [_admiralbet_event(capture, sport_id)]}, ["football"]
    )

    assert matches == []
    assert skipped == 1


def test_admiralbet_keeps_an_event_that_matches_its_request(monkeypatch):
    capture = _capture("admiralbet")

    matches, skipped = _admiralbet_scrape(
        monkeypatch, {1: [_admiralbet_event(capture, 1)]}, ["football"]
    )

    assert [match.sport for match in matches] == ["football"]
    assert skipped == 0


def test_admiralbet_drops_a_non_football_event_in_the_football_response(monkeypatch):
    """A stray non-football event in the football response is dropped, counted."""
    capture = _capture("admiralbet")
    football = _admiralbet_event(capture, 1)
    stray = {**_admiralbet_event(capture, 2), "id": 6917980}

    matches, skipped = _admiralbet_scrape(
        monkeypatch, {1: [football, stray]}, ["football"]
    )

    assert [(match.event_id, match.sport) for match in matches] == [("6917979", "football")]
    assert skipped == 1


# ─── D2: a failed request cancels its siblings (the fetch_pages rule) ───────


def test_gather_or_cancel_cancels_the_siblings_of_a_failure():
    from scrapers.base import gather_or_cancel

    finished: list[int] = []

    async def ok(index: int) -> int:
        await asyncio.sleep(0.02)
        finished.append(index)
        return index

    async def refused() -> int:
        await asyncio.sleep(0)
        raise RuntimeError("refused")

    async def scenario() -> None:
        with pytest.raises(RuntimeError):
            await gather_or_cancel([ok(1), refused(), ok(2)])
        # Time for a sibling left running to finish: none may.
        await asyncio.sleep(0.1)

    asyncio.run(scenario())
    assert finished == []
    assert asyncio.run(gather_or_cancel(ok(i) for i in range(3))) == [0, 1, 2]


def test_wwin_a_refused_day_window_cancels_the_queued_windows(monkeypatch):
    """D2: plain ``gather`` kept the other ~59 day/bet windows going.

    They went on hitting a book that had just refused the scan, each with its
    retries, and then failed on a closed client ("Task exception was never
    retrieved"). Now the first refusal cancels the rest.
    """
    from contextlib import asynccontextmanager
    from datetime import UTC, datetime

    from scrapers import wwin as wwin_module

    requested: list[tuple[str, str]] = []

    class _EmptyBody:
        content = b""
        headers: dict[str, str] = {}

    @asynccontextmanager
    async def fake_transport(book, mode):
        assert book == "wwin"
        yield object()

    async def fake_fetch(client, url, params=None, headers=None, **kwargs):
        requested.append((params["tfrom"], params["bets"]))
        if len(requested) == 1:
            raise errors.ScrapeError(errors.ScrapeKind.BLOCKED, "wwin refused")
        await asyncio.sleep(0.01)
        return _EmptyBody()

    monkeypatch.setattr(wwin_module, "transport_client", fake_transport)
    monkeypatch.setattr(wwin_module, "fetch_with_retry", fake_fetch)

    async def scenario() -> None:
        with pytest.raises(errors.ScrapeError):
            await wwin_module.WWINScraper().scrape(
                scan_time=datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
            )
        # Long enough for every queued window to have gone out before the fix.
        await asyncio.sleep(0.3)

    asyncio.run(scenario())

    windows = 15 * len(range(0, len(wwin_module._request_market_ids()), 2))
    assert windows > 20
    # The first wave of six (the adapter's semaphore) plus at most the one
    # window the failed request's released slot let through.
    assert len(requested) <= 7


def test_premier_a_failed_odds_chunk_cancels_its_siblings(monkeypatch):
    """D2: one failed delta chunk stops the others before they reach the book.

    The fake limiter lets one chunk out at a time, as the book's rate limiter
    does; plain ``gather`` sent every queued chunk after the failure.
    """
    from contextlib import asynccontextmanager

    from scrapers import premier_kladionica as premier_module

    chunks = 8
    events = [
        {"id": index, "home": "H", "away": "A", "league": "L", "kickoff_ms": None, "status": 0}
        for index in range(premier_module.ODDS_CHUNK * chunks)
    ]
    sent: list[str] = []

    @asynccontextmanager
    async def fake_transport(book, mode):
        assert book == "premier_kladionica"
        yield object()

    async def fake_full_sync(self, client):
        return [[[0, 0, 0, 0, 7]]]

    def fake_index(self, sections, scan_time, only_ids):
        return events, {}, {}, {}

    async def scenario() -> None:
        limiter = asyncio.Semaphore(1)

        async def fake_delta(self, client, dog_ids, client_ver):
            async with limiter:
                sent.append(dog_ids)
                if len(sent) == 1:
                    raise errors.ScrapeError(errors.ScrapeKind.BLOCKED, "premier refused")
                await asyncio.sleep(0.01)
            return []

        monkeypatch.setattr(premier_module.PremierKladionicaScraper, "_delta_sync", fake_delta)
        with pytest.raises(errors.ScrapeError):
            await premier_module.PremierKladionicaScraper().scrape()
        await asyncio.sleep(0.3)

    monkeypatch.setattr(premier_module, "transport_client", fake_transport)
    monkeypatch.setattr(premier_module.PremierKladionicaScraper, "_full_sync", fake_full_sync)
    monkeypatch.setattr(premier_module.PremierKladionicaScraper, "_index_sync", fake_index)

    asyncio.run(scenario())

    # The failed chunk plus at most the one its released slot let through.
    assert 1 <= len(sent) <= 2 < chunks


# ─── SR12-6: the Mozzart portal's offset walk fails the same way ────────────
#
# The portal's ``betOffer2`` pages are bounded by ``total`` instead of a
# short-page rule, so the partial-offer proofs move with them: a broken or
# empty page must fail the book before any odds request is spent, and the
# walk's three numbers still reach the cost record.

_WIRE = Path(__file__).parent / "fixtures" / "wire"
_CATALOG = json.loads((_WIRE / "mozzart_ba_all_games.json").read_text(encoding="utf-8"))["payload"]
_DISCOVERY_ROW = json.loads((_WIRE / "mozzart_ba_odds_discovery.json").read_text(encoding="utf-8"))["payload"][0]
_BATCH_ROW = json.loads((_WIRE / "mozzart_ba_odds_batch.json").read_text(encoding="utf-8"))["payload"][0]
_LIST_ROW = json.loads((_WIRE / "mozzart_ba_betoffer2_page.json").read_text(encoding="utf-8"))["payload"]["matches"][0]


class _PortalResponse:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def json(self) -> Any:
        return self._payload


def _portal_items(offset: int, size: int) -> list[dict]:
    rows = []
    for index in range(size):
        row = json.loads(json.dumps(_LIST_ROW))
        row["id"] = 20000000 + offset + index
        rows.append(row)
    return rows


def _fake_portal(monkeypatch, page_sizes: list[int], total: int, *, break_at: int | None = None):
    """Fake the portal API; return the per-endpoint request counts."""
    counts = {"betOffer2": 0, "getAllGames": 0, "getBettingOdds": 0}

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_transport(book, mode):
        assert book == "mozzartbet"
        yield object()

    async def fake_fetch(client, url, headers=None, params=None, *, method="GET",
                         content=None, policy=None, **kw):
        body = kw.get("json")
        if url.endswith("/betOffer2"):
            read = counts["betOffer2"]
            counts["betOffer2"] += 1
            offset = body["offset"]
            if break_at is not None and offset == break_at:
                raise RuntimeError("page broke")
            size = page_sizes[read] if read < len(page_sizes) else 0
            return _PortalResponse({"total": total, "matches": _portal_items(offset, size)})
        if url.endswith("/getAllGames"):
            counts["getAllGames"] += 1
            return _PortalResponse(_CATALOG)
        if url.endswith("/getBettingOdds"):
            counts["getBettingOdds"] += 1
            if len(body["matchIds"]) == 1:
                probe = json.loads(json.dumps(_DISCOVERY_ROW))
                probe["id"] = body["matchIds"][0]
                return _PortalResponse([probe])
            rows = []
            for event_id in body["matchIds"]:
                row = json.loads(json.dumps(_BATCH_ROW))
                row["id"] = event_id
                rows.append(row)
            return _PortalResponse(rows)
        raise AssertionError(url)

    monkeypatch.setattr(mozzart_module, "transport_client", fake_transport)
    monkeypatch.setattr(mozzart_module, "fetch_with_retry", fake_fetch)
    return counts


def _portal_walk(monkeypatch, page_sizes: list[int], total: int, *, break_at: int | None = None):
    """Run the Mozzartbet scrape over fake portal pages; return the outcome."""
    from scrapers import cost

    _install_quiet_policy(monkeypatch, "mozzartbet")
    counts = _fake_portal(monkeypatch, page_sizes, total, break_at=break_at)

    async def scenario():
        token = cost.begin_book("mozzartbet", "prematch", uses_browser=False)
        try:
            try:
                outcome: Any = await mozzart_module.MozzartbetScraper().scrape()
            except errors.ScrapeError as exc:
                outcome = exc
            return outcome, cost.finish_book("success")
        finally:
            cost._current.reset(token)

    outcome, record = asyncio.run(scenario())
    return outcome, counts, record


def test_mozzartbet_a_failed_page_fails_the_book(monkeypatch):
    """SR10-4: a broken second page must not return page 1 as a good scrape."""
    outcome, counts, _record = _portal_walk(
        monkeypatch, [100, 100, 37], total=237, break_at=100
    )

    assert isinstance(outcome, errors.ScrapeError)
    # E1: the pages after the first are requested concurrently, so the page
    # at offset 200 may already be out when offset 100 breaks. The catalog,
    # the discovery probe and the first page's batches start before the walk
    # ends; the error still drops the whole book (nothing is published).
    assert counts["betOffer2"] in (2, 3)
    assert counts["getAllGames"] <= 1
    assert counts["getBettingOdds"] <= 1 + 2, "at most the probe and page 1's batches"


def test_mozzartbet_a_full_walk_records_its_pages(monkeypatch):
    """SR11-7: every page read; the three numbers reach the cost record."""
    outcome, counts, record = _portal_walk(monkeypatch, [100, 100, 37], total=237)

    assert not isinstance(outcome, errors.ScrapeError)
    assert (record["list_pages"], record["list_pages_read"], record["list_items"]) == (3, 3, 237)
    assert counts["betOffer2"] == 3, "a walk that reaches the total asks for no extra page"
    assert counts["getBettingOdds"] == 1 + 5, "one discovery probe and five batches"


def test_mozzartbet_an_empty_page_before_the_total_fails_the_book(monkeypatch):
    """SR11-7: a walk that stops short is a partial offer, not a scrape."""
    outcome, counts, record = _portal_walk(monkeypatch, [100, 4, 0], total=237)

    assert isinstance(outcome, errors.ScrapeError)
    assert outcome.kind is errors.ScrapeKind.PARSE_ERROR
    assert "stopped at offset 104 of 237" in str(outcome)
    # E1: the short page can fail the walk before the page at offset 200 is
    # back, so the record holds two or three pages; the items are the same.
    assert record["list_pages"] == 3
    assert record["list_pages_read"] in (2, 3)
    assert record["list_items"] == 104
    # Page 1's batches may already be out (E1); the partial list still fails
    # the whole book, so none of them is published.
    assert counts["getBettingOdds"] <= 1 + 2 + 1


# ─── E1: the list pages after the first are read concurrently ───────────────


def test_mozzartbet_the_walk_asks_exactly_the_sequential_pages(monkeypatch):
    """1,037 rows: the same 11 pages a sequential walk asks for, no extra."""
    outcome, counts, record = _portal_walk(monkeypatch, [100] * 10 + [37], total=1037)

    assert not isinstance(outcome, errors.ScrapeError)
    assert counts["betOffer2"] == 11
    assert (record["list_pages"], record["list_pages_read"], record["list_items"]) == (11, 11, 1037)
    assert counts["getBettingOdds"] == 1 + 21, "one probe and ceil(1037 / 50) batches"


def test_mozzartbet_the_list_pages_overlap(monkeypatch):
    _install_quiet_policy(monkeypatch, "mozzartbet")
    _fake_portal(monkeypatch, [100] * 10 + [37], total=1037)
    original = mozzart_module.MozzartbetScraper._fetch_list_page
    in_flight = {"now": 0, "peak": 0}
    offsets: list[int] = []

    async def tracked(self, client, offset, mode):
        offsets.append(offset)
        in_flight["now"] += 1
        in_flight["peak"] = max(in_flight["peak"], in_flight["now"])
        try:
            await asyncio.sleep(0.01)
            return await original(self, client, offset, mode)
        finally:
            in_flight["now"] -= 1

    monkeypatch.setattr(mozzart_module.MozzartbetScraper, "_fetch_list_page", tracked)
    asyncio.run(mozzart_module.MozzartbetScraper().scrape())

    assert offsets[0] == 0
    assert sorted(offsets) == list(range(0, 1037, 100))
    assert in_flight["peak"] == mozzart_module.LIST_CONCURRENCY


def test_mozzartbet_odds_batches_start_before_the_walk_ends(monkeypatch):
    """E1: a page's batches go out as soon as it (and the discovery) is in."""
    _install_quiet_policy(monkeypatch, "mozzartbet")
    _fake_portal(monkeypatch, [100] * 10 + [37], total=1037)
    original_page = mozzart_module.MozzartbetScraper._fetch_list_page
    original_odds = mozzart_module.MozzartbetScraper._fetch_odds_batch
    events: list[str] = []

    async def slow_last_page(self, client, offset, mode):
        if offset == 1000:
            await asyncio.sleep(0.2)
        page = await original_page(self, client, offset, mode)
        events.append(f"page:{offset}")
        return page

    async def tracked_odds(self, client, ids, mode, **kw):
        if len(ids) > 1:
            events.append("batch")
        return await original_odds(self, client, ids, mode, **kw)

    monkeypatch.setattr(mozzart_module.MozzartbetScraper, "_fetch_list_page", slow_last_page)
    monkeypatch.setattr(mozzart_module.MozzartbetScraper, "_fetch_odds_batch", tracked_odds)
    matches = asyncio.run(mozzart_module.MozzartbetScraper().scrape())

    assert events.index("batch") < events.index("page:1000")
    assert events.count("batch") == 21, "the same batches a sequential scrape sends"
    assert matches


def test_mozzartbet_a_failed_page_cancels_the_queued_pages(monkeypatch):
    outcome, counts, _record = _portal_walk(
        monkeypatch, [100] * 30, total=3000, break_at=100
    )

    assert isinstance(outcome, errors.ScrapeError)
    assert counts["betOffer2"] <= 1 + mozzart_module.LIST_CONCURRENCY + 1
    assert counts["getBettingOdds"] <= 1 + 2, "at most the probe and page 1's batches"


def test_mozzartbet_an_empty_first_page_under_a_total_costs_one_request(monkeypatch):
    outcome, counts, record = _portal_walk(monkeypatch, [0], total=237)

    assert isinstance(outcome, errors.ScrapeError)
    assert outcome.kind is errors.ScrapeKind.PARSE_ERROR
    assert counts == {"betOffer2": 1, "getAllGames": 0, "getBettingOdds": 0}
    assert (record["list_pages"], record["list_pages_read"], record["list_items"]) == (3, 1, 0)
