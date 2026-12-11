"""POST /api/verify re-prices the exact bet a cached surebet was built on.

Each test builds the surebet with the real pipeline (matcher + engine), caches
it the way a scan does, and then serves "fresh" bookmaker data from fake
scrapers, so the endpoint is exercised end to end with no network.
"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import server.api as api
from engine.arbitrage import ArbitrageEngine
from engine.matcher import MatchMatcher
from models.schemas import Market, MarketType, Match, OddsValue
from scrapers.errors import ScrapeError, ScrapeKind
from server.app import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _clear_verify_window():
    """Keep the process-global verify bucket from leaking between tests."""
    api._verify_request_times.clear()
    yield
    api._verify_request_times.clear()


KICKOFF = (datetime.now(UTC) + timedelta(hours=3)).replace(tzinfo=None, second=0, microsecond=0)
LEAGUE = "Premijer Liga BiH"


def _match(bookmaker, home, away, markets, *, event_id="", verified=False):
    return Match(
        bookmaker=bookmaker,
        home_team=home,
        away_team=away,
        league=LEAGUE,
        kickoff=KICKOFF,
        event_id=event_id,
        match_code=event_id,
        deep_link_verified=verified,
        markets=markets,
        fetched_at=datetime.now(UTC).replace(tzinfo=None),
    )


def _x12(one, draw, two):
    return Market(market_type=MarketType.MATCH_RESULT, odds=[
        OddsValue(label="1", value=one),
        OddsValue(label="X", value=draw),
        OddsValue(label="2", value=two),
    ])


def _fh_ou(over, under):
    return Market(market_type=MarketType.FIRST_HALF_OU, odds=[
        OddsValue(label="Over 1.5", value=over),
        OddsValue(label="Under 1.5", value=under),
    ])


def _arb_books(first="mbet", second="sportplus", third="wwin", events=None):
    """Three books whose best 1 / X / 2 legs form a ~5% arbitrage."""
    events = events or {}
    return [
        _match(first, "Zeljeznicar", "Sarajevo", [_x12(2.40, 3.00, 2.60)],
               event_id=events.get(first, "")),
        _match(second, "Zeljeznicar", "Sarajevo", [_x12(1.90, 3.90, 2.60)],
               event_id=events.get(second, "")),
        _match(third, "Zeljeznicar", "Sarajevo", [_x12(1.90, 3.00, 3.60)],
               event_id=events.get(third, "")),
    ]


class _FakeScraper:
    feeds: dict[str, list[Match]] = {}

    def __init__(self, book: str):
        self.book = book

    async def scrape(
        self, live: bool = False, scan_time: datetime | None = None, sports_wanted: object = None
    ) -> list[Match]:
        return [m.model_copy(deep=True) for m in self.feeds.get(self.book, [])]


class _Refresher(_FakeScraper):
    """A fake that also implements the optional `EventRefresher` (SR11-1)."""

    refresh_calls: list[tuple[str, list[str]]] = []
    scrape_calls: list[str] = []
    fail: dict[str, Exception] = {}

    async def scrape(self, live=False, scan_time=None, sports_wanted=None):
        type(self).scrape_calls.append(self.book)
        return await super().scrape(live=live, scan_time=scan_time)

    async def refresh_events(self, event_ids, *, live, scan_time):
        type(self).refresh_calls.append((self.book, list(event_ids)))
        failure = type(self).fail.get(self.book)
        if failure is not None:
            raise failure
        return await super().scrape(live=live, scan_time=scan_time)


@pytest.fixture
def refresher(monkeypatch):
    """Point every book at `_Refresher`; its records are cleared per test."""
    _Refresher.refresh_calls.clear()
    _Refresher.scrape_calls.clear()
    _Refresher.fail.clear()
    for book in api.BOOKMAKERS:
        monkeypatch.setitem(api.SCRAPERS, book, lambda book=book: _Refresher(book))
    yield _Refresher


@pytest.fixture
def harness(monkeypatch):
    feeds: dict[str, list[Match]] = {}
    for book in api.BOOKMAKERS:
        monkeypatch.setitem(api.SCRAPERS, book, lambda book=book: _FakeScraper(book))
        monkeypatch.setitem(api._bookmaker_enabled, book, True)
    monkeypatch.setattr(_FakeScraper, "feeds", feeds)
    saved_surebets = list(api.cached_surebets)
    saved_matches = list(api.cached_matches)
    saved_proofs = {mode: dict(v) for mode, v in api._deep_link_verifications.items()}
    api.cached_surebets.clear()
    api.cached_matches.clear()
    api._deep_link_verifications.clear()
    yield feeds
    api.cached_surebets[:] = saved_surebets
    api.cached_matches[:] = saved_matches
    api._deep_link_verifications.clear()
    api._deep_link_verifications.update(saved_proofs)


def _cache_surebet(matches: list[Match], market: MarketType) -> dict:
    """Run the real pipeline over `matches` and cache its surebet for `market`."""
    groups = MatchMatcher().group_matches([m.model_copy(deep=True) for m in matches])
    surebets = ArbitrageEngine().find_surebets(groups, min_profit=0.0)
    found = [s for s in surebets if s.market_type == market]
    assert found, f"the fixture did not produce a {market.value} surebet"
    cached = found[0].model_dump(mode="json")
    api.cached_surebets.append(cached)
    return cached


def _verify(surebet_id: str) -> dict:
    response = client.post("/api/verify", json={"surebet_id": surebet_id, "mode": "prematch"})
    assert response.status_code == 200, response.text
    return response.json()


def test_unchanged_odds_are_still_an_arbitrage(harness):
    books = _arb_books()
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]

    body = _verify(cached["id"])

    assert body["still_profitable"] is True
    assert body["current"]["profit_percent"] == cached["profit_percent"]
    assert not any(leg["changed"] for leg in body["drift"].values())


def test_a_moved_leg_is_reported_as_no_longer_profitable(harness):
    books = _arb_books()
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]
    harness["sportplus"] = [_match("sportplus", "Zeljeznicar", "Sarajevo", [_x12(1.90, 3.00, 2.60)])]

    body = _verify(cached["id"])

    assert body["still_profitable"] is False
    assert body["drift"]["X"]["changed"] is True


def test_a_leg_on_a_proven_route_pattern_is_found_without_a_stored_proof(harness):
    """A dated route-pattern proof is enough when the listing has an event id.

    The scan applies the declaration before grouping; verify must too, or every
    surebet with such a leg reads "not found" no matter what the odds do.
    """
    books = _arb_books(first="mozzartbet")
    books[0] = books[0].model_copy(update={"event_id": "ev-1", "match_code": "ev-1"})
    proven = [books[0].model_copy(update={"deep_link_verified": True}), *books[1:]]
    cached = _cache_surebet(proven, MarketType.MATCH_RESULT)
    for match in books:  # scrapers always emit deep_link_verified=False
        harness[match.bookmaker] = [match]
    api._deep_link_verifications["prematch"] = {}

    body = _verify(cached["id"])

    assert body["still_profitable"] is True, body


def test_without_a_proof_the_route_book_leg_stays_unverified(harness):
    books = _arb_books(first="mozzartbet")
    # The route pattern is proven, but a listing with no event id has no link to
    # open, so this is the branch that still blocks.
    books[0] = books[0].model_copy(update={"event_id": "", "match_code": ""})
    proven = [books[0].model_copy(update={"deep_link_verified": True}), *books[1:]]
    cached = _cache_surebet(proven, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]

    body = _verify(cached["id"])

    # The unproven Mozzartbet listing cannot join the fixture, but SportPlus
    # and WWIN still verify with each other (the matcher tries the next-best
    # group when the gate refuses the best one). Pricing that two-book group
    # would judge a different bet — Mozzartbet's leg swapped for another
    # book's price — so the cached bet's verdict is unknown, not False.
    assert body["still_profitable"] is None, body
    assert "mozzartbet" in body["message"]


def test_a_fixture_that_comes_back_reversed_is_priced_in_the_cached_frame(harness):
    books = _arb_books()
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    # Every book now lists the fixture away-first, with 1 and 2 swapped to match.
    for match in books:
        one, draw, two = (o.value for o in match.markets[0].odds)
        harness[match.bookmaker] = [
            _match(match.bookmaker, "Sarajevo", "Zeljeznicar", [_x12(two, draw, one)])
        ]

    body = _verify(cached["id"])

    assert body["still_profitable"] is True
    for stake in cached["stakes"]:
        leg = body["drift"][stake["outcome_label"]]
        assert leg["new_odds"] == stake["odds"], (stake["outcome_label"], leg)
        assert leg["new_bookmaker"] == stake["bookmaker"]


def test_a_line_market_surebet_can_be_verified(harness):
    books = [
        _match("mbet", "Zeljeznicar", "Sarajevo", [_fh_ou(2.20, 1.60)]),
        _match("sportplus", "Zeljeznicar", "Sarajevo", [_fh_ou(1.70, 2.10)]),
    ]
    cached = _cache_surebet(books, MarketType.FIRST_HALF_OU)
    for match in books:
        harness[match.bookmaker] = [match]

    body = _verify(cached["id"])

    assert body["still_profitable"] is True, body
    assert set(body["drift"]) == {"Over 1.5", "Under 1.5"}


def test_a_dust_surebet_is_still_profitable_below_the_headline_threshold(harness):
    books = [
        _match("mbet", "Zeljeznicar", "Sarajevo", [_x12(2.01, 3.00, 2.60)]),
        _match("sportplus", "Zeljeznicar", "Sarajevo", [_x12(1.90, 4.00, 2.60)]),
        _match("wwin", "Zeljeznicar", "Sarajevo", [_x12(1.90, 3.00, 4.00)]),
    ]
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    assert 0 < cached["profit_percent"] < api.MIN_PROFIT_PERCENT
    for match in books:
        harness[match.bookmaker] = [match]

    body = _verify(cached["id"])

    assert body["still_profitable"] is True
    assert body["meets_min_profit"] is False


def test_repeated_verifies_are_rate_limited_per_client(harness, monkeypatch):
    books = _arb_books()
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]
    monkeypatch.setattr(api, "VERIFY_RATE_LIMIT", 1)
    monkeypatch.setattr(api, "_verify_request_times", {})

    first = client.post("/api/verify", json={"surebet_id": cached["id"], "mode": "prematch"})
    second = client.post("/api/verify", json={"surebet_id": cached["id"], "mode": "prematch"})

    assert first.status_code == 200, first.text
    assert second.status_code == 429, second.text
    assert "Rate limit exceeded" in second.json()["detail"]


def test_a_hung_book_is_cut_at_its_adapter_deadline_and_frees_the_feed(harness, monkeypatch):
    """M9-3: verify scrapes under the mode lock, so it needs the scan's deadline.

    Without it one adapter that never answers holds the lock forever and every
    later scan and verify on that feed answers "already scanning".
    """
    import asyncio
    from types import SimpleNamespace

    books = _arb_books()
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]

    class _Hung(_FakeScraper):
        async def scrape(self, live=False, scan_time=None, sports_wanted=None):
            await asyncio.sleep(3600)
            return []

    monkeypatch.setitem(api.SCRAPERS, "sportplus", lambda: _Hung("sportplus"))
    monkeypatch.setattr(
        api, "policy_for", lambda book, mode: SimpleNamespace(adapter_deadline=0.05)
    )

    body = _verify(cached["id"])

    assert any("sportplus: adapter deadline" in e for e in body["errors"])
    assert not api._lock_for("prematch").locked()


def test_the_books_of_a_verify_refresh_at_the_same_time(harness, monkeypatch):
    """A re-check waits for its slowest book, not the sum of all of them.

    Every fake book waits until all three have started. Refreshed one after
    another, the first book would wait forever and hit its deadline.
    """
    import asyncio
    from types import SimpleNamespace

    books = _arb_books()
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]
    started: set[str] = set()

    class _Barrier(_FakeScraper):
        async def scrape(self, live=False, scan_time=None, sports_wanted=None):
            started.add(self.book)
            while len(started) < len(books):
                await asyncio.sleep(0.01)
            return await super().scrape(live=live, scan_time=scan_time)

    for match in books:
        monkeypatch.setitem(
            api.SCRAPERS, match.bookmaker, lambda book=match.bookmaker: _Barrier(book)
        )
    monkeypatch.setattr(
        api, "policy_for", lambda book, mode: SimpleNamespace(adapter_deadline=5.0)
    )

    body = _verify(cached["id"])

    assert body["errors"] == []
    assert body["still_profitable"] is True


# ─── M10-6: the route pins the cached leg's settlement and period ─────────────


def test_verify_passes_the_cached_legs_settlement_and_period(harness, monkeypatch):
    books = _arb_books()
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]

    seen: dict[str, object] = {}
    original = ArbitrageEngine.evaluate_market

    def spy(self, group, market_type, labels=None, settlement=None, period=None):
        seen["settlement"] = settlement
        seen["period"] = period
        return original(
            self, group, market_type, labels=labels, settlement=settlement, period=period
        )

    monkeypatch.setattr(ArbitrageEngine, "evaluate_market", spy)
    _verify(cached["id"])

    assert seen["settlement"] == cached["stakes"][0]["settlement"]
    assert seen["period"] == cached["stakes"][0]["period"]
    assert seen["settlement"]


def test_an_old_cache_without_settlements_still_verifies(harness):
    """Pre-M10-6 caches carry "" for both; the route must pass None, not ""."""
    books = _arb_books()
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]
    for stake in cached["stakes"]:
        stake["settlement"] = ""
        stake["period"] = ""

    body = _verify(cached["id"])

    assert body["still_profitable"] is True


# ---- SR11-1: a verify refreshes only the legs' own events ------------------

def _events() -> dict[str, str]:
    return {"mbet": "ev-1", "sportplus": "ev-2", "wwin": "ev-3"}


def test_a_refresher_is_asked_for_each_legs_own_event(harness, refresher):
    """One event request per book, and never the full `scrape()`."""
    books = _arb_books(events=_events())
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    assert {s["bookmaker"]: s["event_id"] for s in cached["stakes"]} == _events()
    for match in books:
        harness[match.bookmaker] = [match]

    body = _verify(cached["id"])

    assert body["still_profitable"] is True, body
    assert sorted(refresher.refresh_calls) == [
        ("mbet", ["ev-1"]),
        ("sportplus", ["ev-2"]),
        ("wwin", ["ev-3"]),
    ]
    assert refresher.scrape_calls == []


def test_a_book_without_a_refresher_keeps_the_full_scrape(harness):
    books = _arb_books(events=_events())
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]

    body = _verify(cached["id"])

    assert body["still_profitable"] is True, body


def test_an_old_leg_without_an_event_id_keeps_the_full_scrape(harness, refresher):
    """A cache written before SR11-1 has no ids: every book must still verify."""
    books = _arb_books()
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]

    body = _verify(cached["id"])

    assert body["still_profitable"] is True, body
    assert refresher.refresh_calls == []
    assert sorted(refresher.scrape_calls) == ["mbet", "sportplus", "wwin"]


def test_a_refresher_that_raises_fails_closed(harness, refresher):
    """A failed refresh is that book's error and an unknown verdict, never stale."""
    books = _arb_books(events=_events())
    cached = _cache_surebet(books, MarketType.MATCH_RESULT)
    for match in books:
        harness[match.bookmaker] = [match]
    refresher.fail["mbet"] = ScrapeError(ScrapeKind.UPSTREAM_5XX, "event ev-1: HTTP 503")

    body = _verify(cached["id"])

    assert body["still_profitable"] is None
    assert any(error.startswith("mbet:") for error in body["errors"]), body["errors"]
    assert ("mbet", ["ev-1"]) in refresher.refresh_calls
    # The other legs still refreshed; only the failing book is missing.
    assert len(refresher.refresh_calls) == 3


