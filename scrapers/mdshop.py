"""
MDShop Scraper — mdshop.ba (Direct HTTP API)

Uses NSoft's getwebevents API endpoint directly via httpx — no browser needed.
Much faster and more reliable than Playwright-based interception.

Endpoint: GET /api/offer/getwebevents
Parameters: sportId, isLive, dateFrom, dateTo, eventMappingTypes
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
    parse_teams_from_name,
    prefixed_betradar_id,
    response_json,
)
from scrapers.cost import note_parse_skip
from scrapers.errors import ScrapeError, classify_exception
from scrapers.retry import fetch_with_retry
from scrapers.transport import transport_client
from scrapers.wire_schemas import validate_response

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "mdshop"

SPORT_MAP: dict[int, str] = {
    1: "football",
    2: "basketball",
    3: "tennis",
    4: "ice_hockey",
}

API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/utf8+json, application/json;q=0.9, text/plain;q=0.8, */*;q=0.7",
    "Accept-Encoding": "gzip, deflate",
    "language": "sr-Latn",
    "officeid": "1678",
    "referer": "https://www.mdshop.ba/",
    "Content-Type": "application/json",
}

BASE_API = "https://mdoffer.mdshop.ba/api/offer/getwebevents"

# NSoft bet type mapping — VERIFIED against the live MDShop catalog (2026-08):
# 135=1X2, 152=Double Chance, 151=BTTS, 137/138=O/U goals (threshold in sbv).
# 136 ("Ide dalje" advance market, knockout games only), 148/149 (half-time
# 1X2s), 140 (HT/FT), 153/154/166/174 (DNB/handicap/combos) and the half-total
# variants 143/144/161/162 are deliberately excluded. Parsing delegates to
# parse_nsoft_bets(), which also enforces strict outcome label sets.


def _parse_teams_from_name(event_name: str) -> tuple[str, str]:
    return parse_teams_from_name(event_name)


class MDShopScraper:
    """
    MDShop scraper using direct HTTP API calls.
    No Playwright needed — fast and reliable.
    """

    def __init__(self) -> None:
        self.base_url = BASE_API
        self.headers = dict(API_HEADERS)

    async def fetch_and_parse(
        self,
        live: bool = False,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        """
        Fetch events for the requested sports and parse into Match objects.
        `live=True` fetches the in-play feed, which uses a different bet type
        ID space handled by parse_nsoft_live_bets(), and a backward-looking
        window (see `scrapers.common.nsoft_event_window`).
        `scan_time` (naive UTC) is the single wall-clock for this scan — passed from
        server/api.py:run_scan. When None, falls back to now for standalone/test usage.
        """
        wanted = (
            {sports.FOOTBALL}
            if sports_wanted is None
            else {sports.normalize_sport(value) or value for value in sports_wanted}
        )
        now_aware = aware_utc(scan_time)
        # Live looks back 12h: NSoft filters by kickoff, so a window starting at
        # now drops every game already in play. See `nsoft_event_window`.
        date_from, date_to = nsoft_event_window(now_aware, live)
        now_str = date_from.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
        future_str = date_to.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]

        all_matches: list[Match] = []
        seen_codes: set[tuple] = set()  # (home, away, sport)

        async with transport_client(
            BOOKMAKER_ID, "live" if live else "prematch"
        ) as client:
            for sport_id, sport_name in SPORT_MAP.items():
                if sport_name not in wanted:
                    continue
                url = (
                    f"{self.base_url}?sportId={sport_id}&isLive={'true' if live else 'false'}"
                    f"&dateFrom={now_str}&dateTo={future_str}"
                    f"&eventMappingTypes=1&eventMappingTypes=2"
                    f"&eventMappingTypes=3&eventMappingTypes=4&eventMappingTypes=5"
                )
                try:
                    response = await fetch_with_retry(client, url, headers=self.headers)
                    # SR11-2: decode, fingerprint, validate and parse off the
                    # event loop; the request above stays on it.
                    all_matches.extend(
                        await offload(
                            self._parse_sport,
                            response,
                            sport_id,
                            sport_name,
                            seen_codes,
                            live,
                        )
                    )
                except ScrapeError:
                    raise
                except Exception as e:
                    # M10-16 (the SR10-4 rule Admiralbet already follows): a
                    # failed sport fails the book. Logging and continuing
                    # published the other sports as a successful scrape.
                    raise ScrapeError(
                        classify_exception(e),
                        f"mdshop {sport_name} fetch failed: {e}",
                    ) from e

        logger.info(f"[MDShop] Total {'live' if live else 'prematch'}: {len(all_matches)} matches")
        return all_matches

    def _parse_sport(
        self,
        response: Any,
        sport_id: Any,
        sport_name: str,
        seen_codes: set,
        live: bool,
    ) -> list[Match]:
        """One sport's events response, validated and parsed (worker thread, SR11-2)."""
        matches: list[Match] = []
        # SR4-3: validate the raw wire payload before any parser can
        # coerce it. A renamed price field or a string price is
        # schema drift, and the book drops out as a whole.
        try:
            data = response_json(response)
        except ValueError as exc:
            raise not_json_error(BOOKMAKER_ID, "response", exc) from exc
        # SR4-4: alert if the raw shape moves outside the fields
        # the schema models. Alert only; never changes the payload.
        observe(
            BOOKMAKER_ID,
            f"{'live' if live else 'prematch'}:events:{sport_id}",
            data,
        )
        validate_response(data, book=BOOKMAKER_ID)
        events = data.get("events", [])
        if not events:
            return []

        logger.info(
            f"[MDShop] {sport_name} {'live' if live else 'prematch'}: {len(events)} events"
        )

        for ev in events:
            try:
                match = self._parse_event(ev, sport_name, seen_codes, live=live)
                if match:
                    matches.append(match)
            except Exception as e:
                logger.debug(f"[MDShop] Parse error: {e}")
                note_parse_skip()
                continue
        return matches

    def _parse_event(
        self, ev: dict, sport_name: str, seen_codes: set, live: bool = False
    ) -> Match | None:
        """Parse a single API event dictionary into a Match."""
        event_name = ev.get("name", "")
        if " - " not in event_name or not nsoft_offered(ev):
            return None

        if live:
            # Skip simulated-reality events ("SRL ...") — not real matches
            name_l = event_name.lower()
            comp_l = str(ev.get("competitionName") or "").lower()
            if "srl" in name_l or "srl" in comp_l or "simul" in comp_l or "virtual" in comp_l:
                return None

        home, away = _parse_teams_from_name(event_name)
        if not home or not away:
            return None

        # Prefer the event ID for dedup — team-name pairs drop 2nd meetings of the same teams
        event_id = str(ev.get("id", ""))
        code = event_id if event_id else (home, away, sport_name)
        if code in seen_codes:
            return None
        seen_codes.add(code)

        kickoff = parse_dt(ev.get("dateTime"))

        source_context = {
            "sport_id": str(ev.get("sportId") or ""),
            "region_id": str(ev.get("regionId") or ""),
            "region_name": str(ev.get("regionName") or ""),
            "competition_id": str(ev.get("competitionId") or ""),
            "competition_name": str(ev.get("competitionName") or ""),
            "event_id": event_id,
            "event_name": event_name,
        }
        markets = self._parse_bets(
            ev.get("bets", []), live=live, source_context=source_context,
            sport=sport_name,
        )
        if not markets:
            return None

        league_name = str(
            ev.get("competitionName") or ev.get("regionName") or ev.get("groupName") or ev.get("categoryName") or sports.display_name(sport_name)
        )

        return Match(
            bookmaker=BOOKMAKER_ID,
            sport=sport_name,
            home_team=home,
            away_team=away,
            league=league_name,
            kickoff=kickoff,
            markets=markets,
            url=build_event_url("mdshop", event_id, "https://www.mdshop.ba", live=live),
            match_code=event_id,
            event_id=event_id,
            betradar_id=betradar_id(
                ev.get("betRadarEventId"), prefixed_betradar_id(ev.get("externalEventId"))
            ),
            source_context=source_context,
            deep_link_verified=False,
            is_live=live,
            fetched_at=utcnow(),
        )

    def _parse_bets(
        self,
        bets: list,
        live: bool = False,
        source_context: dict[str, str] | None = None,
        sport: str = "football",
    ) -> list[Market]:
        """Parse bet objects into Market list (validated NSoft parser)."""
        if live:
            return parse_nsoft_live_bets(
                bets, bookmaker=BOOKMAKER_ID, source_context=source_context
            )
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

    async def scrape(
        self,
        live: bool = False,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        """
        Wrapper method compatible with our existing scraper interface.
        """
        return await self.fetch_and_parse(
            live=live, scan_time=scan_time, sports_wanted=sports_wanted
        )
