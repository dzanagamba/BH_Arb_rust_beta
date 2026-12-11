"""
Betole Scraper — betole.ba

Platform: ExeFeed / NSoft
Strategy: page through the direct `restapi/offer/ba/sport/S/desk` JSON feed with
httpx and map its numeric pick codes to markets.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from engine.market_registry import MarketSpec, record_unmapped
from engine.structural_drift import observe
from engine.timeutil import utcnow
from models.schemas import Market, MarketType, Match, OddsValue
from scrapers.base import gather_or_cancel, offload
from scrapers.common import not_json_error, parse_dt, response_json, spec_resolver
from scrapers.errors import ScrapeError, ScrapeKind, classify_exception
from scrapers.retry import fetch_with_retry
from scrapers.transport import transport_client
from scrapers.wire_schemas import (
    validate_betole_desk,
    validate_betole_offers,
)

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "betole"
OFFER_URL = "https://www.betole.ba/ba/sport/S"
API_URL = "https://www.betole.ba/restapi/offer/ba/sport/S/desk"
# SR7-1: the full offer for a batch of event ids. The desk feed above carries
# only four complete supported families; this endpoint carries the whole offer
# (763 picks against 30 on the 2026-11-08 probe) at roughly 3 KB per event, so
# batching keeps the scan at ~21 extra requests for ~820 events instead of one
# request per event.
BULK_URL = "https://www.betole.ba/restapi/offer/ba/matches/by-ids"
BULK_BATCH = 40
# Batches in flight. The batches are independent; the per-book limiter still
# spaces every request at the configured ceiling, so this only hides latency.
BULK_CONCURRENCY = 8
# C2 (operator-approved 2026-12-11, revisits SR10-4; the Mozzartbet
# ODDS_FAILURE_LIMIT pattern, SR10-7): during a scan a transport-exhausted
# batch leaves only its own events unpriced. After this many consecutive failed
# batches the scan stops asking, so a degrading endpoint costs fewer requests
# than a healthy one. A scan in which no batch succeeds still fails the book.
BULK_FAILURE_LIMIT = 3
# Batch failures that fail the whole book at once instead of counting towards
# the stop: a changed wire shape, a rate limiter, a challenge.
_FAIL_BOOK_KINDS = frozenset({
    ScrapeKind.SCHEMA_DRIFT, ScrapeKind.RATE_LIMITED, ScrapeKind.BLOCKED,
})
API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
PAGE_SIZE = 1500


# The single registry-resolution step of :func:`_parse_betole_markets`, at
# module scope so the Betole resolution path is directly testable (M9-10: the
# shared resolver, bound to this book).
_betole_registered_spec = spec_resolver("betole")


def _parse_betole_markets(raw_odds: dict, mode: str = "prematch") -> list[Market]:
    """Map registered Betole pick-code groups into supported markets."""
    if not isinstance(raw_odds, dict):
        return []

    def read_odd(code: str) -> float | None:
        try:
            value = float(raw_odds.get(code, 0.0))
        except (ValueError, TypeError):
            return None
        return value if value >= 1.01 else None

    def registered_spec(
        code: str, market_type: MarketType, line: float | None = None
    ) -> MarketSpec | None:
        return _betole_registered_spec(mode, code, market_type, line=line)

    def build_market(
        market_type: MarketType,
        code_to_label: dict[str, str],
        *,
        line: float | None = None,
    ) -> Market | None:
        spec = None
        matched_code = ""
        odds: list[OddsValue] = []
        for code, label in code_to_label.items():
            candidate = registered_spec(code, market_type, line=line)
            if candidate is not None:
                spec = candidate
                matched_code = code
            value = read_odd(code)
            if value is not None and candidate is not None and label in candidate.labels:
                odds.append(OddsValue(label=label, value=value))
        if spec is None or len(odds) < spec.min_legs:
            return None
        if not {o.label for o in odds}.issubset(spec.labels):
            return None
        return Market(market_type=market_type, odds=odds, source_id=matched_code)

    markets: list[Market] = []
    mappings = [
        (MarketType.MATCH_RESULT, {"1": "1", "2": "X", "3": "2"}, None),
        (MarketType.DOUBLE_CHANCE, {"7": "1X", "8": "12", "9": "X2"}, None),
        (MarketType.BTTS, {"272": "GG", "273": "NG"}, None),
        (MarketType.FIRST_HALF_1X2, {"4": "1", "5": "X", "6": "2"}, None),
        (MarketType.OVER_UNDER_1_5, {"242": "Over 1.5", "21": "Under 1.5"}, 1.5),
        (MarketType.OVER_UNDER_2_5, {"24": "Over 2.5", "22": "Under 2.5"}, 2.5),
        (MarketType.OVER_UNDER_3_5, {"25": "Over 3.5", "219": "Under 3.5"}, 3.5),
        (MarketType.OVER_UNDER_4_5, {"27": "Over 4.5", "453": "Under 4.5"}, 4.5),
        (MarketType.OVER_UNDER_5_5, {"223": "Over 5.5", "266": "Under 5.5"}, 5.5),
    ]
    for market_type, code_to_label, line in mappings:
        if market_type == MarketType.FIRST_HALF_1X2 and mode == "prematch":
            # Experimental market; retain the existing verified code mapping.
            odds = [
                OddsValue(label=label, value=value)
                for code, label in code_to_label.items()
                if (value := read_odd(code)) is not None
            ]
            if len(odds) == 3:
                markets.append(
                    Market(market_type=market_type, odds=odds, source_id=str(next(iter(code_to_label))))
                )
            continue
        market = build_market(market_type, code_to_label, line=line)
        if market is not None:
            markets.append(market)

    known_codes = {
        "1", "2", "3", "4", "5", "6", "7", "8", "9",
        "21", "22", "24", "25", "219", "242", "272", "273",
        "27", "453", "223", "266",
    }
    for code in raw_odds:
        if str(code) not in known_codes:
            record_unmapped("betole", code)
    return markets


def _event_to_match(event: dict, live: bool) -> Match | None:
    """Build one Match from a Betole desk event, including its Betradar id."""
    event_id = str(event.get("id") or event.get("matchCode") or "")
    if not event_id:
        return None
    if bool(event.get("live")) != live:
        return None
    if event.get("blocked"):
        return None
    home = str(event.get("home") or "").strip()
    away = str(event.get("away") or "").strip()
    if not home or not away:
        return None
    if live and "srl" in f"{home} {away}".lower():
        return None  # Simulated reality — not a real match
    markets = _parse_betole_markets(event.get("odds", {}), mode="live" if live else "prematch")
    if not markets:
        return None
    return Match(
        bookmaker=BOOKMAKER_ID,
        home_team=home,
        away_team=away,
        league=str(event.get("leagueName") or "Fudbal"),
        kickoff=parse_dt(event.get("kickOffTime")),
        markets=markets,
        url=OFFER_URL,
        match_code=str(event.get("matchCode") or event_id),
        event_id=event_id,
        betradar_id=str(event.get("brMatchId") or ""),
        deep_link_verified=False,
        is_live=live,
        fetched_at=utcnow(),
    )


def _desk_candidate(event: dict, live: bool) -> bool:
    """Whether this desk event can become a match in the requested mode.

    Used before the full-offer fetch so a live or blocked event does not cost a
    batch slot (the desk feed mixes prematch and in-play events).
    """
    if not isinstance(event, dict):
        return False
    if bool(event.get("live")) != live or event.get("blocked"):
        return False
    return bool(
        str(event.get("home") or "").strip()
        and str(event.get("away") or "").strip()
    )


def _decode_offers(response: Any) -> list[dict]:
    """One full-offer batch: JSON, fingerprint, schema (SR11-2 worker thread)."""
    try:
        payload = response_json(response)
    except ValueError as exc:
        raise not_json_error("betole", "full-offer batch", exc) from exc
    # SR4-3d: validate the raw rows before they can reach the parser.
    observe(BOOKMAKER_ID, "offers", payload)
    validate_betole_offers(payload, book=BOOKMAKER_ID)
    return [row for row in payload if isinstance(row, dict)]


def _decode_desk(response: Any, offset: int) -> list:
    """One desk page: JSON, fingerprint, schema (SR11-2 worker thread)."""
    try:
        data = response_json(response)
    except ValueError as exc:
        raise not_json_error("betole", f"desk page at offset {offset}", exc) from exc
    # SR4-4: alert on a raw-shape change; alert only.
    observe(BOOKMAKER_ID, "desk", data)
    # SR4-3d: validate the envelope and every event's odds map before the
    # parser reads them.
    return validate_betole_desk(data, book=BOOKMAKER_ID).esMatches


def _desk_event_id(event: dict) -> str:
    return str(event.get("id") or event.get("matchCode") or "")


# The flags a by-ids row may carry that are newer than the desk listing's.
_ROW_FLAGS = ("live", "blocked")


def _matches_from(events: list[dict], offers: dict[str, dict], live: bool) -> list[Match]:
    """Join each desk event with its full offer and parse it (SR11-2 thread).

    Prices come only from the event's ``by-ids`` row. An event the full-offer
    response did not return stays unpriced (the caller counts it in the scrape
    note); the desk's own, smaller odds map is never served in its place, which
    would publish a partial offer as a successful scrape. The row's ``live`` and
    ``blocked`` flags are newer than the desk's, so they win where present.
    """
    matches: list[Match] = []
    for event in events:
        row = offers.get(_desk_event_id(event))
        if row is None:
            continue
        joined = {**event, "odds": row.get("odds") or {}}
        for flag in _ROW_FLAGS:
            if flag in row:
                joined[flag] = row[flag]
        match = _event_to_match(joined, live)
        if match is not None:
            matches.append(match)
    return matches


async def _fetch_offer_batch(client, chunk: list[str]) -> list[dict]:
    """One ``by-ids`` batch, decoded and validated, or a classified ScrapeError."""
    try:
        response = await fetch_with_retry(
            client,
            BULK_URL,
            headers=API_HEADERS,
            params={
                "annex": "0",
                "desktopVersion": "2.47.6.10",
                "locale": "ba",
                "matchIdsToken": ",".join(chunk),
            },
        )
        # SR11-2: decode and validate off the event loop.
        return await offload(_decode_offers, response)
    except ScrapeError:
        raise
    except Exception as exc:
        # Never falls back to the desk's smaller, partial offer.
        raise ScrapeError(
            classify_exception(exc),
            f"betole full-offer batch for {len(chunk)} events failed: {exc}",
        ) from exc


def _chunks(ids: list[str]) -> list[list[str]]:
    return [ids[start:start + BULK_BATCH] for start in range(0, len(ids), BULK_BATCH)]


async def _fetch_offer_pages(client, ids: list[str], live: bool) -> list[dict]:
    """Every ``by-ids`` row for these ids, validated for shape and kept whole.

    SR11-1: the row carries the event shell — ``home``, ``away``,
    ``kickOffTime``, ``leagueName``, ``live``, ``brMatchId``, ``matchCode`` —
    not just the odds map (recorded shape ``betole|offers`` v2, 2026-11-12), so
    one fetch serves a verify's one-event refresh. ``validate_betole_offers``
    proves every row carries ``id`` and ``odds`` before any parser reads it; the
    dicts are returned as the book sent them. SR10-4: here (the refresh) a
    failed batch fails the whole call; the scan's own walk is
    :func:`_fetch_offer_walk`, which leaves only that batch's events unpriced.
    """
    pages: list[dict] = []
    if not ids:
        return pages
    mode = "live" if live else "prematch"
    semaphore = asyncio.Semaphore(BULK_CONCURRENCY)

    async def one(chunk: list[str]) -> list[dict]:
        async with semaphore:
            return await _fetch_offer_batch(client, chunk)

    # M10-19 item 10: the fetch_pages pattern (SR10-3). A failed batch fails
    # the call at once; the siblings are cancelled and the queued batches are
    # never requested, instead of hitting the book ~29 more times first.
    results = await gather_or_cancel(one(chunk) for chunk in _chunks(ids))
    for result in results:
        pages.extend(result)
    logger.debug("[Betole] %s: %d full-offer rows", mode, len(pages))
    return pages


@dataclass
class OfferWalk:
    """What the scan's full-offer walk read and what it left unpriced."""

    rows: dict[str, dict] = field(default_factory=dict)
    # Events whose batch was sent and failed (transport-exhausted).
    failed_ids: set[str] = field(default_factory=set)
    # Events whose batch was never sent because the walk halted.
    unrequested_ids: set[str] = field(default_factory=set)
    halted: bool = False


