"""
MBet Scraper — mbet.ba (Alea Platform)

Uses the events_cached API with offset pagination.
Direct HTTP calls via httpx — no browser needed.

Endpoint: GET https://api.mbet.ba/events_cached
Parameters: live (always false), offer_plan, fields, lang, limit, offset, start, end, orderBy,
and on prematch pages markets=<sport prefixes> (SR11-8 step 1)
"""

import logging
from datetime import datetime, timedelta
from typing import Any

from engine import sports
from engine.market_registry import record_unmapped
from engine.structural_drift import observe, observe_shape
from engine.timeutil import aware_utc, utcnow
from models.schemas import Market, MarketType, Match, OddsValue
from scrapers import native
from scrapers.base import fetch_pages, offload
from scrapers.common import (
    half_ou_from_ranges,
    not_json_error,
    parse_dt,
    response_json,
    spec_resolver,
)
from scrapers.cost import note_parse_skip
from scrapers.errors import ScrapeError, ScrapeKind, classify_exception
from scrapers.retry import fetch_with_retry
from scrapers.transport import transport_client
from scrapers.wire_schemas import record_unknown_keys, validate_mbet_response

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "mbet"

# Sport id prefix -> sport name. Football only (2026-12-11): every other
# prefix normalizes to "" and the event is dropped, never relabelled.
SPORT_MAP: dict[str, str] = {
    "fb": "football",
}

API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

BASE_API = "https://api.mbet.ba/events_cached"

# SR11-8 step 1: the prematch odds-key prefix of each sport the parser reads.
# ``markets=<prefixes>`` is the site's own filter: the server keeps every event
# and drops only the odds whose key prefix is not listed (probe 2026-11-18:
# same 100 events, identical ofb/obb/otn odds maps, 23.6 % fewer bytes).
PREMATCH_MARKET_PREFIX: dict[str, str] = {
    sports.FOOTBALL: "ofb",
}


def prematch_markets_param(wanted: set[str]) -> str | None:
    """``markets`` value for a prematch page, or ``None`` to send no filter.

    Fails safe: a wanted sport without a known prefix means no filter at all, so
    a newly enabled sport can never be silently emptied.
    """
    prefixes = [PREMATCH_MARKET_PREFIX.get(sport) for sport in sorted(wanted)]
    if not prefixes or any(p is None for p in prefixes):
        return None
    return ",".join(p for p in prefixes if p)


def _get_active_value(entry) -> float | None:
    """Extract the float value from an odds entry, returning None if suspended/inactive."""
    if isinstance(entry, dict):
        if entry.get("market_status") != "ACTIVE" or entry.get("oddtype_status") != 1:
            return None  # suspended or closed
        val = entry.get("value")
    else:
        val = entry
    try:
        f = float(val) if val is not None else 0.0
        return f if f >= 1.01 else None
    except (ValueError, TypeError):
        return None


# Half-time goal ranges (captured 2026-11-28, docs/evidence/2026-11-28-half-totals/):
# `fhg` is first-half goals and `shg` second-half goals. Their "0"/"1+",
# "0-1"/"2+" and "0-2"/"3+" pairs are the 0.5/1.5/2.5 half totals; prices
# agreed with NSoft's labelled 143/144 blocks on the same events.
HALF_GOAL_PREFIXES: dict[str, MarketType] = {
    "fhg": MarketType.FIRST_HALF_OU,
    "shg": MarketType.SECOND_HALF_OU,
}


def _half_totals(raw_sport_id: str, odds_dict: dict) -> list[Market]:
    """First/second-half totals from MBet's prematch football goal ranges."""
    markets: list[Market] = []
    for prefix, market_type in HALF_GOAL_PREFIXES.items():
        key_prefix = f"o{raw_sport_id}:{prefix}:"
        by_range: dict[str, float] = {}
        for key, entry in odds_dict.items():
            if not isinstance(key, str) or not key.startswith(key_prefix):
                continue
            value = _get_active_value(entry)
            if value is not None:
                by_range[key[len(key_prefix):]] = value
        markets += half_ou_from_ranges(market_type, by_range, source_id=f"o{raw_sport_id}:{prefix}")
    return markets


