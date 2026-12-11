"""
Mozzartbet Scraper — the Bosnian Mozzart portal API (plain HTTP)

The book's Bosnian offer is read from www.mozzart.ba, the Mozzart brand's
Bosnian portal: the same betting platform as www.mozzartbet.ba with an
unauthenticated JSON API and no Cloudflare, so the book no longer needs the
shared browser. Measured 2026-11-21 (SR12-6): every shared fixture carries the
same numeric event id (1,062 of 1,062 rows), team names are byte-equal, and a
close-in-time A/B found identical odds on every compared leg (455/455 over 30
events across the scanner's five families); evidence and tables live in
``docs/evidence/2026-11-21-sr12-6-scan/README.md``. Player-facing links stay
www.mozzartbet.ba (the operator's curated destinations).

Three endpoints, all same-origin JSON on https://www.mozzart.ba:

* ``POST /betOffer2``      — the fixture list (``size``/``offset`` pages,
  ``total`` bounds the walk; rows carry no odds)
* ``GET  /getAllGames``    — the market catalog (group name -> subgame ids)
* ``POST /getBettingOdds`` — batched odds, 50 match ids per call, the
  scanner's five market groups requested as one subgame set

Each batch's rows are re-keyed onto the platform's own wire shape (game id
1/2/3/130/4, ``subgame.name`` labels) and read by the same parser and market
registry the mozzartbet.ba flow used, so the emitted ``Match`` objects keep
their exact identity: book, event id, teams, kickoff, league and labels.
"""

import asyncio
import logging
from datetime import datetime
from typing import Any

from engine.market_registry import lookup_type, record_unmapped, registered_spec
from engine.structural_drift import observe, observe_shape
from engine.timeutil import utcnow
from models.schemas import Market, MarketType, Match, OddsValue
from scrapers import native
from scrapers.base import gather_or_cancel, offload
from scrapers.common import half_ou_from_ranges, not_json_error, parse_dt, response_json
from scrapers.cost import record_list_walk
from scrapers.errors import ScrapeError, ScrapeKind, classify_exception
from scrapers.retry import fetch_with_retry
from scrapers.transport import policy_for, transport_client
from scrapers.wire_schemas import (
    record_unknown_keys,
    validate_mozzart_ba_catalog,
    validate_mozzart_ba_list,
    validate_mozzart_ba_odds,
)

logger = logging.getLogger(__name__)

BOOKMAKER_ID = "mozzartbet"
FOOTBALL_SPORT_ID = 1
# Player-facing links stay the operator's curated mozzartbet.ba pages; only
# the data retrieval moved to the portal API (SR12-6).
BASE_URL = "https://www.mozzartbet.ba"
API_BASE = "https://www.mozzart.ba"
API_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "X-Requested-With": "XMLHttpRequest",
    "Referer": f"{API_BASE}/bs/kladjenje-2018",
    "Origin": API_BASE,
}

# The scanner's five families, keyed by the platform's own game short name and
# re-keyed onto the platform's game ids, so the market registry, the parser
# and the labels stay exactly the ones the mozzartbet.ba flow used. The ids
# are not hardcoded: ``getAllGames`` names the catalog's union group and one
# ``getBettingOdds`` discovery probe (the same endpoint the batches use) names
# every id in it, so an id rotation or a renamed display group is learned per
# scrape rather than breaking it.
FAMILIES: dict[str, tuple[int, str]] = {
    "ki": (1, "Konačan ishod"),
    "ds": (2, "Dupla šansa"),
    "ug": (3, "Ukupno golova"),
    "tgg": (130, "Oba tima daju gol"),
    "1pp": (4, "Prvo poluvrijeme"),
    # Half-time goal ranges (captured 2026-11-28, docs/evidence/
    # 2026-11-28-half-totals/); the platform's own game ids 8 and 9. Parsed by
    # exact short name before the full-time totals branch, whose name test
    # ("ukupno golova") would otherwise also match these games.
    "1ug": (8, "Ukupno golova prvo poluvrijeme"),
    "2ug": (9, "Ukupno golova drugo poluvrijeme"),
}

# The pick labels inside each family that the platform parser consumes
# (``_map_outcome_label`` and the totals line map). A probe row carrying a
# label outside its family's set is learned and then ignored by the parser,
# exactly as the mozzartbet.ba flow ignored the offer rows it did not price.
FAMILY_LABELS: dict[str, frozenset[str]] = {
    "ki": frozenset({"1", "x", "2"}),
    "ds": frozenset({"1x", "12", "x2"}),
    "ug": frozenset({
        "2+", "0-1", "3+", "0-2", "4+", "0-3", "5+", "0-4", "6+", "0-5",
    }),
    "tgg": frozenset({"gg", "ng", "da", "ne"}),
    "1pp": frozenset({"1", "x", "2"}),
    "1ug": frozenset({"0", "1+", "0-1", "2+", "0-2", "3+"}),
    "2ug": frozenset({"0", "1+", "0-1", "2+", "0-2", "3+"}),
}

# The half families are read when the discovery probe names them, but their
# absence never costs another probe or a scan note: a fixture without a
# half-time offer is ordinary, not a degraded catalog.
OPTIONAL_FAMILIES = frozenset({"1ug", "2ug"})

# Half-time families -> market type (ranges priced by half_ou_from_ranges).
HALF_FAMILIES: dict[str, MarketType] = {
    "1ug": MarketType.FIRST_HALF_OU,
    "2ug": MarketType.SECOND_HALF_OU,
}

# The catalog's union group: every priced subgame of the sport, so the one
# discovery probe sees all five families whatever the display groups are
# called (measured 2026-11-21: the plain double-chance trio lives only here).
DISCOVERY_GROUP = "Kompletna ponuda"

