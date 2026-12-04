"""Read-side views of a feed's cached scan: freshness, group pages, summaries.

Split out of `server/api.py` (M9-13). Every function takes the cached rows it
reads as arguments, so the routes in `server.api` stay the only owners of the
in-memory feed state.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from config.settings import (
    LIVE_ODDS_TTL_SECONDS,
    ODDS_TTL_SECONDS,
    VERIFIED_KICKOFF_WINDOW_MINUTES,
)
from engine.deeplinks import settle_link
from engine.matcher import MatchMatcher, swap_match_teams_and_odds
from models.schemas import Match, MatchEvidence, MatchGroup, ScanStatus
from server.timeutil import naive_utc as _naive_utc
from server.timeutil import utcnow

GROUP_PAGE_SIZE = 50


GROUP_PAGE_MAX = 200


def cache_size(path: str) -> int:
    """Return a cache file's size in bytes, or 0 when it does not exist."""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def age_seconds(value: datetime | None, now: datetime | None = None) -> float | None:
    """Age of a stored timestamp in seconds, or None when it is unknown."""
    if value is None:
        return None
    reference = now or utcnow()
    try:
        return (reference - _naive_utc(value)).total_seconds()
    except Exception:
        return None


def parse_timestamp(value: object) -> datetime | None:
    """Read an ISO timestamp from a cached row, or None when absent/malformed."""
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def freshness_block(mode: str, status: ScanStatus, matches: list[dict]) -> dict[str, Any]:
    """Summarize whether the served feed can still be called current.

    `stale` is deliberately conservative. It is true when the scan itself is
    older than the feed's TTL, and also when any book that supplied a listing
    cannot prove it was fetched inside that TTL. The cached rows stay in the
    payload: the dashboard must still be able to diagnose a stale feed. What
    changes is that they are labelled historical instead of current.
    """
    ttl = LIVE_ODDS_TTL_SECONDS if mode == "live" else ODDS_TTL_SECONDS
    now = utcnow()
    scan_age = age_seconds(status.last_scan_time, now)
    per_book: dict[str, dict[str, Any]] = {}
    for row in matches:
        if not isinstance(row, dict):
            continue
        bookmaker = str(row.get("bookmaker") or "")
        if not bookmaker:
            continue
        entry = per_book.setdefault(
            bookmaker,
            {
                "bookmaker": bookmaker,
                "matches": 0,
                "oldest_fetched_at": None,
                "newest_fetched_at": None,
                "oldest_age_sec": None,
                "newest_age_sec": None,
                "missing_fetched_at": 0,
                "stale": True,
            },
        )
        entry["matches"] += 1
        fetched_at = parse_timestamp(row.get("fetched_at"))
        if fetched_at is None:
            entry["missing_fetched_at"] += 1
            continue
        fetched_at = _naive_utc(fetched_at)
        if entry["oldest_fetched_at"] is None or fetched_at < entry["_oldest"]:
            entry["_oldest"] = fetched_at
            entry["oldest_fetched_at"] = fetched_at.isoformat()
        if entry["newest_fetched_at"] is None or fetched_at > entry["_newest"]:
            entry["_newest"] = fetched_at
            entry["newest_fetched_at"] = fetched_at.isoformat()

    stale_books: list[str] = []
    for bookmaker, entry in per_book.items():
        oldest = entry.pop("_oldest", None)
        newest = entry.pop("_newest", None)
        entry["oldest_age_sec"] = age_seconds(oldest, now)
        entry["newest_age_sec"] = age_seconds(newest, now)
        # No timestamp is not proof of freshness. A book that cannot state when
        # it fetched a price is treated as stale until it can.
        entry["stale"] = entry["oldest_age_sec"] is None or entry["oldest_age_sec"] > ttl
        if entry["stale"]:
            stale_books.append(bookmaker)

    if scan_age is None:
        state = "never_scanned"
        stale = True
    elif scan_age > ttl:
        state = "scan_older_than_ttl"
        stale = True
    elif stale_books:
        state = "book_older_than_ttl"
        stale = True
    else:
        state = "fresh"
        stale = False

    return {
        "mode": mode,
        "as_of": now.isoformat(),
        "scan_time": status.last_scan_time.isoformat() if status.last_scan_time else None,
        "age_sec": scan_age,
        "ttl_sec": ttl,
        "stale": stale,
        "state": state,
        "stale_books": sorted(stale_books),
        "per_book": dict(sorted(per_book.items())),
    }


