"""
MaxBet Scraper — maxbet.ba (Singular sportsbook, Direct HTTP API)

The www.maxbet.ba site embeds its sportsbook from sportsbook.maxbet.ba, an
Angular app backed by a public REST API. One request per mode returns every
football match with the odd types asked for in ``ot`` — no browser needed.

Endpoint: GET https://sportsbook.maxbet.ba/sportsbook/rest/v2/matches
Parameters: sportId=1, ot=<odd type id> (repeatable), ln=cnr; a refresh adds
matchId=<event id>, which scopes the same list to that one event (E7, captured
2026-12-11 in docs/evidence/2026-12-11-event-recheck/maxbet/)

Odd types (measured 2026-10-27 against /rest/v2/odd_types and the matches feed):
  1  = "Konačan ishod" (1X2, regular time)   outcomeId 1001/1002/1003
  10 = "Dupla šansa"                          outcomeId 10001/10002/10003
  27 = "GG - NG"                              outcomeId 27001/27002
  17 = "Ukupno golova" (match total, line in specifiers.total)
                                              outcomeId 17001 over / 17002 under
Only these four are requested (plus the prematch half totals 62/82, see
``HALF_TOTAL_ODD_TYPES``), so no other market can reach the parser.

Type 17 (Betradar 18, ``F|TOTAL_GOALS``) is the catalogue's only full-time
football over/under, and the feed sends it for few events (37 of 740 on
2026-12-11). 501 "Multigolovi" (Betradar 548) is a goal-range market with no
complementary pair, not a total, so it is not read
(docs/evidence/2026-12-11-maxbet-ft-totals/).

An outcome with ``status`` other than 0 is suspended (a 1.02 "over 0.5" in a
game already scored in carries status 1), and is dropped like any inactive odd.
"""

import logging
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from engine import sports
from engine.deeplinks import build_event_url
from engine.market_registry import (
    MarketSpec,
    has_source_id,
    record_unmapped,
    specs_for,
)
from engine.structural_drift import observe
from engine.timeutil import naive_utc, utcnow
from models.schemas import Market, MarketType, Match, OddsValue
from scrapers.base import offload
from scrapers.common import (
    betradar_id,
    half_line,
    half_ou_markets,
    loads_json,
    not_json_error,
    parse_dt,
    qualify_league,
)
from scrapers.errors import ScrapeError, ScrapeKind
from scrapers.retry import fetch_with_retry
from scrapers.transport import transport_client
from scrapers.wire_schemas import validate_maxbet_events

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "maxbet"

BASE_URL = "https://sportsbook.maxbet.ba"
MATCHES_API = f"{BASE_URL}/sportsbook/rest/v2/matches"
FOOTBALL_SPORT_ID = 1
ODD_TYPE_IDS = (1, 10, 27, 17)
# Half-time totals, prematch only (measured 2026-11-28 against
# /rest/v2/odd_types and the matches feed, docs/evidence/2026-11-28-half-totals/):
#   62 = "Ukupno golova 1. poluvrijeme" (Betradar 68), 62001 više / 62002 manje
#   82 = "Ukupno golova II poluvrijeme" (Betradar 90), 82001 više / 82002 manje
# Line in specifiers.total. Read by parse_maxbet_half_totals, not the registry.
HALF_TOTAL_ODD_TYPES: dict[int, tuple[MarketType, str, str, str]] = {
    # odd type: (market type, over outcomeId, under outcomeId, text prefix)
    62: (MarketType.FIRST_HALF_OU, "62001", "62002", "ug 1p "),
    82: (MarketType.SECOND_HALF_OU, "82001", "82002", "ug 2p "),
}

# Football only (2026-12-11): an event with any other sportId is dropped
# by `parse_events`, never relabelled.
SPORT_IDS = {
    sports.FOOTBALL: 1,
}

API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": f"{BASE_URL}/",
}

# outcomeId -> canonical label. The id is language independent; the label text
# ("Više {total}") is only cross-checked against it.
OUTCOME_LABELS: dict[str, str] = {
    "1001": "1", "1002": "X", "1003": "2",
    "10001": "1X", "10002": "12", "10003": "X2",
    "27001": "GG", "27002": "NG",
    "17001": "Over", "17002": "Under",
}
_LABEL_TEXT: dict[str, tuple[str, ...]] = {
    "Over": ("više", "vise", "over", "+"),
    "Under": ("manje", "under", "-"),
}

# Event status values seen on the feed: 1 = not started, 3 = in play (never read).
PREMATCH_STATUS = 1


