"""
Formula.ba Scraper — formula.ba (NSoft sports-sm distribution API, plain HTTP)

Formula.ba embeds NSoft's newer sportsbook (``sports-sm-web.7platform.net``),
not the ``bihoffer`` API MDShop and Admiralbet use, so ``parse_nsoft_bets``
does not apply. Two unauthenticated GETs per scan, both the ones the book's own
football page makes (captured 2026-11-28,
``docs/evidence/2026-11-28-formula-evlbet-capture/``):

* ``/api/v1/meta`` — the catalogue: category (country) and tournament names.
  The event list carries only their ids, and the catalogue covers only the
  events on offer when it is read, so it is fetched next to the list on every
  scan, never cached.
* ``/api/v1/events?filter[sportId]=18&offerTemplate=WEB_OVERVIEW&shortProps=1``
  — every football prematch event with its overview markets, one response.

``shortProps=1`` shortens every key to one letter; the response's own
``data._mapping`` names them, so the parser decodes through that map instead of
hard-coding letters. A response without the map, or one missing a field the
parser needs, is schema drift and drops the book.

Markets (catalogue ids, outcome ids identical on every captured event):
  6   1X2 "regularnog dijela utakmice"      outcome 6 = 1, 9 = X, 12 = 2
  368 DVOZNAK (double chance)               1004 = 1X, 1007 = 12, 1013 = X2
  443 ZBROJ GOLOVA (all goal totals in one block, empty specialValues)
                                            1364 = 2.5 Manje, 1415 = 2.5 Više
Market 443 holds every goal-total outcome ("2-3", "1 gol", ...), so a line is
taken from the outcome id, never from text or a line field. The overview list
carries only the over side of 1.5 and 3.5 and only the "DA" side of BTTS, so
those are not priced from it.

Home and away come from each competitor's ``type`` (1 = home, 2 = away): in
315 of 612 captured events the away competitor is listed first.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from engine import sports
from engine.deeplinks import build_event_url
from engine.market_registry import has_source_id, record_unmapped
from engine.structural_drift import observe
from engine.timeutil import aware_utc, utcnow
from models.schemas import Market, MarketType, Match, OddsValue
from scrapers.base import offload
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
from scrapers.wire_schemas import validate_formula_events, validate_formula_meta

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "formula"
BASE_URL = "https://www.formula.ba"
API_BASE = "https://sports-sm-distribution-api.de-2.nsoftcdn.com/api/v1"
META_API = f"{API_BASE}/meta"
EVENTS_API = f"{API_BASE}/events"
COMPANY_UUID = "95408b8e-1a6c-43ae-b32b-157848cc670a"
FOOTBALL_SPORT_ID = 18
# The feed's ``filter[from]`` is a Sarajevo wall-clock time. The adapter asks
# from one hour before the scan, so a clock difference never hides an upcoming
# game, and drops every event whose kickoff has already passed itself.
_TIMEZONE = "Europe/Sarajevo"
# E7: a refresh walks Sarajevo day windows (``filter[from]``/``filter[to]`` are
# parameters the scrape already sends) for this many days before giving up.
REFRESH_DAY_WINDOWS = 14

API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Origin": BASE_URL,
    "Referer": f"{BASE_URL}/",
}

_LANG = {
    "default": "hr", "events": "hr", "sport": "hr", "category": "hr",
    "tournament": "hr", "team": "hr", "market": "hr",
}
_META_LANG = {"default": "hr", "marketGroup": "hr", **{k: "hr" for k in _LANG if k != "default"}}

# outcomeId -> (market type, canonical label, the catalogue's own outcome name).
# The name is only a cross-check: an outcome whose text disagrees with its id
# is not trusted.
OUTCOMES: dict[int, tuple[MarketType, str, str]] = {
    6: (MarketType.MATCH_RESULT, "1", "1"),
    9: (MarketType.MATCH_RESULT, "X", "X"),
    12: (MarketType.MATCH_RESULT, "2", "2"),
    1004: (MarketType.DOUBLE_CHANCE, "1X", "1X"),
    1007: (MarketType.DOUBLE_CHANCE, "12", "12"),
    1013: (MarketType.DOUBLE_CHANCE, "X2", "X2"),
    1364: (MarketType.OVER_UNDER_2_5, "Under 2.5", "2.5 Manje"),
    1415: (MarketType.OVER_UNDER_2_5, "Over 2.5", "2.5 Više"),
}
_LINES: dict[MarketType, float] = {MarketType.OVER_UNDER_2_5: 2.5}

_registered_spec = spec_resolver(BOOKMAKER_ID)

# Fields the parser reads, per decoded level. The response's `_mapping` must
# name every one of them.
_REQUIRED_KEYS = {
    "event": ("id", "sportId", "categoryId", "tournamentId", "name", "active",
              "startsAt", "markets", "competitors", "rootEventId"),
    "market": ("id", "marketId", "active", "outcomes"),
    "outcome": ("id", "outcomeId", "active", "name", "odd"),
    "competitor": ("type", "name"),
}


def _compact(value: Any) -> str:
    """JSON without spaces, as the page sends its query parameters."""
    return json.dumps(value, separators=(",", ":"))


def _rows(value: Any) -> list[Any]:
    """A collection the feed serves either as a list or as an id-keyed object."""
    if isinstance(value, dict):
        return list(value.values())
    if isinstance(value, list):
        return value
    return []


def _decode(row: Any, mapping: dict[str, str]) -> dict[str, Any]:
    if not isinstance(row, dict):
        return {}
    return {name: row[short] for name, short in mapping.items() if short in row}


def decode_events(data: Any) -> list[dict[str, Any]]:
    """Expand the shortProps payload to full field names through ``_mapping``."""
    if not isinstance(data, dict):
        raise ScrapeError(ScrapeKind.SCHEMA_DRIFT, "formula events data is not an object")
    mapping = data.get("_mapping")
    if not isinstance(mapping, dict):
        raise ScrapeError(ScrapeKind.SCHEMA_DRIFT, "formula events response has no _mapping")
    for level, keys in _REQUIRED_KEYS.items():
        names = mapping.get(level)
        missing = [key for key in keys if not isinstance(names, dict) or key not in names]
        if missing:
            raise ScrapeError(
                ScrapeKind.SCHEMA_DRIFT,
                f"formula _mapping.{level} lacks {', '.join(missing)}",
            )
    ev_map, mk_map, oc_map, cp_map = (
        mapping["event"], mapping["market"], mapping["outcome"], mapping["competitor"]
    )
    raw_events = data.get("events")
    if not isinstance(raw_events, list):
        raise ScrapeError(ScrapeKind.SCHEMA_DRIFT, "formula events list is not an array")
    decoded: list[dict[str, Any]] = []
    for raw in raw_events:
        if not isinstance(raw, dict):
            raise ScrapeError(ScrapeKind.SCHEMA_DRIFT, "formula events list holds a non-object")
        event = _decode(raw, ev_map)
        markets = []
        for raw_market in _rows(event.get("markets")):
            market = _decode(raw_market, mk_map)
            market["outcomes"] = [_decode(o, oc_map) for o in _rows(market.get("outcomes"))]
            markets.append(market)
        event["markets"] = markets
        event["competitors"] = [_decode(c, cp_map) for c in _rows(event.get("competitors"))]
        decoded.append(event)
    return decoded


def parse_formula_markets(markets: list[dict[str, Any]], mode: str = "prematch") -> list[Market]:
    """Registry-validated markets out of one decoded event's ``markets``."""
    grouped: dict[tuple[str, MarketType], dict[str, tuple[float, str]]] = {}
    for market in markets:
        if not isinstance(market, dict) or market.get("active") not in (1, True):
            continue
        source_id = str(market.get("marketId") or "")
        if not source_id:
            continue
        if not has_source_id(BOOKMAKER_ID, mode, source_id):
            # A family the registry does not price is counted, never guessed.
            record_unmapped(BOOKMAKER_ID, source_id, mode=mode)
            continue
        outcomes = market.get("outcomes")
        if not isinstance(outcomes, list):
            # A missing or malformed outcome list prices nothing from this
            # market; it is never coerced into one.
            continue
        for outcome in outcomes:
            if not isinstance(outcome, dict) or outcome.get("active") not in (1, True):
                continue
            known = OUTCOMES.get(outcome.get("outcomeId"))  # type: ignore[arg-type]
            if known is None:
                continue
            market_type, label, name = known
            if str(outcome.get("name") or "").strip() != name:
                continue
            odd = outcome.get("odd")
            if isinstance(odd, bool) or not isinstance(odd, int | float) or odd < 1.01:
                continue
            legs = grouped.setdefault((source_id, market_type), {})
            if label in legs:
                # The same outcome twice in one block is not a price we can trust.
                legs[label] = (-1.0, "")
                continue
            legs[label] = (float(odd), str(outcome.get("id") or ""))

    out: list[Market] = []
    for (source_id, market_type), legs in grouped.items():
        spec = _registered_spec(mode, source_id, market_type, line=_LINES.get(market_type))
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


