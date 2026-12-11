"""
SportPlus Scraper — sportplus.ba

Direct REST API via httpx.

Endpoint: GET https://www.sportplus.ba/api/v1/prematch/offer
Returns: { "matches": [...] } with competitor names and market arrays.
"""

import json
import logging
from datetime import datetime
from typing import Any

from engine import sports
from engine.market_registry import record_unmapped
from engine.structural_drift import observe
from engine.timeutil import utcnow
from models.schemas import Market, MarketType, Match, OddsValue
from scrapers.base import offload
from scrapers.common import (
    betradar_id,
    half_ou_markets,
    loads_json,
    normalize_outcome,
    parse_local_dt,
    qualify_league,
    response_json,
    spec_resolver,
)
from scrapers.cost import note_parse_skip
from scrapers.errors import ScrapeError, ScrapeKind, classify_exception
from scrapers.retry import fetch_with_retry
from scrapers.transport import transport_client
from scrapers.wire_schemas import validate_sportplus_prematch

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "sportplus"

# Football only (2026-12-11): any other sportName normalizes to "" and the
# match is dropped, never relabelled.
SPORT_MAP: dict[str, str] = {
    "NOGOMET": "football",
}

API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Encoding": "gzip, deflate, br",
}

BASE_API = "https://www.sportplus.ba/api/v1/prematch/offer"


def _envelope(resp: object) -> str:
    """What the response said, for a body that could not be parsed (SR8-5)."""
    body = getattr(resp, "content", b"") or b""
    try:
        body = bytes(body)
    except TypeError:  # pragma: no cover - a non-bytes body is already a bug
        body = b""
    headers = getattr(resp, "headers", None) or {}
    try:
        content_type = headers.get("content-type", "") or "no content-type"
    except AttributeError:  # pragma: no cover - plain dict includes .get
        content_type = "unknown content-type"
    return (
        f"HTTP {getattr(resp, 'status_code', '?')}, {content_type}, "
        f"{len(body)} bytes, head={body[:80]!r}"
    )


def _wanted_sports(values: tuple[str, ...] | list[str] | None) -> set[str]:
    """Canonical sports to parse. Default is football, the historical path."""
    if values is None:
        return {sports.FOOTBALL}
    wanted = {sports.normalize_sport(value) or value for value in values}
    return wanted or {sports.FOOTBALL}


# (market id, upper-cased name) -> (line, over alias, under alias).
SPORTPLUS_FIRST_HALF_TOTALS: dict[tuple[object, str], tuple[str, str, str]] = {
    (298, "ZBROJ GOLOVA 1. POL. 1.5"): ("1.5", "Više", "Manje"),
    (20, "DA LI ĆE BITI GOL U 1.POL."): ("0.5", "Da", "Ne"),
}


# M9-10: the one registry lookup, bound to this book.
_registered_spec = spec_resolver("sportplus")


