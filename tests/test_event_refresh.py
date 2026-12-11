"""SR11-1: `refresh_events` re-reads one event from an endpoint `scrape()` uses.

A verify must not cost a whole feed. Betole's `by-ids` row carries the event
shell (recorded shape `betole|offers` v2), so the adapter can answer for one
event without the desk listing. These tests pin the request count, the parsed
identity and the fail-closed paths — all offline, through the adapter's own
fetcher.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import httpx
import pytest
import respx

from scrapers import betole as betole_module
from scrapers.betole import BULK_URL, BetoleScraper
from scrapers.errors import ScrapeError, ScrapeKind
from scrapers.premier_kladionica import SYNC_URL, PremierKladionicaScraper
from scrapers.protocol import EventRefresher
from tests.test_transport_adapters import (
    _capture,
    _install_quiet_policy,
    _premier_sections,
)

EVENT_ID = 900001
KICKOFF_MS = 1893456000000  # 2030-01-01T00:00:00Z


def _row(**over):
    row = {
        "id": EVENT_ID,
        "matchCode": EVENT_ID,
        "home": "San Carlos",
        "away": "Zeledon",
        "leagueName": "Costa Rica - Primera",
        "kickOffTime": KICKOFF_MS,
        "live": False,
        "blocked": False,
        "brMatchId": 777,
        "status": 1,
        "sport": "Nogomet",
        "odds": {"1": 2.0, "2": 3.4, "3": 3.6, "24": 1.9, "22": 2.1, "272": 1.8, "273": 2.0},
    }
    row.update(over)
    return row


class _Response:
    def __init__(self, payload, json_error=None):
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


@pytest.fixture
def wire(monkeypatch):
    """Answer every request from `state` and record the URLs it asked for."""
    state = {"calls": [], "payload": [_row()], "error": None, "json_error": None}

    async def fake_fetch(client, url, headers=None, params=None):
        state["calls"].append((url, dict(params or {})))
        if state["error"] is not None:
            raise state["error"]
        return _Response(state["payload"], state["json_error"])

    monkeypatch.setattr(betole_module, "fetch_with_retry", fake_fetch)
    monkeypatch.setattr(betole_module, "transport_client", lambda *a, **k: _Client())
    return state


def test_one_by_ids_request_and_no_desk_page(wire):
    matches = asyncio.run(
        BetoleScraper().refresh_events([str(EVENT_ID)], scan_time=None)
    )

    assert [url for url, _params in wire["calls"]] == [BULK_URL]
    assert wire["calls"][0][1]["matchIdsToken"] == str(EVENT_ID)
    match = matches[0]
    assert match.bookmaker == "betole"
    assert match.event_id == str(EVENT_ID)
    assert (match.home_team, match.away_team) == ("San Carlos", "Zeledon")
    assert match.league == "Costa Rica - Primera"
    assert match.kickoff == datetime(2030, 1, 1)
    assert match.betradar_id == "777"
    assert {market.market_type.value for market in match.markets} == {
        "1x2",
        "btts",
        "over_under_2_5",
    }


def test_it_parses_the_same_match_a_full_scrape_would(wire, monkeypatch):
    """The refreshed Match must equal the scan's for the same event."""
    desk_row = _row(odds={"1": 2.0, "3": 3.6})  # the desk serves a partial offer
    wire["payload"] = [_row()]
    desk = {
        "esMatches": [desk_row],
        "description": "betole desk",
        "elasticTook": 1,
    }

    async def fake_fetch(client, url, headers=None, params=None):
        wire["calls"].append((url, dict(params or {})))
        if url == betole_module.API_URL:
            return _Response(desk)
        return _Response(wire["payload"])

    monkeypatch.setattr(betole_module, "fetch_with_retry", fake_fetch)
    scraper = BetoleScraper()

    scrolled = asyncio.run(scraper.scrape(scan_time=None))
    scan_calls = list(wire["calls"])
    refreshed = asyncio.run(
        scraper.refresh_events([str(EVENT_ID)], scan_time=None)
    )
    refresh_calls = wire["calls"][len(scan_calls):]

    # The scan path asks the desk page and then the by-ids batch; a verify asks
    # only the batch, which is the whole point of the row.
    assert [url for url, _params in scan_calls] == [betole_module.API_URL, BULK_URL]
    assert [url for url, _params in refresh_calls] == [BULK_URL]
    assert len(scrolled) == len(refreshed) == 1
    a = scrolled[0].model_dump()
    b = refreshed[0].model_dump()
    for payload in (a, b):
        payload.pop("fetched_at")
    assert a == b