# M9-10: the one registry lookup, bound to this book.
_registered_spec = spec_resolver("mbet")


def _resolve_mbet_market(raw_sport_id: str, odds_dict: dict) -> dict[str, list[OddsValue]]:
    """
    MBet uses dynamic odds keys like:
    - o{sport}:fs:1 (full-time 1X2)
    - o{sport}:dc:1X (full-time double chance)
    - o{sport}:gg:GG (both to score)
    - o{sport}:tg:3+ (over 2.5)
    - o{sport}:ht:1 (half-time 1X2, discarded)

    Other 1/X/2-shaped keys are deliberately not aliases for full-time result:
    `fts` is first team to score, `sh` is second-half result, and `fi` is a
    baseball first-inning market.
    """
    s = raw_sport_id
    markets: dict[str, list[OddsValue]] = {}
    prefix = f"o{s}:"
    for key in odds_dict:
        if not isinstance(key, str) or not key.startswith(prefix):
            continue
        market_prefix = key[len(prefix):].split(":", 1)[0]
        # `hc` stays listed: it is known and deliberately not priced below, so
        # it must not be re-proposed as a "new" market by the mapping learner.
        if market_prefix not in {"fs", "dc", "gg", "tg", "ht", "hc", "fhg", "shg", "dnb"}:
            record_unmapped("mbet", f"ofb:{market_prefix}", mode="prematch")

    # 1X2 — fs is MBet/Alea's football full-time result (Konacan ishod).
    # Do not fall back to fts/ht/sh/fi: they are different markets with the
    # same 1/X/2-shaped key suffixes.
    source_id = "ofb:fs"
    spec = _registered_spec("prematch", source_id, MarketType.MATCH_RESULT)
    odds_1x2 = []
    k1 = f"o{s}:fs:1"
    kX = f"o{s}:fs:X"
    k2 = f"o{s}:fs:2"
    if spec is not None and k1 in odds_dict:
        o1 = _get_active_value(odds_dict.get(k1))
        oX = _get_active_value(odds_dict.get(kX))
        o2 = _get_active_value(odds_dict.get(k2))
        by_label = {"1": o1, "X": oX, "2": o2}
        odds_1x2 = [
            OddsValue(label=label, value=value)
            for label, value in by_label.items()
            if value is not None and label in spec.labels
        ]
        if len(odds_1x2) < spec.min_legs or not {o.label for o in odds_1x2}.issubset(spec.labels):
            odds_1x2 = []
    if odds_1x2:
        markets["1X2"] = odds_1x2

    # Double Chance
    source_id = "ofb:dc"
    spec = _registered_spec("prematch", source_id, MarketType.DOUBLE_CHANCE)
    dc_k = f"o{s}:dc:"
    dc_odds = []
    for label in ("1X", "X2", "12"):
        key = dc_k + label
        odd = _get_active_value(odds_dict.get(key))
        if odd and spec is not None and label in spec.labels:
            dc_odds.append(OddsValue(label=label, value=odd))
    if spec is not None and len(dc_odds) >= spec.min_legs:
        markets["DC"] = dc_odds

    # Half Time 1X2 (first-half result)
    ht_odds = []
    for label in ("1", "X", "2"):
        key = f"o{s}:ht:{label}"
        odd = _get_active_value(odds_dict.get(key))
        if odd:
            ht_odds.append(OddsValue(label=label, value=odd))
    if len(ht_odds) >= 3:
        markets["first_half_1x2"] = ht_odds

    # Handicap — NOT read. `ofb:hc` on football is a THREE-WAY handicap, not an
    # Asian line: every line group carries `H1|L`, `HX|L` and `H2|L`, where `L`
    # is the HOME team's line and `HX` is "home wins by exactly L" (the draw at
    # the line). The 2026-11-12 capture of 18 football events (112 line groups,
    # 112 with HX) sums to an overround over the three legs (1.064–1.182) but to
    # 0.824–1.039 over H1+H2 alone, because the exact-margin draw is missing.
    # Emitting H1/H2 as an Asian handicap therefore invents an edge on 64 of 84
    # lines, and the old price-derived sign made it worse: it emitted both
    # `H1|-1` and `H1|+1` under the same label ("1 -1" at 4.33 and 1.51). The
    # operator declined new market types on 2026-11-12 (SR10-8), so the family
    # stays dropped rather than mislabelled — the scan reports MBet without a
    # handicap rather than with a false one.

    # Both Teams to Score
    source_id = "ofb:gg"
    spec = _registered_spec("prematch", source_id, MarketType.BTTS)
    gg_val = _get_active_value(odds_dict.get(f"o{s}:gg:GG"))
    ng_val = _get_active_value(odds_dict.get(f"o{s}:gg:NG"))
    btts_odds = [
        OddsValue(label=label, value=value)
        for label, value in (("GG", gg_val), ("NG", ng_val))
        if value is not None
    ]
    actual = {odd.label for odd in btts_odds}
    if (
        spec is not None
        and gg_val
        and ng_val
        and len(actual) >= spec.min_legs
        and actual.issubset(spec.labels)
    ):
        markets["BTTS"] = btts_odds

    # Draw No Bet — `ofb:dnb:1`/`ofb:dnb:2`, ACTIVE pairs captured 2026-12-11
    # (docs/evidence/2026-12-11-dnb/): a draw is refunded, which is exactly
    # AH 0, so it is emitted as "1 0"/"2 0" and pairs with SportPlus's AH 0.
    dnb_spec = _registered_spec("prematch", "ofb:dnb", MarketType.ASIAN_HANDICAP, line=0.0)
    dnb_odds = [
        OddsValue(label=label, value=value)
        for label, value in (
            ("1 0", _get_active_value(odds_dict.get(f"o{s}:dnb:1"))),
            ("2 0", _get_active_value(odds_dict.get(f"o{s}:dnb:2"))),
        )
        if value is not None
    ]
    if (
        dnb_spec is not None
        and len({odd.label for odd in dnb_odds}) >= dnb_spec.min_legs
        and {odd.label for odd in dnb_odds}.issubset(dnb_spec.labels)
    ):
        markets["asian_handicap"] = dnb_odds

    # Over/Under markets — special keys
    # O/U 2.5: tg:3+ (over), tg:0-2 (under)
    # O/U 1.5: tg:2+ (over), tg:0-1 (under)
    # O/U 3.5: tg:4+ (over), tg:0-3 (under)
    ou_mappings = [
        (MarketType.OVER_UNDER_2_5, f"o{s}:tg:3+", f"o{s}:tg:0-2"),
        (MarketType.OVER_UNDER_1_5, f"o{s}:tg:2+", f"o{s}:tg:0-1"),
        (MarketType.OVER_UNDER_3_5, f"o{s}:tg:4+", f"o{s}:tg:0-3"),
        (MarketType.OVER_UNDER_4_5, f"o{s}:tg:5+", f"o{s}:tg:0-4"),
        (MarketType.OVER_UNDER_5_5, f"o{s}:tg:6+", f"o{s}:tg:0-5"),
    ]
    for mt, over_key, under_key in ou_mappings:
        threshold = {
            MarketType.OVER_UNDER_1_5: "1.5",
            MarketType.OVER_UNDER_2_5: "2.5",
            MarketType.OVER_UNDER_3_5: "3.5",
            MarketType.OVER_UNDER_4_5: "4.5",
            MarketType.OVER_UNDER_5_5: "5.5",
        }[mt]
        spec = _registered_spec("prematch", "ofb:tg", mt, line=float(threshold))
        over_val = None
        under_val = None
        if over_key in odds_dict:
            entry = odds_dict[over_key]
            if isinstance(entry, dict):
                if entry.get("market_status") != "ACTIVE" or entry.get("oddtype_status") != 1:
                    pass  # suspended — skip
                else:
                    val = entry.get("value")
                    try:
                        over_val = float(val) if val else 0
                    except (ValueError, TypeError):
                        pass
            else:
                try:
                    over_val = float(entry) if entry else 0
                except (ValueError, TypeError):
                    pass
        if under_key in odds_dict:
            entry = odds_dict[under_key]
            if isinstance(entry, dict):
                if entry.get("market_status") != "ACTIVE" or entry.get("oddtype_status") != 1:
                    pass
                else:
                    val = entry.get("value")
                    try:
                        under_val = float(val) if val else 0
                    except (ValueError, TypeError):
                        pass
            else:
                try:
                    under_val = float(entry) if entry else 0
                except (ValueError, TypeError):
                    pass
        ou_odds = [
            OddsValue(label=label, value=value)
            for label, value in (
                (f"Over {threshold}", over_val),
                (f"Under {threshold}", under_val),
            )
            if value is not None
        ]
        actual = {odd.label for odd in ou_odds}
        if (
            spec is not None
            and over_val
            and under_val
            and over_val >= 1.01
            and under_val >= 1.01
            and len(actual) >= spec.min_legs
            and actual.issubset(spec.labels)
        ):
            markets[mt.value] = ou_odds

    return markets