class SportPlusScraper:
    """Scraper for sportplus.ba — direct REST API."""

    def __init__(self) -> None:
        self.url = BASE_API
        self.headers = dict(API_HEADERS)

    async def fetch_and_parse(
        self,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        wanted = _wanted_sports(sports_wanted)
        all_matches: list[Match] = []
        seen_codes: set[tuple] = set()

        async with transport_client(BOOKMAKER_ID, "prematch") as client:
            try:
                resp = await fetch_with_retry(
                    client, self.url, headers=self.headers, require_body=True
                )
                # SR11-2: one ~27 MB body; decode, fingerprint, validate and
                # parse it in a worker thread so the other books' I/O runs.
                all_matches.extend(
                    await offload(
                        self._parse_prematch, resp, seen_codes, wanted
                    )
                )

            except ScrapeError:
                raise
            except Exception as e:
                # SR10-4: a fetch error fails the book. Swallowing it made a
                # dead feed read as a successful empty offer.
                raise ScrapeError(
                    classify_exception(e), f"sportplus prematch fetch failed: {e}"
                ) from e

        logger.info(f"[SportPlus] Total: {len(all_matches)} matches")
        return all_matches

    def _parse_prematch(
        self, resp: Any, seen_codes: set, wanted: set[str]
    ) -> list[Match]:
        """Decode, validate and parse the prematch body (worker thread, SR11-2)."""
        matches: list[Match] = []

        # Response may be double-serialized
        try:
            data = response_json(resp)
        except ValueError as exc:
            raise ScrapeError(
                ScrapeKind.SCHEMA_DRIFT,
                f"{BOOKMAKER_ID} response is not JSON "
                f"({_envelope(resp)}): {exc}",
            ) from exc
        if isinstance(data, str):
            try:
                data = loads_json(data)
            except ValueError as exc:
                raise ScrapeError(
                    ScrapeKind.SCHEMA_DRIFT,
                    f"{BOOKMAKER_ID} double-serialised body is not JSON "
                    f"({_envelope(resp)}): {exc}",
                ) from exc

        # SR4-3f: validate the envelope and every market block before
        # the parser reads them.
        observe(BOOKMAKER_ID, "prematch", data)
        raw_matches = validate_sportplus_prematch(
            data, book=BOOKMAKER_ID
        ).matches
        logger.info(f"[SportPlus] {len(raw_matches)} raw matches")

        for m in raw_matches:
            try:
                match = self._parse_match(m, seen_codes, wanted)
                if match:
                    matches.append(match)
            except Exception as e:
                logger.debug(f"[SportPlus] Parse error: {e}")
                note_parse_skip()
                continue
        return matches

    def _parse_match(self, m: dict, seen_codes: set, wanted: set[str] | None = None) -> Match | None:
        wanted = wanted or {sports.FOOTBALL}
        raw_sport = str(m.get("sportName", "")).upper()
        sport_name = sports.normalize_sport(SPORT_MAP.get(raw_sport) or raw_sport)
        if not sport_name or sport_name not in wanted:
            return None

        competitors_str = m.get("competitors", "")
        if " - " not in competitors_str:
            return None

        parts = competitors_str.split(" - ", 1)
        home = parts[0].strip()
        away = parts[1].strip()
        if not home or not away:
            return None

        # Prefer the match ID for dedup — team-name pairs drop 2nd meetings of the same teams
        match_id = str(m.get("id", ""))
        code = match_id if match_id else (home, away, sport_name)
        if code in seen_codes:
            return None
        seen_codes.add(code)

        # SportPlus sends Sarajevo wall-clock time with no offset.
        kickoff = parse_local_dt(m.get("matchDate"))

        # Extract league/competition name + country
        league_raw = m.get("leagueName")
        country_raw = m.get("countryName")
        country = str(country_raw).strip() if country_raw else ""
        league_name = qualify_league(str(league_raw or ""), country)
        league_name = league_name or sports.display_name(sport_name)

        markets = self._parse_markets(m.get("markets", []))
        if not markets:
            return None
        for market in markets:
            market.source_context.update({
                "sportplus_match_id": match_id,
                "sportplus_sport_id": str(m.get("sportId") or ""),
                "sportplus_match_date": str(m.get("matchDate") or ""),
                "sportplus_competitors": competitors_str,
            })

        return Match(
            bookmaker=BOOKMAKER_ID,
            sport=sport_name,
            home_team=home,
            away_team=away,
            league=league_name,
            country=country,
            kickoff=kickoff,
            markets=markets,
            url="https://www.sportplus.ba/prematch/betting",
            match_code=match_id,
            event_id=match_id,
            betradar_id=betradar_id(m.get("betRadarId")),
            deep_link_verified=False,
            fetched_at=utcnow(),
        )

    def _parse_markets(self, raw_markets: list) -> list[Market]:
        """Parse SportPlus football market objects into Market list."""
        # SportPlus exposes standard O/U 2.5 (id=768) and the same threshold
        # through the goal-range blocks (ids=800/802). Keep one canonical
        # market per type while retaining the best valid quote if both blocks
        # are present.
        markets_by_type: dict[MarketType, dict[str, OddsValue]] = {}

        # Where each kept quote came from: market type -> label -> (block code,
        # block id, the block's own alias for that pick). The ticket filler
        # finds a pick by block code and alias, so these follow the quote that
        # won, never the block the loop happened to see last.
        leg_sources: dict[MarketType, dict[str, tuple[str, str, str]]] = {}
        half_markets: list[Market] = []

        def _raw_alias(label: str, market_type: MarketType) -> str:
            """The SportPlus ``alias`` for a canonical label, for a ticket prefill."""
            if label in {"1", "X", "2", "1X", "12", "X2"}:
                return label
            if label == "GG":
                return "Da"
            if label == "NG":
                return "Ne"
            if label.startswith("Over "):
                return "Više"
            if label.startswith("Under "):
                return "Manje"
            if label.startswith("1 "):
                return "1"
            if label.startswith("2 "):
                return "2"
            return label

        def add_market(
            market_type: MarketType,
            odds: list[OddsValue],
            raw_market: dict,
            aliases: dict[str, str] | None = None,
        ) -> None:
            """Keep the best quote per label, with the block that quoted it.

            ``aliases`` gives the block's own pick alias per label when it is
            not the standard spelling (the goal-range picks "3+", "02", ...).
            """
            by_label = markets_by_type.setdefault(market_type, {})
            sources = leg_sources.setdefault(market_type, {})
            code = str(raw_market.get("code") or "")
            block_id = str(raw_market.get("id") or "")
            for odd in odds:
                current = by_label.get(odd.label)
                if current is None or odd.value > current.value:
                    by_label[odd.label] = odd
                    alias = (aliases or {}).get(odd.label) or _raw_alias(odd.label, market_type)
                    sources[odd.label] = (code, block_id, alias)

        goal_range_odds: dict[str, OddsValue] = {}
        # The block and alias of each kept goal-range quote, by canonical label.
        goal_range_source: dict[str, tuple[dict, str]] = {}
        range_labels = {
            "2+": "Over 1.5",
            "01": "Under 1.5",
            "3+": "Over 2.5",
            "02": "Under 2.5",
            "4+": "Over 3.5",
            "03": "Under 3.5",
        }

        # Qualification/advance markets (e.g. id=1285 "NAČIN PROLAZA") are
        # 1X2-shaped but NOT match results — always exclude them.
        ADVANCE_KEYWORDS = ("DALJE", "PROLAZ", "KVALIFIKACIJE", "ADVANCE", "QUALIF")

        for market in raw_markets:
            if not isinstance(market, dict):
                continue
            market_id = market.get("id")
            market_name = str(market.get("name", "")).upper().strip()
            if any(w in market_name for w in ADVANCE_KEYWORDS):
                if isinstance(market_id, int | str):
                    record_unmapped("sportplus", market_id, context=market_name)
                continue

            odds_raw = market.get("odds", [])
            if not odds_raw:
                continue

            # 1X2 & Double Chance (same market block)
            if market_name in SPORT_MAP or market_id == 1:
                source_id = market_id if isinstance(market_id, int | str) else ""
                mr_spec = _registered_spec("prematch", source_id, MarketType.MATCH_RESULT)
                dc_spec = _registered_spec("prematch", source_id, MarketType.DOUBLE_CHANCE)
                match_result_odds = []
                dc_odds = []
                for o in odds_raw:
                    alias = o.get("alias")
                    val = o.get("value")
                    try:
                        odd_val = float(val) if val else 0
                    except (ValueError, TypeError):
                        continue
                    if (
                        mr_spec is not None
                        and alias in mr_spec.labels
                        and odd_val >= 1.01
                    ):
                        match_result_odds.append(
                            OddsValue(label=normalize_outcome(alias, MarketType.MATCH_RESULT), value=odd_val)
                        )
                    elif (
                        dc_spec is not None
                        and alias in dc_spec.labels
                        and odd_val >= 1.01
                    ):
                        dc_odds.append(
                            OddsValue(label=normalize_outcome(alias, MarketType.DOUBLE_CHANCE), value=odd_val)
                        )
                if (
                    mr_spec is not None
                    and len({o.label for o in match_result_odds}) >= mr_spec.min_legs
                    and {o.label for o in match_result_odds}.issubset(mr_spec.labels)
                ):
                    add_market(MarketType.MATCH_RESULT, match_result_odds, market)
                if (
                    dc_spec is not None
                    and len({o.label for o in dc_odds}) >= dc_spec.min_legs
                    and {o.label for o in dc_odds}.issubset(dc_spec.labels)
                ):
                    add_market(MarketType.DOUBLE_CHANCE, dc_odds, market)

            # Over/Under 2.5
            elif market_name == "ZBROJ GOLOVA 2,5" or market_id == 768:
                source_id = market_id if isinstance(market_id, int | str) else ""
                spec = _registered_spec(
                    "prematch", source_id, MarketType.OVER_UNDER_2_5, line=2.5
                )
                odds_list = self._parse_ou_odds(odds_raw, "2.5")
                if spec is not None and odds_list and len(odds_list) >= spec.min_legs:
                    add_market(MarketType.OVER_UNDER_2_5, odds_list, market)

            # First-half totals (captured 2026-11-28, docs/evidence/
            # 2026-11-28-half-totals/). Both the id and the name must match:
            # 298 "ZBROJ GOLOVA 1. POL. 1.5" (Manje/Više) is the 1.5 line and
            # 20 "DA LI ĆE BITI GOL U 1.POL." (Da = a goal in the first half)
            # is the 0.5 line. One market per line, never merged.
            elif (market_id, market_name) in SPORTPLUS_FIRST_HALF_TOTALS:
                line, over_alias, under_alias = SPORTPLUS_FIRST_HALF_TOTALS[(market_id, market_name)]
                by_alias: dict[str, float] = {}
                for o in odds_raw:
                    try:
                        by_alias[str(o.get("alias"))] = float(o.get("value") or 0)
                    except (ValueError, TypeError):
                        continue
                if set(by_alias) != {over_alias, under_alias}:
                    continue
                for built in half_ou_markets(
                    MarketType.FIRST_HALF_OU,
                    {line: (by_alias[over_alias], by_alias[under_alias])},
                    source_id=str(market_id),
                ):
                    built.source_context = {
                        "sportplus_market_code": str(market.get("code") or ""),
                        "sportplus_market_id": str(market_id),
                        "sportplus_odd_aliases": json.dumps({
                            f"Over {line}": over_alias, f"Under {line}": under_alias,
                        }),
                    }
                    half_markets.append(built)

            # First Half 1X2 (id=4 "PRVO POLUVRIJEME")
            elif market_name == "PRVO POLUVRIJEME" or market_id == 4:
                fh_odds = []
                for o in odds_raw:
                    alias = o.get("alias")
                    val = o.get("value")
                    try:
                        odd_val = float(val) if val else 0
                    except (ValueError, TypeError):
                        continue
                    if alias in ("1", "X", "2") and odd_val >= 1.01:
                        fh_odds.append(
                            OddsValue(label=normalize_outcome(alias, MarketType.FIRST_HALF_1X2), value=odd_val)
                        )
                if {o.label for o in fh_odds} == {"1", "X", "2"}:
                    add_market(MarketType.FIRST_HALF_1X2, fh_odds, market)

            # Asian Handicap (id=25 "AZIJSKI HENDIKEP") — level-ball (0-line):
            # both sides refund at 1.00 on a draw ("neriješeno kvota 1,00"),
            # stated in the block's own description (capture 2026-12-11,
            # docs/evidence/2026-12-11-dnb/). That is exactly draw no bet, so
            # the registry prices id 25 as AH line 0 like every DNB block.
            elif market_name == "AZIJSKI HENDIKEP" or market_id == 25:
                source_id = market_id if isinstance(market_id, int | str) else ""
                spec = _registered_spec(
                    "prematch", source_id, MarketType.ASIAN_HANDICAP, line=0.0
                )
                by_alias = {o.get("alias"): o.get("value") for o in odds_raw if o.get("alias") in ("1", "2")}
                try:
                    home_val = float(by_alias.get("1") or 0)
                    away_val = float(by_alias.get("2") or 0)
                except (ValueError, TypeError):
                    home_val = away_val = 0.0
                if (
                    spec is not None
                    and home_val >= 1.01
                    and away_val >= 1.01
                    and {"1 0", "2 0"}.issubset(spec.labels)
                ):
                    add_market(MarketType.ASIAN_HANDICAP, [
                        OddsValue(label="1 0", value=home_val),
                        OddsValue(label="2 0", value=away_val),
                    ], market)

            # Both Teams to Score
            elif market_name == "OBA TIMA DAJU GOL" or market_id == 6:
                source_id = market_id if isinstance(market_id, int | str) else ""
                spec = _registered_spec("prematch", source_id, MarketType.BTTS)
                btts_odds = self._parse_btts_odds(odds_raw)
                if spec is not None and btts_odds and len(btts_odds) >= spec.min_legs:
                    add_market(MarketType.BTTS, btts_odds, market)

            # Goal Range — maps to O/U 1.5, O/U 2.5, O/U 3.5
            elif market_name == "RASPON GOLOVA" or market_id in (800, 802):
                for o in odds_raw:
                    alias = o.get("alias")
                    val = o.get("value")
                    try:
                        odd_val = float(val) if val else 0
                    except (ValueError, TypeError):
                        continue
                    label = range_labels.get(alias)
                    if label and odd_val >= 1.01:
                        threshold = label.split()[-1]
                        market_type = {
                            "1.5": MarketType.OVER_UNDER_1_5,
                            "2.5": MarketType.OVER_UNDER_2_5,
                            "3.5": MarketType.OVER_UNDER_3_5,
                        }.get(threshold)
                        source_id = (
                            market_id
                            if isinstance(market_id, int | str)
                            else ""
                        )
                        spec = (
                            _registered_spec(
                                "prematch", source_id, market_type, line=float(threshold)
                            )
                            if market_type is not None
                            else None
                        )
                        if spec is not None and label in spec.labels:
                            current = goal_range_odds.get(label)
                            if current is None or odd_val > current.value:
                                goal_range_odds[label] = OddsValue(label=label, value=odd_val)
                                goal_range_source[label] = (market, str(alias))
            else:
                if market_id is not None and market_name not in {
                    "PRVO POLUVRIJEME",
                    "AZIJSKI HENDIKEP",
                }:
                    record_unmapped("sportplus", market_id, context=market_name)

        for market_type, over_label, under_label in (
            (MarketType.OVER_UNDER_1_5, "Over 1.5", "Under 1.5"),
            (MarketType.OVER_UNDER_2_5, "Over 2.5", "Under 2.5"),
            (MarketType.OVER_UNDER_3_5, "Over 3.5", "Under 3.5"),
        ):
            over = goal_range_odds.get(over_label)
            under = goal_range_odds.get(under_label)
            source_id = 800
            spec = _registered_spec(
                "prematch", source_id, market_type, line=float(over_label.split()[-1])
            )
            if over is None or under is None:
                continue
            actual = {over.label, under.label}
            if (
                spec is not None
                and len(actual) >= spec.min_legs
                and actual.issubset(spec.labels)
            ):
                # Each leg with its own range block and alias: "2+" and "01"
                # sit in different blocks (802 and 800), and a directly listed
                # market (768) keeps its legs unless a range quote beats them.
                for leg in (over, under):
                    block, alias = goal_range_source[leg.label]
                    add_market(market_type, [leg], block, aliases={leg.label: alias})

        result: list[Market] = []
        for market_type, odds_by_label in markets_by_type.items():
            sources = leg_sources.get(market_type, {})
            legs = [sources[label] for label in odds_by_label]
            blocks = {(code, block_id) for code, block_id, _alias in legs}
            if len(blocks) == 1:
                ((market_code, market_id),) = blocks
                source_id = market_id
            else:
                # The legs were quoted by different blocks: there is no one
                # block for the ticket filler to look in, so it gets no code
                # and refuses rather than guesses. The ids stay as provenance.
                market_code = market_id = ""
                source_id = ",".join(dict.fromkeys(block_id for _c, block_id, _a in legs))
            result.append(
                Market(
                    market_type=market_type,
                    odds=list(odds_by_label.values()),
                    source_id=source_id,
                    source_context={
                        "sportplus_market_code": market_code,
                        "sportplus_market_id": market_id,
                        "sportplus_odd_aliases": json.dumps(
                            {label: alias for label, (_c, _i, alias) in zip(odds_by_label, legs, strict=True)}
                        ),
                    },
                )
            )
        return result + half_markets

    def _parse_ou_odds(self, odds_raw: list, threshold: str) -> list[OddsValue]:
        """Parse Over/Under odds from a market block."""
        over = None
        under = None
        for o in odds_raw:
            alias = str(o.get("alias", "")).lower()
            val = o.get("value")
            try:
                odd_val = float(val) if val else 0
            except (ValueError, TypeError):
                continue
            if alias in ("više", "vise", "over") and odd_val >= 1.01:
                over = OddsValue(label=f"Over {threshold}", value=odd_val)
            elif alias in ("manje", "under") and odd_val >= 1.01:
                under = OddsValue(label=f"Under {threshold}", value=odd_val)
        if over and under:
            return [over, under]
        return []

    def _parse_btts_odds(self, odds_raw: list) -> list[OddsValue]:
        """Parse Both Teams to Score odds."""
        gg = None
        ng = None
        for o in odds_raw:
            alias = str(o.get("alias", "")).lower()
            val = o.get("value")
            try:
                odd_val = float(val) if val else 0
            except (ValueError, TypeError):
                continue
            if alias in ("da", "gg") and odd_val >= 1.01:
                gg = OddsValue(label="GG", value=odd_val)
            elif alias in ("ne", "ng") and odd_val >= 1.01:
                ng = OddsValue(label="NG", value=odd_val)
        if gg and ng:
            return [gg, ng]
        return []

    async def scrape(
        self,
        *,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        """The adapter contract."""
        return await self.fetch_and_parse(sports_wanted=sports_wanted)