def test_a_failed_request_raises(wire):
    wire["error"] = ScrapeError(ScrapeKind.UPSTREAM_5XX, "by-ids: HTTP 503")

    with pytest.raises(ScrapeError):
        asyncio.run(BetoleScraper().refresh_events([str(EVENT_ID)], scan_time=None))


def test_a_blank_or_non_json_body_raises(wire):
    wire["json_error"] = ValueError("Expecting value: line 1 column 1 (char 0)")

    with pytest.raises(ScrapeError):
        asyncio.run(BetoleScraper().refresh_events([str(EVENT_ID)], scan_time=None))


def test_a_payload_that_is_not_a_row_list_raises(wire):
    wire["payload"] = {"rows": []}

    with pytest.raises(ScrapeError):
        asyncio.run(BetoleScraper().refresh_events([str(EVENT_ID)], scan_time=None))


def test_an_event_the_book_no_longer_lists_is_not_an_error(wire):
    wire["payload"] = [_row(id=1)]

    matches = asyncio.run(
        BetoleScraper().refresh_events([str(EVENT_ID)], scan_time=None)
    )

    assert matches == []


# --- Premier (SR11-1, second book) ---
#
# Premier's delta response carries positions only (``dogTipK`` rows); the teams,
# league and kickoff are in the full sync's section 5.  So a refresh must still
# read the full sync — identity comes from the payload — and then ask for one
# delta chunk instead of one per 150 events.  Two requests instead of nine on
# the 2026-11-13 prematch scan.

PREMIER_SCAN_TIME = datetime(2026, 11, 16, 12, 0)
SECOND_DOG_ID = 4490800


def _premier_lists(*, two_events: bool = False):
    """The full-sync and delta-sync section lists, optionally with a 2nd event."""
    full, delta = _premier_sections(_capture("premier_kladionica"))
    if two_events:
        second = list(full[5][0])
        second[0] = SECOND_DOG_ID
        second[7], second[8] = "Second Home", "Second Away"
        full[5] = [full[5][0], second]
        extra = []
        for row in delta[12]:
            copied = list(row)
            copied[0] = SECOND_DOG_ID
            extra.append(copied)
        delta[12] = [*delta[12], *extra]
    return full, delta


def _serve_premier(mock, full, delta):
    """Answer the full sync when no ids are asked for, the delta otherwise."""

    def side_effect(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)[0][2]
        sent.append(payload)
        sections = full if payload.get("dogadjajIDs") == "" else delta
        return httpx.Response(200, json=[sections])

    sent: list[dict] = []
    route = mock.post(SYNC_URL).mock(side_effect=side_effect)
    return route, sent


def test_premier_refresh_makes_one_full_sync_and_one_delta(monkeypatch):
    _install_quiet_policy(monkeypatch, "premier_kladionica")
    full, delta = _premier_lists()
    dog_id = full[5][0][0]

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            route, sent = _serve_premier(mock, full, delta)
            matches = await PremierKladionicaScraper().refresh_events(
                [str(dog_id)], scan_time=PREMIER_SCAN_TIME
            )
            return route.call_count, sent, matches

    calls, sent, matches = asyncio.run(scenario())

    assert calls == 2
    assert [body["dogadjajIDs"] for body in sent] == ["", str(dog_id)]
    assert [match.event_id for match in matches] == [str(dog_id)]


