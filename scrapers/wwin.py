"""
WWIN Scraper — wwin.ba

Direct HTTP against the sport-livecontent REST API (SR12-6: the endpoints
answer plain HTTP, so the shared browser session is no longer needed).

Verified against the live feed (2026-08-15):

Prematch:
  GET /content/sport-livecontent/api/PrematchEvents/events
      ?key=bs&bets=95,6,3,11&tfrom={epoch}&tto={epoch}&spid=2
  Returns { p: [events] } where each event embeds `bets[]`:
    idBt 95 -> 1X2 (t: 1/X/2)
    idBt 6  -> double chance (t: 1X/12/X2)
    idBt 3  -> BTTS (t: Yes/No)
    idBt 11 -> O/U totals (spec="total=X,Y", t: Over/Under); the full
               half-goal lines 0,5 / 1,5 / 2,5 / 3,5 / 4,5 / 5,5 are mapped.
               Quarter/whole lines are a different bet and are not mapped.
  Football sport id is 2. Events expose `hname`/`aname`, `tname` (league),
  `cname` (country), `startTime` (epoch seconds), `brid` (Betradar id).
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from config import settings
from engine.market_registry import ids_for, record_unmapped
from engine.structural_drift import observe
from engine.timeutil import aware_utc, utcnow
from models.schemas import Market, MarketType, Match, OddsValue
from scrapers.base import gather_or_cancel, offload
from scrapers.common import (
    betradar_id,
    half_line,
    half_ou_markets,
    loads_json,
    not_json_error,
    qualify_league,
    spec_resolver,
)
from scrapers.errors import ScrapeError, ScrapeKind
from scrapers.retry import fetch_with_retry
from scrapers.transport import policy_for, transport_client
from scrapers.wire_schemas import validate_wwin_events

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "wwin"
BASE_URL = "https://wwin.ba"
API_ROOT = f"{BASE_URL}/content/sport-livecontent/api"
FOOTBALL_SPORT_ID = 2


PREMATCH_DAY_WINDOWS_MAX = 15


def prematch_day_windows() -> int:
    """How many day windows the prematch walk requests (E6).

    Day ``d`` covers 23:00 the evening before to 02:00 after it (UTC), so
    ``PREMATCH_HORIZON_DAYS + 1`` windows reach the server's horizon cut;
    anything past it would be dropped after the scrape anyway. Never more than
    the 15 the walk asked for before the cap (fewer requests only).
    """
    horizon = settings.PREMATCH_HORIZON_DAYS
    if horizon <= 0:
        return PREMATCH_DAY_WINDOWS_MAX
    return min(PREMATCH_DAY_WINDOWS_MAX, horizon + 1)


def _decode_body(body: bytes | bytearray, content_type: str, label: str) -> Any | None:
    """Decode one slice's plain bytes; ``None`` means "no rows for this slice" (E3 worker).

    The feed answers a day window past its published horizon with **HTTP 200
    and a 0-byte body** (measured 2026-11-08: days 8-9 of the 15-day prematch
    walk, for every bet group), so an empty body is "no rows", not drift. An
    HTML page is a challenge and gives the breaker ``blocked``; any other
    non-JSON body stays ``schema_drift``.
    """
    if not body or not body.strip():
        logger.info("[%s] %s answered an empty body (no rows)", BOOKMAKER_ID, label)
        return None
    try:
        return loads_json(body)
    except ValueError as exc:
        if "text/html" in content_type.lower() or body.lstrip().startswith(b"<"):
            raise ScrapeError(
                ScrapeKind.BLOCKED,
                f"{BOOKMAKER_ID} {label} answered an HTML page (challenge)",
            ) from exc
        raise not_json_error(BOOKMAKER_ID, str(label), exc) from exc


def _json_body(resp: Any, label: str) -> Any | None:
    """Sync entry point kept for callers holding a response; the scrape uses the worker."""
    return _decode_body(resp.content or b"", str(resp.headers.get("content-type") or ""), label)


def _decode_slice(
    body: bytes | bytearray, content_type: str, label: str
) -> tuple[Any | None, list[dict]]:
    """One day slice: JSON, fingerprint, wire schema (E3 worker thread)."""
    data = _decode_body(body, content_type, label)
    if data is None:
        return None, []
    # SR4-3i: the page key and every event's bets[] are validated
    # before the parser reads them; a drifted feed drops the book.
    observe(BOOKMAKER_ID, "prematch-events", data)
    events = validate_wwin_events(data, book=BOOKMAKER_ID)
    return data, events


def _request_market_ids() -> list[int | str]:
    """Return the bet IDs requested from WWIN's prematch feed."""
    ids: set[int | str] = {2}  # first-half 1X2 remains an experimental feed
    # First-half goal totals share id 2's request (two ids per call);
    # second-half totals take one more request per day window.
    ids.update(HALF_TOTALS_IDS)
    for market_type in (
        MarketType.MATCH_RESULT,
        MarketType.DOUBLE_CHANCE,
        MarketType.BTTS,
        MarketType.OVER_UNDER_0_5,
        MarketType.OVER_UNDER_1_5,
        MarketType.OVER_UNDER_2_5,
        MarketType.OVER_UNDER_3_5,
        MarketType.OVER_UNDER_4_5,
        MarketType.OVER_UNDER_5_5,
    ):
        ids.update(ids_for("wwin", "prematch", market_type))
    ordered: list[int | str] = [
        sid for sid in (95, 6, 3, 11, 2, *HALF_TOTALS_IDS) if sid in ids
    ]
    known = set(ordered)
    ordered.extend(sorted((sid for sid in ids if sid not in known), key=str))
    return ordered