def _spec_for(mode: str, odd_type_id: int, line: float | None) -> MarketSpec | None:
    """The registry entry for an odd type (and, for totals, its exact line)."""
    specs = specs_for(BOOKMAKER_ID, mode, odd_type_id)
    if not specs:
        if not has_source_id(BOOKMAKER_ID, mode, odd_type_id):
            record_unmapped(BOOKMAKER_ID, odd_type_id)
        return None
    for spec in specs:
        if spec.line is None and line is None:
            return spec
        if spec.line is not None and line is not None and abs(spec.line - line) < 1e-9:
            return spec
    # A total at a line the registry does not price (a whole or quarter line,
    # e.g. 6.5): known id, not a market.
    return None


def _label_for(outcome: dict) -> str | None:
    label = OUTCOME_LABELS.get(str(outcome.get("outcomeId") or ""))
    if label in _LABEL_TEXT:
        text = str(outcome.get("outcome") or "").strip().lower()
        if not text.startswith(_LABEL_TEXT[label]):
            return None
    elif label is not None:
        text = str(outcome.get("outcome") or "").strip().upper()
        if text and text != label:
            return None
    return label


def _outcome_source_updated_at(outcome: dict) -> datetime | None:
    """The book's own per-outcome update time, when the payload carries one.

    MaxBet's raw odds carry ``updateDate``/``providerTimestamp``. The capture
    trims them, so fixtures leave this empty; a live payload that has them must
    not lose them (N0-2). Unparseable or absent values stay ``None``.

    The live feed sends ``updateDate`` as a millisecond epoch string
    (``"1796972749000"``, docs/evidence/2026-12-11-maxbet-ft-totals/). It is
    never this field: it is when MaxBet last *changed* the price, and 96.5 %
    of MaxBet's prices are unchanged for more than the 10-minute TTL (median
    66 min, 2026-12-11), so as a source timestamp the stale-price guard would
    refuse nearly the whole book. The operator chose to show it instead
    (``_outcome_price_changed_at``).
    """
    raw = outcome.get("updateDate") or outcome.get("providerTimestamp")
    if isinstance(raw, str) and raw.strip().isdigit():
        return None
    return parse_dt(raw)


def _outcome_price_changed_at(outcome: dict) -> datetime | None:
    """When MaxBet last changed this price: ``updateDate``, a millisecond epoch.

    Display only (``OddsValue.price_changed_at``); no guard reads it. Anything
    but a plain digit string stays ``None``.
    """
    raw = outcome.get("updateDate")
    if not isinstance(raw, str) or not raw.strip().isdigit():
        return None
    try:
        return naive_utc(datetime.fromtimestamp(int(raw.strip()) / 1000, UTC))
    except (OverflowError, OSError, ValueError):
        return None


def parse_maxbet_half_totals(odds: list) -> list[Market]:
    """First/second-half totals (odd types 62/82) from a prematch ``odds[]``."""
    markets: list[Market] = []
    for market in odds or []:
        if not isinstance(market, dict):
            continue
        known = HALF_TOTAL_ODD_TYPES.get(market.get("id"))  # type: ignore[arg-type]
        if known is None:
            continue
        market_type, over_id, under_id, prefix = known
        specifiers = market.get("specifiers")
        if not isinstance(specifiers, dict):
            continue
        line = half_line(specifiers.get("total"))
        if line is None:
            continue
        outcomes = market.get("outcomes")
        if not isinstance(outcomes, list):
            continue  # a malformed outcome list prices nothing
        sides: dict[str, tuple[float, str]] = {}
        broken = False
        for outcome in outcomes:
            if not isinstance(outcome, dict):
                continue
            if outcome.get("status") != 0 or outcome.get("marketAvailableForBetting") is False:
                continue
            kind = str(outcome.get("outcomeId") or "")
            text = str(outcome.get("outcome") or "").strip().casefold()
            expected = {over_id: "više", under_id: "manje"}.get(kind)
            if expected is None or not text.startswith(prefix + expected):
                broken = True
                break
            try:
                value = float(outcome.get("oddValue") or 0.0)
            except (TypeError, ValueError):
                continue
            if kind not in sides:
                sides[kind] = (value, str(outcome.get("id") or ""))
        if broken or over_id not in sides or under_id not in sides:
            continue
        built = half_ou_markets(
            market_type,
            {line: (sides[over_id][0], sides[under_id][0])},
            source_id=str(market.get("id")),
            outcome_ids={line: (sides[over_id][1], sides[under_id][1])},
        )
        for item in built:
            item.outcome_ids = {k: v for k, v in item.outcome_ids.items() if v}
        markets.extend(built)
    return markets


