"""The NSoft ``getwebevents`` offer API, shared by MDShop and Admiralbet (F4).

Both books serve the same NSoft envelope (``{"events": [...]}`` with each
event's ``bets[]``), so the request window, the decode and schema check, the
market parse and the ``Match`` they build are one path here. What differs per
book is data in its :class:`NSoftFeed`: the host and headers, how the request
URL spells its timestamps and mapping types, and how an event names its teams,
league and kickoff.

The adapters keep the request itself (``fetch_with_retry`` in their own
module), so a test that patches a book's fetch still intercepts every request.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from engine import sports
from engine.deeplinks import build_event_url
from engine.structural_drift import observe
from engine.timeutil import aware_utc, utcnow
from models.schemas import Market, Match
from scrapers.base import offload
from scrapers.common import (
    betradar_id,
    not_json_error,
    nsoft_offered,
    parse_nsoft_bets,
    parse_nsoft_half_totals,
    prefixed_betradar_id,
    response_json,
)
from scrapers.cost import note_parse_skip
from scrapers.errors import ScrapeError, ScrapeKind, classify_exception
from scrapers.transport import transport_client
from scrapers.wire_schemas import validate_response

logger = logging.getLogger(__name__)

# Football only (2026-12-11): an event carrying any other sportId is never
# requested, and a feed that checks the event's own sportId drops it.
SPORT_MAP: dict[int, str] = {
    1: "football",
}

# How far ahead the prematch window reaches. NSoft filters ``getwebevents`` by
# kickoff against ``dateFrom``/``dateTo``.
NSOFT_PREMATCH_HORIZON = timedelta(days=14)

# E7: a refresh walks one-day ``dateFrom``/``dateTo`` windows — the parameters
# the scrape already sends — for this many days before giving up.
REFRESH_DAY_WINDOWS = 14


def nsoft_event_window(now: datetime) -> tuple[datetime, datetime]:
    """The (dateFrom, dateTo) window of a prematch getwebevents request."""
    return now, now + NSOFT_PREMATCH_HORIZON


@dataclass(frozen=True)
class NSoftFeed:
    """One book's NSoft offer: where to ask and how its events read."""

    book: str
    api_url: str
    #: The site the event links point at (``engine.deeplinks``).
    site_url: str
    headers: Mapping[str, str]
    #: ``strftime`` pattern of ``dateFrom``/``dateTo``; a trailing ``%f`` is
    #: cut to milliseconds.
    stamp: str
    #: The ``eventMappingTypes`` part of the query, as the book's site sends it.
    mapping_types: str
    #: ``(home, away)``; ``("", "")`` drops the event.
    teams: Callable[[dict], tuple[str, str]]
    league: Callable[[dict, str], str]
    kickoff: Callable[[dict], datetime | None]
    #: Drop an event whose own ``sportId`` is missing or not the requested one.
    check_sport: bool = False
    #: Accept a bare event list as the envelope (Admiralbet's historical form).
    bare_list: bool = False

    def events_url(self, sport_id: int, date_from: datetime, date_to: datetime) -> str:
        return (
            f"{self.api_url}?sportId={sport_id}&isLive=false"
            f"&dateFrom={_stamp(date_from, self.stamp)}&dateTo={_stamp(date_to, self.stamp)}"
            f"&{self.mapping_types}"
        )


def _stamp(value: datetime, pattern: str) -> str:
    text = value.strftime(pattern)
    return text[:-3] if pattern.endswith("%f") else text


def wanted_sports(sports_wanted: tuple[str, ...] | list[str] | None) -> set[str]:
    """The canonical sports a scan asked for; football when it named none."""
    if sports_wanted is None:
        return {sports.FOOTBALL}
    return {sports.normalize_sport(value) or value for value in sports_wanted}


def decode_events(response: Any, feed: NSoftFeed, sport_id: int) -> list:
    """One sport's response: JSON, fingerprint, schema; its events (SR11-2 thread).

    SR4-3: the raw payload is validated before any parser can coerce it, so a
    renamed price field or a string price is schema drift and the book drops
    out as a whole. SR4-4: the fingerprint only alerts; it never changes the
    payload.
    """
    try:
        data = response_json(response)
    except ValueError as exc:
        raise not_json_error(feed.book, "response", exc) from exc
    observe(feed.book, f"prematch:events:{sport_id}", data)
    envelope = {"events": data} if feed.bare_list and isinstance(data, list) else data
    validate_response(envelope, book=feed.book)
    events = envelope.get("events", []) if isinstance(envelope, dict) else []
    return events if isinstance(events, list) else []