async def _fetch_offer_walk(client, ids: list[str], live: bool) -> OfferWalk:
    """The scan's full-offer batches, failure-tolerant (C2, revisits SR10-4).

    A transport-exhausted batch leaves only its own events unpriced (they are
    dropped, never priced from the desk or a cache) and is counted; after
    ``BULK_FAILURE_LIMIT`` consecutive failed batches no further batch is sent
    (SR10-7: a degrading endpoint costs fewer requests than a healthy one).
    A drifted, rate-limited or blocked batch fails the book at once and cancels
    its siblings, and a walk in which no batch succeeded fails the book with
    the last batch's classified error.
    """
    walk = OfferWalk()
    if not ids:
        return walk
    mode = "live" if live else "prematch"
    chunks = _chunks(ids)
    semaphore = asyncio.Semaphore(BULK_CONCURRENCY)
    consecutive_failures = 0
    succeeded = 0
    last_error: list[ScrapeError] = []
    # Filled per batch index, so the joined order never depends on completion.
    by_batch: list[list[dict]] = [[] for _ in chunks]

    async def one(index: int, chunk: list[str]) -> None:
        nonlocal consecutive_failures, succeeded
        async with semaphore:
            if walk.halted:
                walk.unrequested_ids.update(chunk)
                return
            try:
                rows = await _fetch_offer_batch(client, chunk)
            except ScrapeError as exc:
                if exc.kind in _FAIL_BOOK_KINDS:
                    walk.halted = True
                    raise
                logger.warning(
                    "[Betole] full-offer batch of %d events failed: %s", len(chunk), exc
                )
                last_error[:] = [exc]
                walk.failed_ids.update(chunk)
                consecutive_failures += 1
                if consecutive_failures >= BULK_FAILURE_LIMIT:
                    walk.halted = True
                return
        consecutive_failures = 0
        succeeded += 1
        by_batch[index] = rows

    # A raising batch (drift, limiter, challenge) cancels the queued siblings
    # before their request goes out (SR10-3, M10-19).
    await gather_or_cancel(one(index, chunk) for index, chunk in enumerate(chunks))
    if not succeeded:
        error = last_error[0] if last_error else None
        raise ScrapeError(
            error.kind if error is not None else ScrapeKind.TRANSPORT,
            f"betole: every full-offer batch failed ({len(walk.failed_ids)} events)"
            + (f": {error}" if error is not None else ""),
        ) from error
    for rows in by_batch:
        for row in rows:
            walk.rows[str(row.get("id"))] = row
    logger.debug("[Betole] %s: %d full-offer rows", mode, len(walk.rows))
    return walk


