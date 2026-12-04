"""Opportunity-rate measurements and crossing lifetimes (P0-6).

The engine prices boards; this module counts what that pricing path saw without
recomputing a second arb formula. A board is one priced market instance for one
event: the best cross-book combination for a market type, line, period and
settlement. `find_surebets` appends a `BoardObservation` for every board it
evaluates, and the server turns those observations into a compact per-scan
summary.

Only aggregates and crossing keys are persisted. The full board set stays in
the scan cache that already holds it.
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from models.schemas import MatchGroup, Surebet

# Bounded storage. A 7-day retention plus a hard key cap keeps the lifetime
# store small even after many scans; the cap is far above a normal day's
# crossings and only drops the oldest disappeared keys first.
LIFETIME_RETENTION = timedelta(days=7)
LIFETIME_MAX_KEYS = 5_000


@dataclass(frozen=True)
class BoardObservation:
    """One board the engine actually evaluated, before display filters."""

    event_key: str
    market_type: str
    line: str
    period: str
    settlement: str
    margin: float
    profit_percent: float
    bookmakers: tuple[str, ...]
    # M10-12: display-only, so the near-miss list can name the fixture. Defaults
    # keep every existing construction (tests, callers) valid; `board_key()` does
    # not read them.
    home_team: str = ""
    away_team: str = ""
    league: str = ""
    kickoff: str = ""
    sport: str = ""


@dataclass
class ScanMetrics:
    """Mutable collector passed through one `find_surebets` call."""

    groups_total: int = 0
    groups_verified: int = 0
    groups_stale: int = 0
    groups_expired: int = 0
    groups_unverified: int = 0
    boards: list[BoardObservation] = field(default_factory=list)


def event_identity(group: MatchGroup) -> str:
    """A stable identity for an event across scans.

    A Betradar id is the strongest key and is used when any member carries one.
    Otherwise the canonical fixture plus kickoff minute is the fallback; the
    minute is stable across scans while still separating same-day doubleheaders
    better than a date alone.
    """
    ids = sorted({m.betradar_id for m in group.matches if m.betradar_id})
    if ids:
        return f"betradar:{ids[0]}"
    kickoff = group.kickoff.isoformat(timespec="minutes") if group.kickoff else ""
    return "|".join(
        (group.sport, group.canonical_home, group.canonical_away, group.league, kickoff)
    )


def surebet_identity(surebet: Surebet) -> str:
    """A stable id for a surebet: event + market + the exact legs (M10-1).

    Prices never enter it. The dashboard keys the bet slip (which legs were
    already placed, at what stake), the verify verdict and the link check on this
    id, and the bet log stores it as ``surebet_id``; a rescan that changed the
    id therefore orphaned an open slip. A moved price keeps the id, because it is
    still the same bet; a leg that moves to another book, line, settlement or
    period is a different bet and gets a new one.
    """
    legs = sorted(
        [stake.bookmaker, stake.outcome_label, stake.line, stake.settlement, stake.period]
        for stake in surebet.stakes
    )
    raw = json.dumps(
        [surebet.event_key, surebet.market_type.value, legs],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def board_key(observation: BoardObservation) -> str:
    """Stable key: event + market + line + period + settlement."""
    return "|".join(
        (
            observation.event_key,
            observation.market_type,
            observation.line,
            observation.period,
            observation.settlement,
        )
    )


def near_misses(
    boards: list[BoardObservation],
    *,
    low: float = 1.0,
    high: float = 1.01,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Boards that just missed: low <= margin <= high, best first, one per board_key.

    Display-only (M10-12): the rows carry no odds, stakes or links, and this list
    never enters the served surebets, the alerts or the bet log. It answers "is
    the board alive?" on a day with no surebet.
    """
    best: dict[str, BoardObservation] = {}
    for board in boards:
        if not (low <= board.margin <= high):
            continue
        key = board_key(board)
        current = best.get(key)
        if current is None or board.margin < current.margin:
            best[key] = board
    ordered = sorted(
        best.values(),
        key=lambda board: (board.margin, board.event_key, board.market_type, board.line),
    )
    return [
        {
            "event_key": board.event_key,
            "home_team": board.home_team,
            "away_team": board.away_team,
            "league": board.league,
            "kickoff": board.kickoff,
            "sport": board.sport,
            "market_type": board.market_type,
            "line": board.line,
            "period": board.period,
            "settlement": board.settlement,
            "margin": round(board.margin, 4),
            "bookmakers": list(board.bookmakers),
        }
        for board in ordered[:limit]
    ]


def _rate_percent(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator * 100.0, 2)


def _zero_result_reason(
    metrics: ScanMetrics,
    boards: int,
    crossed: int,
    crossed_above_floor: int,
    actionable: int,
) -> str:
    if actionable > 0:
        return "actionable"
    if boards == 0:
        if metrics.groups_stale > 0:
            return "stale_data"
        if metrics.groups_expired > 0:
            return "expired_data"
        if metrics.groups_total > 0 and metrics.groups_unverified == metrics.groups_total:
            return "unverified_data"
        return "no_priced_boards"
    if crossed == 0:
        return "no_crossing"
    if crossed_above_floor == 0:
        return "crossing_below_floor"
    return "crossing_guarded"