def _teams(competitors: list[dict[str, Any]]) -> tuple[str, str]:
    """Home and away by competitor ``type``; anything but one of each is refused."""
    by_type: dict[Any, list[str]] = {}
    for competitor in competitors:
        by_type.setdefault(competitor.get("type"), []).append(
            str(competitor.get("name") or "").strip()
        )
    home, away = by_type.get(1, []), by_type.get(2, [])
    if len(competitors) != 2 or len(home) != 1 or len(away) != 1:
        return "", ""
    return home[0], away[0]


def _plain_body(resp: Any, what: str) -> Any:
    """A fetched body's plain data for the parse worker: its bytes, never the response."""
    body = getattr(resp, "content", None)
    if isinstance(body, (bytes, bytearray)):
        return body
    try:
        return resp.json()
    except ValueError as exc:
        raise not_json_error(BOOKMAKER_ID, what, exc) from exc


def _payload(body: Any, what: str) -> Any:
    """Decode a plain body (bytes/str) in the worker; already-decoded data passes through."""
    if isinstance(body, (bytes, bytearray, str)):
        try:
            return loads_json(body)
        except ValueError as exc:
            raise not_json_error(BOOKMAKER_ID, what, exc) from exc
    return body


def _build_matches(
    events: list[dict[str, Any]],
    catalogue: dict[str, dict[str, dict[str, Any]]],
    scan_time: datetime | None = None,
) -> tuple[list[Match], str | None]:
    """Validated events as matches, plus the skip note (E3 worker thread)."""
    categories = catalogue.get("categories") or {}
    tournaments = catalogue.get("tournaments") or {}
    now = scan_time or utcnow()
    fetched_at = utcnow()
    skipped: Counter[str] = Counter()
    seen: set[str] = set()
    matches: list[Match] = []
    for event in events:
        if event.get("sportId") != FOOTBALL_SPORT_ID or event.get("active") not in (1, True):
            continue
        event_id = str(event.get("id") or "")
        if not event_id or event_id in seen:
            continue
        home, away = _teams(event.get("competitors") or [])
        if not home or not away:
            skipped["teams"] += 1
            continue
        tournament = tournaments.get(str(event.get("tournamentId")))
        category = categories.get(str(event.get("categoryId")))
        if tournament is None or category is None:
            # Fail closed: a listing without its league cannot be placed.
            skipped["catalogue"] += 1
            continue
        kickoff = parse_dt(event.get("startsAt"))
        if kickoff is not None and kickoff <= now:
            continue
        markets = parse_formula_markets(event.get("markets") or [])
        if not markets:
            continue
        seen.add(event_id)
        matches.append(Match(
            bookmaker=BOOKMAKER_ID,
            sport=sports.FOOTBALL,
            home_team=home,
            away_team=away,
            league=qualify_league(str(tournament.get("name") or ""),
                                  str(category.get("name") or "")),
            kickoff=kickoff,
            markets=markets,
            url=build_event_url(BOOKMAKER_ID, event_id, BASE_URL),
            match_code=str(event.get("displayId") or ""),
            event_id=event_id,
            betradar_id=betradar_id(event.get("rootEventId")),
            deep_link_verified=False,
            fetched_at=fetched_at,
        ))
    note: str | None = None
    if skipped:
        parts = []
        if skipped["catalogue"]:
            parts.append(f"{skipped['catalogue']} events missing from the meta catalogue")
        if skipped["teams"]:
            parts.append(f"{skipped['teams']} events without one home and one away competitor")
        note = "Formula: " + "; ".join(parts) + " (not priced)"
        logger.warning("[Formula] %s", note)
    return matches, note