def test_premier_refresh_returns_the_match_a_scrape_returns(monkeypatch):
    """Identity comes from the payload, so both paths must agree field for field."""
    _install_quiet_policy(monkeypatch, "premier_kladionica")
    full, delta = _premier_lists(two_events=True)
    dog_id = full[5][0][0]
    scraper = PremierKladionicaScraper()

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            _serve_premier(mock, full, delta)
            scanned = await scraper.scrape(
                scan_time=PREMIER_SCAN_TIME, sports_wanted=None
            )
            refreshed = await scraper.refresh_events(
                [str(dog_id)], scan_time=PREMIER_SCAN_TIME
            )
            return scanned, refreshed

    scanned, refreshed = asyncio.run(scenario())

    assert len(scanned) == 2
    assert len(refreshed) == 1
    wanted = next(match for match in scanned if match.event_id == str(dog_id)).model_dump()
    got = refreshed[0].model_dump()
    for payload in (wanted, got):
        payload.pop("fetched_at")
    assert got == wanted


def test_premier_refresh_of_an_unknown_id_is_empty_and_asks_no_delta(monkeypatch):
    _install_quiet_policy(monkeypatch, "premier_kladionica")
    full, delta = _premier_lists()

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            route, sent = _serve_premier(mock, full, delta)
            matches = await PremierKladionicaScraper().refresh_events(
                ["999999999"], scan_time=PREMIER_SCAN_TIME
            )
            return route.call_count, sent, matches

    calls, sent, matches = asyncio.run(scenario())

    assert calls == 1
    assert [body["dogadjajIDs"] for body in sent] == [""]
    assert matches == []


def test_premier_refresh_fails_closed(monkeypatch):
    _install_quiet_policy(monkeypatch, "premier_kladionica")
    full, delta = _premier_lists()
    dog_id = full[5][0][0]
    scraper = PremierKladionicaScraper()

    async def upstream_500():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.post(SYNC_URL).mock(return_value=httpx.Response(500))
            with pytest.raises(ScrapeError) as caught:
                await scraper.refresh_events(
                    [str(dog_id)], scan_time=PREMIER_SCAN_TIME
                )
            return caught.value.kind

    assert asyncio.run(upstream_500()) is ScrapeKind.UPSTREAM_5XX

    def side_effect(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)[0][2]
        if payload.get("dogadjajIDs") == "":
            return httpx.Response(200, json=[full])
        return httpx.Response(200, text="<html>blocked</html>")

    async def non_json_delta():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.post(SYNC_URL).mock(side_effect=side_effect)
            with pytest.raises(ScrapeError):
                await scraper.refresh_events(
                    [str(dog_id)], scan_time=PREMIER_SCAN_TIME
                )

    asyncio.run(non_json_delta())


def test_premier_is_an_event_refresher():
    assert isinstance(PremierKladionicaScraper(), EventRefresher)


def test_premier_scrape_request_count_is_unchanged(monkeypatch):
    """The new keyword must not change what a scan asks the book for."""
    _install_quiet_policy(monkeypatch, "premier_kladionica")
    full, delta = _premier_lists()

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            route, sent = _serve_premier(mock, full, delta)
            matches = await PremierKladionicaScraper().scrape(
                scan_time=PREMIER_SCAN_TIME, sports_wanted=None
            )
            return route.call_count, sent, matches

    calls, sent, matches = asyncio.run(scenario())

    assert calls == 2
    assert [body["dogadjajIDs"] for body in sent] == ["", str(full[5][0][0])]
    assert len(matches) == 1