# Verified WWIN market ids (football).
# 95 = full-time 1X2, 6 = double chance, 3 = BTTS (Yes/No),
# 11 = totals with the line in `spec` ("total=2,5"),
# 2 = half-time 1X2 (first half result, t: 1/X/2).
# 446 = "1. pol. - zbir golova" (first-half goal totals, line in `spec`),
# named in the site's staticContent markets table (2026-11-28 capture,
# docs/evidence/2026-11-28-half-totals/). 53 is "1. pol. - zbir kartona"
# (first-half cards, never read); 710 = "2. pol. - zbir golova".
# Handicap (7, 10), HT/FT (4), advance "Prolaz" (476),
# Asian totals (443), correct score (51) etc. are deliberately excluded.
WWIN_OU_LINES = {
    "0,5": MarketType.OVER_UNDER_0_5,
    "1,5": MarketType.OVER_UNDER_1_5,
    "2,5": MarketType.OVER_UNDER_2_5,
    "3,5": MarketType.OVER_UNDER_3_5,
    "4,5": MarketType.OVER_UNDER_4_5,
    "5,5": MarketType.OVER_UNDER_5_5,
}


# The single registry-resolution step of :func:`_build_markets_from_bets`, at
# module scope so the WWIN resolution path is directly testable (M9-10: the
# shared resolver, bound to this book).
_wwin_registered_spec = spec_resolver("wwin")


FIRST_HALF_TOTALS_ID = 446
SECOND_HALF_TOTALS_ID = 710
HALF_TOTALS_IDS = {
    FIRST_HALF_TOTALS_ID: MarketType.FIRST_HALF_OU,
    SECOND_HALF_TOTALS_ID: MarketType.SECOND_HALF_OU,
}


def _half_totals(bets: list, bet_type: int) -> list[Market]:
    """Half goal totals (446 first, 710 second) at the 0.5/1.5/2.5 lines.

    Each line needs exactly one bet whose outcomes are one Over and one
    Under; a line seen twice, or with any other outcome, is dropped.
    """
    prices: dict[str, tuple[float | None, float | None]] = {}
    seen: set[str] = set()
    for bet in bets:
        if not isinstance(bet, dict) or bet.get("idBt") != bet_type:
            continue
        raw = str(bet.get("spec") or "")
        if not raw.startswith("total="):
            continue
        line = half_line(raw.removeprefix("total="))
        if line is None:
            continue
        if line in seen:
            prices.pop(line, None)
            continue
        seen.add(line)
        sides: dict[str, float] = {}
        valid = True
        odds = bet.get("odds")
        if not isinstance(odds, list):
            continue  # a malformed odds list prices nothing
        for odd in odds:
            if not isinstance(odd, dict) or odd.get("isv", 1) == 0:
                continue
            label = str(odd.get("t") or "")
            if label not in ("Over", "Under") or label in sides:
                valid = False
                break
            try:
                sides[label] = float(odd.get("va") or 0.0)
            except (TypeError, ValueError):
                valid = False
                break
        if valid:
            prices[line] = (sides.get("Over"), sides.get("Under"))
    return half_ou_markets(HALF_TOTALS_IDS[bet_type], prices, source_id=str(bet_type))


