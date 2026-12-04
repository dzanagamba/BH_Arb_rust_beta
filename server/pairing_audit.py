"""Measure cross-book pairing quality from a saved scan.

The audit answers the question a surebet list cannot: how many offers did the
matcher leave unpaired even though another book listed the same fixture? It
reads the same cache the dashboard serves, so the number is reproducible and
not a hand-picked sample.

It lives here rather than in `scripts/` so coverage measures the measurement:
`scripts/pairing_audit.py` is the CLI wrapper and keeps these commands:

    python scripts/pairing_audit.py
    python scripts/pairing_audit.py --cache cache/last_scan.json --check
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from engine import name_identity
from engine.certainty import CertaintyGate
from engine.matcher import GROUP_MIN_CONFIDENCE, MatchMatcher
from models.schemas import Match, MatchGroup

MAX_KICKOFF_MINUTES = 15.0
MIN_TEAM_SIMILARITY = 0.80
DEFAULT_MAX_MISS_RATE = 0.02


def _kickoff(match: dict[str, Any]) -> datetime | None:
    raw = match.get("kickoff")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None


def _match_key(match: dict[str, Any]) -> tuple[str, str]:
    bookmaker = str(match.get("bookmaker", ""))
    event_id = str(match.get("event_id") or "")
    if event_id:
        return bookmaker, event_id
    # Older caches have no event id; keep the fallback unique per listing.
    return bookmaker, "|".join(
        str(match.get(field, ""))
        for field in ("home_team", "away_team", "league_normalized", "kickoff")
    )


def _league_related(left: str, right: str) -> bool:
    """Same league, or one name is a country-qualified form of the other."""
    if not left or not right:
        return False
    if left == right:
        return True
    return left.endswith(right) or right.endswith(left)


def _team_score(left: dict[str, Any], right: dict[str, Any]) -> float:
    """Best whole-fixture similarity, direct or home/away swapped."""
    direct = min(
        name_identity.similarity(left.get("home_team", ""), right.get("home_team", "")),
        name_identity.similarity(left.get("away_team", ""), right.get("away_team", "")),
    )
    swapped = min(
        name_identity.similarity(left.get("home_team", ""), right.get("away_team", "")),
        name_identity.similarity(left.get("away_team", ""), right.get("home_team", "")),
    )
    return max(direct, swapped)


def _book_pair(row: dict[str, Any]) -> str:
    """The two books a strict miss sits between, order-independent."""
    return "|".join(
        sorted({str(row.get("bookmaker", "")), str(row.get("other_bookmaker", ""))})
    )


def _spelling_pattern(row: dict[str, Any]) -> str:
    """A stable signature of how the two books spell the same fixture.

    The same fixture missed by the same pair of books produces the same
    pattern across scans, which is what makes a recurring blocker visible. The
    identity normalizer is used so case, accents and org noise do not split one
    pattern into a dozen.
    """

    def side(left: Any, right: Any) -> str:
        return f"{name_identity.normalize(str(left or ''))}~{name_identity.normalize(str(right or ''))}"

    return (
        f"{side(row.get('home_team'), row.get('other_home'))}|"
        f"{side(row.get('away_team'), row.get('other_away'))}"
    )


def _strict_miss_groups(
    rows: list[dict[str, Any]], matches: int
) -> list[dict[str, Any]]:
    """Group repeated misses by book pair, league and spelling pattern.

    Denominators are explicit: ``share`` is over strict misses and
    ``match_share`` over all listings in the scan. A group is a ranking aid, not
    a coverage claim.
    """
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        key = (
            _book_pair(row),
            str(row.get("league", "")),
            _spelling_pattern(row),
        )
        groups.setdefault(key, []).append(row)
    total = len(rows)
    result: list[dict[str, Any]] = []
    for (book_pair, league, pattern), members in groups.items():
        example = members[0]
        result.append(
            {
                "book_pair": book_pair,
                "bookmakers": book_pair.split("|") if book_pair else [],
                "league": league,
                "pattern": pattern,
                "count": len(members),
                "share": round(len(members) / total, 4) if total else 0.0,
                "match_share": round(len(members) / matches, 4) if matches else 0.0,
                "example": {
                    "home_team": example.get("home_team", ""),
                    "away_team": example.get("away_team", ""),
                    "other_home": example.get("other_home", ""),
                    "other_away": example.get("other_away", ""),
                    "similarity": example.get("similarity", 0.0),
                },
            }
        )
    result.sort(key=lambda row: (-row["count"], row["book_pair"], row["league"], row["pattern"]))
    return result


def classify_miss(
    a: Any,
    b: Any,
    group: Any,
    gate: Any,
    confidence: float,
    min_confidence: float,
) -> tuple[str, str]:
    """Why one strict miss happened, as ``(class, detail)`` (M10-2).

    The order is the decision order the matcher uses: a book already inside the
    group is a duplicate, not a miss; then the pair itself, then the confidence
    floor, then the group-level gate. ``gate`` is any object with
    ``evaluate_pair``/``evaluate`` returning ``.status``/``.reasons``, which is
    what the tests stub.
    """
    if str(a.bookmaker) in {str(match.bookmaker) for match in group.matches}:
        return "book_already_in_group", f"{a.bookmaker} is already in the group"

    pair = gate.evaluate_pair(a, b)
    if getattr(pair, "status", "suggested") != "verified":
        prefixes = sorted({reason.split(":")[0] for reason in getattr(pair, "reasons", [])})
        return f"pair_refused:{','.join(prefixes) or 'unknown'}", "; ".join(
            getattr(pair, "reasons", [])
        )

    if confidence < min_confidence:
        return "pruned_by_confidence", f"{confidence:.3f} < {min_confidence:.3f}"

    verdict = gate.evaluate(a, group)
    if getattr(verdict, "status", "suggested") != "verified":
        prefixes = sorted({reason.split(":")[0] for reason in getattr(verdict, "reasons", [])})
        return f"group_refused:{','.join(prefixes) or 'unknown'}", "; ".join(
            getattr(verdict, "reasons", [])
        )
    return "would_verify_now", ""


def audit(cache: dict[str, Any], max_examples: int | None = 25) -> dict[str, Any]:
    """Count strict misses; ``max_examples=None`` returns every one (M10-2)."""
    matches = [match for match in cache.get("matches", []) if isinstance(match, dict)]
    groups = [group for group in cache.get("match_groups", []) if isinstance(group, dict)]

    group_of: dict[tuple[str, str], dict[str, Any]] = {}
    group_books: dict[int, set[str]] = {}
    duplicate_book_groups: list[int] = []
    for group in groups:
        members = group.get("bookmakers", [])
        books = [str(member.get("bookmaker", "")) for member in members]
        group_books[id(group)] = set(books)
        if len(set(books)) != len(books):
            duplicate_book_groups.append(int(group.get("group_id", 0)))
        for member in members:
            group_of[(str(member.get("bookmaker", "")), str(member.get("event_id", "")))] = group

    by_kickoff: dict[datetime, list[dict[str, Any]]] = defaultdict(list)
    for match in matches:
        kickoff = _kickoff(match)
        if kickoff is not None:
            by_kickoff[kickoff].append(match)

    ungrouped = [match for match in matches if _match_key(match) not in group_of]
    strict_misses: list[dict[str, Any]] = []
    duplicates = 0
    for match in ungrouped:
        kickoff = _kickoff(match)
        if kickoff is None:
            continue
        best: dict[str, Any] | None = None
        for other_kickoff, candidates in by_kickoff.items():
            if abs((other_kickoff - kickoff).total_seconds()) > MAX_KICKOFF_MINUTES * 60:
                continue
            for other in candidates:
                if other.get("bookmaker") == match.get("bookmaker"):
                    continue
                if not _league_related(
                    str(match.get("league_normalized", "")),
                    str(other.get("league_normalized", "")),
                ):
                    continue
                if _team_score(match, other) < MIN_TEAM_SIMILARITY:
                    continue
                candidate_group = group_of.get(_match_key(other))
                if candidate_group is None:
                    continue
                if match.get("bookmaker") in group_books[id(candidate_group)]:
                    duplicates += 1
                elif best is None:
                    best = {
                        "bookmaker": match.get("bookmaker", ""),
                        "home_team": match.get("home_team", ""),
                        "away_team": match.get("away_team", ""),
                        "league": match.get("league_normalized", ""),
                        "kickoff": str(match.get("kickoff", "")),
                        "other_bookmaker": other.get("bookmaker", ""),
                        "other_home": other.get("home_team", ""),
                        "other_away": other.get("away_team", ""),
                        "other_league": other.get("league_normalized", ""),
                        "similarity": round(_team_score(match, other), 3),
                    }
        if best is not None:
            strict_misses.append(best)

    per_book: dict[str, dict[str, int]] = {}
    grouped_counts = Counter(
        str(member.get("bookmaker", ""))
        for group in groups
        for member in group.get("bookmakers", [])
    )
    for match in matches:
        book = str(match.get("bookmaker", ""))
        entry = per_book.setdefault(book, {"matches": 0, "grouped": 0})
        entry["matches"] += 1
    for book, entry in per_book.items():
        entry["grouped"] = grouped_counts.get(book, 0)

    sizes = Counter(len(group.get("bookmakers", [])) for group in groups)
    miss_rate = round(len(strict_misses) / len(matches), 4) if matches else 0.0
    strict_miss_groups = _strict_miss_groups(strict_misses, len(matches))
    return {
        "scan_time": cache.get("scan_time"),
        "matches": len(matches),
        "groups": len(groups),
        "group_sizes": {str(size): count for size, count in sorted(sizes.items())},
        "per_book": per_book,
        "ungrouped": len(ungrouped),
        "duplicate_listings": duplicates,
        "strict_misses": len(strict_misses),
        "strict_miss_rate": miss_rate,
        "strict_miss_examples": strict_misses if max_examples is None else strict_misses[:max_examples],
        "strict_miss_group_count": len(strict_miss_groups),
        "strict_miss_groups": strict_miss_groups[:25],
        "duplicate_book_groups": duplicate_book_groups,
    }


def explain(cache: dict[str, Any], *, matcher: Any = None, gate: Any = None) -> dict[str, Any]:
    """Classify *every* strict miss of one saved scan (M10-2).

    The groups are rebuilt with today's matcher, so the explanation is about the
    grouping in front of it, not about the grouping the cache recorded. The gate
    and the allowlists are therefore today's too; ``note`` says so.
    """
    rows = [match for match in cache.get("matches", []) if isinstance(match, dict)]
    matches = [Match.model_validate(row) for row in rows]
    matcher = matcher or MatchMatcher()
    gate = gate or CertaintyGate()
    # `group_matches` rewrites each listing's team names to the canonical
    # spelling, so the raw keys are captured before it runs: the audit rows
    # carry the book's own spelling.
    by_legs: dict[tuple[str, str, str], Match] = {}
    for match in matches:
        by_legs.setdefault((match.bookmaker, match.home_team, match.away_team), match)
    groups = matcher.group_matches(matches)

    audit_input = {
        "matches": rows,
        "match_groups": [
            {
                "group_id": index,
                "bookmakers": [
                    {"bookmaker": match.bookmaker, "event_id": match.event_id or ""}
                    for match in group.matches
                ],
            }
            for index, group in enumerate(groups)
        ],
    }
    report = audit(audit_input, max_examples=None)

    group_of: dict[tuple[str, str], MatchGroup] = {}
    for group in groups:
        for match in group.matches:
            if match.event_id:
                group_of[(match.bookmaker, match.event_id)] = group

    explained: list[dict[str, Any]] = []
    classes: Counter[str] = Counter()
    for miss in report["strict_miss_examples"]:
        a = by_legs.get(
            (str(miss["bookmaker"]), str(miss["home_team"]), str(miss["away_team"]))
        )
        b = by_legs.get(
            (str(miss["other_bookmaker"]), str(miss["other_home"]), str(miss["other_away"]))
        )
        if a is None or b is None:
            cls, detail, confidence, group = "unresolved_listing", "listing not rebuilt", 0.0, None
        else:
            group = group_of.get((b.bookmaker, b.event_id or ""))
            if group is None:
                cls, detail, confidence = "unresolved_listing", "twin has no group", 0.0
            else:
                confidence, _ = matcher._calculate_confidence(a, group)
                cls, detail = classify_miss(
                    a, b, group, gate, confidence, GROUP_MIN_CONFIDENCE
                )
        classes[cls] += 1
        explained.append(
            {
                "class": cls,
                "detail": detail,
                "book": miss["bookmaker"],
                "home": miss["home_team"],
                "away": miss["away_team"],
                "league": miss["league"],
                "kickoff": miss["kickoff"],
                "group_anchor": f"{b.home_team} - {b.away_team}" if b else "",
                "group_books": sorted(m.bookmaker for m in group.matches) if group else [],
                "confidence": round(confidence, 3),
                "reasons": (detail or "").split("; ") if detail else [],
            }
        )

    explained.sort(key=lambda row: (row["class"], row["book"], row["home"]))
    return {
        "note": (
            "Explains today's grouping of this cache with today's ledger, gate and "
            "allowlists — not the ledger the scan ran with. A 'would_verify_now' "
            "class is a measurement, not permission to merge (M10-4 owns that)."
        ),
        "scan_time": cache.get("scan_time"),
        "strict_misses": report["strict_misses"],
        "explained": len(explained),
        "classes": dict(sorted(classes.items())),
        "rows": explained,
    }
