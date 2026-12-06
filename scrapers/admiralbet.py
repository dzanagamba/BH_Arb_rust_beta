"""
Admiralbet Scraper — admiralbet.ba

Direct HTTP against the NSoft offer API (SR12-6: the endpoint answers plain
HTTP, so the shared browser session is no longer needed).

API: GET bihoffer.admiralbet.ba/api/offer/getwebevents?sportId=1&isLive=...
"""

import logging
from datetime import datetime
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
    nsoft_event_window,
    nsoft_offered,
    parse_dt,
    parse_nsoft_bets,
    parse_nsoft_half_totals,
    parse_nsoft_live_bets,
    prefixed_betradar_id,
    qualify_league,
    response_json,
)
from scrapers.cost import note_parse_skip
from scrapers.errors import ScrapeError, classify_exception
from scrapers.retry import fetch_with_retry
from scrapers.transport import policy_for, transport_client
from scrapers.wire_schemas import validate_response

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "admiralbet"
BASE_URL = "https://www.admiralbet.ba"
API_DOMAIN = "https://bihoffer.admiralbet.ba"

SPORT_MAP: dict[int, str] = {
    1: "football",
    2: "basketball",
    3: "tennis",
    4: "ice_hockey",
}

# Bet type ID mapping — VERIFIED against the live Admiralbet catalog (2026-08):
#   - 135/1639: 1X2 (Admiralbet serves 1X2 as 1639, MDShop as 135)
#   - 152: Double Chance, 151: BTTS, 137/138: O/U goals (threshold in sBV)
#   - 136 is "Ide dalje" — the 2-way ADVANCE/qualification market that appears
#     ONLY on knockout games. It must NEVER be treated as 1X2 or DC.
#   - 148/149 (HT/2nd-half 1X2), 140 (HT/FT), 153/154/166/174 (DNB/handicap/
#     combos), 161/162 (team totals) are excluded. 143/144 (first/second-half
#     totals) are read by parse_nsoft_half_totals (2026-11-28).
# Parsing delegates to parse_nsoft_bets(), which additionally enforces strict
# outcome label sets per market type (defense-in-depth against misclassification).


def _parse_teams(event: dict) -> tuple[str, str]:
    # Try various team name fields
    home = event.get("home", event.get("homeTeam", event.get("homeName", "")))
    away = event.get("guest", event.get("awayTeam", event.get("awayName", "")))
    if isinstance(home, dict):
        home = home.get("name", "")
    if isinstance(away, dict):
        away = away.get("name", "")
    if isinstance(home, str) and isinstance(away, str) and home and away:
        return home.strip(), away.strip()
    # Fall back to event name
    name = event.get("name", "")
    if isinstance(name, str) and " - " in name:
        parts = name.split(" - ", 1)
        return parts[0].strip(), parts[1].strip()
    return "", ""


def _league_name(event: dict) -> str:
    """Admiralbet names competitions without the country, so it is prefixed."""
    competition = str(event.get("competitionName") or event.get("leagueName") or "")
    return qualify_league(competition, str(event.get("regionName") or ""))


def _parse_bets(
    bets: list,
    live: bool = False,
    source_context: dict[str, str] | None = None,
    sport: str = "football",
) -> list[Market]:
    if live:
        # Live feed uses the NSoft live bet type ID space (6/18/42/995/22/28).
        return parse_nsoft_live_bets(
            bets, bookmaker=BOOKMAKER_ID, source_context=source_context
        )
    # The registry carries Admiralbet's bookmaker-specific prematch IDs.
    markets = parse_nsoft_bets(
        bets,
        bookmaker=BOOKMAKER_ID,
        mode="prematch",
        source_context=source_context,
        sport=sport,
    )
    if sport == "football":
        markets += parse_nsoft_half_totals(bets, source_context)
    return markets



def _decoded_events(resp: Any, sport_id: Any, live: bool) -> list:
    """Decode one sport's response body, then check it (SR11-2 thread)."""
    try:
        data = response_json(resp)
    except ValueError as exc:
        raise not_json_error(BOOKMAKER_ID, "response", exc) from exc
    return _checked_events(data, sport_id, live)


def _checked_events(data: Any, sport_id: Any, live: bool) -> list:
    """Fingerprint and validate one sport's payload; its events (SR11-2 thread)."""
    # SR4-4: alert on a raw-shape change outside the modelled fields; alert
    # only, the payload is untouched.
    observe(
        BOOKMAKER_ID,
        f"{'live' if live else 'prematch'}:events:{sport_id}",
        data,
    )
    # SR4-3c: Admiralbet serves the same NSoft envelope as MDShop, so it reuses
    # the NSoft models. The adapter's historical bare-list form is wrapped so
    # the same schema applies; a non-JSON body or a drifted row is schema drift.
    if isinstance(data, list):
        envelope: dict = {"events": data}
    else:
        envelope = data
    validate_response(envelope, book=BOOKMAKER_ID)
    events = envelope.get("events", []) if isinstance(envelope, dict) else []
    return events if isinstance(events, list) else []


def _event_sport(ev: dict, requested: str | None) -> str | None:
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


def _parse_responses(responses: list[tuple[str, list]], live: bool) -> list[Match]:
    """Build the matches from each requested sport's events (SR11-2 thread).

    ``responses`` pairs every response's events with the sport it was
    requested for, so an event is checked against its own request.
    """
    seen: set[str] = set()
    matches: list[Match] = []
    for requested, events in responses:
        matches.extend(_parse_events(events, live, requested=requested, seen=seen))
    total = sum(len(events) for _sport, events in responses)
    logger.info(f"[Admiralbet] {len(matches)} {'live' if live else 'prematch'} matches from {total} raw events")
    return matches