# --- E7 (2026-12-11): the other books ---------------------------------------
#
# MaxBet carries a server-side ``matchId`` filter on the very list endpoint
# its scrape calls (captured 2026-12-11, one event / 11 KB). The remaining
# books have no proven id filter — ``id``/``eventId``/``ids`` and friends are
# silently ignored, measured per book — so their refresh walks the windows or
# pages their scrape already sends (``tfrom``/``tto`` day windows, ``offset``
# pages, ``dateFrom``/``dateTo`` days) and stops as soon as the event is in
# hand, the Mozzartbet SR11-3 pattern. A request that fails raises the book's
# ``ScrapeError``; an event no window holds raises ``PARSE_ERROR`` instead of
# returning stale or empty odds. Evidence:
# ``docs/evidence/2026-12-11-event-recheck/``.

E7_SCAN_TIME = datetime(2029, 12, 31, 12, 0)


def _assert_same_match(scanned, refreshed):
    assert len(scanned) == len(refreshed) == 1
    a = scanned[0].model_dump()
    b = refreshed[0].model_dump()
    for payload in (a, b):
        payload.pop("fetched_at")
    assert a == b


# --- MaxBet: `matchId` on the list endpoint it already calls ----------------

MAXBET_ID = 985993


def _maxbet_body(capture, event_id=MAXBET_ID):
    return [{
        "id": event_id,
        "eventType": "Match",
        "antepost": False,
        "sportId": 1,
        "status": 1,
        "name": "Home FC v Away FC",
        "startDate": "2030-01-01T18:00:00",
        "leagueName": "Test League",
        "categoryName": "",
        "odds": capture["bets"],
        "externalIds": {},
    }]


def test_maxbet_refresh_is_one_request_with_match_id(monkeypatch):
    from scrapers.maxbet import MaxBetScraper

    _install_quiet_policy(monkeypatch, "maxbet")
    capture = _capture("maxbet")
    sent: list[dict] = []

    def side_effect(request):
        sent.append(dict(request.url.params))
        if request.url.params.get("matchId") not in (None, str(MAXBET_ID)):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=_maxbet_body(capture))

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            route = mock.get(url__startswith="https://sportsbook.maxbet.ba/sportsbook/rest/v2/matches").mock(
                side_effect=side_effect
            )
            scraper = MaxBetScraper()
            refreshed = await scraper.refresh_events([str(MAXBET_ID)], scan_time=E7_SCAN_TIME)
            refresh_calls = route.call_count
            sent.clear()
            scanned = await scraper.scrape(scan_time=E7_SCAN_TIME, sports_wanted=None)
            return refresh_calls, sent, scanned, refreshed

    refresh_calls, scrape_sent, scanned, refreshed = asyncio.run(scenario())

    assert refresh_calls == 1
    assert "matchId" not in scrape_sent[0]  # the scan asks for the whole list
    _assert_same_match(scanned, refreshed)
    assert isinstance(MaxBetScraper(), EventRefresher)


def test_maxbet_refresh_of_a_missing_event_raises(monkeypatch):
    from scrapers.maxbet import MaxBetScraper

    _install_quiet_policy(monkeypatch, "maxbet")

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.get(url__startswith="https://sportsbook.maxbet.ba/sportsbook/rest/v2/matches").mock(
                return_value=httpx.Response(200, json=[])
            )
            with pytest.raises(ScrapeError) as caught:
                await MaxBetScraper().refresh_events([str(MAXBET_ID)], scan_time=E7_SCAN_TIME)
            return caught.value.kind

    assert asyncio.run(scenario()) is ScrapeKind.PARSE_ERROR


def test_maxbet_refresh_failure_raises_the_books_kind(monkeypatch):
    from scrapers.maxbet import MaxBetScraper

    _install_quiet_policy(monkeypatch, "maxbet")

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.get(url__startswith="https://sportsbook.maxbet.ba/sportsbook/rest/v2/matches").mock(
                return_value=httpx.Response(503)
            )
            with pytest.raises(ScrapeError) as caught:
                await MaxBetScraper().refresh_events([str(MAXBET_ID)], scan_time=E7_SCAN_TIME)
            return caught.value.kind

    assert asyncio.run(scenario()) is ScrapeKind.UPSTREAM_5XX