def _build_markets_from_bets(bets: list) -> list[Market]:
    """Map registered WWIN prematch bet IDs into internal markets."""
    markets: list[Market] = []
    for bet_type in HALF_TOTALS_IDS:
        markets.extend(_half_totals(bets, bet_type))

    def read_odds(bet: dict) -> list[OddsValue]:
        odds: list[OddsValue] = []
        raw = bet.get("odds")
        for o in raw if isinstance(raw, list) else []:
            if not isinstance(o, dict):
                continue
            label = str(o.get("t") or "")
            try:
                value = float(o.get("va", 0.0))
            except (ValueError, TypeError):
                continue
            if value >= 1.01 and o.get("isv", 1) != 0:
                odds.append(OddsValue(label=label, value=value))
        return odds

    def registered_spec(bet_id, market_type: MarketType, line: float | None = None) -> Any:
        return _wwin_registered_spec("prematch", bet_id, market_type, line=line)

    for bet in bets:
        if not isinstance(bet, dict):
            continue
        bet_id = bet.get("idBt")
        odds = read_odds(bet)

        if bet_id == 95:
            spec = registered_spec(bet_id, MarketType.MATCH_RESULT)
            if spec is None:
                continue
            by_label = {o.label: o for o in odds if o.label in spec.labels}
            if len(by_label) >= spec.min_legs and set(by_label).issubset(spec.labels):
                markets.append(Market(
                    market_type=MarketType.MATCH_RESULT,
                    odds=[by_label[label] for label in ("1", "X", "2") if label in by_label],
                    source_id=str(bet_id),
                ))
        elif bet_id == 6:
            spec = registered_spec(bet_id, MarketType.DOUBLE_CHANCE)
            if spec is None:
                continue
            by_label = {o.label: o for o in odds if o.label in spec.labels}
            if len(by_label) >= spec.min_legs and set(by_label).issubset(spec.labels):
                markets.append(Market(
                    market_type=MarketType.DOUBLE_CHANCE,
                    odds=[by_label[label] for label in ("1X", "12", "X2") if label in by_label],
                    source_id=str(bet_id),
                ))
        elif bet_id == 3:
            spec = registered_spec(bet_id, MarketType.BTTS)
            if spec is None:
                continue
            by_label = {o.label: o for o in odds}
            gg = by_label.get("Yes")
            ng = by_label.get("No")
            btts_odds = [
                OddsValue(label=label, value=value)
                for label, value in (("GG", gg.value if gg else None), ("NG", ng.value if ng else None))
                if value is not None
            ]
            actual = {odd.label for odd in btts_odds}
            if (
                spec is not None
                and gg
                and ng
                and len(actual) >= spec.min_legs
                and actual.issubset(spec.labels)
            ):
                markets.append(
                    Market(market_type=MarketType.BTTS, odds=btts_odds, source_id=str(bet_id))
                )
        elif bet_id == 2:
            # First-half 1X2 is an experimental market retained outside the
            # core registry; keep the historical payload support.
            by_label = {o.label: o for o in odds if o.label in ("1", "X", "2")}
            if set(by_label) == {"1", "X", "2"}:
                markets.append(Market(
                    market_type=MarketType.FIRST_HALF_1X2,
                    odds=[by_label[label] for label in ("1", "X", "2")],
                    source_id=str(bet_id),
                ))
        elif bet_id == 11:
            raw_spec = str(bet.get("spec") or "")
            line = raw_spec.replace("total=", "").strip()
            canonical_line = line.replace(",", ".")
            market_type = WWIN_OU_LINES.get(line)
            if market_type is None:
                market_type = next(
                    (
                        mt
                        for key, mt in WWIN_OU_LINES.items()
                        if key.replace(",", ".") == canonical_line
                    ),
                    None,
                )
            if market_type is None:
                continue
            try:
                line_value = float(canonical_line)
            except ValueError:
                continue
            spec = registered_spec(bet_id, market_type, line=line_value)
            if spec is None:
                continue
            over = next((o for o in odds if o.label.lower() == "over"), None)
            under = next((o for o in odds if o.label.lower() == "under"), None)
            ou_odds = [
                OddsValue(label=label, value=value)
                for label, value in (
                    (f"Over {canonical_line}", over.value if over else None),
                    (f"Under {canonical_line}", under.value if under else None),
                )
                if value is not None
            ]
            actual = {odd.label for odd in ou_odds}
            if (
                spec is not None
                and over
                and under
                and len(actual) >= spec.min_legs
                and actual.issubset(spec.labels)
            ):
                markets.append(
                    Market(market_type=market_type, odds=ou_odds, source_id=str(bet_id))
                )
        elif bet_id in HALF_TOTALS_IDS:
            continue  # read by _half_totals above
        else:
            if bet_id is not None:
                record_unmapped("wwin", bet_id)
    return markets


def _remember_countries(data: object, countries: dict[object, str]) -> None:
    """Collect ``categories`` (country id -> name); events carry only ``idc``."""
    if not isinstance(data, dict):
        return
    for category in data.get("categories") or []:
        if isinstance(category, dict) and category.get("id") is not None:
            countries[category["id"]] = str(category.get("cname") or "")


def _country(event: dict, countries: dict[object, str]) -> str:
    return str(event.get("cname") or countries.get(event.get("idc")) or "")