def unverified_link_count(matches: list[dict]) -> int:
    """Matches whose per-event link is unproven AND can still block.

    The predicate is `engine.deeplinks.settle_link`, the same one the gate and
    the cache restore use, with the match's `deep_link_verified` flag as the
    proof. It cannot be reduced to `supports_event_id(book)`: that disagrees with
    the gate exactly on a book with no declaration at all, which is the one case
    where the gate blocks everything and this diagnostic is the reason an
    operator needs. Under it a removed declaration would report 0 unverified
    links while the gate refused every group. A book that declares
    `supports_event_id: false` is excluded by the shared predicate either way:
    the gate settles its link from that declaration, so counting it would report
    thousands of blockers that block nothing.

    One function for both feeds, because the live counter exists only so the
    dashboard can answer for the feed it is showing: a live empty state that
    quoted the prematch count would be quoting a different scan than the one on
    screen.
    """
    return sum(
        1
        for match in matches
        if match.get("event_id")
        and not settle_link(
            str(match.get("bookmaker", "")),
            event_id=str(match.get("event_id") or ""),
            url=str(match.get("url") or ""),
            proof=bool(match.get("deep_link_verified")),
        ).settled
    )


def group_summary(row: dict) -> dict:
    """One report row without the potentially large evidence trail."""
    evidence = row.get("evidence")
    evidence_rows = evidence if isinstance(evidence, list) else []
    reasons = sorted(
        {
            str(item.get("reason"))
            for item in evidence_rows
            if isinstance(item, dict) and item.get("reason")
        }
    )
    bookmakers = row.get("bookmakers")
    legs = bookmakers if isinstance(bookmakers, list) else []
    return {
        "group_id": row.get("group_id"),
        "sport": row.get("sport", "football"),
        "canonical_match": row.get("canonical_match", ""),
        "league": row.get("league", ""),
        "kickoff": row.get("kickoff", ""),
        "status": row.get("status", ""),
        "bookmakers": [
            {
                "bookmaker": leg.get("bookmaker", ""),
                "event_id": leg.get("event_id", ""),
                "num_markets": leg.get("num_markets", 0),
            }
            for leg in legs
            if isinstance(leg, dict)
        ],
        "evidence_count": len(evidence_rows),
        "reasons": reasons,
    }


def group_page(
    report: list[dict],
    mode: str,
    *,
    status: str,
    sport: str,
    search: str,
    limit: int,
    offset: int,
) -> dict:
    """Filter and page the cached report, never returning the whole list by default."""
    rows = list(report)
    if status:
        rows = [row for row in rows if str(row.get("status", "")) == status]
    if sport:
        rows = [
            row for row in rows if str(row.get("sport") or "football") == sport
        ]
    if search:
        needle = search.casefold()
        rows = [
            row
            for row in rows
            if needle
            in f"{row.get('canonical_match', '')} {row.get('league', '')}".casefold()
        ]
    page = max(1, min(limit, GROUP_PAGE_MAX))
    start = max(0, offset)
    total = len(rows)
    window = rows[start : start + page]
    return {
        "mode": mode,
        "total": total,
        "count": len(window),
        "limit": page,
        "offset": start,
        "has_more": start + len(window) < total,
        "groups": [group_summary(row) for row in window],
    }


def sport_summary(
    matches: list[dict], report: list[dict], surebets: list[dict]
) -> dict[str, dict[str, int]]:
    """Per-sport match/group/verified/surebet counts for the results payload."""
    summary: dict[str, dict[str, int]] = {}
    for match in matches:
        sport = str(match.get("sport") or "football")
        bucket = summary.setdefault(
            sport, {"matches": 0, "groups": 0, "verified_groups": 0, "surebets": 0}
        )
        bucket["matches"] += 1
    for group in report:
        sport = str(group.get("sport") or "football")
        bucket = summary.setdefault(
            sport, {"matches": 0, "groups": 0, "verified_groups": 0, "surebets": 0}
        )
        bucket["groups"] += 1
        if group.get("status") == "verified":
            bucket["verified_groups"] += 1
    for surebet in surebets:
        sport = str(surebet.get("sport") or "football")
        bucket = summary.setdefault(
            sport, {"matches": 0, "groups": 0, "verified_groups": 0, "surebets": 0}
        )
        bucket["surebets"] += 1
    return dict(sorted(summary.items()))