# --- MBet: walk the `offset` pages its scrape already sends -----------------

MBET_ID = "e:fb:test:0000"


def _mbet_event(capture, event_id=MBET_ID):
    return {
        "id": event_id,
        "id_sport": "fb",
        "competitors": [{"name": "Home FC"}, {"name": "Away FC"}],
        "utc_scheduled": "2030-01-01T18:00:00Z",
        "tournament": {"name": "Test League"},
        "odds": capture["bets"],
    }


def _serve_mbet_pages(mock, capture, *, target_offset="100"):
    sent: list[str] = []

    def side_effect(request):
        offset = request.url.params.get("offset", "")
        sent.append(offset)
        if offset == target_offset:
            return httpx.Response(200, json={"events": [_mbet_event(capture)]})
        if offset == "0":
            # A full first page that does not hold the event: the walk goes on.
            filler = [_mbet_event(capture, f"e:fb:fill:{i:04d}") for i in range(100)]
            return httpx.Response(200, json={"events": filler})
        return httpx.Response(200, json={"events": []})

    route = mock.get(url__startswith="https://api.mbet.ba/events_cached").mock(side_effect=side_effect)
    return route, sent


def test_mbet_refresh_walks_pages_until_the_event_is_found(monkeypatch):
    from scrapers.mbet import MBetScraper

    _install_quiet_policy(monkeypatch, "mbet")
    capture = _capture("mbet")

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            route, sent = _serve_mbet_pages(mock, capture)
            refreshed = await MBetScraper().refresh_events([MBET_ID], scan_time=E7_SCAN_TIME)
            return list(sent), refreshed

    sent, refreshed = asyncio.run(scenario())

    assert sent == ["0", "100"]
    assert [m.event_id for m in refreshed] == [MBET_ID]
    assert isinstance(MBetScraper(), EventRefresher)


def test_mbet_refresh_matches_the_scrape_parse_of_the_same_event(monkeypatch):
    from scrapers.mbet import MBetScraper

    _install_quiet_policy(monkeypatch, "mbet")
    capture = _capture("mbet")

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            _serve_mbet_pages(mock, capture, target_offset="0")
            # The scrape's walk stops at the short second page; only offset 0
            # serves the target, so both paths parse the same row.
            scraper = MBetScraper()
            scanned = await scraper.scrape(scan_time=E7_SCAN_TIME, sports_wanted=None)
            refreshed = await scraper.refresh_events([MBET_ID], scan_time=E7_SCAN_TIME)
            return scanned, refreshed

    scanned, refreshed = asyncio.run(scenario())
    scanned = [m for m in scanned if m.event_id == MBET_ID]
    _assert_same_match(scanned, refreshed)


def test_mbet_refresh_of_a_missing_event_raises(monkeypatch):
    from scrapers.mbet import MBetScraper

    _install_quiet_policy(monkeypatch, "mbet")
    capture = _capture("mbet")

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            _route, sent = _serve_mbet_pages(mock, capture, target_offset="never")
            with pytest.raises(ScrapeError) as caught:
                await MBetScraper().refresh_events([MBET_ID], scan_time=E7_SCAN_TIME)
            return list(sent), caught.value.kind

    sent, kind = asyncio.run(scenario())
    # Page 0 is full, page 100 is short: the walk ends there, not at page 200.
    assert sent == ["0", "100"]
    assert kind is ScrapeKind.PARSE_ERROR


# --- WWIN: walk the day windows its scrape already sends --------------------

WWIN_SCAN_TIME = datetime(2026, 11, 8, 12, 0)
WWIN_EVENT_ID = 4679952


