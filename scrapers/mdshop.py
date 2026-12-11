"""
MDShop Scraper — mdshop.ba (Direct HTTP API)

Reads NSoft's getwebevents offer over plain HTTP, through the NSoft path it
shares with Admiralbet (``scrapers.nsoft``).

Endpoint: GET /api/offer/getwebevents
Parameters: sportId, isLive, dateFrom, dateTo, eventMappingTypes
"""

import logging
from datetime import datetime

from engine import sports
from models.schemas import Match
from scrapers import nsoft
from scrapers.base import offload
from scrapers.common import parse_dt, parse_teams_from_name
from scrapers.retry import fetch_with_retry

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "mdshop"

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

# NSoft bet type mapping — VERIFIED against the MDShop catalog (2026-08):
# 135=1X2, 152=Double Chance, 151=BTTS, 137/138=O/U goals (threshold in sbv).
# 136 ("Ide dalje" advance market, knockout games only), 148/149 (half-time
# 1X2s), 140 (HT/FT), 153/154/166/174 (DNB/handicap/combos) and the half-total
# variants 161/162 are deliberately excluded; 143/144 are the half totals.
# Parsing delegates to parse_nsoft_bets(), which also enforces strict outcome
# label sets.


def _teams(ev: dict) -> tuple[str, str]:
    """MDShop names an event "Home - Away"; any other name is not a match."""
    name = ev.get("name", "")
    if " - " not in name:
        return "", ""
    return parse_teams_from_name(name)


def _league(ev: dict, sport: str) -> str:
    return str(
        ev.get("competitionName") or ev.get("regionName") or ev.get("groupName")
        or ev.get("categoryName") or sports.display_name(sport)
    )


FEED = nsoft.NSoftFeed(
    book=BOOKMAKER_ID,
    api_url=BASE_API,
    site_url="https://www.mdshop.ba",
    headers=API_HEADERS,
    stamp="%Y-%m-%dT%H:%M:%S.%f",
    mapping_types=(
        "eventMappingTypes=1&eventMappingTypes=2"
        "&eventMappingTypes=3&eventMappingTypes=4&eventMappingTypes=5"
    ),
    teams=_teams,
    league=_league,
    kickoff=lambda ev: parse_dt(ev.get("dateTime")),
)


class MDShopScraper:
    """MDShop — direct HTTP against the NSoft offer API."""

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
        """The adapter contract.

        ``scan_time`` (naive UTC) is the scan's single wall clock, passed from
        ``run_scan``; ``None`` means now.
        """
        responses = await nsoft.fetch_events(
            FEED, fetch_with_retry, scan_time, sports_wanted
        )
        # SR11-2: parse in a worker thread; the transport client is closed.
        return await offload(nsoft.parse_responses, responses, FEED)