def parse_maxbet_odds(odds: list, mode: str = "prematch") -> list[Market]:
    """Parse a match's ``odds[]`` array into registry-validated markets."""
    markets: list[Market] = []
    for market in odds or []:
        if not isinstance(market, dict):
            continue
        odd_type_id = market.get("id")
        if odd_type_id is None or odd_type_id in HALF_TOTAL_ODD_TYPES:
            continue
        line: float | None = None
        specifiers = market.get("specifiers")
        total = specifiers.get("total") if isinstance(specifiers, dict) else None
        if total is not None:
            try:
                line = float(str(total))
            except (TypeError, ValueError):
                continue
        spec = _spec_for(mode, odd_type_id, line)
        if spec is None:
            continue

        values: dict[str, float] = {}
        source_times: dict[str, datetime | None] = {}
        changed_times: dict[str, datetime | None] = {}
        # SR9-2: each outcome's own ``id`` prefills the slip through
        # ``?outcome=<id>``; ``outcomeId`` is the type id (1001 = "1"), not this
        # one. A payload that omits it leaves the map empty and the destination
        # falls back to the match page rather than guessing.
        outcome_ids: dict[str, str] = {}
        outcomes = market.get("outcomes")
        if not isinstance(outcomes, list):
            # A missing or malformed outcome list prices nothing from this
            # market; it is never coerced into one.
            continue
        for outcome in outcomes:
            if not isinstance(outcome, dict):
                continue
            if outcome.get("status") != 0 or outcome.get("marketAvailableForBetting") is False:
                continue
            label = _label_for(outcome)
            if label is None:
                continue
            if label in ("Over", "Under"):
                label = f"{label} {spec.line:g}"
            try:
                value = float(outcome.get("oddValue") or 0.0)
            except (TypeError, ValueError):
                continue
            if value < 1.01 or label not in spec.labels or label in values:
                continue
            values[label] = value
            source_times[label] = _outcome_source_updated_at(outcome)
            changed_times[label] = _outcome_price_changed_at(outcome)
            raw_outcome_id = outcome.get("id")
            if raw_outcome_id is not None and str(raw_outcome_id):
                outcome_ids[label] = str(raw_outcome_id)

        if len(values) >= spec.min_legs and set(values) <= spec.labels:
            markets.append(Market(
                market_type=spec.market_type,
                odds=[
                    OddsValue(
                        label=label,
                        value=value,
                        source_updated_at=source_times.get(label),
                        price_changed_at=changed_times.get(label),
                    )
                    for label, value in values.items()
                ],
                source_id=str(odd_type_id),
                outcome_ids=outcome_ids,
            ))
    return markets


def _teams(event: dict) -> tuple[str, str]:
    """Home/away as the event name spells them, else the competitor list.

    The event name ("Boston River v Torque") uses the full club names the
    other books use; the competitor records are often abbreviated
    ("Montevideo C.").
    """
    name = str(event.get("name") or "")
    if name.count(" v ") == 1:
        home, away = (part.strip() for part in name.split(" v "))
        if home and away:
            return home, away
    competitors = event.get("competitors") or []
    if len(competitors) == 2:
        return (
            str(competitors[0].get("name") or "").strip(),
            str(competitors[1].get("name") or "").strip(),
        )
    return "", ""


def _plain_body(resp: Any) -> Any:
    """A fetched body's plain data for the parse worker: its bytes, never the response."""
    body = getattr(resp, "content", None)
    if isinstance(body, (bytes, bytearray)):
        return body
    try:
        return resp.json()
    except ValueError as exc:
        raise not_json_error(BOOKMAKER_ID, "matches response", exc) from exc


def _build_matches(events: list) -> list[Match]:
    """Validated events as matches (E3 worker thread)."""
    requested_sport_id = FOOTBALL_SPORT_ID
    fetched_at = utcnow()
    seen: set[str] = set()
    matches: list[Match] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        if event.get("eventType") != "Match" or event.get("antepost"):
            continue
        if event.get("sportId") != requested_sport_id or event.get("status") != PREMATCH_STATUS:
            continue
        event_id = str(event.get("id") or "")
        if not event_id or event_id in seen:
            continue
        home, away = _teams(event)
        if not home or not away:
            continue
        markets = parse_maxbet_odds(event.get("odds") or [], mode="prematch")
        markets += parse_maxbet_half_totals(event.get("odds") or [])
        if not markets:
            continue
        seen.add(event_id)
        external = event.get("externalIds") or {}
        matches.append(Match(
            bookmaker=BOOKMAKER_ID,
            sport=sports.FOOTBALL,
            home_team=home,
            away_team=away,
            # League names carry the country in English ("Germany DFB
            # Pokal"); `country` stays empty on purpose, because the
            # matcher compares it as text and the other books name
            # countries in Bosnian.
            league=qualify_league(
                str(event.get("leagueName") or ""), str(event.get("categoryName") or "")
            ),
            kickoff=parse_dt(event.get("startDate")),
            markets=markets,
            url=build_event_url(BOOKMAKER_ID, event_id, BASE_URL),
            match_code=str(external.get("shortCode") or ""),
            event_id=event_id,
            betradar_id=betradar_id(external.get("betradarUnified")),
            deep_link_verified=False,
            fetched_at=fetched_at,
        ))
    return matches