def _wwin_event(capture):
    from datetime import UTC as _UTC

    return {
        "id": WWIN_EVENT_ID,
        "hname": "Home FC",
        "aname": "Away FC",
        "tname": "Test League",
        "cname": "Testland",
        "startTime": int(datetime(2026, 11, 9, 18, tzinfo=_UTC).timestamp()),
        "brid": 12345,
        "bets": capture["bets"],
    }


def _wwin_day0_tfrom():
    from datetime import UTC as _UTC
    from datetime import timedelta as _td

    day_start = datetime(2026, 11, 8, tzinfo=_UTC)
    return str(int((day_start - _td(hours=1)).timestamp()))


def test_wwin_refresh_stops_at_the_day_that_holds_the_event(monkeypatch):
    import scrapers.wwin as wwin_module
    from scrapers.wwin import WWINScraper

    _install_quiet_policy(monkeypatch, "wwin")
    capture = _capture("wwin")
    sent: list[dict] = []

    def side_effect(request):
        params = dict(request.url.params)
        sent.append(params)
        if params.get("tfrom") == _wwin_day0_tfrom():
            return httpx.Response(200, json={"p": [_wwin_event(capture)]})
        return httpx.Response(200, json={"p": []})

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.get(url__startswith="https://wwin.ba/content/sport-livecontent/api/PrematchEvents/events").mock(
                side_effect=side_effect
            )
            return await WWINScraper().refresh_events(
                [str(WWIN_EVENT_ID)], scan_time=WWIN_SCAN_TIME
            )

    matches = asyncio.run(scenario())

    request_ids = wwin_module._request_market_ids()
    groups = [",".join(str(s) for s in request_ids[i:i + 2]) for i in range(0, len(request_ids), 2)]
    assert [p["bets"] for p in sent] == groups  # one day only, never day 1+
    assert all(p["tfrom"] == _wwin_day0_tfrom() for p in sent)
    assert [m.event_id for m in matches] == [str(WWIN_EVENT_ID)]
    assert isinstance(WWINScraper(), EventRefresher)


def test_wwin_refresh_failure_raises(monkeypatch):
    from scrapers.wwin import WWINScraper

    _install_quiet_policy(monkeypatch, "wwin")

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.get(url__startswith="https://wwin.ba/content/sport-livecontent/api/PrematchEvents/events").mock(
                return_value=httpx.Response(503)
            )
            with pytest.raises(ScrapeError) as caught:
                await WWINScraper().refresh_events(
                    [str(WWIN_EVENT_ID)], scan_time=WWIN_SCAN_TIME
                )
            return caught.value.kind

    assert asyncio.run(scenario()) is ScrapeKind.UPSTREAM_5XX


# --- EVLBet: walk day windows (DateFrom/DateTo), one page per pass ---------

EVL_ID = 108045966


def test_evlbet_refresh_fetches_one_day_window_per_pass(monkeypatch):
    from test_evlbet import evlbet_event, evlbet_page

    from scrapers.evlbet import EvlbetScraper

    _install_quiet_policy(monkeypatch, "evlbet")
    sent: list[dict] = []

    def side_effect(request):
        params = dict(request.url.params)
        sent.append(params)
        bet_type = params["BetTypeKey"]
        event = evlbet_event(bet_type=bet_type, betx_id=EVL_ID)
        if params.get("DateFrom", "").startswith("2030-01-01"):
            return httpx.Response(200, json=evlbet_page([event]))
        return httpx.Response(200, json=evlbet_page([], count=0))

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.get(url__startswith="https://sportapis.evlbet.com/SportsOfferApi/api/sport/offer/v3/sports/offer").mock(
                side_effect=side_effect
            )
            return await EvlbetScraper().refresh_events(
                [str(EVL_ID)], scan_time=datetime(2029, 12, 31, 12, 0)
            )

    matches = asyncio.run(scenario())

    # Days 2029-12-31 and 2030-01-01, three passes each; the walk stops there.
    assert len(sent) == 6
    assert {p["BetTypeKey"] for p in sent} == {"12008", "12151", "12016"}
    assert all(p["DateTo"] > p["DateFrom"] for p in sent)
    assert [m.event_id for m in matches] == [str(EVL_ID)]
    assert isinstance(EvlbetScraper(), EventRefresher)