def find_surebet_group(
    groups: list[MatchGroup], target: dict
) -> MatchGroup | None:
    """Find the fresh group for a cached surebet, in the cached orientation.

    The surebet stores the canonical names of the group it was built on. A fresh
    grouping can anchor the same fixture on a different book, so a member
    match's normalized names are accepted as well as the group's canonical
    ones. When the fixture comes back with home and away reversed, every member
    is flipped into the cached frame, so outcome "1" still means the same team
    the cached stake backed. Kickoff must agree within the verified window.
    """
    home = (target.get("home_team") or "").lower()
    away = (target.get("away_team") or "").lower()
    if not home or not away:
        return None
    kickoff = target.get("kickoff")
    target_kickoff: datetime | None = None
    if isinstance(kickoff, str):
        try:
            target_kickoff = datetime.fromisoformat(kickoff)
        except ValueError:
            target_kickoff = None
    if target_kickoff is not None:
        target_kickoff = _naive_utc(target_kickoff)

    for group in groups:
        names = {((group.canonical_home or "").lower(), (group.canonical_away or "").lower())}
        names.update(
            ((m.home_team_normalized or "").lower(), (m.away_team_normalized or "").lower())
            for m in group.matches
        )
        if (home, away) in names:
            reversed_frame = False
        elif (away, home) in names:
            reversed_frame = True
        else:
            continue
        if target_kickoff is not None and group.kickoff is not None:
            group_kickoff = _naive_utc(group.kickoff)
            delta = abs((group_kickoff - target_kickoff).total_seconds()) / 60.0
            if delta > VERIFIED_KICKOFF_WINDOW_MINUTES:
                continue
        if reversed_frame:
            return group.model_copy(update={
                "canonical_home": group.canonical_away,
                "canonical_away": group.canonical_home,
                "matches": [swap_match_teams_and_odds(m) for m in group.matches],
            })
        return group
    return None


def repair_group_from_leg_events(
    matcher: MatchMatcher,
    fresh_matches: list[Match],
    target: dict[str, Any],
    cached_matches: list[dict[str, Any]],
) -> MatchGroup | None:
    """Re-pair a cached verified group from each leg's own event id (SR11-4).

    A verify fetches each leg by the event id the surebet was built on, so the
    fresh listing is that event by construction. Re-running the fuzzy group
    matcher over only the legs can still refuse the pair when the scan had a
    third book bridging two spellings ("Singapore" vs "Singapur", with different
    league names): the scan's group proved the pair, so the verify must not lose
    that proof.

    Each fresh leg is gated against its own cached listing (same bookmaker, same
    event id) with the shared certainty gate, so sport, league, kickoff,
    category, team identity and the link half are checked on today's payload.
    The fresh match is flipped when the gate says so, keeping the cached frame.
    A missing leg, a missing cached listing, a duplicate book or any gate
    refusal returns ``None``; nothing here is guessed.
    """
    stakes = target.get("stakes") or []
    if len(stakes) < 2:
        return None
    wanted: set[tuple[str, str]] = set()
    for stake in stakes:
        bookmaker = str(stake.get("bookmaker") or "")
        event_id = str(stake.get("event_id") or "")
        if not bookmaker or not event_id:
            return None
        wanted.add((bookmaker, event_id))

    fresh_by_key: dict[tuple[str, str], Match] = {}
    for match in fresh_matches:
        key = (match.bookmaker, str(match.event_id or match.match_code or ""))
        if key in wanted and key not in fresh_by_key:
            fresh_by_key[key] = match

    cached_by_key: dict[tuple[str, str], Match] = {}
    for row in cached_matches:
        if not isinstance(row, dict):
            continue
        key = (
            str(row.get("bookmaker") or ""),
            str(row.get("event_id") or row.get("match_code") or ""),
        )
        if key not in wanted or key in cached_by_key:
            continue
        try:
            cached_by_key[key] = Match.model_validate(row)
        except ValidationError:
            return None

    matches: list[Match] = []
    evidence: list[MatchEvidence] = []
    seen_books: set[str] = set()
    for stake in stakes:
        key = (str(stake["bookmaker"]), str(stake["event_id"]))
        fresh = fresh_by_key.get(key)
        cached = cached_by_key.get(key)
        if fresh is None or cached is None or key[0] in seen_books:
            return None
        donor = MatchGroup(
            canonical_home=cached.home_team,
            canonical_away=cached.away_team,
            sport=cached.sport,
            league=cached.league,
            kickoff=cached.kickoff,
            matches=[cached],
        )
        result = matcher.gate.evaluate(fresh, donor)
        if result.status != "verified":
            return None
        matches.append(
            swap_match_teams_and_odds(fresh) if result.is_swapped else fresh
        )
        evidence.extend(result.evidence)
        seen_books.add(key[0])

    kickoff: datetime | None = None
    raw_kickoff = target.get("kickoff")
    if isinstance(raw_kickoff, str):
        try:
            parsed = datetime.fromisoformat(raw_kickoff)
        except ValueError:
            parsed = None
        if parsed is not None:
            kickoff = _naive_utc(parsed)
    return MatchGroup(
        canonical_home=str(target.get("home_team") or matches[0].home_team),
        canonical_away=str(target.get("away_team") or matches[0].away_team),
        sport=str(target.get("sport") or matches[0].sport),
        league=str(target.get("league") or ""),
        kickoff=kickoff or matches[0].kickoff,
        matches=matches,
        status="verified",
        evidence=evidence,
    )