# The list page size the SPA's own filters use is 15; the endpoint accepts
# larger pages (measured 2026-11-21: 50, 100 and 200 all answer), so the walk
# reads 100-row pages: ~11 requests for the whole football feed instead of ~69.
LIST_PAGE_SIZE = 100
# The odds endpoint measured a hard cap between 50 and 100 match ids per call
# (100 ids returns an empty list), so batches stay at the measured-safe 50.
ODDS_BATCH_SIZE = 50
# SR10-7's rule for the batched offer walk: a degrading endpoint must cost
# fewer requests than a healthy one. After this many consecutive failed
# batches (each already retried once per attempt inside the retry budget)
# the scrape stops asking and keeps the matches already priced.
ODDS_FAILURE_LIMIT = 3
# Odds batches in flight. The batches start only once the whole list is read
# and checked against ``total`` (a partial list must cost no odds request,
# SR11-7), so they never overlap the list walk; the small window keeps the
# portal's sub-second responses flowing without piling up 4 MB bodies.
ODDS_CONCURRENCY = 4
# List pages in flight after the first page (E1). The first page goes alone and
# names ``total``, so the remaining offsets are known and requested
# concurrently: the same pages a sequential walk asks for, under the same
# per-book limiter.
LIST_CONCURRENCY = 4
# How many fixtures the discovery probe may read before a family that priced
# no scanner pick is reported as absent instead of probed further.
DISCOVERY_PROBES = 5
# Batch failures that fail the whole book instead of counting towards the
# SR10-7 stop: a changed wire shape, a rate limiter, a challenge.
_FAIL_BOOK_KINDS = frozenset({
    ScrapeKind.SCHEMA_DRIFT, ScrapeKind.RATE_LIMITED, ScrapeKind.BLOCKED,
})

# ---- Standalone helpers (no class dependency) ----

_parse_datetime = parse_dt


def _extract_team_name(val) -> str:
    if not val:
        return ""
    if isinstance(val, dict):
        return str(val.get("name", val.get("shortName", "")))
    return str(val) if isinstance(val, str) else ""


def _extract_teams(event: dict) -> tuple[str, str]:
    home_keys = [
        "home", "homeTeam", "home_team", "participant1", "homeParticipant",
        "teamHome", "team1", "Home", "homeTeamName", "hostTeam"
    ]
    away_keys = [
        "visitor", "guest", "guestTeam", "awayTeam", "away_team", "participant2",
        "guestParticipant", "teamAway", "team2", "Away", "awayTeamName", "visitorTeam"
    ]
    home = ""
    for k in home_keys:
        v = event.get(k)
        if v:
            home = _extract_team_name(v)
            if home:
                break
    away = ""
    for k in away_keys:
        v = event.get(k)
        if v:
            away = _extract_team_name(v)
            if away:
                break
    if not home or not away:
        name = str(event.get("name", event.get("matchName", event.get("eventName", ""))))
        if " - " in name:
            parts = name.split(" - ", 1)
            home = home or parts[0].strip()
            away = away or parts[1].strip()
    return home.strip(), away.strip()


def _extract_league(event: dict) -> str:
    for k in ["leagueName", "league", "competitionName", "competition",
              "tournamentName", "tournament", "championship", "League"]:
        v = event.get(k)
        if v:
            if isinstance(v, dict):
                name = v.get("name", v.get("shortName", ""))
                if name:
                    return str(name)
            elif isinstance(v, str) and v:
                return v
    return ""


def _extract_kickoff(event: dict) -> datetime | None:
    for k in ["startTime", "kickOffTime", "kickOff", "kickoff", "startAt", "date",
              "matchTime", "eventDate", "startDate", "timestamp", "dateTime"]:
        v = event.get(k)
        if v:
            dt = _parse_datetime(v)
            if dt:
                return dt
    return None


def _map_outcome_label(label: str, market_type: MarketType) -> str:
    raw = str(label).strip()
    rl = raw.lower()
    if market_type == MarketType.MATCH_RESULT:
        if raw in ("1", "Home"):
            return "1"
        if rl in ("x", "draw", "neriješeno", "remi"):
            return "X"
        if raw in ("2", "Away"):
            return "2"
        return raw
    if market_type in (MarketType.OVER_UNDER_1_5, MarketType.OVER_UNDER_2_5, MarketType.OVER_UNDER_3_5):
        t = {"OVER_UNDER_1_5": "1.5", "OVER_UNDER_2_5": "2.5", "OVER_UNDER_3_5": "3.5"}[market_type.name]
        if rl in ("over", "vise", "više", "3+") or "over" in rl:
            return f"Over {t}"
        if rl in ("under", "manje", "0-2") or "under" in rl:
            return f"Under {t}"
        return raw
    if market_type == MarketType.BTTS:
        if rl in ("gg", "da", "yes", "both", "gol-gol"):
            return "GG"
        if rl in ("ng", "ne", "no"):
            return "NG"
        return raw
    if market_type == MarketType.DOUBLE_CHANCE:
        u = raw.upper()
        if u in ("1X", "12", "X2"):
            return u
        return raw
    return raw