FetchFn = Callable[..., Awaitable[Any]]


async def fetch_events(
    feed: NSoftFeed,
    fetch: FetchFn,
    scan_time: datetime | None,
    sports_wanted: tuple[str, ...] | list[str] | None,
) -> list[tuple[str, list]]:
    """Each requested sport's validated events, paired with that sport.

    ``fetch`` is the adapter's own ``fetch_with_retry``. ``scan_time`` (naive
    UTC) is the scan's single wall clock; ``None`` means now. M10-16/SR10-4: a
    failed sport fails the book; publishing the other sports would read a
    partial offer as a successful scrape.
    """
    wanted = wanted_sports(sports_wanted)
    date_from, date_to = nsoft_event_window(aware_utc(scan_time))
    responses: list[tuple[str, list]] = []
    async with transport_client(feed.book, "prematch") as client:
        for sport_id, sport_name in SPORT_MAP.items():
            if sport_name not in wanted:
                continue
            url = feed.events_url(sport_id, date_from, date_to)
            try:
                response = await fetch(client, url, headers=dict(feed.headers))
                # SR11-2: the decode (the football body is ~31.5 MB), the
                # fingerprint and the schema walk run off the event loop.
                events = await offload(decode_events, response, feed, sport_id)
            except ScrapeError:
                raise
            except Exception as exc:
                raise ScrapeError(
                    classify_exception(exc),
                    f"{feed.book} {sport_name} events fetch failed: {exc}",
                ) from exc
            responses.append((sport_name, events))
    return responses


def event_sport(ev: dict, requested: str | None) -> str | None:
    """The event's sport from its own ``sportId``, or ``None`` to drop it.

    Sport is a hard identity gate, so it is never guessed: a missing or
    unknown ``sportId`` is dropped, and so is one that disagrees with the sport
    the request asked for (``requested``; ``None`` when the caller has no
    request to compare against).
    """
    raw = ev.get("sportId")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        sport = SPORT_MAP.get(int(raw))
    except (TypeError, ValueError):
        return None
    if sport is None or (requested is not None and sport != requested):
        return None
    return sport


def source_context(ev: dict, event_id: str) -> dict[str, str]:
    """The provenance an NSoft listing and each of its markets carry."""
    return {
        "sport_id": str(ev.get("sportId") or ""),
        "region_id": str(ev.get("regionId") or ""),
        "region_name": str(ev.get("regionName") or ""),
        "competition_id": str(ev.get("competitionId") or ""),
        "competition_name": str(ev.get("competitionName") or ""),
        "event_id": event_id,
        "event_name": str(ev.get("name") or ""),
    }


def parse_bets(
    bets: list, book: str, context: dict[str, str] | None = None
) -> list[Market]:
    """An event's prematch markets: the registry's ids, then the half totals."""
    markets = parse_nsoft_bets(
        bets, bookmaker=book, mode="prematch", source_context=context
    )
    markets += parse_nsoft_half_totals(bets, context)
    return markets


def event_to_match(
    ev: Any,
    feed: NSoftFeed,
    sport: str,
    seen: set[str],
) -> Match | None:
    """One NSoft event as a ``Match``, or ``None`` when it cannot be priced.

    ``seen`` is shared across the scan's sports, so an event served twice is
    published once. The event id is the dedup key: a team-name pair would drop
    a second meeting of the same teams.
    """
    if not isinstance(ev, dict) or not nsoft_offered(ev):
        return None
    if feed.check_sport:
        checked = event_sport(ev, sport)
        if checked is None:
            logger.debug(
                "[%s] event %s dropped: sportId %r is not the requested %s",
                feed.book, ev.get("id"), ev.get("sportId"), sport,
            )
            note_parse_skip()
            return None
    home, away = feed.teams(ev)
    if not home or not away:
        return None
    event_id = str(ev.get("id", ev.get("eventId", "")))
    code = event_id if event_id else f"{home}|{away}"
    if code in seen:
        return None
    seen.add(code)
    context = source_context(ev, event_id)
    markets = parse_bets(ev.get("bets", []), feed.book, context)
    if not markets:
        return None
    return Match(
        bookmaker=feed.book,
        sport=sport,
        home_team=home,
        away_team=away,
        league=feed.league(ev, sport),
        kickoff=feed.kickoff(ev),
        markets=markets,
        url=build_event_url(feed.book, event_id, feed.site_url),
        match_code=event_id,
        event_id=event_id,
        betradar_id=betradar_id(
            ev.get("betRadarEventId"), prefixed_betradar_id(ev.get("externalEventId"))
        ),
        source_context=context,
        deep_link_verified=False,
        fetched_at=utcnow(),
    )


