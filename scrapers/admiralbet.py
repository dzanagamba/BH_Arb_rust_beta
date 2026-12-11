"""
Admiralbet Scraper — admiralbet.ba

Direct HTTP against the NSoft offer API (SR12-6: the endpoint answers plain
HTTP, so the shared browser session is no longer needed), through the NSoft
path it shares with MDShop (``scrapers.nsoft``).

API: GET bihoffer.admiralbet.ba/api/offer/getwebevents?sportId=1&isLive=false
"""

import logging
from datetime import datetime

from models.schemas import Match
from scrapers import nsoft
from scrapers.base import offload
from scrapers.common import parse_dt, qualify_league
from scrapers.retry import fetch_with_retry

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "admiralbet"
BASE_URL = "https://www.admiralbet.ba"
API_DOMAIN = "https://bihoffer.admiralbet.ba"

API_HEADERS = {
    "Accept": "application/utf8+json, application/json;q=0.9, text/plain;q=0.8, */*;q=0.7",
    "language": "bs-Latn",
    "officeid": "2037",
    "Referer": f"{BASE_URL}/sport-prematch?sport=Fudbal",
}

# Bet type ID mapping — VERIFIED against the Admiralbet catalog (2026-08):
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


def _league_name(event: dict, _sport: str = "") -> str:
    """Admiralbet names competitions without the country, so it is prefixed."""
    competition = str(event.get("competitionName") or event.get("leagueName") or "")
    return qualify_league(competition, str(event.get("regionName") or ""))


def _kickoff(event: dict) -> datetime | None:
    return parse_dt(event.get("dateTime") or event.get("dateFrom") or event.get("kickoff"))


FEED = nsoft.NSoftFeed(
    book=BOOKMAKER_ID,
    api_url=f"{API_DOMAIN}/api/offer/getwebevents",
    site_url=BASE_URL,
    headers=API_HEADERS,
    stamp="%Y-%m-%dT%H:%M:%S.000",
    mapping_types="eventMappingTypes=1,2,3,4,5",
    teams=_parse_teams,
    league=_league_name,
    kickoff=_kickoff,
    # The event's own sportId must be the requested sport: an event carrying
    # any other sportId is dropped, never relabelled.
    check_sport=True,
    # SR4-3c: the adapter's historical bare-list form is wrapped so the same
    # NSoft schema applies.
    bare_list=True,
)


class AdmiralbetScraper:
    """Admiralbet — direct HTTP against the NSoft offer API (SR12-6)."""

    async def refresh_events(
        self, event_ids: list[str], *, scan_time: datetime
    ) -> list[Match]:
        """Re-read just these events (E7) through the shared NSoft path."""
        return await nsoft.refresh_events(FEED, fetch_with_retry, event_ids, scan_time)

    async def scrape(
        self,
        *,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        """The adapter contract."""
        responses = await nsoft.fetch_events(
            FEED, fetch_with_retry, scan_time, sports_wanted
        )
        # SR11-2: parse in a worker thread; the transport client is closed.
        return await offload(nsoft.parse_responses, responses, FEED)