def _parse_markets(
    event: dict,
    mode: str = "prematch",
    bookmaker: str = BOOKMAKER_ID,
) -> list[Market]:
    markets: list[Market] = []
    raw_odds = event.get("odds")
    if not raw_odds or not isinstance(raw_odds, list):
        return markets

    mr_odds: list[OddsValue] = []
    dc_odds: list[OddsValue] = []
    btts_dict: dict[str, float] = {}
    ht_odds: list[OddsValue] = []
    ou_dict: dict[str, dict[str, float]] = {
        "1.5": {}, "2.5": {}, "3.5": {}, "4.5": {}, "5.5": {}
    }
    half_ranges: dict[str, dict[str, float]] = {short: {} for short in HALF_FAMILIES}

    for o in raw_odds:
        if not isinstance(o, dict):
            continue
        game = o.get("game") or {}
        subgame = o.get("subgame") or {}
        raw_gid = game.get("id") if isinstance(game, dict) else None
        gid: int | str | None
        if isinstance(raw_gid, str) and raw_gid.isdigit():
            gid = int(raw_gid)
        else:
            gid = raw_gid
        gshort = str(game.get("shortName", "") if isinstance(game, dict) else "").lower()
        gname = str(game.get("name", "") if isinstance(game, dict) else "").lower()

        # Qualification/advance games ("ko ide dalje", "prolaz", ...) are not
        # match results — always exclude them.
        if any(w in f"{gshort} {gname}" for w in ("dalje", "prolaz", "kvalifikacije")):
            if gid is not None:
                record_unmapped(bookmaker, gid, context=f"{gshort} {gname}")
            continue

        sname = str(subgame.get("name", "") if isinstance(subgame, dict) else "").strip()

        try:
            val = float(o["value"]) if o.get("value") else 0.0
        except (ValueError, TypeError):
            continue
        if val < 1.01:
            continue

        # Half-time totals first, by exact short name: "ukupno golova prvo
        # poluvrijeme" must never reach the full-time totals branch below.
        if gshort in HALF_FAMILIES or ("poluvrijeme" in gname and "ukupno golova" in gname):
            if gshort in HALF_FAMILIES and mode == "prematch":
                half_ranges[gshort].setdefault(sname, val)
            continue

        # 1X2 (Game id=1 or ki / konačan ishod)
        if gid == 1 or gshort == "ki" or "konačan ishod" in gname or "konacan ishod" in gname:
            spec = registered_spec(
                bookmaker, mode, gid if gid is not None else gname, MarketType.MATCH_RESULT
            )
            label = _map_outcome_label(sname, MarketType.MATCH_RESULT)
            if spec is not None and label in spec.labels:
                mr_odds.append(OddsValue(label=label, value=val))

        # Double Chance (Game id=2 or ds / dupla šansa)
        elif gid == 2 or gshort == "ds" or "dupla šansa" in gname or "dupla sansa" in gname:
            spec = registered_spec(
                bookmaker, mode, gid if gid is not None else gname, MarketType.DOUBLE_CHANCE
            )
            label = _map_outcome_label(sname, MarketType.DOUBLE_CHANCE)
            if spec is not None and label in spec.labels:
                dc_odds.append(OddsValue(label=label, value=val))

        # BTTS (Game id=130 or tgg / oba tima daju gol)
        elif gid == 130 or gshort == "tgg" or "oba tima daju gol" in gname:
            spec = registered_spec(
                bookmaker, mode, gid if gid is not None else gname, MarketType.BTTS
            )
            s_lower = sname.lower()
            if spec is not None and s_lower in ("gg", "da"):
                btts_dict["GG"] = val
            elif spec is not None and s_lower in ("ng", "ne"):
                btts_dict["NG"] = val

        # Total Goals Over/Under (Game id=3 or ug / ukupno golova)
        elif gid == 3 or gshort == "ug" or "ukupno golova" in gname:
            line_name = {
                "2+": "1.5", "0-1": "1.5",
                "3+": "2.5", "0-2": "2.5",
                "4+": "3.5", "0-3": "3.5",
                "5+": "4.5", "0-4": "4.5",
                "6+": "5.5", "0-5": "5.5",
            }.get(sname)
            market_type = {
                "1.5": MarketType.OVER_UNDER_1_5,
                "2.5": MarketType.OVER_UNDER_2_5,
                "3.5": MarketType.OVER_UNDER_3_5,
                "4.5": MarketType.OVER_UNDER_4_5,
                "5.5": MarketType.OVER_UNDER_5_5,
            }.get(line_name or "")
            spec = (
                registered_spec(
                    bookmaker,
                    mode,
                    gid if gid is not None else gname,
                    market_type,
                    line=float(line_name),
                )
                if market_type is not None and line_name is not None
                else None
            )
            if spec is not None and line_name is not None:
                if sname in ("2+", "3+", "4+", "5+", "6+"):
                    label = f"Over {line_name}"
                else:
                    label = f"Under {line_name}"
                if label in spec.labels:
                    ou_dict[line_name][label] = val

        # First-half 1X2 (game id=4 / 1pp). Experimental, like Betole's: the
        # family has no registry row and the labels are the plain 1/X/2.
        elif gid == 4 or gshort == "1pp":
            label = _map_outcome_label(sname, MarketType.MATCH_RESULT)
            if label in ("1", "X", "2"):
                ht_odds.append(OddsValue(label=label, value=val))
        else:
            if gid is not None:
                record_unmapped(bookmaker, gid, context=f"{gshort} {gname}")

    # Only accept 1X2 when the registered minimum and label set are satisfied.
    mr_spec = lookup_type(bookmaker, mode, 1, MarketType.MATCH_RESULT)
    if (
        mr_spec is not None
        and len({o.label for o in mr_odds}) >= mr_spec.min_legs
        and {o.label for o in mr_odds}.issubset(mr_spec.labels)
    ):
        markets.append(
            Market(market_type=MarketType.MATCH_RESULT, odds=mr_odds, source_id="1")
        )

    dc_spec = lookup_type(bookmaker, mode, 2, MarketType.DOUBLE_CHANCE)
    if (
        dc_spec is not None
        and len({o.label for o in dc_odds}) >= dc_spec.min_legs
        and {o.label for o in dc_odds}.issubset(dc_spec.labels)
    ):
        markets.append(
            Market(market_type=MarketType.DOUBLE_CHANCE, odds=dc_odds, source_id="2")
        )

    btts_spec = lookup_type(bookmaker, mode, 130, MarketType.BTTS)
    btts_odds = [
        OddsValue(label=label, value=btts_dict[label])
        for label in ("GG", "NG")
        if label in btts_dict
    ]
    actual = {odd.label for odd in btts_odds}
    if (
        btts_spec is not None
        and len(actual) >= btts_spec.min_legs
        and actual.issubset(btts_spec.labels)
    ):
        markets.append(
            Market(market_type=MarketType.BTTS, odds=btts_odds, source_id="130")
        )

    if len({o.label for o in ht_odds}) == 3:
        markets.append(
            Market(
                market_type=MarketType.FIRST_HALF_1X2,
                odds=ht_odds,
                source_id="4",
            )
        )

    mt_map = {
        "1.5": MarketType.OVER_UNDER_1_5,
        "2.5": MarketType.OVER_UNDER_2_5,
        "3.5": MarketType.OVER_UNDER_3_5,
        "4.5": MarketType.OVER_UNDER_4_5,
        "5.5": MarketType.OVER_UNDER_5_5,
    }
    for thresh, odds_map in ou_dict.items():
        over_label = f"Over {thresh}"
        under_label = f"Under {thresh}"
        market_type = mt_map[thresh]
        spec = lookup_type(
            bookmaker, mode, 3, market_type, line=float(thresh)
        )
        ou_odds = [
            OddsValue(label=label, value=odds_map[label])
            for label in (over_label, under_label)
            if label in odds_map
        ]
        actual = {odd.label for odd in ou_odds}
        if (
            spec is not None
            and len(actual) >= spec.min_legs
            and actual.issubset(spec.labels)
        ):
            markets.append(
                Market(market_type=market_type, odds=ou_odds, source_id="3")
            )

    for short, market_type in HALF_FAMILIES.items():
        markets += half_ou_from_ranges(
            market_type, half_ranges[short], source_id=str(FAMILIES[short][0])
        )

    return markets


