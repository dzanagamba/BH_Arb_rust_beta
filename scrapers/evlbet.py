"""
EVLBet Scraper — evlbet.com (SportsOfferApi v3, plain HTTP)

EVLBet was dropped on 2026-11-13 (SR4-3g) because its old ``matches/flat`` feed
served no odds. The book's own football page now calls
``sportapis.evlbet.com/SportsOfferApi/api/sport/offer/v3/sports/offer``,
captured 2026-11-28 (``docs/evidence/2026-11-28-formula-evlbet-capture/``):

* ``SportIds=388`` is football; ``Limit`` is capped at 100 by the server, so a
  full list is ``ceil(Count / 100)`` pages per pass.
* Every event carries the 1X2 ``BasicOffer`` (BetTypeKey 12005) plus **one**
  extra market, the one named by the request's ``BetTypeKey``. Three passes
  are read: 12008 double chance (required: it carries the 1X2), 12151 the
  book's main goal-total line, 12016 BTTS. A failed 12151 or 12016 pass leaves
  those markets unpriced and says so in ``last_scrape_note``; it never fails
  the book or adds a retry pass. The passes run concurrently (E2, same
  requests): the optional two start once the 12008 pass's first page read.
* Outcomes are keyed by Betradar UOF keys (``1/1X2/1``,
  ``1/TOTAL_GOALS/Over?sbv=2.5``), so a price is mapped by its key, never by
  its display text. ``1/1X2`` is Betradar's regular-time 1X2.

Identity: ``BetxId`` is the stable event key. ``Id`` is not: it equals the
``TrackerId`` (the Betradar id) once the book links the event and ``-BetxId``
before. An event whose teams or kickoff disagree between passes is refused.

The headers ``TerminalId``/``LanguageId``/``Device-Type`` are the page's own
plain app headers; without them the API returns ``[]``.

The operator decided on 2026-11-28 to treat EVLBet as its own price source,
not a Betole skin (``docs/evidence/2026-11-28-formula-evlbet-comparison/``:
46 % of shared 1X2 markets identical). ``engine/skin_detection.py`` still
watches the pair each scan.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from engine import sports
from engine.deeplinks import build_event_url
from engine.market_registry import has_source_id, record_unmapped
from engine.structural_drift import observe
from engine.timeutil import aware_utc, utcnow
from models.schemas import Market, MarketType, Match, OddsValue
from scrapers.base import fetch_pages, gather_or_cancel, offload
from scrapers.common import (
    betradar_id,
    loads_json,
    not_json_error,
    parse_dt,
    qualify_league,
    spec_resolver,
)
from scrapers.errors import ScrapeError, ScrapeKind
from scrapers.retry import fetch_with_retry
from scrapers.transport import transport_client
from scrapers.wire_schemas import validate_evlbet_page

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "evlbet"
BASE_URL = "https://evlbet.com"
OFFER_API = "https://sportapis.evlbet.com/SportsOfferApi/api/sport/offer/v3/sports/offer"
FOOTBALL_SPORT_ID = 388
PAGE_SIZE = 100
# 1,767 events on 2026-11-28 = 18 pages; the cap only stops a runaway walk.
MAX_PAGES = 40
# Events whose kickoff passes during the walk drop out of later pages, so the
# list may come back a little short of the first page's ``Count``. More than
# this share missing means the walk broke, and the pass fails closed.
WALK_SHORTFALL = 0.02
# The feed's own far-future bound (the page sends the same value).
_DATE_TO = "2035-02-13T23:00:00.000Z"
# E7: a refresh walks UTC day windows (``DateFrom``/``DateTo`` are parameters
# the scrape already sends) for this many days before giving up — the same
# fourteen days every other book's prematch window reaches.
REFRESH_DAY_WINDOWS = 14

BET_TYPE_1X2 = "12005"
BET_TYPE_DC = "12008"
BET_TYPE_TOTALS = "12151"
BET_TYPE_BTTS = "12016"
# (BetTypeKey requested, required). The 12008 pass carries the 1X2 as well.
PASSES: tuple[tuple[str, bool], ...] = (
    (BET_TYPE_DC, True),
    (BET_TYPE_TOTALS, False),
    (BET_TYPE_BTTS, False),
)

API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "srl",
    "LanguageId": "srl",
    "TerminalId": "1",
    "Device-Type": "desktop",
    "Origin": BASE_URL,
    "Referer": f"{BASE_URL}/",
}

# UOF key -> (BetTypeKey the offer must carry, market type, canonical label).
_FIXED_KEYS: dict[str, tuple[str, MarketType, str]] = {
    "1/1X2/1": (BET_TYPE_1X2, MarketType.MATCH_RESULT, "1"),
    "1/1X2/X": (BET_TYPE_1X2, MarketType.MATCH_RESULT, "X"),
    "1/1X2/2": (BET_TYPE_1X2, MarketType.MATCH_RESULT, "2"),
    "1/DOUBLE_CHANCE/1X": (BET_TYPE_DC, MarketType.DOUBLE_CHANCE, "1X"),
    "1/DOUBLE_CHANCE/12": (BET_TYPE_DC, MarketType.DOUBLE_CHANCE, "12"),
    "1/DOUBLE_CHANCE/X2": (BET_TYPE_DC, MarketType.DOUBLE_CHANCE, "X2"),
    "1/BOTH_TEAMS_TO_SCORE/Y": (BET_TYPE_BTTS, MarketType.BTTS, "GG"),
    "1/BOTH_TEAMS_TO_SCORE/N": (BET_TYPE_BTTS, MarketType.BTTS, "NG"),
}
_TOTAL_KEY = re.compile(r"^1/TOTAL_GOALS/(Over|Under)\?sbv=(\d+\.5)$")
_TOTAL_TYPES: dict[float, MarketType] = {
    0.5: MarketType.OVER_UNDER_0_5,
    1.5: MarketType.OVER_UNDER_1_5,
    2.5: MarketType.OVER_UNDER_2_5,
    3.5: MarketType.OVER_UNDER_3_5,
    4.5: MarketType.OVER_UNDER_4_5,
    5.5: MarketType.OVER_UNDER_5_5,
}
# EVLBet marks a women's side with a "ž/" prefix ("ž/Tottenham"); the
# normalizer reads the "(Ž)" suffix form.
_WOMEN_PREFIX = re.compile(r"^\s*ž\s*/\s*", re.IGNORECASE)

_registered_spec = spec_resolver(BOOKMAKER_ID)


def team_name(raw: Any) -> str:
    name = str(raw or "").strip()
    if _WOMEN_PREFIX.match(name):
        rest = _WOMEN_PREFIX.sub("", name).strip()
        return f"{rest} (Ž)" if rest else ""
    return name


def _classify(uof_key: str) -> tuple[str, MarketType, str, float | None] | None:
    fixed = _FIXED_KEYS.get(uof_key)
    if fixed is not None:
        return fixed[0], fixed[1], fixed[2], None
    total = _TOTAL_KEY.match(uof_key)
    if total is None:
        return None
    line = float(total.group(2))
    market_type = _TOTAL_TYPES.get(line)
    if market_type is None:
        return None
    return BET_TYPE_TOTALS, market_type, f"{total.group(1)} {total.group(2)}", line


def parse_evlbet_markets(offers: list[dict[str, Any]], mode: str = "prematch") -> list[Market]:
    """Registry-validated markets out of one event's offers (BasicOffer first)."""
    grouped: dict[tuple[str, MarketType], dict[str, tuple[float, str]]] = {}
    lines: dict[tuple[str, MarketType], float | None] = {}
    poisoned: set[str] = set()
    for offer in offers:
        if not isinstance(offer, dict) or offer.get("Active") is not True:
            continue
        source_id = str(offer.get("BetTypeKey") or "")
        if not source_id:
            continue
        if not has_source_id(BOOKMAKER_ID, mode, source_id):
            # A family the registry does not price is counted, never guessed.
            record_unmapped(BOOKMAKER_ID, source_id, mode=mode)
            continue
        odds = offer.get("Odds")
        if not isinstance(odds, list):
            continue  # a malformed odds list prices nothing
        for odd in odds:
            if not isinstance(odd, dict) or odd.get("Active") is not True:
                continue
            known = _classify(str(odd.get("UofKey") or ""))
            if (
                known is None
                or known[0] != source_id
                or (known[3] is not None and str(offer.get("Sbv") or "") != f"{known[3]:g}")
            ):
                # An unknown key, a key under the wrong block or a line that
                # disagrees with the block's Sbv: the whole block is not trusted.
                poisoned.add(source_id)
                continue
            bet_type, market_type, label, line = known
            price = odd.get("Odd")
            if isinstance(price, bool) or not isinstance(price, int | float) or price < 1.01:
                continue
            key = (source_id, market_type)
            legs = grouped.setdefault(key, {})
            lines[key] = line
            if label in legs:
                # The same outcome twice is not a price we can trust.
                legs[label] = (-1.0, "")
                continue
            legs[label] = (float(price), str(odd.get("Id") or ""))

    out: list[Market] = []
    for key, legs in grouped.items():
        source_id, market_type = key
        if source_id in poisoned:
            continue
        spec = _registered_spec(mode, source_id, market_type, line=lines.get(key))
        if spec is None:
            continue
        values = {label: leg for label, leg in legs.items() if leg[0] >= 1.01}
        if len(values) != len(legs) or len(values) < spec.min_legs or not set(values) <= spec.labels:
            continue
        out.append(Market(
            market_type=market_type,
            odds=[OddsValue(label=label, value=value) for label, (value, _) in values.items()],
            source_id=source_id,
            outcome_ids={label: oid for label, (_, oid) in values.items() if oid},
            settlement=spec.settlement,
        ))
    return out