def _decode_page(resp: Any, offset: int) -> list:
    """One events page: JSON, structural fingerprint, wire schema (SR11-2).

    Pure CPU on the response body, so ``fetch_page`` runs it with
    ``scrapers.base.offload``; the shared state it touches (the drift baselines and
    the unmapped counters) is locked.
    """
    fast = native.decode("mbet_page", resp)
    if fast is not None:
        # The native decoder accepted the page: the same shape check, unknown
        # keys and validated events the Python path below produces (each odds
        # entry keeps only the keys this adapter reads).
        events, informative, points, optional, unknown = fast
        observe_shape(BOOKMAKER_ID, "events", informative, points, optional)
        record_unknown_keys(unknown, book=BOOKMAKER_ID)
        return events
    try:
        payload = response_json(resp)
    except ValueError as exc:
        raise not_json_error("mbet", f"page at offset {offset}", exc) from exc
    # SR4-3e: validate the envelope and every event's odds map before the
    # parser reads them.
    observe(BOOKMAKER_ID, "events", payload)
    return validate_mbet_response(payload, book=BOOKMAKER_ID).events


def _page_url(base_url: str, offset: int, now_str: str, future_str: str, markets_query: str) -> str:
    """One ``events_cached`` page URL, exactly as the scrape builds it."""
    return (
        f"{base_url}?live=false&offer_plan=true&fields=all"
        f"&lang=ba&limit=100&offset={offset}"
        f"&start={now_str}&end={future_str}"
        f"&orderBy=startTimeAsc{markets_query}"
    )


