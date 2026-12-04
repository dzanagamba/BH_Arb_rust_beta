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
        BetoleScraper().refresh_events([str(EVENT_ID)], live=False, scan_time=None)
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
    assert match.is_live is False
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

    scrolled = asyncio.run(scraper.scrape(live=False, scan_time=None))
    scan_calls = list(wire["calls"])
    refreshed = asyncio.run(
        scraper.refresh_events([str(EVENT_ID)], live=False, scan_time=None)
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
        asyncio.run(BetoleScraper().refresh_events([str(EVENT_ID)], live=False, scan_time=None))


def test_a_blank_or_non_json_body_raises(wire):
    wire["json_error"] = ValueError("Expecting value: line 1 column 1 (char 0)")

    with pytest.raises(ScrapeError):
        asyncio.run(BetoleScraper().refresh_events([str(EVENT_ID)], live=False, scan_time=None))


def test_a_payload_that_is_not_a_row_list_raises(wire):
    wire["payload"] = {"rows": []}

    with pytest.raises(ScrapeError):
        asyncio.run(BetoleScraper().refresh_events([str(EVENT_ID)], live=False, scan_time=None))


def test_an_event_the_book_no_longer_lists_is_not_an_error(wire):
    wire["payload"] = [_row(id=1)]

    matches = asyncio.run(
        BetoleScraper().refresh_events([str(EVENT_ID)], live=False, scan_time=None)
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
                [str(dog_id)], live=False, scan_time=PREMIER_SCAN_TIME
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
                live=False, scan_time=PREMIER_SCAN_TIME, sports_wanted=None
            )
            refreshed = await scraper.refresh_events(
                [str(dog_id)], live=False, scan_time=PREMIER_SCAN_TIME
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
                ["999999999"], live=False, scan_time=PREMIER_SCAN_TIME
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
                    [str(dog_id)], live=False, scan_time=PREMIER_SCAN_TIME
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
                    [str(dog_id)], live=False, scan_time=PREMIER_SCAN_TIME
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
                live=False, scan_time=PREMIER_SCAN_TIME, sports_wanted=None
            )
            return route.call_count, sent, matches

    calls, sent, matches = asyncio.run(scenario())

    assert calls == 2
    assert [body["dogadjajIDs"] for body in sent] == ["", str(full[5][0][0])]
    assert len(matches) == 1