def summarize_scan(
    metrics: ScanMetrics,
    surebets: list[Any],
    price_dropped: list[Any],
    *,
    mode: str,
    scan_time: datetime,
    floor_profit_percent: float,
) -> dict[str, Any]:
    """Turn one scan's board observations into the compact denominator report."""
    boards = metrics.boards
    margins = [board.margin for board in boards]
    profits = [board.profit_percent for board in boards]
    crossed = sum(1 for profit in profits if profit > 0)
    crossed_above_floor = sum(1 for profit in profits if profit >= floor_profit_percent)
    actionable = len(surebets)

    summary: dict[str, Any] = {
        "mode": mode,
        "scan_time": scan_time.isoformat(),
        "floor_profit_percent": floor_profit_percent,
        "groups": {
            "total": metrics.groups_total,
            "verified": metrics.groups_verified,
            "stale": metrics.groups_stale,
            "expired": metrics.groups_expired,
            "unverified": metrics.groups_unverified,
        },
        "boards": len(boards),
        "crossed": crossed,
        "crossed_above_floor": crossed_above_floor,
        "actionable": actionable,
        "price_guard_dropped": len(price_dropped),
        "crossing_rate_percent": _rate_percent(crossed, len(boards)),
        "floor_crossing_rate_percent": _rate_percent(crossed_above_floor, len(boards)),
        "actionable_rate_percent": _rate_percent(actionable, len(boards)),
        "median_margin": round(statistics.median(margins), 4) if margins else None,
        "best_margin": round(min(margins), 4) if margins else None,
        "median_profit_percent": round(statistics.median(profits), 2) if profits else None,
        "best_profit_percent": round(max(profits), 2) if profits else None,
    }
    summary["zero_result_reason"] = _zero_result_reason(
        metrics, len(boards), crossed, crossed_above_floor, actionable
    )
    return summary


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))
    return ordered[index]


def update_lifetimes(
    tracked: dict[str, dict[str, Any]],
    boards: list[BoardObservation],
    now: datetime,
    *,
    retention: timedelta = LIFETIME_RETENTION,
    max_keys: int = LIFETIME_MAX_KEYS,
) -> dict[str, dict[str, Any]]:
    """Update first/last crossing and disappearance times for this scan.

    A key enters the store only when it crossed (profit > 0). A tracked key that
    is present but no longer crosses, or is absent entirely, gets a
    `disappeared_at` timestamp; the first one is kept so a later reappearance
    does not rewrite history.
    """
    now_iso = now.isoformat()
    seen = {board_key(board): board for board in boards}
    current_crossed = {
        key: board for key, board in seen.items() if board.profit_percent > 0
    }

    for key in seen:
        record = tracked.get(key)
        if record is not None:
            record["last_seen_at"] = now_iso

    for key, board in current_crossed.items():
        record = tracked.get(key)
        if record is None:
            record = {
                "first_crossed_at": now_iso,
                "last_crossed_at": now_iso,
                "last_seen_at": now_iso,
                "disappeared_at": None,
                "market_type": board.market_type,
                "line": board.line,
                "period": board.period,
                "settlement": board.settlement,
            }
            tracked[key] = record
        record["last_crossed_at"] = now_iso
        record["last_seen_at"] = now_iso
        record["disappeared_at"] = None
        record["last_margin"] = round(board.margin, 4)
        record["last_profit_percent"] = round(board.profit_percent, 2)

    for key, record in tracked.items():
        if key not in current_crossed and record.get("disappeared_at") is None:
            record["disappeared_at"] = now_iso

    cutoff = (now - retention).isoformat()
    expired = [
        key
        for key, record in tracked.items()
        if record.get("disappeared_at") and record["disappeared_at"] < cutoff
    ]
    for key in expired:
        tracked.pop(key, None)

    if len(tracked) > max_keys:
        keep = sorted(
            tracked.items(),
            key=lambda item: item[1].get("last_seen_at") or "",
            reverse=True,
        )[:max_keys]
        tracked.clear()
        tracked.update(keep)
    return tracked


def update_first_seen(
    tracked: dict[str, dict[str, Any]],
    ids: Iterable[str],
    now: datetime,
    *,
    max_missed: int = 1,
) -> dict[str, dict[str, Any]]:
    """Remember when each served surebet id was first seen (M12-1).

    An id that is present keeps its first time. An id that is absent is
    kept for `max_missed` scans — one failed book must not make every
    surebet that used it look new — and then forgotten, so the store is
    never larger than a few scans' worth of surebets.
    """
    now_iso = now.isoformat()
    present = set(ids)
    for surebet_id in present:
        record = tracked.get(surebet_id)
        if record is None:
            tracked[surebet_id] = {"first": now_iso, "missed": 0}
        else:
            record["missed"] = 0
    for surebet_id in [key for key in tracked if key not in present]:
        tracked[surebet_id]["missed"] = int(tracked[surebet_id].get("missed", 0)) + 1
        if tracked[surebet_id]["missed"] > max_missed:
            del tracked[surebet_id]
    return tracked


def lifetime_distribution(
    tracked: dict[str, dict[str, Any]], now: datetime
) -> dict[str, Any]:
    """p50/p90 lifetime over the bounded crossing-key store.

    A still-live crossing contributes the time it has survived so far. A
    disappeared one stops at `disappeared_at`. Samples and the alive count are
    reported so a percentile is never read without its denominator.
    """
    lifetimes: list[float] = []
    alive = 0
    for record in tracked.values():
        try:
            first = datetime.fromisoformat(record["first_crossed_at"])
            end = (
                datetime.fromisoformat(record["disappeared_at"])
                if record.get("disappeared_at")
                else now
            )
        except (KeyError, TypeError, ValueError):
            continue
        if not record.get("disappeared_at"):
            alive += 1
        lifetimes.append(max(0.0, (end - first).total_seconds()))

    return {
        "samples": len(lifetimes),
        "alive": alive,
        "p50_sec": _percentile(lifetimes, 0.50),
        "p90_sec": _percentile(lifetimes, 0.90),
        "max_sec": max(lifetimes) if lifetimes else None,
    }