def test_evlbet_refresh_matches_the_scrape_parse(monkeypatch):
    from test_evlbet import _passes

    from scrapers.evlbet import EvlbetScraper

    _install_quiet_policy(monkeypatch, "evlbet")
    scraper = EvlbetScraper()
    expected, _note = __import__("scrapers.evlbet", fromlist=["_build_matches"])._build_matches(
        _passes(betx_id=EVL_ID), datetime(2030, 1, 1, 8, 0)
    )

    def side_effect(request):
        from test_evlbet import evlbet_event, evlbet_page

        bet_type = request.url.params["BetTypeKey"]
        return httpx.Response(200, json=evlbet_page([evlbet_event(bet_type=bet_type, betx_id=EVL_ID)]))

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.get(url__startswith="https://sportapis.evlbet.com/SportsOfferApi/api/sport/offer/v3/sports/offer").mock(
                side_effect=side_effect
            )
            return await scraper.refresh_events(
                [str(EVL_ID)], scan_time=datetime(2030, 1, 1, 8, 0)
            )

    _assert_same_match(expected, asyncio.run(scenario()))


def test_evlbet_refresh_of_a_missing_event_raises(monkeypatch):
    from test_evlbet import evlbet_page

    import scrapers.evlbet as evlbet_module
    from scrapers.evlbet import EvlbetScraper

    _install_quiet_policy(monkeypatch, "evlbet")
    monkeypatch.setattr(evlbet_module, "REFRESH_DAY_WINDOWS", 2)

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            route = mock.get(url__startswith="https://sportapis.evlbet.com/SportsOfferApi/api/sport/offer/v3/sports/offer").mock(
                return_value=httpx.Response(200, json=evlbet_page([], count=0))
            )
            with pytest.raises(ScrapeError) as caught:
                await EvlbetScraper().refresh_events(
                    [str(EVL_ID)], scan_time=datetime(2029, 12, 31, 12, 0)
                )
            return route.call_count, caught.value.kind

    calls, kind = asyncio.run(scenario())
    assert calls == 6  # 2 days x 3 passes, then the walk gives up
    assert kind is ScrapeKind.PARSE_ERROR


# --- Formula: walk Sarajevo day windows (filter[from]/filter[to]) ----------

FORMULA_ID = 3721848


def _serve_formula(mock, *, hit_from: str | None = "2030-01-01"):
    from test_formula import formula_envelope, formula_event, formula_meta

    sent: list[str] = []
    mock.get(url__startswith="https://sports-sm-distribution-api.de-2.nsoftcdn.com/api/v1/meta").mock(
        return_value=httpx.Response(200, json=formula_meta())
    )

    def side_effect(request):
        sent.append(request.url.params.get("filter[from]", ""))
        if hit_from and request.url.params.get("filter[from]", "").startswith(hit_from):
            return httpx.Response(200, json=formula_envelope([formula_event(event_id=FORMULA_ID)]))
        return httpx.Response(200, json=formula_envelope([]))

    route = mock.get(
        url__startswith="https://sports-sm-distribution-api.de-2.nsoftcdn.com/api/v1/events"
    ).mock(side_effect=side_effect)
    return route, sent


def test_formula_refresh_walks_day_windows_after_one_meta(monkeypatch):
    from scrapers.formula import FormulaScraper

    _install_quiet_policy(monkeypatch, "formula")

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            route, sent = _serve_formula(mock)
            matches = await FormulaScraper().refresh_events(
                [str(FORMULA_ID)], scan_time=datetime(2029, 12, 31, 12, 0)
            )
            return route.call_count, list(sent), matches

    calls, sent, matches = asyncio.run(scenario())

    # Local (Sarajevo) days 2029-12-31 then 2030-01-01: the walk stops at the hit.
    assert calls == 2
    assert sent[0].startswith("2029-12-31")
    assert sent[1].startswith("2030-01-01")
    assert [m.event_id for m in matches] == [str(FORMULA_ID)]
    assert isinstance(FormulaScraper(), EventRefresher)