# ---- SR11-4: a pair the fuzzy matcher refuses is re-paired by event id -----

def _btts(gg: float, ng: float) -> Market:
    return Market(market_type=MarketType.BTTS, odds=[
        OddsValue(label="GG", value=gg),
        OddsValue(label="NG", value=ng),
    ])


def _btts_match(
    bookmaker: str,
    home: str,
    event_id: str,
    gg: float,
    ng: float,
    *,
    league: str = "International, Friendly International",
    kickoff: datetime = KICKOFF,
) -> Match:
    return Match(
        bookmaker=bookmaker,
        home_team=home,
        away_team="Brazil",
        league=league,
        kickoff=kickoff,
        event_id=event_id,
        match_code=event_id,
        markets=[_btts(gg, ng)],
        fetched_at=datetime.now(UTC).replace(tzinfo=None),
    )


def _cache_refused_pair(harness) -> dict:
    """A cached BTTS surebet built on two books whose spellings disagree.

    The scan that produced it had other books bridging "Singapore" and
    "Singapur"; the target is stored in the shape the engine writes, and the
    cached listings are those two books' rows from that scan.
    """
    cached_mbet = _btts_match("mbet", "Singapore", "ev-1", 2.10, 1.70)
    cached_sportplus = _btts_match(
        "sportplus", "Singapur", "ev-2", 1.75, 2.05,
        league="PRIJATELJSKE UTAKMICE REPREZENTACIJE",
    )
    target = {
        "id": "refused-pair",
        "sport": "football",
        "home_team": "Singapore",
        "away_team": "Brazil",
        "league": "international_friendly",
        "kickoff": KICKOFF.isoformat(),
        "market_type": "btts",
        "profit_percent": 3.73,
        "total_margin": 0.9640,
        "stakes": [
            {
                "bookmaker": "mbet", "outcome_label": "GG", "odds": 2.10,
                "event_id": "ev-1", "settlement": "full_time",
                "period": "full_time", "line": "", "selection": "GG",
            },
            {
                "bookmaker": "sportplus", "outcome_label": "NG", "odds": 2.05,
                "event_id": "ev-2", "settlement": "full_time",
                "period": "full_time", "line": "", "selection": "NG",
            },
        ],
    }
    api.cached_surebets.append(target)
    # A scan stores the matcher's normalized rows; normalize here the same way.
    cached = MatchMatcher().normalize_matches([cached_mbet, cached_sportplus])
    api.cached_matches[:] = [m.model_dump(mode="json") for m in cached]
    return target