def _window_ids(events_body: Any) -> set[str]:
    """The event ids in one events body (E7 worker thread).

    Decodes through the response's own ``_mapping`` exactly like a scrape, so
    a drifted shape raises here instead of reading as "event absent".
    """
    payload = _payload(events_body, "events response")
    data = payload.get("data") if isinstance(payload, dict) else None
    return {str(event.get("id")) for event in decode_events(data)}


def _decode_and_parse(
    meta_body: Any, events_body: Any, scan_time: datetime | None
) -> tuple[list[Match], str | None]:
    """Both bodies: JSON, fingerprint, wire schemas, matches (E3 worker thread)."""
    meta_payload = _payload(meta_body, "meta response")
    events_payload = _payload(events_body, "events response")
    observe(BOOKMAKER_ID, "meta", meta_payload)
    observe(BOOKMAKER_ID, "events", events_payload)
    catalogue = validate_formula_meta(meta_payload, book=BOOKMAKER_ID)
    events = validate_formula_events(decode_events(events_payload.get("data")
                                                   if isinstance(events_payload, dict) else None),
                                      book=BOOKMAKER_ID)
    return _build_matches(events, catalogue, scan_time)


class FormulaScraper:
    """Formula.ba football prematch from the NSoft sports-sm distribution API."""

    def __init__(self) -> None:
        self.headers = dict(API_HEADERS)
        self.last_scrape_note: str | None = None

    def _params(self, scan_time: datetime | None) -> tuple[dict[str, Any], dict[str, Any]]:
        now = scan_time or utcnow()
        # Naive UTC -> Sarajevo wall clock, one hour back (see _TIMEZONE).

        local = (now.replace(tzinfo=UTC) - timedelta(hours=1)).astimezone(ZoneInfo(_TIMEZONE))
        since = local.strftime("%Y-%m-%dT%H:%M:%S")
        meta = {
            "deliveryPlatformId": 3,
            "dataFormat": _compact({"default": "object", "events": "object", "markets": "object",
                 "marketGroups": "array"}),
            "language": _compact(_META_LANG),
            "timezone": _TIMEZONE, "company": "{}", "companyUuid": COMPANY_UUID,
            "filter[from]": since, "filter[to]": "", "dataStructure": "flat",
            "offerTemplate": "WEB_OVERVIEW",
        }
        events = {
            "deliveryPlatformId": 3,
            "dataFormat": _compact({"default": "object", "events": "array", "outcomes": "array"}),
            "language": _compact(_LANG),
            "timezone": _TIMEZONE, "company": "{}", "companyUuid": COMPANY_UUID,
            "filter[sportId]": FOOTBALL_SPORT_ID, "filter[from]": since,
            "sort": "categoryPosition,categoryName,tournamentPosition,tournamentName,startsAt",
            "offerTemplate": "WEB_OVERVIEW", "shortProps": 1,
        }
        return meta, events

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

        meta_params, event_params = self._params(scan_time)
        async with transport_client(BOOKMAKER_ID, "prematch") as client:
            meta_resp = await fetch_with_retry(
                client, META_API, params=meta_params, headers=self.headers
            )
            events_resp = await fetch_with_retry(
                client, EVENTS_API, params=event_params, headers=self.headers
            )
        # E3: decode, fingerprint, validate and parse off the event loop.
        matches, note = await offload(
            _decode_and_parse,
            _plain_body(meta_resp, "meta response"),
            _plain_body(events_resp, "events response"),
            scan_time,
        )
        if note is not None:
            self.last_scrape_note = note
        logger.info("[Formula] prematch: %d matches", len(matches))
        return matches

    def parse_events(
        self,
        events: list[dict[str, Any]],
        catalogue: dict[str, dict[str, dict[str, Any]]],
        scan_time: datetime | None = None,
    ) -> list[Match]:
        """Sync entry point (tests call it directly); the scrape uses the worker."""
        matches, note = _build_matches(events, catalogue, scan_time)
        if note is not None:
            self.last_scrape_note = note
        return matches

    async def refresh_events(
        self, event_ids: list[str], *, scan_time: datetime
    ) -> list[Match]:
        """Re-read just these events (E7): walk day windows after one meta read.

        The events endpoint has no proven id filter — ``filter[id]`` and
        ``filter[eventId]`` are silently ignored (measured 2026-12-11,
        ``docs/evidence/2026-12-11-event-recheck/formula/``) — so the refresh
        narrows the ``filter[from]`` window the scrape already sends to one
        Sarajevo day at a time (``filter[to]`` bounds it; the meta catalogue
        already carries ``filter[to]``) and stops at the first day holding
        every requested event. The meta read is the scrape's own, unscoped:
        a listing without its league cannot be placed, so the catalogue is
        never narrowed. Same params, headers, decode and parser as
        ``scrape()``; identity comes from the payload. Any request or schema
        failure raises ``ScrapeError``; an event no window holds, or the
        parser cannot price, raises ``PARSE_ERROR`` — never cached odds.
        """
        self.last_scrape_note = None
        ids = [str(event_id) for event_id in event_ids if str(event_id)]
        if not ids:
            return []
        wanted = set(ids)
        meta_params, event_params = self._params(scan_time)
        # Sarajevo day boundaries, aligned with the scrape's ``since`` above.
        local = (aware_utc(scan_time) - timedelta(hours=1)).astimezone(ZoneInfo(_TIMEZONE))
        day0 = local.replace(hour=0, minute=0, second=0, microsecond=0)

        matches: list[Match] = []
        async with transport_client(BOOKMAKER_ID, "prematch") as client:
            meta_resp = await fetch_with_retry(
                client, META_API, params=meta_params, headers=self.headers
            )
            meta_body = _plain_body(meta_resp, "meta response")
            for day in range(REFRESH_DAY_WINDOWS):
                window_from = day0 + timedelta(days=day)
                window_params = {
                    **event_params,
                    "filter[from]": window_from.strftime("%Y-%m-%dT%H:%M:%S"),
                    "filter[to]": (window_from + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S"),
                }
                events_resp = await fetch_with_retry(
                    client, EVENTS_API, params=window_params, headers=self.headers
                )
                events_body = _plain_body(events_resp, "events response")
                present = await offload(_window_ids, events_body)
                if not wanted <= present:
                    continue
                window_matches, note = await offload(
                    _decode_and_parse, meta_body, events_body, scan_time
                )
                if note is not None:
                    self.last_scrape_note = note
                matches = [m for m in window_matches if m.event_id in wanted]
                break
        missing = [event_id for event_id in ids if event_id not in {m.event_id for m in matches}]
        if missing:
            raise ScrapeError(
                ScrapeKind.PARSE_ERROR,
                f"formula refresh: event(s) {missing} not priced in the scoped windows",
            )
        logger.info("[Formula] %d of %d events refreshed", len(matches), len(ids))
        return matches

    async def scrape(
        self,
        *,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        return await self.fetch_and_parse(scan_time=scan_time, sports_wanted=sports_wanted)