async def _fetch_full_offers(client, events: list[dict], live: bool) -> dict[str, dict]:
    """Fetch complete offers for these events, in batches: event id -> row.

    The desk listing carries four complete supported families per event; this
    endpoint carries the whole offer (double chance, the 1.5/3.5/4.5/5.5 totals
    and the first-half 1X2 already served by the desk). A failed batch leaves
    its events unpriced (C2); serving the desk odds instead would publish a
    partial offer as a full one. The rows are returned whole (``odds`` plus the
    event flags) so the join can read the newer ``live``/``blocked`` state.
    """
    return (await _fetch_offer_walk(client, _desk_ids(events), live)).rows


def _desk_ids(events: list[dict]) -> list[str]:
    return [str(event.get("id")) for event in events if event.get("id") is not None]


class BetoleScraper:
    """Scraper for betole.ba — ExeFeed platform."""

    def __init__(self) -> None:
        # Read by run_scan after each scrape: events left unpriced because the
        # full-offer response carried no row for them or their batch failed
        # (a visible gap, SR10-4 / C2).
        self.last_scrape_note: str | None = None

    async def fetch_and_parse(self, live: bool = False, scan_time: datetime | None = None) -> list[Match]:
        """Fetch Betole's desk listing, then each event's full offer.

        The desk feed mixes prematch and in-play events (`live` flag per
        event); in live mode only the in-play ones are kept. The desk listing
        itself carries only four complete supported families, so each event's
        full offer is fetched in batches before parsing (SR7-1); an event the
        full offer does not return, or whose batch failed (C2), is left
        unpriced and counted in ``last_scrape_note``, never priced from the
        desk's odds; a scan in which every batch fails fails the book.
        `scan_time` is accepted for uniform window API compatibility (not used — desk feed is unwindowed).
        """
        self.last_scrape_note = None
        matches: list[Match] = []
        seen_ids: set[str] = set()
        events: list[dict] = []

        async with transport_client(
            BOOKMAKER_ID, "live" if live else "prematch"
        ) as client:
            for offset in range(0, 30000, PAGE_SIZE):
                response = await fetch_with_retry(
                    client,
                    API_URL,
                    headers=API_HEADERS,
                    params={
                        "desktopVersion": "2.47.6.7",
                        "locale": "ba",
                        "from": str(offset),
                    },
                )

                # SR11-2: decode and validate off the event loop.
                page_events = await offload(_decode_desk, response, offset)
                if not page_events:
                    break

                new_events = 0
                for event in page_events:
                    if not isinstance(event, dict):
                        continue
                    event_id = str(event.get("id") or event.get("matchCode") or "")
                    if not event_id or event_id in seen_ids:
                        continue
                    seen_ids.add(event_id)
                    new_events += 1
                    if _desk_candidate(event, live):
                        events.append(event)

                if len(page_events) < PAGE_SIZE or new_events == 0:
                    break

            walk = await _fetch_offer_walk(client, _desk_ids(events), live)
        offers = walk.rows

        # C2: the events of a failed or never-sent batch are unpriced and
        # dropped (never priced from the desk), and the gap is named.
        skipped = walk.failed_ids | walk.unrequested_ids
        unpriced = sum(
            1 for event in events
            if _desk_event_id(event) not in offers
            and str(event.get("id")) not in skipped
        )
        notes: list[str] = []
        if walk.halted:
            notes.append(
                "full-offer endpoint degraded: stopped after "
                f"{BULK_FAILURE_LIMIT} consecutive failed batches; "
                f"{len(skipped)} event(s) unpriced"
            )
        elif walk.failed_ids:
            notes.append(
                f"{len(walk.failed_ids)} event(s) unpriced: their full-offer batch failed"
            )
        if unpriced:
            notes.append(f"{unpriced} event(s) unpriced: no row in the full-offer response")
        if notes:
            self.last_scrape_note = "; ".join(notes)
            logger.warning("[Betole] %s", self.last_scrape_note)

        # SR11-2: parsing every listing's markets runs in a worker thread.
        matches.extend(await offload(_matches_from, events, offers, live))

        logger.info(f"[Betole] {len(matches)} {'live' if live else 'prematch'} matches parsed")
        return matches

    async def scrape(
        self,
        live: bool = False,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        # SR6-2: part of the shared adapter contract; this desk serves one sport
        # per request, so the filter is accepted and unused.
        return await self.fetch_and_parse(live=live, scan_time=scan_time)

    async def refresh_events(
        self, event_ids: list[str], *, live: bool, scan_time: datetime
    ) -> list[Match]:
        """Re-read just these events from the endpoint `scrape()` already calls.

        SR11-1: no desk page is requested, so a verify costs one batch instead of
        the whole feed. Identity comes from the row the book sent, never from the
        served cache. A row that cannot become a match is dropped, so the verify
        reports the book missing exactly as if the event had left the feed; any
        request or parse failure raises `ScrapeError` (never cached odds).
        """
        ids = [str(event_id) for event_id in event_ids if str(event_id)]
        if not ids:
            return []
        mode = "live" if live else "prematch"
        async with transport_client(BOOKMAKER_ID, mode) as client:
            rows = await _fetch_offer_pages(client, ids, live)
        by_id = {str(row.get("id")): row for row in rows}
        matches: list[Match] = []
        for event_id in ids:
            row = by_id.get(event_id)
            match = _event_to_match(row, live) if row is not None else None
            if match is not None:
                matches.append(match)
        logger.info("[Betole] %d of %d events refreshed", len(matches), len(ids))
        return matches