def _parse_events(
    all_raw_events: list,
    live: bool,
    *,
    requested: str | None = None,
    seen: set[str] | None = None,
) -> list[Match]:
    """Build the matches from raw events (SR11-2 worker thread).

    ``requested`` is the sport the response was requested for; an event whose
    ``sportId`` is missing, unknown or different is dropped and counted as a
    parse skip.
    """
    # Parse events into Match objects
    seen = set() if seen is None else seen
    matches: list[Match] = []
    for ev in all_raw_events:
        if not isinstance(ev, dict) or not nsoft_offered(ev):
            continue
        sport_name = _event_sport(ev, requested)
        if sport_name is None:
            logger.debug(
                "[Admiralbet] event %s dropped: sportId %r is not the requested %s",
                ev.get("id"), ev.get("sportId"), requested,
            )
            note_parse_skip()
            continue
        if live:
            # Skip simulated-reality events ("SRL ...") — not real matches
            name_l = str(ev.get("name", "")).lower()
            comp_l = str(ev.get("competitionName") or "").lower()
            if "srl" in name_l or "srl" in comp_l or "simul" in comp_l or "virtual" in comp_l:
                continue
        home, away = _parse_teams(ev)
        if not home or not away:
            continue
        mid = str(ev.get("id", ev.get("eventId", "")))
        # Prefer the event ID for dedup — team-name pairs drop 2nd meetings of the same teams
        code = mid if mid else f"{home}|{away}"
        if code in seen:
            continue
        seen.add(code)
        league = _league_name(ev)
        kickoff = parse_dt(ev.get("dateTime") or ev.get("dateFrom") or ev.get("kickoff"))
        source_context = {
            "sport_id": str(ev.get("sportId") or ""),
            "region_id": str(ev.get("regionId") or ""),
            "region_name": str(ev.get("regionName") or ""),
            "competition_id": str(ev.get("competitionId") or ""),
            "competition_name": str(ev.get("competitionName") or ""),
            "event_id": mid,
            "event_name": str(ev.get("name") or ""),
        }
        markets = _parse_bets(
            ev.get("bets", []), live=live, source_context=source_context,
            sport=sport_name,
        )
        if not markets:
            continue
        matches.append(Match(
            bookmaker=BOOKMAKER_ID, sport=sport_name, home_team=home, away_team=away,
            league=league, kickoff=kickoff, markets=markets,
            url=build_event_url("admiralbet", mid, BASE_URL, live=live), match_code=mid,
            event_id=mid, source_context=source_context, deep_link_verified=False,
            betradar_id=betradar_id(
                ev.get("betRadarEventId"), prefixed_betradar_id(ev.get("externalEventId"))
            ),
            is_live=live,
            fetched_at=utcnow(),
        ))
    return matches

class AdmiralbetScraper:
    """Admiralbet — direct HTTP against the NSoft offer API (SR12-6)."""

    async def fetch_and_parse(
        self,
        live: bool = False,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        wanted = (
            {sports.FOOTBALL}
            if sports_wanted is None
            else {sports.normalize_sport(value) or value for value in sports_wanted}
        )
        mode = "live" if live else "prematch"
        # Each response's events with the sport that request asked for.
        responses: list[tuple[str, list]] = []
        try:
            # Fetch each requested sport over plain HTTP. Live looks back 12h:
            # NSoft filters by kickoff, so a window starting at now drops every
            # game already in play. See `scrapers.common.nsoft_event_window`.
            now_aware = aware_utc(scan_time)
            window_from, window_to = nsoft_event_window(now_aware, live)
            date_from = window_from.strftime("%Y-%m-%dT%H:%M:%S.000")
            date_to = window_to.strftime("%Y-%m-%dT%H:%M:%S.000")

            async with transport_client(BOOKMAKER_ID, mode) as client:
                for sport_id, sport_name in SPORT_MAP.items():
                    if sport_name not in wanted:
                        continue
                    url = (
                        f"{API_DOMAIN}/api/offer/getwebevents"
                        f"?sportId={sport_id}&isLive={'true' if live else 'false'}"
                        f"&dateFrom={date_from}&dateTo={date_to}"
                        f"&eventMappingTypes=1,2,3,4,5"
                    )
                    resp = await fetch_with_retry(
                        client,
                        url,
                        headers={
                            "Accept": "application/utf8+json, application/json;q=0.9, text/plain;q=0.8, */*;q=0.7",
                            "language": "bs-Latn",
                            "officeid": "2037",
                            "Referer": f"{BASE_URL}/sport-prematch?sport=Fudbal",
                        },
                        policy=policy_for(BOOKMAKER_ID, mode),
                    )
                    # SR11-2: the decode (the football body is ~31.5 MB), the
                    # fingerprint and the NSoft schema walk are pure CPU, so
                    # they run off the event loop.
                    responses.append((
                        sport_name,
                        await offload(_decoded_events, resp, sport_id, live),
                    ))
        except ScrapeError:
            raise
        except Exception as e:
            # SR10-4: a failed sport fails the book. Logging and returning the
            # sports already read published a partial offer as a successful
            # scrape.
            raise ScrapeError(
                classify_exception(e), f"admiralbet events fetch failed: {e}"
            ) from e

        # SR11-2: parse in a worker thread; the transport client is closed.
        return await offload(_parse_responses, responses, live)

    async def scrape(
        self,
        live: bool = False,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        return await self.fetch_and_parse(
            live=live, scan_time=scan_time, sports_wanted=sports_wanted
        )