def _fresh_pair(*, ng: float = 2.05, event_id: str = "ev-2",
                kickoff: datetime = KICKOFF) -> list[Match]:
    return [
        _btts_match("mbet", "Singapore", "ev-1", 2.10, 1.70),
        _btts_match(
            "sportplus", "Singapur", event_id, 1.75, ng,
            league="PRIJATELJSKE UTAKMICE REPREZENTACIJE", kickoff=kickoff,
        ),
    ]


def test_a_pair_the_fuzzy_matcher_refuses_is_re_paired_from_event_ids(harness):
    target = _cache_refused_pair(harness)
    fresh = _fresh_pair()
    # The bug this row fixes: the legs alone do not group.
    assert MatchMatcher().group_matches([m.model_copy(deep=True) for m in fresh]) == []
    for match in fresh:
        harness[match.bookmaker] = [match]

    body = _verify(target["id"])

    assert body["still_profitable"] is True, body
    assert body["current"]["profit_percent"] == pytest.approx(3.73, abs=0.01)


def test_a_re_paired_leg_reports_moved_odds(harness):
    target = _cache_refused_pair(harness)
    for match in _fresh_pair(ng=1.85):
        harness[match.bookmaker] = [match]

    body = _verify(target["id"])

    assert body["still_profitable"] is False, body
    assert body["drift"]["NG"]["changed"] is True
    assert body["drift"]["NG"]["new_odds"] == 1.85
    assert body["drift"]["GG"]["changed"] is False


def test_without_the_cached_listing_the_pair_stays_unconfirmed(harness):
    target = _cache_refused_pair(harness)
    api.cached_matches.clear()
    for match in _fresh_pair():
        harness[match.bookmaker] = [match]

    body = _verify(target["id"])

    assert body["still_profitable"] is None, body
    assert "Match not found" in body["message"]


def test_a_wrong_event_id_is_never_paired(harness):
    target = _cache_refused_pair(harness)
    for match in _fresh_pair(event_id="ev-other"):
        harness[match.bookmaker] = [match]

    body = _verify(target["id"])

    assert body["still_profitable"] is None, body
    assert "Match not found" in body["message"]


def test_a_kickoff_outside_the_verified_window_is_not_re_paired(harness):
    target = _cache_refused_pair(harness)
    for match in _fresh_pair(kickoff=KICKOFF + timedelta(hours=3)):
        harness[match.bookmaker] = [match]

    body = _verify(target["id"])

    assert body["still_profitable"] is None, body
    assert "Match not found" in body["message"]