def group_odds_table(
    row: dict, matches: list[dict], quarantined: Iterable[str]
) -> dict[str, Any]:
    """Every member book's prices for one verified group (M12-4). Display only.

    Orientation is proven from the raw team names alone: a listing whose names
    equal the group entry's is used as is, one that equals them crosswise is
    flipped with the one shared flip (`swap_match_teams_and_odds`), and
    anything else is skipped, never guessed. The result carries no margin,
    stake, profit, url or surebet claim, so it cannot be read as a price the
    certainty gate checked.
    """
    quarantined_books = set(quarantined)
    by_book_event: dict[tuple[str, str], list[dict]] = {}
    for listing in matches:
        key = (str(listing.get("bookmaker") or ""), str(listing.get("event_id") or ""))
        by_book_event.setdefault(key, []).append(listing)

    boards: dict[tuple[str, str, str], dict[str, Any]] = {}
    skipped_books: list[dict[str, str]] = []
    for entry in row.get("bookmakers") or []:
        if not isinstance(entry, dict):
            continue
        book = str(entry.get("bookmaker") or "")
        hits = by_book_event.get((book, str(entry.get("event_id") or "")), [])
        if not hits:
            skipped_books.append({"bookmaker": book, "reason": "listing_not_found"})
            continue
        if len(hits) > 1:
            skipped_books.append({"bookmaker": book, "reason": "ambiguous_listing"})
            continue
        listing = hits[0]
        home_raw = str(entry.get("home_team_raw") or "")
        away_raw = str(entry.get("away_team_raw") or "")
        listing_home = str(listing.get("home_team") or "")
        listing_away = str(listing.get("away_team") or "")
        if listing_home == home_raw and listing_away == away_raw:
            is_reversed = False
        elif listing_home == away_raw and listing_away == home_raw:
            is_reversed = True
        else:
            skipped_books.append({"bookmaker": book, "reason": "orientation_unknown"})
            continue
        try:
            match = Match.model_validate(listing)
        except ValidationError:
            skipped_books.append({"bookmaker": book, "reason": "listing_not_readable"})
            continue
        if is_reversed:
            match = swap_match_teams_and_odds(match)
        for market in match.markets:
            prices: dict[str, dict[str, Any]] = {}
            for odds in market.odds:
                prices[str(odds.label)] = {
                    "value": float(odds.value),
                    "stale": bool(odds.stale_price),
                }
            if not prices:
                continue
            board = boards.setdefault(
                (str(market.market_type), str(market.period), str(market.settlement)),
                {
                    "market_type": str(market.market_type),
                    "period": str(market.period),
                    "settlement": str(market.settlement),
                    "labels": [],
                    "rows": [],
                },
            )
            for label in prices:
                if label not in board["labels"]:
                    board["labels"].append(label)
            board_row: dict[str, Any] = {"bookmaker": book, "prices": prices}
            if book in quarantined_books:
                board_row["priced"] = False
            board["rows"].append(board_row)

    kept_boards: list[dict[str, Any]] = []
    for board in boards.values():
        if len({str(item["bookmaker"]) for item in board["rows"]}) < 2:
            continue
        best: dict[str, dict[str, Any]] = {}
        for label in board["labels"]:
            eligible: list[tuple[str, float]] = []
            for item in board["rows"]:
                cell = item["prices"].get(label)
                if cell is None or cell["stale"] or item.get("priced") is False:
                    continue
                eligible.append((str(item["bookmaker"]), cell["value"]))
            if not eligible:
                continue
            top = max(value for _, value in eligible)
            best[label] = {
                "value": top,
                "books": [name for name, value in eligible if value == top],
            }
        board["best"] = best
        kept_boards.append(board)

    return {
        "group_id": row.get("group_id"),
        "canonical_match": row.get("canonical_match", ""),
        "kickoff": row.get("kickoff", ""),
        "boards": kept_boards,
        "skipped_books": skipped_books,
    }
