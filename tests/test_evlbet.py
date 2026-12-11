"""EVLBet: which events and odds reach the matcher, and in what shape.

Payload shapes are the ones the live SportsOfferApi v3 offer pages served on
2026-11-28 (``docs/evidence/2026-11-28-formula-evlbet-capture/`` and
``tests/fixtures/markets/evlbet_prematch.json``).

WHAT THESE TESTS PROVE
----------------------
* The captured offers parse into 1X2, double chance, BTTS and the main total
  line, mapped by UOF key; a key under the wrong ``BetTypeKey`` block or a
  total whose ``Sbv`` disagrees with its key is not priced.
* An unregistered ``BetTypeKey`` is counted as unmapped, never guessed.
* The three passes merge by ``BetxId``; an event whose passes disagree on
  teams or kickoff is refused and named in ``last_scrape_note``.
* The 12008 pass is required: if it fails, the book fails. A failed 12151 or
  12016 pass only leaves those markets unpriced, with a note, and is not retried.
* E2: the passes overlap but send exactly the sequential walk's requests; the
  optional passes wait for the required pass's first page, so a book that is
  down still costs one request.
* A walk that stops well short of ``Count`` fails closed.
* "ž/" women's sides become the "(Ž)" form the normalizer reads.
* A page that is not an object (the header-less ``[]``) is schema drift.

WHAT THEY DO NOT PROVE
----------------------
That ``TrackerId`` is Betradar's id: that is the dated comparison in
``docs/evidence/2026-11-28-formula-evlbet-comparison/``.
"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from engine.market_registry import unmapped_markets
from engine.normalizer import canonical_team_name
from models.schemas import MarketType
from scrapers import evlbet
from scrapers.errors import ScrapeError, ScrapeKind
from scrapers.evlbet import EvlbetScraper, parse_evlbet_markets, team_name
from scrapers.wire_schemas import validate_evlbet_page

FIXTURE = Path(__file__).parent / "fixtures" / "markets" / "evlbet_prematch.json"
SCAN_TIME = datetime(2026, 11, 28, 8, 0)


def _offers() -> list[dict[str, Any]]:
    return copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8"))["bets"])


def _by_type(offers: list[dict[str, Any]], bet_type: str) -> dict[str, Any]:
    return next(o for o in offers if o["BetTypeKey"] == bet_type)


def evlbet_event(
    offers: list[dict[str, Any]] | None = None,
    *,
    bet_type: str = "12008",
    betx_id: int = 108045966,
    home: str = "Slovan Bratislava",
    away: str = "Shakhtar Donetsk",
    start: str = "2030-01-01T18:00:00Z",
    tracker: str | None = "76045182",
) -> dict[str, Any]:
    """One match row as a ``bet_type`` pass serves it: BasicOffer + that market."""
    offers = _offers() if offers is None else offers
    basic = next((o for o in offers if o["BetTypeKey"] == "12005"), None)
    return {
        "BetxId": betx_id,
        "Id": int(tracker) if tracker else -betx_id,
        "SportId": 388,
        "EventType": 1,
        "IsBlocked": False,
        "Forbidden": None,
        "TeamHome": home,
        "TeamAway": away,
        "MatchStartTime": start,
        "LeagueName": "Konferencijska liga",
        "CategoryName": "International Clubs",
        "EventCode": "19140",
        "TrackerId": tracker,
        "TrackerSportId": 1,
        "BasicOffer": basic,
        "Offers": [o for o in offers if o["BetTypeKey"] == bet_type],
    }


def evlbet_page(events: list[dict[str, Any]], count: int | None = None) -> dict[str, Any]:
    return {
        "Count": len(events) if count is None else count,
        "Response": [{
            "Id": 388,
            "Categories": [{"Leagues": [{"Matches": events}]}],
        }],
    }


def _passes(**kwargs: Any) -> dict[str, list[dict[str, Any]]]:
    return {b: [evlbet_event(bet_type=b, **kwargs)] for b, _ in evlbet.PASSES}


# ---- markets ---------------------------------------------------------------


def test_the_capture_parses_into_its_four_markets():
    markets = {m.market_type: m for m in parse_evlbet_markets(_offers())}
    assert set(markets) == {
        MarketType.MATCH_RESULT, MarketType.DOUBLE_CHANCE,
        MarketType.OVER_UNDER_2_5, MarketType.BTTS,
    }
    assert {o.label for o in markets[MarketType.BTTS].odds} == {"GG", "NG"}
    assert {o.label for o in markets[MarketType.OVER_UNDER_2_5].odds} == {"Over 2.5", "Under 2.5"}
    assert all(m.settlement == "full_time" for m in markets.values())
    assert all(set(m.outcome_ids) == {o.label for o in m.odds} for m in markets.values())


def test_a_key_under_the_wrong_block_is_not_priced():
    offers = _offers()
    dc = _by_type(offers, "12008")
    dc["Odds"][0]["UofKey"] = "1/1X2/1"
    types = {m.market_type for m in parse_evlbet_markets(offers)}
    assert MarketType.DOUBLE_CHANCE not in types


def test_a_total_whose_sbv_disagrees_with_its_key_is_not_priced():
    offers = _offers()
    _by_type(offers, "12151")["Sbv"] = "3.5"
    assert MarketType.OVER_UNDER_2_5 not in {m.market_type for m in parse_evlbet_markets(offers)}
    assert MarketType.OVER_UNDER_3_5 not in {m.market_type for m in parse_evlbet_markets(offers)}


def test_another_registered_total_line_maps_to_its_own_type():
    offers = _offers()
    totals = _by_type(offers, "12151")
    totals["Sbv"] = "3.5"
    for odd in totals["Odds"]:
        odd["UofKey"] = odd["UofKey"].replace("sbv=2.5", "sbv=3.5")
    assert MarketType.OVER_UNDER_3_5 in {m.market_type for m in parse_evlbet_markets(offers)}


@pytest.mark.parametrize("change", ["inactive_odd", "inactive_offer", "duplicate", "low_price"])
def test_a_doubtful_outcome_drops_its_market(change):
    offers = _offers()
    btts = _by_type(offers, "12016")
    if change == "inactive_odd":
        btts["Odds"][0]["Active"] = False
    elif change == "inactive_offer":
        btts["Active"] = False
    elif change == "duplicate":
        btts["Odds"].append(copy.deepcopy(btts["Odds"][0]))
    else:
        btts["Odds"][0]["Odd"] = 1.0
    assert MarketType.BTTS not in {m.market_type for m in parse_evlbet_markets(offers)}


def test_an_unregistered_bet_type_is_counted_not_guessed():
    offers = _offers()
    extra = copy.deepcopy(_by_type(offers, "12016"))
    extra["BetTypeKey"] = "12228"
    before = unmapped_markets.get("evlbet:12228", 0)
    parse_evlbet_markets([extra])
    assert unmapped_markets.get("evlbet:12228", 0) == before + 1


# ---- events ----------------------------------------------------------------


def test_passes_merge_into_one_listing_per_event():
    scraper = EvlbetScraper()
    matches = scraper.parse_passes(_passes(), scan_time=SCAN_TIME)
    assert len(matches) == 1
    match = matches[0]
    assert {m.market_type for m in match.markets} == {
        MarketType.MATCH_RESULT, MarketType.DOUBLE_CHANCE,
        MarketType.OVER_UNDER_2_5, MarketType.BTTS,
    }
    assert match.event_id == "108045966"
    assert match.betradar_id == "76045182"
    assert match.match_code == "19140"
    assert match.league == "International Clubs - Konferencijska liga"
    assert match.deep_link_verified is False
    assert match.url == "https://evlbet.com"
    assert scraper.last_scrape_note is None


def test_passes_that_disagree_on_identity_refuse_the_event():
    passes = _passes()
    passes["12016"] = [evlbet_event(bet_type="12016", start="2030-01-01T19:00:00Z")]
    scraper = EvlbetScraper()
    assert scraper.parse_passes(passes, scan_time=SCAN_TIME) == []
    assert "disagree" in (scraper.last_scrape_note or "")


def test_an_unlinked_event_has_no_betradar_id_and_a_past_kickoff_is_dropped():
    scraper = EvlbetScraper()
    [match] = scraper.parse_passes(_passes(tracker=None), scan_time=SCAN_TIME)
    assert match.betradar_id == ""
    past = scraper.parse_passes(_passes(start="2026-11-28T07:00:00Z"), scan_time=SCAN_TIME)
    assert past == []


def test_womens_prefix_becomes_the_normalizer_form():
    assert team_name("ž/Tottenham") == "Tottenham (Ž)"
    assert team_name("Ž/Island U19") == "Island U19 (Ž)"
    assert team_name("Bodo/Glimt") == "Bodo/Glimt"
    assert canonical_team_name(team_name("ž/Tottenham")) == "Tottenham (W)"


def test_a_header_less_answer_is_schema_drift():
    with pytest.raises(ScrapeError) as caught:
        validate_evlbet_page([])
    assert caught.value.kind == ScrapeKind.SCHEMA_DRIFT
    page = evlbet_page([evlbet_event()])
    page["Response"][0]["Categories"][0]["Leagues"][0]["Matches"][0]["BetxId"] = "x"
    with pytest.raises(ScrapeError):
        validate_evlbet_page(page)


# ---- the HTTP walk ---------------------------------------------------------


def _run(handler) -> tuple[list, EvlbetScraper, respx.Route]:
    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            route = mock.get(url__startswith=evlbet.OFFER_API).mock(side_effect=handler)
            scraper = EvlbetScraper()
            try:
                matches = await scraper.scrape()
            except ScrapeError as exc:
                return exc, scraper, route
            return matches, scraper, route

    return asyncio.run(scenario())


def test_a_failed_optional_pass_leaves_its_market_unpriced_with_a_note():
    def handler(request: httpx.Request) -> httpx.Response:
        bet_type = request.url.params["BetTypeKey"]
        if bet_type == "12016":
            return httpx.Response(404)
        return httpx.Response(200, json=evlbet_page([evlbet_event(bet_type=bet_type)]))

    matches, scraper, route = _run(handler)
    assert isinstance(matches, list) and len(matches) == 1
    assert MarketType.BTTS not in {m.market_type for m in matches[0].markets}
    assert "12016" in (scraper.last_scrape_note or "")
    # 12008 + 12151 once each, 12016 once: a 404 is not retried.
    assert route.call_count == 3


def test_a_failed_required_pass_fails_the_book():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    result, _scraper, route = _run(handler)
    assert isinstance(result, ScrapeError)
    assert route.call_count == 1


# ---- E2: the three passes run concurrently ---------------------------------


def _run_paged(monkeypatch, page) -> tuple[Any, EvlbetScraper, list[tuple[str, int]]]:
    """Run the scrape with ``_page`` replaced by ``page(bet_type, offset)``.

    Returns the outcome, the scraper and every request in send order.
    """
    from contextlib import asynccontextmanager

    sent: list[tuple[str, int]] = []

    @asynccontextmanager
    async def fake_transport(book, mode):
        yield object()

    async def fake_page(self, client, bet_type, offset, scan_time):
        sent.append((bet_type, offset))
        return await page(bet_type, offset)

    monkeypatch.setattr(evlbet, "transport_client", fake_transport)
    monkeypatch.setattr(EvlbetScraper, "_page", fake_page)
    scraper = EvlbetScraper()
    try:
        outcome: Any = asyncio.run(scraper.scrape())
    except ScrapeError as exc:
        outcome = exc
    return outcome, scraper, sent


def _paged(bet_type: str, offset: int, total: int) -> dict[str, Any]:
    size = max(min(100, total - offset), 0)
    rows = [
        evlbet_event(bet_type=bet_type, betx_id=offset + i + 1, home=f"H{offset + i}")
        for i in range(size)
    ]
    return evlbet_page(rows, count=total)


def test_the_passes_overlap_and_send_the_same_requests(monkeypatch):
    in_flight: set[str] = set()
    overlapped: set[frozenset[str]] = set()

    async def page(bet_type: str, offset: int) -> dict[str, Any]:
        in_flight.add(bet_type)
        overlapped.add(frozenset(in_flight))
        await asyncio.sleep(0.01)
        in_flight.discard(bet_type)
        return _paged(bet_type, offset, 230)

    matches, scraper, sent = _run_paged(monkeypatch, page)

    assert isinstance(matches, list) and len(matches) == 230
    assert any(len(group) == 3 for group in overlapped), "the passes never overlapped"
    assert sorted(sent) == sorted(
        (bet_type, offset) for bet_type, _ in evlbet.PASSES for offset in (0, 100, 200)
    ), "exactly the sequential walk's 9 requests"
    assert sent[0] == ("12008", 0), "the required pass's first page goes alone"
    assert scraper.last_scrape_note is None


def test_a_book_that_is_down_costs_one_request(monkeypatch):
    async def page(bet_type: str, offset: int) -> dict[str, Any]:
        raise ScrapeError(ScrapeKind.TRANSPORT, "down")

    result, _scraper, sent = _run_paged(monkeypatch, page)

    assert isinstance(result, ScrapeError)
    assert sent == [("12008", 0)], "the optional passes never start"


def test_a_required_pass_failing_mid_walk_fails_the_book(monkeypatch):
    async def page(bet_type: str, offset: int) -> dict[str, Any]:
        await asyncio.sleep(0)
        if bet_type == "12008" and offset == 100:
            raise ScrapeError(ScrapeKind.TRANSPORT, "page 2 broke")
        return _paged(bet_type, offset, 230)

    result, _scraper, _sent = _run_paged(monkeypatch, page)

    assert isinstance(result, ScrapeError)
    assert result.kind == ScrapeKind.TRANSPORT


def test_failed_optional_passes_are_noted_in_pass_order(monkeypatch):
    async def page(bet_type: str, offset: int) -> dict[str, Any]:
        # 12016 fails first in time; the note still lists 12151 first.
        await asyncio.sleep(0.02 if bet_type == "12151" else 0)
        if bet_type != "12008":
            raise ScrapeError(ScrapeKind.TIMEOUT, f"{bet_type} timed out")
        return _paged(bet_type, offset, 1)

    matches, scraper, _sent = _run_paged(monkeypatch, page)

    assert isinstance(matches, list) and len(matches) == 1
    assert scraper.last_scrape_note == (
        "EVLBet: market pass 12151 (timeout), 12016 (timeout) failed; "
        "those markets not priced"
    )


def test_a_walk_that_stops_short_of_count_fails_closed():
    full = [evlbet_event(betx_id=i) for i in range(1, 101)]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["Offset"] == "0":
            return httpx.Response(200, json=evlbet_page(full, count=400))
        return httpx.Response(200, json=evlbet_page([], count=400))

    result, _scraper, _route = _run(handler)
    assert isinstance(result, ScrapeError)
    assert result.kind == ScrapeKind.PARSE_ERROR


def test_the_walk_reads_every_page_of_count():
    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["Offset"])
        bet_type = request.url.params["BetTypeKey"]
        size = min(100, 230 - offset)
        rows = [evlbet_event(bet_type=bet_type, betx_id=offset + i + 1, home=f"H{offset + i}")
                for i in range(max(size, 0))]
        return httpx.Response(200, json=evlbet_page(rows, count=230))

    matches, _scraper, route = _run(handler)
    assert isinstance(matches, list) and len(matches) == 230
    assert route.call_count == 9  # 3 pages x 3 passes