def _decode_and_parse(body: Any, sport: str) -> list[Match]:
    """One matches body: JSON, fingerprint, wire schema, matches (E3 worker thread)."""
    if isinstance(body, (bytes, bytearray, str)):
        try:
            events = loads_json(body)
        except ValueError as exc:
            raise not_json_error(BOOKMAKER_ID, "matches response", exc) from exc
    else:
        events = body
    # SR4-3j: the bare event list and every match's odds[] are
    # validated before the parser reads them; a drifted feed
    # drops the book instead of reading as an empty list.
    observe(BOOKMAKER_ID, f"matches:{sport}", events)
    events = validate_maxbet_events(events, book=BOOKMAKER_ID)
    return _build_matches(events)


def _matches_params(sport: str, match_id: str | None = None) -> list[tuple[str, str | int]]:
    """The matches-list query, optionally scoped to one event (E7).

    ``matchId`` is the site's own filter on this list endpoint: measured
    2026-12-11 (``docs/evidence/2026-12-11-event-recheck/maxbet/``) it returns
    exactly the one event, with the same markets the full list parses to.
    A list of pairs keeps the repeated ``ot`` keys.
    """
    params: list[tuple[str, str | int]] = [("sportId", SPORT_IDS[sport])]
    params += [("ot", odd_type) for odd_type in ODD_TYPE_IDS]
    params += [("ot", odd_type) for odd_type in HALF_TOTAL_ODD_TYPES]
    params.append(("ln", "cnr"))
    if match_id is not None:
        params.append(("matchId", match_id))
    return params


class MaxBetScraper:
    """MaxBet scraper using the sportsbook's public REST API."""

    def __init__(self) -> None:
        self.headers = dict(API_HEADERS)

    async def fetch_and_parse(
        self,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        wanted = (
            [sports.FOOTBALL]
            if sports_wanted is None
            else [
                sports.normalize_sport(value) or value
                for value in sports_wanted
                if (sports.normalize_sport(value) or value) in SPORT_IDS
            ]
        )
        if not wanted:
            return []

        all_matches: list[Match] = []
        async with transport_client(BOOKMAKER_ID, "prematch") as client:
            for sport in wanted:
                response = await fetch_with_retry(
                    client, f"{MATCHES_API}?{urlencode(_matches_params(sport))}", headers=self.headers
                )
                # E3: decode, fingerprint, validate and parse off the event loop.
                all_matches.extend(
                    await offload(_decode_and_parse, _plain_body(response), sport)
                )

        logger.info(f"[MaxBet] prematch: {len(all_matches)} matches")
        return all_matches

    def parse_events(self, events: list) -> list[Match]:
        """Sync entry point (tests call it directly); the scrape uses the worker."""
        return _build_matches(events)

    async def refresh_events(
        self, event_ids: list[str], *, scan_time: datetime
    ) -> list[Match]:
        """Re-read just these events (E7): one ``matchId`` request per id.

        The same list endpoint, headers, decode and parser as ``scrape()``,
        scoped by the site's own ``matchId`` filter (captured 2026-12-11).
        Identity comes from the payload. Any request or parse failure raises
        ``ScrapeError``; an id the scoped response does not price raises
        ``PARSE_ERROR`` — a verify must never fall back to cached odds.
        ``scan_time`` is unused, exactly as in ``scrape()``.
        """
        ids = [str(event_id) for event_id in event_ids if str(event_id)]
        if not ids:
            return []
        matches: list[Match] = []
        async with transport_client(BOOKMAKER_ID, "prematch") as client:
            for event_id in ids:
                response = await fetch_with_retry(
                    client,
                    f"{MATCHES_API}?{urlencode(_matches_params(sports.FOOTBALL, event_id))}",
                    headers=self.headers,
                )
                found = await offload(_decode_and_parse, _plain_body(response), sports.FOOTBALL)
                matches.extend(m for m in found if str(m.event_id) == event_id)
        missing = [event_id for event_id in ids if event_id not in {m.event_id for m in matches}]
        if missing:
            raise ScrapeError(
                ScrapeKind.PARSE_ERROR,
                f"maxbet refresh: event(s) {missing} not priced in the scoped response",
            )
        logger.info("[MaxBet] %d of %d events refreshed", len(matches), len(ids))
        return matches

    async def scrape(
        self,
        *,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        return await self.fetch_and_parse(sports_wanted=sports_wanted)