def _event_to_match(event: dict, seen: set, live: bool = False) -> Match | None:
    home, away = _extract_teams(event)
    if not home or not away:
        return None
    mid = str(event.get("id", event.get("matchId", event.get("eventId", ""))))
    # Prefer the event ID for dedup — team-name pairs drop 2nd meetings of the same teams
    code = mid if mid else f"{home}|{away}"
    if code in seen:
        return None
    seen.add(code)
    league = _extract_league(event)
    kickoff = _extract_kickoff(event)
    markets = _parse_markets(event, mode="live" if live else "prematch")
    if not markets:
        return None
    return Match(
        bookmaker=BOOKMAKER_ID, home_team=home, away_team=away, league=league,
        kickoff=kickoff, markets=markets,
        url=f"{BASE_URL}/sr/{'uzivo' if live else 'kladjenje'}/sport/1", match_code=mid,
        event_id=mid, deep_link_verified=False,
        is_live=live,
        fetched_at=utcnow(),
    )

# ---- Portal-API helpers ----


def _list_body(size: int, offset: int) -> dict:
    """The ``betOffer2`` page query, the SPA's own filter shape."""
    return {
        "sportIds": [FOOTBALL_SPORT_ID], "competitionIds": [],
        "exceptSportIds": None, "exceptCompetitionIds": None, "lastN": None,
        "matchId": None, "matchIds": None, "changedFromTime": None,
        "changedToTime": None, "requestId": None, "sort": "bycompetition",
        "packOnlyPriority": True, "date": "all", "size": size, "offset": offset,
        "es": True, "selected_status": "all",
    }


def resolve_discovery_ids(catalog: dict) -> list[int]:
    """The union group's subgame ids, by exact catalog group name.

    The union group is the one declaration the adapter needs: the discovery
    probe names every id in it, so a renamed display group or a rotated id is
    learned per scrape. A missing union group is a missing declaration: the
    caller fails the book.
    """
    football = catalog.get(str(FOOTBALL_SPORT_ID)) or []
    for group in football:
        if not isinstance(group, dict):
            continue
        if group.get("name") == DISCOVERY_GROUP:
            # The captured group repeats ids in its display order; a request
            # carries each id once.
            seen: set[int] = set()
            ordered: list[int] = []
            for sid in group.get("subgameIds") or []:
                sid = int(sid)
                if sid not in seen:
                    seen.add(sid)
                    ordered.append(sid)
            return ordered
    raise ScrapeError(
        ScrapeKind.SCHEMA_DRIFT,
        f"mozzart.ba catalog has no {DISCOVERY_GROUP!r} group",
    )