class MBetScraper:
    """Scraper for mbet.ba — Alea platform, 100-event paginated API."""

    def __init__(self) -> None:
        self.base_url = BASE_API
        self.headers = dict(API_HEADERS)

    async def _fetch_page(self, client, url: str, offset: int) -> list:
        """One page read + decode; a failed page fails the book (SR10-4)."""
        try:
            resp = await fetch_with_retry(client, url, headers=self.headers)
        except ScrapeError:
            raise
        except Exception as e:
            raise ScrapeError(
                classify_exception(e),
                f"mbet page at offset {offset} failed: {e}",
            ) from e
        # SR11-2: decode, fingerprint and validate in a worker thread.
        return await offload(_decode_page, resp, offset)

    async def fetch_and_parse(
        self,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        # Single wall-clock from run_scan ensures uniform 14-day window across scrapers
        now_aware = aware_utc(scan_time)
        wanted = (
            {sports.FOOTBALL}
            if sports_wanted is None
            else {sports.normalize_sport(value) or value for value in sports_wanted}
        )
        now_str = now_aware.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        future = now_aware + timedelta(days=14)
        future_str = future.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

        seen_codes: set[tuple] = set()
        markets = prematch_markets_param(wanted)
        markets_query = f"&markets={markets}" if markets else ""

        async with transport_client(BOOKMAKER_ID, "prematch") as client:

            async def fetch_page(index: int) -> list | None:
                offset = index * 100
                url = _page_url(self.base_url, offset, now_str, future_str, markets_query)
                return await self._fetch_page(client, url, offset)

            raw_events = await fetch_pages(fetch_page, page_size=100, max_pages=200)

        all_matches = await offload(
            self._parse_events, raw_events, seen_codes, wanted
        )

        logger.info(f"[MBet] Total prematch: {len(all_matches)} matches")
        return all_matches

    def _parse_events(
        self,
        raw_events: list,
        seen_codes: set,
        wanted: set[str],
    ) -> list[Match]:
        """Parse every validated event, in page order (runs in a worker thread)."""
        matches: list[Match] = []
        for e in raw_events:
            try:
                match = self._parse_event(e, seen_codes, wanted=wanted)
                if match:
                    matches.append(match)
            except Exception as ex:
                logger.debug(f"[MBet] Parse error: {ex}")
                note_parse_skip()
                continue
        return matches

    def _parse_event(
        self,
        e: dict,
        seen_codes: set,
        wanted: set[str] | None = None,
    ) -> Match | None:
        wanted = wanted or {sports.FOOTBALL}
        raw_sport_id = e.get("id_sport", "")
        sport_name = sports.normalize_sport(SPORT_MAP.get(raw_sport_id) or raw_sport_id)
        if sport_name not in wanted:
            return None

        competitors = e.get("competitors", [])
        if len(competitors) < 2:
            return None

        home = str(competitors[0].get("name", "")).strip()
        away = str(competitors[1].get("name", "")).strip()
        if not home or not away:
            return None

        # Prefer the event ID for dedup — team-name pairs drop 2nd meetings of the same teams
        event_id = str(e.get("id", ""))
        code = event_id if event_id else (home, away, sport_name)
        if code in seen_codes:
            return None
        seen_codes.add(code)

        # Parse start time via the shared helper (naive UTC, offset-aware)
        kickoff = parse_dt(e.get("utc_scheduled"))

        # Parse odds
        raw_odds = e.get("odds", {})
        if not isinstance(raw_odds, dict):
            return None

        markets: list[Market] = []
        if sport_name == sports.FOOTBALL:
            market_dicts = _resolve_mbet_market(raw_sport_id, raw_odds)
            source_ids = {
                "1X2": "ofb:fs",
                "DC": "ofb:dc",
                "BTTS": "ofb:gg",
                "first_half_1x2": "ofb:ht",
                "over_under_1_5": "ofb:tg",
                "over_under_2_5": "ofb:tg",
                "over_under_3_5": "ofb:tg",
                "over_under_4_5": "ofb:tg",
                "over_under_5_5": "ofb:tg",
                "asian_handicap": "ofb:dnb",
            }
            for key, odds_list in market_dicts.items():
                source_id = source_ids.get(key, "")
                if key == "1X2":
                    markets.append(Market(market_type=MarketType.MATCH_RESULT, odds=odds_list, source_id=source_id))
                elif key == "DC":
                    markets.append(Market(market_type=MarketType.DOUBLE_CHANCE, odds=odds_list, source_id=source_id))
                elif key == "BTTS":
                    markets.append(Market(market_type=MarketType.BTTS, odds=odds_list, source_id=source_id))
                elif key == "first_half_1x2":
                    markets.append(Market(market_type=MarketType.FIRST_HALF_1X2, odds=odds_list, source_id=source_id))
                elif key == "over_under_1_5":
                    markets.append(Market(market_type=MarketType.OVER_UNDER_1_5, odds=odds_list, source_id=source_id))
                elif key == "over_under_2_5":
                    markets.append(Market(market_type=MarketType.OVER_UNDER_2_5, odds=odds_list, source_id=source_id))
                elif key == "over_under_3_5":
                    markets.append(Market(market_type=MarketType.OVER_UNDER_3_5, odds=odds_list, source_id=source_id))
                elif key == "over_under_4_5":
                    markets.append(Market(market_type=MarketType.OVER_UNDER_4_5, odds=odds_list, source_id=source_id))
                elif key == "over_under_5_5":
                    markets.append(Market(market_type=MarketType.OVER_UNDER_5_5, odds=odds_list, source_id=source_id))
                elif key == "asian_handicap":
                    markets.append(Market(market_type=MarketType.ASIAN_HANDICAP, odds=odds_list, source_id=source_id))
            markets += _half_totals(raw_sport_id, raw_odds)

        if not markets:
            return None

        # Extract real league/tournament name from nested fields
        tournament = e.get("tournament") or {}
        category = e.get("category") or {}
        league_name = str(
            tournament.get("name") or category.get("name") or sports.display_name(sport_name)
        )

        return Match(
            bookmaker=BOOKMAKER_ID,
            sport=sport_name,
            home_team=home,
            away_team=away,
            league=league_name,
            kickoff=kickoff,
            markets=markets,
            url="https://mbet.ba/",
            match_code=event_id,
            event_id=event_id,
            deep_link_verified=False,
            fetched_at=utcnow(),
        )

    async def refresh_events(
        self, event_ids: list[str], *, scan_time: datetime
    ) -> list[Match]:
        """Re-read just these events (E7): walk the scrape's own pages to them.

        ``events_cached`` has no proven id filter — ``id``/``eventId``/``ids``/
        ``event_id`` are silently ignored (measured 2026-12-11,
        ``docs/evidence/2026-12-11-event-recheck/mbet/``) — so the refresh
        reads the same 100-event pages in ``startTimeAsc`` order and stops as
        soon as every requested event is in hand; a near-term leg is usually
        on the first or second page instead of all ~17. Same URL, headers,
        decode and parser as ``scrape()``; identity comes from the payload.
        A failed page raises its ``ScrapeError``; an event no page holds (or
        the parser cannot price) raises ``PARSE_ERROR`` — never cached odds.
        """
        ids = [str(event_id) for event_id in event_ids if str(event_id)]
        if not ids:
            return []
        wanted_ids = set(ids)
        wanted = {sports.FOOTBALL}
        now_aware = aware_utc(scan_time)
        now_str = now_aware.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        future_str = (now_aware + timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        markets = prematch_markets_param(wanted)
        markets_query = f"&markets={markets}" if markets else ""

        found: list = []
        found_ids: set[str] = set()
        async with transport_client(BOOKMAKER_ID, "prematch") as client:
            # The scrape's own bounds: at most 200 pages of 100.
            for index in range(200):
                offset = index * 100
                url = _page_url(self.base_url, offset, now_str, future_str, markets_query)
                events = await self._fetch_page(client, url, offset)
                for event in events:
                    if isinstance(event, dict) and str(event.get("id", "")) in wanted_ids:
                        if str(event.get("id", "")) not in found_ids:
                            found.append(event)
                            found_ids.add(str(event.get("id", "")))
                if wanted_ids <= found_ids or len(events) < 100:
                    break

        matches = await offload(self._parse_events, found, set(), wanted)
        priced = {m.event_id for m in matches}
        missing = [event_id for event_id in ids if event_id not in priced]
        if missing:
            raise ScrapeError(
                ScrapeKind.PARSE_ERROR,
                f"mbet refresh: event(s) {missing} not priced in the scoped pages",
            )
        logger.info("[MBet] %d of %d events refreshed", len(matches), len(ids))
        return matches

    async def scrape(
        self,
        *,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        """The adapter contract."""
        return await self.fetch_and_parse(scan_time=scan_time, sports_wanted=sports_wanted)