def page_events(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The events of one validated page (sport -> category -> league -> match)."""
    return [
        match
        for sport in payload.get("Response") or []
        for category in sport.get("Categories") or []
        for league in category.get("Leagues") or []
        for match in league.get("Matches") or []
    ]


def _identity(event: dict[str, Any]) -> tuple[Any, ...]:
    return (event.get("TeamHome"), event.get("TeamAway"), event.get("MatchStartTime"))


def _plain_body(resp: Any, bet_type: str, offset: int) -> Any:
    """A fetched body's plain data for the parse worker: its bytes, never the response."""
    body = getattr(resp, "content", None)
    if isinstance(body, (bytes, bytearray)):
        return body
    try:
        return resp.json()
    except ValueError as exc:
        raise not_json_error(BOOKMAKER_ID, f"offer {bet_type} page at {offset}", exc) from exc


def _decode_page(body: Any, bet_type: str, offset: int) -> dict[str, Any]:
    """One offer page: JSON, fingerprint, wire schema (E3 worker thread)."""
    if isinstance(body, (bytes, bytearray, str)):
        try:
            payload = loads_json(body)
        except ValueError as exc:
            raise not_json_error(BOOKMAKER_ID, f"offer {bet_type} page at {offset}", exc) from exc
    else:
        payload = body
    observe(BOOKMAKER_ID, "offer", payload)
    return validate_evlbet_page(payload, book=BOOKMAKER_ID)


def _build_matches(
    passes: dict[str, list[dict[str, Any]]],
    scan_time: datetime | None = None,
) -> tuple[list[Match], str | None]:
    """Merge the passes by ``BetxId`` into matches, plus the skip note (E3 worker thread)."""
    now = scan_time or utcnow()
    fetched_at = utcnow()
    skipped: Counter[str] = Counter()
    events: dict[int, dict[str, Any]] = {}
    offers: dict[int, list[dict[str, Any]]] = {}
    conflicted: set[int] = set()
    for bet_type, _required in PASSES:
        for event in passes.get(bet_type) or []:
            key = event.get("BetxId")
            if not isinstance(key, int) or key in conflicted:
                continue
            seen = events.get(key)
            if seen is None:
                events[key] = event
                basic = event.get("BasicOffer")
                offers[key] = [basic] if isinstance(basic, dict) else []
            elif _identity(seen) != _identity(event):
                # The same key naming two fixtures is refused outright.
                conflicted.add(key)
                continue
            offers[key].extend(
                offer for offer in event.get("Offers") or []
                if isinstance(offer, dict) and str(offer.get("BetTypeKey")) == bet_type
            )

    matches: list[Match] = []
    for key, event in events.items():
        if key in conflicted:
            skipped["conflict"] += 1
            continue
        if (
            event.get("SportId") != FOOTBALL_SPORT_ID
            or event.get("EventType") != 1
            or event.get("IsBlocked") is not False
            or event.get("Forbidden")
        ):
            continue
        home, away = team_name(event.get("TeamHome")), team_name(event.get("TeamAway"))
        if not home or not away:
            skipped["teams"] += 1
            continue
        kickoff = parse_dt(event.get("MatchStartTime"))
        if kickoff is not None and kickoff <= now:
            continue
        markets = parse_evlbet_markets(offers.get(key) or [])
        if not markets:
            continue
        tracker = (
            betradar_id(event.get("TrackerId")) if event.get("TrackerSportId") == 1 else ""
        )
        event_id = str(key)
        matches.append(Match(
            bookmaker=BOOKMAKER_ID,
            sport=sports.FOOTBALL,
            home_team=home,
            away_team=away,
            league=qualify_league(str(event.get("LeagueName") or ""),
                                  str(event.get("CategoryName") or "")),
            kickoff=kickoff,
            markets=markets,
            url=build_event_url(BOOKMAKER_ID, event_id, BASE_URL),
            match_code=str(event.get("EventCode") or ""),
            event_id=event_id,
            betradar_id=tracker,
            deep_link_verified=False,
            fetched_at=fetched_at,
        ))
    note: str | None = None
    if skipped:
        parts = []
        if skipped["conflict"]:
            parts.append(f"{skipped['conflict']} events whose passes disagree on teams or kickoff")
        if skipped["teams"]:
            parts.append(f"{skipped['teams']} events without both team names")
        note = "EVLBet: " + "; ".join(parts) + " (not priced)"
        logger.warning("[EVLBet] %s", note)
    return matches, note


class EvlbetScraper:
    """EVLBet football prematch from SportsOfferApi v3."""

    def __init__(self) -> None:
        self.headers = dict(API_HEADERS)
        self.last_scrape_note: str | None = None

    @staticmethod
    def _params(
        bet_type: str,
        offset: int,
        scan_time: datetime | None,
        *,
        date_from: datetime | None = None,
        date_to: str | None = None,
    ) -> dict[str, Any]:
        now = scan_time or utcnow()
        return {
            "Offset": offset,
            "Limit": PAGE_SIZE,
            # Naive UTC, as the page sends it (milliseconds and Z).
            "DateFrom": (date_from or now).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "SportIds": FOOTBALL_SPORT_ID,
            "DateTo": date_to or _DATE_TO,
            "BetTypeKey": bet_type,
        }

    async def _page(
        self,
        client: Any,
        bet_type: str,
        offset: int,
        scan_time: datetime | None,
        *,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        response = await fetch_with_retry(
            client, OFFER_API,
            params=params if params is not None else self._params(bet_type, offset, scan_time),
            headers=self.headers,
        )
        # E3: decode, fingerprint and validate off the event loop. The passes
        # still fetch concurrently; their decodes queue on the one parse worker.
        return await offload(_decode_page, _plain_body(response, bet_type, offset), bet_type, offset)

    async def _pass(
        self,
        client: Any,
        bet_type: str,
        scan_time: datetime | None,
        first_page_read: asyncio.Event | None = None,
    ) -> list[dict[str, Any]]:
        """Every event of one ``BetTypeKey`` pass, or a classified ScrapeError.

        ``first_page_read`` is set once the pass's first page decoded, which
        releases the optional passes (E2).
        """
        first = await self._page(client, bet_type, 0, scan_time)
        if first_page_read is not None:
            first_page_read.set()
        total = int(first.get("Count") or 0)
        events = page_events(first)
        if total <= len(events):
            return events
        pages = min(MAX_PAGES, math.ceil(total / PAGE_SIZE))

        async def fetch(index: int) -> list[dict[str, Any]]:
            return page_events(await self._page(client, bet_type, index * PAGE_SIZE, scan_time))

        events += await fetch_pages(fetch, PAGE_SIZE, pages - 1, first_page=1)
        if len(events) < total * (1 - WALK_SHORTFALL):
            raise ScrapeError(
                ScrapeKind.PARSE_ERROR,
                f"evlbet {bet_type} list stopped at {len(events)} of {total} events",
            )
        return events

    async def _pass_window(
        self,
        client: Any,
        bet_type: str,
        scan_time: datetime | None,
        date_from: datetime,
        date_to: datetime,
        wanted: set[str],
        first_page_read: asyncio.Event | None = None,
    ) -> list[dict[str, Any]]:
        """One pass's events for ``wanted`` inside one day window (E7).

        Pages are read in order until every wanted event is in hand or the
        window's ``Count`` is exhausted; only the wanted events are kept, so
        the merge sees exactly what a filtered scrape would build for them.
        """
        date_to_str = date_to.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        found: list[dict[str, Any]] = []
        found_ids: set[str] = set()
        offset = 0
        while offset < MAX_PAGES * PAGE_SIZE:
            page = await self._page(
                client, bet_type, offset, scan_time,
                params=self._params(
                    bet_type, offset, scan_time, date_from=date_from, date_to=date_to_str
                ),
            )
            if first_page_read is not None:
                first_page_read.set()
                first_page_read = None
            total = int(page.get("Count") or 0)
            events = page_events(page)
            for event in events:
                key = str(event.get("BetxId"))
                if key in wanted and key not in found_ids:
                    found.append(event)
                    found_ids.add(key)
            if wanted <= found_ids or not events or offset + PAGE_SIZE >= total:
                break
            offset += PAGE_SIZE
        return found

    async def fetch_and_parse(
        self,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        self.last_scrape_note = None
        if sports_wanted is not None and sports.FOOTBALL not in {
            sports.normalize_sport(value) or value for value in sports_wanted
        }:
            return []

        passes: dict[str, list[dict[str, Any]]] = {}
        failed: list[str] = []
        # E2: the three passes run concurrently (the same requests, all under
        # the book's limiter). The optional passes wait for the required
        # pass's first page, so a book that is down costs the one page it
        # cost before; a required pass that fails later cancels the optional
        # passes' queued pages (gather_or_cancel) and fails the book.
        required_first_page = asyncio.Event()

        async def run(bet_type: str, required: bool) -> list[dict[str, Any]] | None:
            if required:
                return await self._pass(client, bet_type, scan_time, required_first_page)
            await required_first_page.wait()
            try:
                return await self._pass(client, bet_type, scan_time)
            except ScrapeError as exc:
                logger.warning("[EVLBet] %s pass failed: %s", bet_type, exc)
                failed.append(f"{bet_type} ({exc.kind})")
                return None

        async with transport_client(BOOKMAKER_ID, "prematch") as client:
            results = await gather_or_cancel(
                run(bet_type, required) for bet_type, required in PASSES
            )
        for (bet_type, _required), events in zip(PASSES, results, strict=True):
            if events is not None:
                passes[bet_type] = events
        # The note lists failed passes in PASSES order, not completion order.
        order = {bet_type: index for index, (bet_type, _required) in enumerate(PASSES)}
        failed.sort(key=lambda entry: order[entry.split(" ", 1)[0]])
        # E3: merging the passes and parsing every listing's markets off the loop.
        matches, parse_note = await offload(_build_matches, passes, scan_time)
        if parse_note is not None:
            self.last_scrape_note = parse_note
        if failed:
            note = "EVLBet: market pass " + ", ".join(failed) + " failed; those markets not priced"
            self.last_scrape_note = (
                f"{self.last_scrape_note}; {note}" if self.last_scrape_note else note
            )
        logger.info("[EVLBet] prematch: %d matches", len(matches))
        return matches

    def parse_passes(
        self,
        passes: dict[str, list[dict[str, Any]]],
        scan_time: datetime | None = None,
    ) -> list[Match]:
        """Sync entry point (tests call it directly); the scrape uses the worker."""
        matches, note = _build_matches(passes, scan_time)
        if note is not None:
            self.last_scrape_note = note
        return matches

    async def refresh_events(
        self, event_ids: list[str], *, scan_time: datetime
    ) -> list[Match]:
        """Re-read just these events (E7): walk day windows, one page at a time.

        The offer endpoint has no proven event filter — ``EventIds``/
        ``EventId``/``MatchIds`` are silently ignored (measured 2026-12-11,
        ``docs/evidence/2026-12-11-event-recheck/evlbet/``) — so the refresh
        narrows the ``DateFrom``/``DateTo`` window the scrape already sends to
        one UTC day at a time, reading each pass's pages only until the event
        is in hand: three requests for a same-day leg whose day fits page 0,
        instead of every pass's full walk. Same params, headers, decode and
        merge as ``scrape()``, including its pass semantics: the 12008 pass is
        required (its failure fails the book), a failed optional pass leaves
        its markets unpriced with a note. An event no window holds, or the
        merge cannot price, raises ``PARSE_ERROR`` — never cached odds.
        """
        self.last_scrape_note = None
        ids = [str(event_id) for event_id in event_ids if str(event_id)]
        if not ids:
            return []
        wanted = set(ids)
        failed: list[str] = []
        passes: dict[str, list[dict[str, Any]]] = {}
        now = aware_utc(scan_time).replace(tzinfo=None)
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)

        async with transport_client(BOOKMAKER_ID, "prematch") as client:
            for day in range(REFRESH_DAY_WINDOWS):
                failed = []
                date_from = day0 + timedelta(days=day)
                date_to = date_from + timedelta(days=1)
                required_first_page = asyncio.Event()

                async def run(
                    bet_type: str,
                    required: bool,
                    _date_from: datetime = date_from,
                    _date_to: datetime = date_to,
                    _first_page: asyncio.Event = required_first_page,
                    _failed: list[str] = failed,
                ) -> list[dict[str, Any]]:
                    if required:
                        return await self._pass_window(
                            client, bet_type, scan_time, _date_from, _date_to, wanted,
                            _first_page,
                        )
                    await _first_page.wait()
                    try:
                        return await self._pass_window(
                            client, bet_type, scan_time, _date_from, _date_to, wanted
                        )
                    except ScrapeError as exc:
                        logger.warning("[EVLBet] %s pass failed: %s", bet_type, exc)
                        _failed.append(f"{bet_type} ({exc.kind})")
                        return []

                results = await gather_or_cancel(
                    run(bet_type, required) for bet_type, required in PASSES
                )
                passes = {
                    bet_type: events
                    for (bet_type, _required), events in zip(PASSES, results, strict=True)
                    if events or bet_type == BET_TYPE_DC
                }
                required_ids = {str(e.get("BetxId")) for e in passes.get(BET_TYPE_DC, [])}
                if wanted <= required_ids:
                    break
            else:
                raise ScrapeError(
                    ScrapeKind.PARSE_ERROR,
                    f"evlbet refresh: event(s) {sorted(wanted)} in no day window",
                )

        matches, parse_note = await offload(_build_matches, passes, scan_time)
        if parse_note is not None:
            self.last_scrape_note = parse_note
        if failed:
            note = "EVLBet: market pass " + ", ".join(failed) + " failed; those markets not priced"
            self.last_scrape_note = (
                f"{self.last_scrape_note}; {note}" if self.last_scrape_note else note
            )
        refreshed = [m for m in matches if m.event_id in wanted]
        missing = [event_id for event_id in ids if event_id not in {m.event_id for m in refreshed}]
        if missing:
            raise ScrapeError(
                ScrapeKind.PARSE_ERROR,
                f"evlbet refresh: event(s) {missing} not priced in the scoped windows",
            )
        logger.info("[EVLBet] %d of %d events refreshed", len(refreshed), len(ids))
        return refreshed

    async def scrape(
        self,
        *,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        return await self.fetch_and_parse(scan_time=scan_time, sports_wanted=sports_wanted)


__all__ = ["EvlbetScraper", "page_events", "parse_evlbet_markets", "team_name"]