def test_formula_refresh_of_a_missing_event_raises(monkeypatch):
    import scrapers.formula as formula_module
    from scrapers.formula import FormulaScraper

    _install_quiet_policy(monkeypatch, "formula")
    monkeypatch.setattr(formula_module, "REFRESH_DAY_WINDOWS", 2)

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            route, _sent = _serve_formula(mock, hit_from=None)
            with pytest.raises(ScrapeError) as caught:
                await FormulaScraper().refresh_events(
                    [str(FORMULA_ID)], scan_time=datetime(2029, 12, 31, 12, 0)
                )
            return route.call_count, caught.value.kind

    calls, kind = asyncio.run(scenario())
    assert calls == 2
    assert kind is ScrapeKind.PARSE_ERROR


# --- MDShop / Admiralbet (shared NSoft path): walk dateFrom/dateTo days -----

NSOFT_ID = 6917979


def _nsoft_event(capture):
    return {
        "id": NSOFT_ID,
        "name": "Home FC - Away FC",
        "dateTime": "2030-01-01T18:00:00",
        "sportId": 1,
        "competitionName": "Test League",
        "regionName": "Test Region",
        "isInOffer": True,
        "bets": capture["bets"],
    }


@pytest.mark.parametrize(
    ("book", "page_url", "cls_name", "bare"),
    [
        ("mdshop", "https://mdoffer.mdshop.ba/api/offer/getwebevents", "MDShopScraper", False),
        ("admiralbet", "https://bihoffer.admiralbet.ba/api/offer/getwebevents", "AdmiralbetScraper", True),
    ],
)
def test_nsoft_refresh_walks_day_windows(book, page_url, cls_name, bare, monkeypatch):
    import importlib

    _install_quiet_policy(monkeypatch, book)
    capture = _capture(book)
    sent: list[str] = []

    def side_effect(request):
        sent.append(request.url.params.get("dateFrom", ""))
        event = _nsoft_event(capture)
        if request.url.params.get("dateFrom", "").startswith("2030-01-01"):
            body = [event] if bare else {"events": [event]}
            return httpx.Response(200, json=body)
        return httpx.Response(200, json=[] if bare else {"events": []})

    cls = getattr(importlib.import_module(f"scrapers.{book if book == 'mdshop' else 'admiralbet'}"), cls_name)

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.get(url__startswith=page_url).mock(side_effect=side_effect)
            return await cls().refresh_events([str(NSOFT_ID)], scan_time=E7_SCAN_TIME)

    matches = asyncio.run(scenario())

    assert sent == ["2029-12-31T00:00:00.000", "2030-01-01T00:00:00.000"]
    assert [m.event_id for m in matches] == [str(NSOFT_ID)]
    assert isinstance(cls(), EventRefresher)


def test_nsoft_refresh_of_a_missing_event_raises(monkeypatch):
    import scrapers.nsoft as nsoft_module
    from scrapers.mdshop import MDShopScraper

    _install_quiet_policy(monkeypatch, "mdshop")
    monkeypatch.setattr(nsoft_module, "REFRESH_DAY_WINDOWS", 2)

    async def scenario():
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
            mock.get(url__startswith="https://mdoffer.mdshop.ba/api/offer/getwebevents").mock(
                return_value=httpx.Response(200, json={"events": []})
            )
            with pytest.raises(ScrapeError) as caught:
                await MDShopScraper().refresh_events([str(NSOFT_ID)], scan_time=E7_SCAN_TIME)
            return caught.value.kind

    assert asyncio.run(scenario()) is ScrapeKind.PARSE_ERROR