async def refresh_events(
    feed: NSoftFeed,
    fetch: FetchFn,
    event_ids: list[str],
    scan_time: datetime | None,
) -> list[Match]:
    """Re-read just these events (E7): walk day windows to them.

    ``getwebevents`` has no proven id filter — ``eventId``/``id``/``eventIds``
    are silently ignored (measured 2026-12-11 for MDShop, and Admiralbet
    serves the same vendor API; ``docs/evidence/2026-12-11-event-recheck/``)
    — so the refresh narrows the ``dateFrom``/``dateTo`` window the scrape
    already sends to one day at a time and stops at the day holding every
    requested event: one request for a same-day leg instead of the whole
    fourteen-day offer. Same URL builder, headers, decode and parser as
    ``fetch_events``/``parse_responses``; identity comes from the payload.
    A failed request raises its ``ScrapeError``; an event no window holds,
    or the parser cannot price, raises ``PARSE_ERROR`` — never cached odds.
    """
    ids = [str(event_id) for event_id in event_ids if str(event_id)]
    if not ids:
        return []
    wanted = set(ids)
    football_id = next(sid for sid, name in SPORT_MAP.items() if name == sports.FOOTBALL)
    now = aware_utc(scan_time).replace(tzinfo=None)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)

    matches: list[Match] = []
    priced: set[str] = set()
    async with transport_client(feed.book, "prematch") as client:
        for day in range(REFRESH_DAY_WINDOWS):
            date_from = day0 + timedelta(days=day)
            url = feed.events_url(football_id, date_from, date_from + timedelta(days=1))
            try:
                response = await fetch(client, url, headers=dict(feed.headers))
                events = await offload(decode_events, response, feed, football_id)
            except ScrapeError:
                raise
            except Exception as exc:
                raise ScrapeError(
                    classify_exception(exc),
                    f"{feed.book} refresh fetch failed: {exc}",
                ) from exc
            hit = [
                event for event in events
                if isinstance(event, dict)
                and str(event.get("id", event.get("eventId", ""))) in wanted
            ]
            if not hit:
                continue
            window_matches = await offload(
                parse_responses, [(sports.FOOTBALL, hit)], feed
            )
            for match in window_matches:
                if match.event_id in wanted and match.event_id not in priced:
                    priced.add(match.event_id)
                    matches.append(match)
            if wanted <= priced:
                break

    missing = [event_id for event_id in ids if event_id not in priced]
    if missing:
        raise ScrapeError(
            ScrapeKind.PARSE_ERROR,
            f"{feed.book} refresh: event(s) {missing} not priced in the scoped windows",
        )
    logger.info("[%s] %d of %d events refreshed", feed.book, len(matches), len(ids))
    return matches


def parse_responses(
    responses: list[tuple[str, list]],
    feed: NSoftFeed,
) -> list[Match]:
    """Every requested sport's events as matches (SR11-2 worker thread).

    An event that raises is skipped and counted (``note_parse_skip``), never
    allowed to drop the rest of the offer.
    """
    seen: set[str] = set()
    matches: list[Match] = []
    for sport, events in responses:
        for ev in events:
            try:
                match = event_to_match(ev, feed, sport, seen)
            except Exception as exc:
                logger.debug("[%s] Parse error: %s", feed.book, exc)
                note_parse_skip()
                continue
            if match is not None:
                matches.append(match)
    total = sum(len(events) for _sport, events in responses)
    logger.info("[%s] %d prematch matches from %d raw events", feed.book, len(matches), total)
    return matches


__all__ = [
    "NSOFT_PREMATCH_HORIZON",
    "REFRESH_DAY_WINDOWS",
    "SPORT_MAP",
    "NSoftFeed",
    "decode_events",
    "event_sport",
    "event_to_match",
    "fetch_events",
    "nsoft_event_window",
    "parse_bets",
    "parse_responses",
    "refresh_events",
    "source_context",
    "wanted_sports",
]