def _build_matches(
    results: list[tuple[int, str, list[dict]]], countries: dict[object, str]
) -> list[Match]:
    """Merge the day slices by event id and build matches (E3 worker thread)."""
    all_matches: list[Match] = []
    seen_ids: set[str] = set()
    # Merge by day then by event_id
    by_day: dict[int, dict[str, dict]] = {}
    for day_offset, _bets, events in results:
        bucket = by_day.setdefault(day_offset, {})
        for event in events:
            if not isinstance(event, dict) or event.get("id") is None:
                continue
            event_id = str(event["id"])
            if event_id not in bucket:
                bucket[event_id] = {**event, "bets": []}
            bucket[event_id]["bets"].extend(event.get("bets", []) or [])

    for day_offset in sorted(by_day.keys()):
        merged = by_day[day_offset]
        for event_id, event in merged.items():
            if event_id in seen_ids:
                continue
            seen_ids.add(event_id)
            home = str(event.get("hname") or "").strip()
            away = str(event.get("aname") or "").strip()
            if not home or not away:
                continue

            markets = _build_markets_from_bets(event.get("bets", []) or [])
            if not markets:
                continue

            kickoff = None
            start = event.get("startTime")
            if isinstance(start, int | float) and start > 0:
                kickoff = datetime.fromtimestamp(start, tz=UTC).replace(tzinfo=None)

            all_matches.append(Match(
                bookmaker=BOOKMAKER_ID,
                home_team=home,
                away_team=away,
                league=qualify_league(str(event.get("tname") or ""), _country(event, countries)) or "Fudbal",
                country=_country(event, countries),
                kickoff=kickoff,
                markets=markets,
                url=f"{BASE_URL}/kladjenje/",
                match_code=event_id,
                event_id=event_id,
                betradar_id=betradar_id(event.get("brid")),
                deep_link_verified=False,
                fetched_at=utcnow(),
            ))
    return all_matches


class WWINScraper:
    """Scraper for wwin.ba — direct HTTP against the REST API (SR12-6)."""

    async def fetch_and_parse(self, scan_time: datetime | None = None) -> list[Match]:
        all_matches: list[Match] = []
        now = aware_utc(scan_time)

        countries: dict[object, str] = {}
        async with transport_client(BOOKMAKER_ID, "prematch") as client:
            # The events endpoint accepts at most two bet ids per call, so fetch
            # the markets in groups and merge by event id. P2: parallel fetch with retry.
            request_ids = _request_market_ids()
            bet_groups = tuple(
                ",".join(str(sid) for sid in request_ids[start:start + 2])
                for start in range(0, len(request_ids), 2)
            )
            sem = asyncio.Semaphore(6)

            async def fetch_one(day_offset: int, bets: str) -> tuple[int, str, list[dict]]:
                day_start = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=day_offset)
                tfrom = int((day_start - timedelta(hours=1)).timestamp())
                tto = int((day_start + timedelta(days=1, hours=2)).timestamp())

                async def send() -> Any:
                    async with sem:
                        return await fetch_with_retry(
                            client,
                            f"{API_ROOT}/PrematchEvents/events",
                            params={
                                "key": "bs",
                                "bets": bets,
                                "tfrom": str(tfrom),
                                "tto": str(tto),
                                "spid": str(FOOTBALL_SPORT_ID),
                            },
                            headers={"Accept": "application/json, text/plain, */*", "Referer": f"{BASE_URL}/kladjenje/"},
                            policy=policy_for(BOOKMAKER_ID, "prematch"),
                        )

                resp = await send()
                # E3: decode, fingerprint and validate off the event loop; only
                # the body's bytes and content type cross to the worker.
                headers = getattr(resp, "headers", None) or {}
                data, events = await offload(
                    _decode_slice,
                    getattr(resp, "content", None) or b"",
                    str(headers.get("content-type") or ""),
                    f"prematch day {day_offset}",
                )
                if data is None:
                    return day_offset, bets, []
                _remember_countries(data, countries)
                return day_offset, bets, events

            # A refused slice fails the book at once: the siblings are
            # cancelled, so the queued day windows are never requested.
            results = await gather_or_cancel(
                fetch_one(d, b)
                for d in range(prematch_day_windows())
                for b in bet_groups
            )

            # E3: merging the slices and building every match off the loop.
            all_matches = await offload(_build_matches, results, countries)

        logger.info(f"[WWIN] Prematch total: {len(all_matches)} matches")
        return all_matches

    async def scrape(
        self,
        *,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        # SR6-2: part of the shared adapter contract; the page walk covers every
        # listed sport, so the filter is accepted and unused.
        return await self.fetch_and_parse(scan_time=scan_time)