def learn_family_table(rows: list) -> dict[int, tuple[int, str, str]]:
    """Subgame id -> (game id, short name, group name) for the five families.

    Reads one discovery row's ``subGame`` metadata (the response names every
    id it priced) and keeps the ids whose family and label the parser
    consumes. A family that priced no consumed label on the probed match is
    simply absent from the table; the caller reports it.
    """
    meta: dict[int, tuple[int, str, str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        kodds = row.get("kodds")
        if not isinstance(kodds, dict):
            continue
        for sid, odd in kodds.items():
            if not isinstance(odd, dict) or not str(sid).isdigit():
                continue
            sub = odd.get("subGame")
            if not isinstance(sub, dict):
                continue
            short = str(sub.get("gameShortName", "")).lower()
            family = FAMILIES.get(short)
            if family is None:
                continue
            label = str(sub.get("subGameName", "")).strip().lower()
            if label not in FAMILY_LABELS[short]:
                continue
            gid, gname = family
            meta[int(sid)] = (gid, short, gname)
    return meta


def _synthesize_event(match: dict, kodds: dict, meta: dict) -> dict | None:
    """One fixture row + its ``kodds`` as the platform's own wire shape.

    The ids, teams, kickoff and league are the row's own (SR11-3: identity
    comes from the payload); each priced, offered (``ACTIVE``) pick becomes a
    ``{game, subgame, value}`` row with the family's game id and the pick's
    own label, so the parser and the registry see exactly the shape the
    mozzartbet.ba flow produced. ``None`` when the row carries no odds.
    """
    odds: list[dict] = []
    for sid, odd in kodds.items():
        if not isinstance(odd, dict):
            continue
        if odd.get("winStatus") not in (None, "ACTIVE"):
            continue
        value = odd.get("value")
        if value is None:
            continue
        try:
            float(value)
        except (TypeError, ValueError):
            continue
        game_meta = meta.get(int(sid)) if str(sid).isdigit() else None
        if game_meta is None:
            continue
        gid, short, gname = game_meta
        sub = odd.get("subGame") or {}
        label = str(sub.get("subGameName", "")) if isinstance(sub, dict) else ""
        odds.append({
            "game": {"id": gid, "shortName": short, "name": gname},
            "subgame": {"name": label},
            "value": value,
        })
    if not odds:
        return None
    parts = match.get("participants") or []
    names = [
        p.get("name") for p in parts if isinstance(p, dict)
    ][:2]
    competition = match.get("competition") or {}
    return {
        "id": match.get("id"),
        "home": {"name": names[0]} if names else None,
        "visitor": {"name": names[1]} if len(names) > 1 else None,
        "startTime": match.get("startTime"),
        "competition": {
            "id": competition.get("id"), "name": competition.get("name"),
        } if isinstance(competition, dict) else None,
        "odds": odds,
    }


def _decode_list_page(resp: Any, offset: int) -> dict:
    """One ``betOffer2`` page: JSON, fingerprint, wire schema (SR11-2)."""
    fast = native.decode("mozzart_list_page", resp)
    if fast is not None:
        page_fast, informative, points, optional, unknown = fast
        observe_shape(BOOKMAKER_ID, "betoffer2", informative, points, optional)
        record_unknown_keys(unknown, book=BOOKMAKER_ID)
        return page_fast
    try:
        payload = response_json(resp)
    except ValueError as exc:
        raise not_json_error(BOOKMAKER_ID, f"betOffer2 offset {offset}", exc) from exc
    observe(BOOKMAKER_ID, "betoffer2", payload)
    page = validate_mozzart_ba_list(payload, book=BOOKMAKER_ID)
    return {"total": page.total, "matches": page.matches}


def _decode_catalog(resp: Any) -> dict:
    """The ``getAllGames`` catalog: JSON, fingerprint, wire schema."""
    try:
        payload = response_json(resp)
    except ValueError as exc:
        raise not_json_error(BOOKMAKER_ID, "getAllGames catalog", exc) from exc
    observe(BOOKMAKER_ID, "allgames", payload)
    return validate_mozzart_ba_catalog(payload, book=BOOKMAKER_ID)


def _decode_odds_batch(resp: Any, endpoint: str) -> list:
    """One ``getBettingOdds`` batch: JSON, fingerprint, wire schema.

    ``endpoint`` separates the two call shapes this adapter makes on the same
    URL: the single-match discovery probe's rows and the 50-match price
    batches differ (the batches carry ``gameCounts``), so each keeps its own
    structural baseline.
    """
    fast = native.decode("mozzart_odds_batch", resp)
    if fast is not None:
        rows, informative, points, optional, unknown = fast
        observe_shape(BOOKMAKER_ID, endpoint, informative, points, optional)
        record_unknown_keys(unknown, book=BOOKMAKER_ID)
        return rows
    try:
        payload = response_json(resp)
    except ValueError as exc:
        raise not_json_error(BOOKMAKER_ID, f"getBettingOdds {endpoint}", exc) from exc
    observe(BOOKMAKER_ID, endpoint, payload)
    return validate_mozzart_ba_odds(payload, book=BOOKMAKER_ID)


def _republish_key(event: dict, raw: dict | None = None) -> tuple | None:
    """What makes two listings one fixture republished under a new event id.

    Teams, kickoff and competition id of two *main* listings (the list row's
    ``mainMatch == "YES"`` and ``specialType == 0``). The book re-lists a
    fixture under a fresh id and keeps the old copy for a while: SR11-11 saw
    274 of 767 such pairs with identical odds (2026-11-17); A5 saw 99 pairs
    on 2026-12-11 05:23, every one with different prices, old ids
    10172556–10179073 and new ids 10179156–10180554. Hours later the new id
    was still listed for 93 of them and the old id for none
    (``docs/evidence/2026-12-11-mozzartbet-republish/``). A row that is not
    a main listing, or misses any part, has no key and is never collapsed.
    """
    if raw is not None and (raw.get("mainMatch") != "YES" or raw.get("specialType") != 0):
        return None
    home, away = _extract_teams(event)
    start = event.get("startTime")
    competition = event.get("competition")
    competition_id = competition.get("id") if isinstance(competition, dict) else None
    if not home or not away or start is None or competition_id is None:
        return None
    return (home, away, start, competition_id)


def _id_number(event_id: str) -> int:
    return int(event_id) if event_id.isdigit() else -1


def collapse_republished(
    pairs: list[tuple[tuple | None, Match]],
) -> tuple[list[Match], int]:
    """Keep the newest (highest event id) listing of each republished fixture.

    The older copy is the one the book retires (A5), so its prices are the
    ones about to disappear. Returns the kept matches in their input order and
    the number left out.
    """
    newest: dict[tuple, int] = {}
    for key, match in pairs:
        if key is not None:
            number = _id_number(match.event_id)
            if number > newest.get(key, -2):
                newest[key] = number
    kept: list[Match] = []
    dropped = 0
    for key, match in pairs:
        if key is not None and _id_number(match.event_id) != newest[key]:
            dropped += 1
            continue
        kept.append(match)
    return kept, dropped


def _build_matches(
    matches_by_id: dict[str, dict], rows: list, meta: dict, live: bool,
    seen: set[str],
) -> list[Match]:
    """Every batch row as a ``Match``, in batch order (worker thread)."""
    return [
        match for _key, match in _build_pairs(matches_by_id, rows, meta, live, seen)
    ]


def _build_pairs(
    matches_by_id: dict[str, dict], rows: list, meta: dict, live: bool,
    seen: set[str],
) -> list[tuple[tuple | None, Match]]:
    """Every batch row as a ``(republish key, Match)`` pair, in batch order.

    ``seen`` is the caller's shared id set across batches, so a portal that
    priced one event in two batch responses cannot publish it twice. A row
    the batch did not answer carries no odds, so its event is not published —
    the same fail-closed rule the per-event error payload had (SR11-3). A row
    without teams, kickoff or competition is drift.
    """
    matches: list[tuple[tuple | None, Match]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_id = row.get("id")
        raw = matches_by_id.get(str(row_id))
        if raw is None:
            # SR11-3's identity rule: the response may only price events the
            # adapter asked about; a row naming another event is drift.
            raise ScrapeError(
                ScrapeKind.SCHEMA_DRIFT,
                f"mozzart.ba odds row names event {row_id} outside the batch",
            )
        event = _synthesize_event(raw, row.get("kodds") or {}, meta)
        if event is None:
            continue
        home, away = _extract_teams(event)
        start = event.get("startTime")
        league = _extract_league(event)
        if not home or not away or start is None or not league:
            raise ScrapeError(
                ScrapeKind.SCHEMA_DRIFT,
                f"mozzart.ba row for event {event.get('id')} has no teams, "
                "kickoff or competition",
            )
        match = _event_to_match(event, seen, live=live)
        if match is not None:
            matches.append((_republish_key(event, raw), match))
    return matches


class MozzartbetScraper:
    """Reads the Bosnian Mozzart portal API (SR12-6) over plain HTTP."""

    def __init__(self) -> None:
        self.last_scrape_note: str | None = None
        self._subgame_ids: list[int] = []

    async def _fetch_list_page(self, client, offset: int, mode: str) -> dict:
        """One ``betOffer2`` page, retried and validated off the loop."""
        try:
            resp = await fetch_with_retry(
                client,
                f"{API_BASE}/betOffer2",
                headers=API_HEADERS,
                method="POST",
                json=_list_body(LIST_PAGE_SIZE, offset),
                policy=policy_for(BOOKMAKER_ID, mode),
            )
        except ScrapeError:
            raise
        except Exception as exc:  # noqa: BLE001 - classified for the caller
            raise ScrapeError(
                classify_exception(exc),
                f"mozzart.ba list page at offset {offset} failed: {exc}",
            ) from exc
        return await offload(_decode_list_page, resp, offset)

    async def _fetch_catalog(self, client, mode: str) -> dict:
        """The market catalog, once per scrape."""
        try:
            resp = await fetch_with_retry(
                client,
                f"{API_BASE}/getAllGames",
                headers=API_HEADERS,
                policy=policy_for(BOOKMAKER_ID, mode),
            )
        except ScrapeError:
            raise
        except Exception as exc:  # noqa: BLE001 - classified for the caller
            raise ScrapeError(
                classify_exception(exc),
                f"mozzart.ba getAllGames failed: {exc}",
            ) from exc
        return await offload(_decode_catalog, resp)

    async def _fetch_odds_batch(
        self, client, ids: list[int], mode: str, *,
        subgames: list[int] | None = None,
        observe_kind: str = "betting-odds",
    ) -> list:
        """One ``getBettingOdds`` batch, retried and validated off the loop."""
        wanted = self._subgame_ids if subgames is None else subgames
        try:
            resp = await fetch_with_retry(
                client,
                f"{API_BASE}/getBettingOdds",
                headers=API_HEADERS,
                method="POST",
                json={"matchIds": ids, "subgames": wanted},
                policy=policy_for(BOOKMAKER_ID, mode),
            )
        except ScrapeError:
            raise
        except Exception as exc:  # noqa: BLE001 - classified for the caller
            raise ScrapeError(
                classify_exception(exc),
                f"mozzart.ba odds batch of {len(ids)} failed: {exc}",
            ) from exc
        return await offload(_decode_odds_batch, resp, observe_kind)

    async def fetch_and_parse(
        self, live: bool = False, scan_time: datetime | None = None
    ) -> list[Match]:
        """The football offer: list pages, the family discovery and odds batches.

        E1: the first list page goes alone (a feed that is down costs one
        request) and names ``total``. Then three things run at once: the
        catalog and discovery probe (from the first page's fixtures), the
        remaining list pages at their known offsets (at most
        ``LIST_CONCURRENCY`` in flight), and each page's odds batches as soon
        as that page and the discovery are in (at most ``ODDS_CONCURRENCY``).
        Any page that comes back short before the total is a partial offer and
        fails the book (SR11-7): ``gather_or_cancel`` cancels everything still
        queued or in flight, so nothing from a partial list is published.
        """
        if live:
            # SR8-1 (operator decision 2026-11-12): the live desk is
            # Socket.IO-only, so this adapter never serves a live feed.
            raise ScrapeError(
                ScrapeKind.SKIPPED, "mozzartbet live is not covered (SR8-1)"
            )
        mode = "prematch"
        matches: list[Match] = []
        self.last_scrape_note = None
        async with transport_client(BOOKMAKER_ID, mode) as client:
            first = await self._fetch_list_page(client, 0, mode)
            total: int = first["total"]
            expected_pages = (total + LIST_PAGE_SIZE - 1) // LIST_PAGE_SIZE
            first_rows: list = list(first["matches"])
            walk = {"pages": 1, "items": len(first_rows), "recorded": False}

            def record_walk() -> None:
                # The walk's three numbers reach the cost record once, also
                # when the read fails, so a failed walk is visible there.
                if not walk["recorded"]:
                    walk["recorded"] = True
                    record_list_walk(expected_pages, walk["pages"], walk["items"])

            if not first_rows and total > 0:
                record_walk()
                raise ScrapeError(
                    ScrapeKind.PARSE_ERROR,
                    f"mozzart.ba list stopped at offset 0 of {total}",
                )
            offsets = list(range(len(first_rows), total, LIST_PAGE_SIZE))
            matches_by_id: dict[str, dict] = {}

            def claim(rows: list) -> list[int]:
                """The page's event ids not already listed by another page."""
                fresh: list[int] = []
                for raw in rows:
                    if isinstance(raw, dict) and raw.get("id") is not None:
                        key = str(raw["id"])
                        if key not in matches_by_id:
                            matches_by_id[key] = raw
                            fresh.append(int(key))
                return fresh

            first_ids = claim(first_rows)
            if not first_ids:
                record_walk()
                if offsets:
                    raise ScrapeError(
                        ScrapeKind.SCHEMA_DRIFT,
                        "mozzart.ba first list page carries no event ids",
                    )
                logger.info("[Mozzartbet] the portal lists no football fixtures")
                return matches

            meta: dict[int, tuple[int, str, str]] = {}
            discovered = asyncio.Event()

            async def discover() -> None:
                # The catalog names the union group; one discovery probe
                # against the odds endpoint names every id in it, which learns
                # the families' ids and labels for this deployment.
                catalog = await self._fetch_catalog(client, mode)
                discovery_ids = await offload(resolve_discovery_ids, catalog)
                missing_families: set[str] = set(FAMILIES) - OPTIONAL_FAMILIES
                for probe_id in first_ids[:DISCOVERY_PROBES]:
                    rows = await self._fetch_odds_batch(
                        client, [probe_id], mode, subgames=discovery_ids,
                        observe_kind="betting-odds-discovery",
                    )
                    probe_meta = await offload(learn_family_table, rows)
                    for sid, entry in probe_meta.items():
                        meta.setdefault(sid, entry)
                    missing_families -= {
                        short for _gid, short, _gname in probe_meta.values()
                    }
                    if not missing_families:
                        break
                self._subgame_ids = sorted(meta)
                if missing_families:
                    self.last_scrape_note = (
                        f"{', '.join(sorted(missing_families))} priced no scanner "
                        f"pick on the first {DISCOVERY_PROBES} fixtures; its "
                        "family was not requested"
                    )
                    logger.warning("[Mozzartbet] %s", self.last_scrape_note)
                if not meta:
                    raise ScrapeError(
                        ScrapeKind.SCHEMA_DRIFT,
                        "mozzart.ba discovery probe learned no scanner subgame id",
                    )
                discovered.set()

            # Batched odds, a bounded window in flight, failure-halted
            # (SR10-7: a degrading endpoint costs fewer requests than a
            # healthy one, never more).
            list_semaphore = asyncio.Semaphore(LIST_CONCURRENCY)
            odds_semaphore = asyncio.Semaphore(ODDS_CONCURRENCY)
            consecutive_failures = 0
            halted = False
            failed_events = 0
            short_note: list[str] = []
            seen: set[str] = set()
            # Keyed by (page, batch), so the published order (and the order a
            # republish collapse reads) is list order, not completion order.
            built: dict[tuple[int, int], list[tuple[tuple | None, Match]]] = {}

            async def one(key: tuple[int, int], batch: list[int]) -> None:
                nonlocal consecutive_failures, halted, failed_events
                async with odds_semaphore:
                    if halted:
                        return
                    try:
                        rows = await self._fetch_odds_batch(client, batch, mode)
                    except ScrapeError as exc:
                        if exc.kind in _FAIL_BOOK_KINDS:
                            # A drifted wire shape fails closed; a limiter or a
                            # challenge fails the book so its breaker backs off
                            # instead of more batches being sent into it.
                            halted = True
                            raise
                        # SR10-7: a transport-exhausted batch is a degraded
                        # endpoint, not a dead book; count it and stop asking
                        # once the limit is crossed.
                        logger.warning(
                            "[Mozzartbet] odds batch %d-%d failed: %s",
                            batch[0], batch[-1], exc,
                        )
                        failed_events += len(batch)
                        consecutive_failures += 1
                        if consecutive_failures >= ODDS_FAILURE_LIMIT:
                            halted = True
                        return
                consecutive_failures = 0
                if len(rows) < len(batch):
                    short_note.append(f"{len(rows)}/{len(batch)}")
                built[key] = await offload(
                    _build_pairs, matches_by_id, rows, meta, False, seen
                )

            async def price(page_index: int, ids: list[int]) -> None:
                await discovered.wait()
                await gather_or_cancel(
                    one((page_index, number), ids[start:start + ODDS_BATCH_SIZE])
                    for number, start in enumerate(range(0, len(ids), ODDS_BATCH_SIZE))
                )

            async def page_at(page_index: int, offset: int) -> None:
                async with list_semaphore:
                    page = await self._fetch_list_page(client, offset, mode)
                rows = page["matches"]
                walk["pages"] += 1
                walk["items"] += len(rows)
                if len(rows) < min(LIST_PAGE_SIZE, total - offset):
                    record_walk()
                    raise ScrapeError(
                        ScrapeKind.PARSE_ERROR,
                        f"mozzart.ba list stopped at offset {offset + len(rows)} of {total}",
                    )
                await price(page_index, claim(rows))

            # A short page, a drifted, rate-limited or blocked batch drops the
            # whole book (fail closed) instead of pricing the rest, and
            # cancels the requests still in flight or queued (SR10-3, M10-19).
            try:
                await gather_or_cancel([
                    discover(),
                    price(0, first_ids),
                    *(page_at(index, offset) for index, offset in enumerate(offsets, 1)),
                ])
            except ScrapeError:
                record_walk()
                raise
            except Exception as exc:  # noqa: BLE001 - classified for the caller
                record_walk()
                raise ScrapeError(
                    classify_exception(exc),
                    f"mozzart.ba scrape failed: {exc}",
                ) from exc
            record_walk()
            matches, republished = collapse_republished(
                [pair for key in sorted(built) for pair in built[key]]
            )
            notes: list[str] = [self.last_scrape_note] if self.last_scrape_note else []
            if halted:
                notes.append(
                    f"odds endpoint degraded: stopped after "
                    f"{ODDS_FAILURE_LIMIT} consecutive failed batches; "
                    f"{len(matches)} event(s) priced before the halt"
                )
            elif failed_events:
                # SR10-4: a dropped batch is a visible gap, never silent.
                notes.append(
                    f"{failed_events} event(s) unpriced: their odds batch failed"
                )
            if short_note:
                notes.append(
                    f"{len(short_note)} odds batch(es) returned fewer rows than "
                    f"requested ({', '.join(short_note[:3])}...)"
                )
            if republished:
                notes.append(
                    f"{republished} listing(s) republished under a newer event id; "
                    "the older copy was left out"
                )
            if notes:
                self.last_scrape_note = "; ".join(notes)
                logger.warning("[Mozzartbet] %s", self.last_scrape_note)

        logger.info(
            "[Mozzartbet] %d prematch matches from %d fixtures",
            len(matches), len(matches_by_id),
        )
        return matches

    async def refresh_events(
        self, event_ids: list[str], *, live: bool, scan_time: datetime
    ) -> list[Match]:
        """Re-read just these events from the portal API (SR11-3).

        The fixture list carries the identity (teams, kickoff, competition)
        and one ``getBettingOdds`` batch carries the prices, so a refresh is
        the same two reads the scrape does, scoped to the requested ids. An
        event the portal no longer lists is dropped, so the verify reports it
        missing; any request, body or schema failure raises ``ScrapeError``
        and never returns cached odds. Live is not covered for this book
        (SR8-1), so a live refresh raises.
        """
        ids = [str(event_id) for event_id in event_ids if str(event_id)]
        if not ids:
            return []
        if live:
            raise ScrapeError(
                ScrapeKind.SKIPPED, "mozzartbet live is not covered (SR8-1)"
            )
        mode = "prematch"
        wanted = set(ids)
        async with transport_client(BOOKMAKER_ID, mode) as client:
            # The list walk stops as soon as every requested shell is found;
            # a requested id absent from the whole list means the portal no
            # longer offers the event, which is a drop, not an error.
            shells: dict[str, dict] = {}
            total: int | None = None
            offset = 0
            while True:
                page = await self._fetch_list_page(client, offset, mode)
                total = page["total"]
                for raw in page["matches"]:
                    if isinstance(raw, dict) and raw.get("id") is not None:
                        key = str(raw["id"])
                        if key in wanted:
                            shells.setdefault(key, raw)
                if len(shells) == len(wanted) or not page["matches"]:
                    break
                offset += len(page["matches"])
                if total is not None and offset >= total:
                    break
                if offset > 100_000:  # a hard cap the total should never allow
                    raise ScrapeError(
                        ScrapeKind.PARSE_ERROR,
                        "mozzart.ba refresh list walk ran past its cap",
                    )
            missing = sorted(wanted - set(shells))
            if missing:
                logger.info(
                    "[Mozzartbet] %d of %d refresh events no longer listed",
                    len(missing), len(wanted),
                )
            if not shells:
                return []

            catalog = await self._fetch_catalog(client, mode)
            discovery_ids = await offload(resolve_discovery_ids, catalog)
            meta: dict[int, tuple[int, str, str]] = {}
            missing_families: set[str] = set(FAMILIES) - OPTIONAL_FAMILIES
            # The refresh probes the requested events themselves: one of them
            # almost always prices every family, and the probe rows are the
            # same rows the refresh will price.
            for probe_id in list(shells)[:DISCOVERY_PROBES]:
                rows = await self._fetch_odds_batch(
                    client, [int(probe_id)], mode, subgames=discovery_ids,
                    observe_kind="betting-odds-discovery",
                )
                probe_meta = await offload(learn_family_table, rows)
                for sid, entry in probe_meta.items():
                    meta.setdefault(sid, entry)
                missing_families -= {
                    short for _gid, short, _gname in probe_meta.values()
                }
                if not missing_families:
                    break
            self._subgame_ids = sorted(meta)
            if not meta:
                raise ScrapeError(
                    ScrapeKind.SCHEMA_DRIFT,
                    "mozzart.ba discovery probe learned no scanner subgame id",
                )
            batch = [int(key) for key in shells]
            rows = await self._fetch_odds_batch(client, batch, mode)
            refreshed = await offload(
                _build_matches, shells, rows, meta, False, set()
            )
        logger.info(
            "[Mozzartbet] %d of %d events refreshed", len(refreshed), len(ids)
        )
        return refreshed

    async def scrape(
        self,
        live: bool = False,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]:
        # SR6-2: the shared adapter contract carries `sports_wanted`; this feed
        # walks the football list it is given, so the filter is accepted and
        # unused (the scan passed it nowhere before, with the same result).
        return await self.fetch_and_parse(live=live, scan_time=scan_time)
