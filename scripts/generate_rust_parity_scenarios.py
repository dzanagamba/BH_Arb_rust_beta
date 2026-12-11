"""Generate deterministic Rust/Python parity scenarios from shipped fixtures.

The generated files are committed under ``tests/fixtures/rust_parity/scenarios``.
They contain no operator runtime state and make no network requests.  Existing
replay fixtures remain the representative corpus; these scenarios add targeted
coverage for sports, markets, links, guards, rounding and false-merge vetoes.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "fixtures" / "rust_parity" / "scenarios"
NOW = "2030-01-01T17:00:00"
KICKOFF = "2030-01-01T18:00:00"
BOOKS = [
    "mozzartbet",
    "mdshop",
    "admiralbet",
    "betole",
    "mbet",
    "sportplus",
    "premier_kladionica",
    "wwin",
    "maxbet",
    "formula",
    "evlbet",
]


def odds(labels: list[str], values: list[float], **extra: Any) -> list[dict[str, Any]]:
    return [
        {"label": label, "value": value, **copy.deepcopy(extra)}
        for label, value in zip(labels, values, strict=True)
    ]


def market(kind: str, labels: list[str], values: list[float], **extra: Any) -> dict[str, Any]:
    return {"market_type": kind, "odds": odds(labels, values), **extra}


def listing(
    book: str,
    home: str,
    away: str,
    league: str,
    markets: list[dict[str, Any]],
    *,
    sport: str = "football",
    event: str | None = None,
    betradar: str = "",
    leg: str = "",
    proof: bool = True,
    kickoff: str = KICKOFF,
    fetched_at: str | None = NOW,
    source_updated_at: str | None = None,
) -> dict[str, Any]:
    return {
        "bookmaker": book,
        "sport": sport,
        "home_team": home,
        "away_team": away,
        "league": league,
        "kickoff": kickoff,
        "markets": markets,
        "url": f"https://example.invalid/{book}/{event or home}",
        "event_id": event or f"{book}-{home}-{away}",
        "betradar_id": betradar,
        "leg": leg,
        "deep_link_verified": proof,
        "is_live": False,
        "fetched_at": fetched_at,
        "source_updated_at": source_updated_at,
    }


def scenario(name: str, mode: str, matches: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {
        "schema": 1,
        "name": name,
        "mode": mode,
        "now": NOW,
        "matches": matches,
        "settings": {"auto_learn": False, "price_guard": True, **extra.pop("settings", {})},
        **extra,
    }


def adjusted(base: list[float], book_index: int) -> list[float]:
    return [round(value + (((book_index * 3 + index) % 5) - 2) * 0.025, 4) for index, value in enumerate(base)]


def football_markets(book_index: int) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    fixed = [
        ("1x2", ["1", "X", "2"], [2.10, 3.30, 3.40]),
        ("btts", ["GG", "NG"], [1.80, 2.05]),
        ("double_chance", ["1X", "X2", "12"], [1.65, 2.15, 1.30]),
        ("first_half_1x2", ["1", "X", "2"], [2.25, 3.10, 3.80]),
    ]
    for kind, labels, base in fixed:
        result.append(market(kind, labels, adjusted(base, book_index)))
    for line in ("0.5", "1.5", "2.5", "3.5", "4.5", "5.5"):
        result.append(
            market(
                f"over_under_{line.replace('.', '_')}",
                [f"Over {line}", f"Under {line}"],
                adjusted([1.90, 1.95], book_index),
            )
        )
    for kind, period in (("first_half_ou", "first_half"), ("second_half_ou", "second_half")):
        for line in ("0.5", "1.5", "2.5"):
            result.append(
                market(
                    kind,
                    [f"Over {line}", f"Under {line}"],
                    adjusted([2.00, 1.85], book_index),
                    period=period,
                )
            )
    for handicap in (-0.5, 0.0, 0.5):
        result.append(
            market(
                "asian_handicap",
                [f"1 {handicap:g}", f"2 {-handicap:g}"],
                adjusted([1.95, 1.90], book_index),
            )
        )
    return result


def all_football() -> dict[str, Any]:
    matches = [
        listing(
            book,
            "Alpha United",
            "Beta City",
            "Premijer Liga BiH",
            football_markets(index),
            event=f"all-football-{index}",
            betradar="br:parity:football",
        )
        for index, book in enumerate(BOOKS)
    ]
    return scenario("all-football-markets", "prematch", matches)


def link_states() -> dict[str, Any]:
    declarations = {
        "mozzartbet": {
            "supports_event_id": True,
            "template": "https://example.invalid/mozzartbet/{event_id}",
            "route_pattern_verified": True,
            "verified_at": "2026-11-01T00:00:00Z",
        },
        "mdshop": {"supports_event_id": False},
        "admiralbet": {"supports_event_id": True, "template": "https://example.invalid/admiralbet/{event_id}"},
        "maxbet": {"supports_event_id": "false"},
        "mbet": {},
    }
    matches: list[dict[str, Any]] = []
    cases = [
        ("route-pattern", "mozzartbet", "mbet", False, True),
        ("explicit-no-route", "mdshop", "mbet", False, True),
        ("exact-proof", "admiralbet", "mbet", True, True),
        ("unproven-route", "admiralbet", "mbet", False, False),
        ("missing-declaration", "mbet", "wwin", True, False),
        ("missing-no-proof", "mbet", "wwin", False, False),
        ("malformed-declaration", "maxbet", "wwin", False, False),
    ]
    for index, (name, left, right, proof, _expected) in enumerate(cases):
        for side, book in enumerate((left, right)):
            matches.append(
                listing(
                    book,
                    f"{name} home",
                    f"{name} away",
                    f"{name} league",
                    [market("1x2", ["1", "X", "2"], [2.10, 3.30, 3.40])],
                    event=f"link-{index}-{side}",
                    proof=proof if side == 0 else True,
                    kickoff=f"2030-01-01T18:{index:02d}:00",
                )
            )
    return scenario(
        "link-verification-states",
        "prematch",
        matches,
        deeplinks=declarations,
        settings={"auto_learn": False},
    )


def false_merges() -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    # Different provider ids are a hard reject even with identical names/time.
    for index, book in enumerate(("mbet", "wwin")):
        matches.append(
            listing(
                book,
                "Different Id Home",
                "Different Id Away",
                "Test League",
                [market("1x2", ["1", "X", "2"], [2.10, 3.30, 3.40])],
                event=f"different-id-{index}",
                betradar=f"br:different:{index}",
                kickoff="2030-01-01T18:00:00",
            )
        )
    # Sport is the outermost identity gate.
    for index, (book, sport) in enumerate((("mbet", "football"), ("wwin", "other_sport"))):
        matches.append(
            listing(
                book,
                "Cross Sport Home",
                "Cross Sport Away",
                "Test League",
                [market("1x2", ["1", "X", "2"], [2.10, 3.30, 3.40])],
                sport=sport,
                event=f"cross-sport-{index}",
                betradar="br:cross-sport",
                kickoff="2030-01-01T18:05:00",
            )
        )
    # A feed-declared leg mismatch is a hard reject.
    for index, book in enumerate(("mbet", "wwin")):
        matches.append(
            listing(
                book,
                "Doubleheader Home",
                "Doubleheader Away",
                "Test League",
                [market("1x2", ["1", "X", "2"], [2.10, 3.30, 3.40])],
                event=f"leg-{index}",
                betradar="br:doubleheader",
                leg=str(index + 1),
                kickoff="2030-01-01T18:10:00",
            )
        )
    # Two settlements are different markets; the odd book cannot complete a
    # three-way winner board across the dominant settlement.
    for book, settlement, values in (
        ("mbet", "regulation", [2.10, 3.30, 3.40]),
        ("wwin", "regulation", [2.05, 3.40, 3.60]),
        ("sportplus", "full_time_incl_ot", [1.20, 6.00, 12.00]),
    ):
        matches.append(
            listing(
                book,
                "Settlement Home",
                "Settlement Away",
                "Test League",
                [market("1x2", ["1", "X", "2"], values, settlement=settlement)],
                event=f"settlement-{book}",
                betradar="br:settlement",
                kickoff="2030-01-01T18:15:00",
            )
        )
    # MDShop and Admiralbet are one declared price source.
    for book, values in (
        ("mdshop", [2.10, 3.30, 3.40]),
        ("admiralbet", [2.05, 3.40, 3.60]),
        ("mbet", [1.20, 6.00, 12.00]),
    ):
        matches.append(
            listing(
                book,
                "One Source Home",
                "One Source Away",
                "Test League",
                [market("1x2", ["1", "X", "2"], values)],
                event=f"source-{book}",
                betradar="br:one-source",
                kickoff="2030-01-01T18:20:00",
            )
        )
    return scenario("false-merge-and-identity-vetoes", "prematch", matches)


def guards() -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    # Frozen source timestamp: mbet's whole market is refused.
    for book, values, source_time in (
        ("mbet", [2.10, 3.30, 3.40], "2030-01-01T16:00:00"),
        ("wwin", [1.90, 3.60, 4.00], None),
        ("sportplus", [2.00, 3.50, 3.80], None),
    ):
        matches.append(
            listing(
                book,
                "Frozen Price Home",
                "Frozen Price Away",
                "Test League",
                [market("1x2", ["1", "X", "2"], values, source_updated_at=source_time)],
                event=f"frozen-{book}",
                betradar="br:frozen",
                source_updated_at=source_time,
                kickoff="2030-01-01T18:25:00",
            )
        )
    # A consensus outlier drops an otherwise real surebet.
    for book, values in (
        ("mozzartbet", [3.30, 2.80, 2.80]),
        ("betole", [3.10, 2.80, 2.80]),
        ("mbet", [2.80, 3.10, 2.80]),
        ("sportplus", [2.80, 3.10, 2.80]),
        ("premier_kladionica", [2.80, 2.80, 3.10]),
        ("wwin", [2.80, 2.80, 3.10]),
    ):
        matches.append(
            listing(
                book,
                "Outlier Home",
                "Outlier Away",
                "Test League",
                [market("1x2", ["1", "X", "2"], values)],
                event=f"outlier-{book}",
                betradar="br:outlier",
                kickoff="2030-01-01T18:30:00",
            )
        )
    # A line-market outlier is visible to the consensus price guard even though
    # football's fixed-market whole-line consistency prefilter is not applied.
    for book, values in (
        ("mozzartbet", [1.80, 2.20]),
        ("wwin", [2.20, 1.80]),
        ("sportplus", [1.55, 2.40]),
    ):
        matches.append(
            listing(
                book,
                "Line Outlier Home",
                "Line Outlier Away",
                "Test League",
                [market("first_half_ou", ["Over 2.5", "Under 2.5"], values, period="first_half")],
                event=f"line-outlier-{book}",
                betradar="br:line-outlier",
                kickoff="2030-01-01T18:32:00",
            )
        )
    # Old fetched_at quarantines a book through feed integrity.
    for book, values, fetched in (
        ("mbet", [2.10, 1.90], "2030-01-01T16:00:00"),
        ("wwin", [1.90, 2.10], NOW),
        ("sportplus", [1.95, 2.05], NOW),
    ):
        matches.append(
            listing(
                book,
                "Integrity Home",
                "Integrity Away",
                "Test League",
                [market("btts", ["GG", "NG"], values)],
                event=f"integrity-{book}",
                betradar="br:integrity",
                kickoff="2030-01-01T18:35:00",
                fetched_at=fetched,
            )
        )
    return scenario("stale-integrity-price-guards", "prematch", matches)


def rounding() -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    cases: list[tuple[str, str, list[str], list[list[float]], dict[str, Any]]] = [
        (
            "near-half-cent",
            "1x2",
            ["1", "X", "2"],
            [
                [4.180593748551464, 1.50, 1.50],
                [1.50, 2.7802475820936583, 1.50],
                [1.50, 1.50, 2.899329580754281],
            ],
            {},
        ),
        (
            "quarter-line",
            "asian_handicap",
            ["1 -0.25", "2 +0.25"],
            [[2.10, 1.50], [1.50, 2.00], [1.60, 1.90]],
            {},
        ),
        (
            "whole-line-push",
            "asian_handicap",
            ["1 0", "2 0"],
            [[2.05, 1.50], [1.50, 1.98], [1.60, 1.90]],
            {},
        ),
    ]
    for case_index, (name, kind, labels, per_book, extra) in enumerate(cases):
        for book_index, book in enumerate(("mbet", "wwin", "sportplus")):
            values = per_book[book_index]
            matches.append(
                listing(
                    book,
                    f"{name} Home",
                    f"{name} Away",
                    "Test League",
                    [market(kind, labels, values, **extra)],
                    event=f"rounding-{case_index}-{book_index}",
                    betradar=f"br:rounding:{case_index}",
                    kickoff=f"2030-01-01T18:{40 + case_index:02d}:00",
                )
            )
    return scenario(
        "stake-rounding-edges",
        "prematch",
        matches,
        settings={"investment": 100.0, "price_guard": False},
    )


def ledger_modes() -> dict[str, Any]:
    def claim(key: str, status: str, last_seen: str) -> dict[str, Any]:
        return {
            "kind": "team_alias",
            "key": key,
            "status": status,
            "confidence": 0.95 if status == "accepted" else 0.3,
            "evidence": [{
                "type": "exact_shared_fixture" if status == "accepted" else "similarity",
                "detail": {"seed": "rust-parity"},
                "scan": "2030-01-01T16:00:00",
                "books": ["mbet", "wwin"],
                "observed_at": last_seen,
            }],
            "contradictions": [],
            "first_seen": last_seen,
            "last_seen": last_seen,
            "decided_at": last_seen,
            "reason": "seed",
            "ttl_days": 90,
        }

    ledger = {
        "schema": 1,
        "generated_at": NOW,
        "claims": {
            "team_alias:alpha fc|alpha united": claim("alpha fc|alpha united", "accepted", NOW),
            "team_alias:stale fc|stale united": claim("stale fc|stale united", "accepted", "2020-01-01T00:00:00"),
            "team_alias:quarantined fc|quarantined united": claim("quarantined fc|quarantined united", "quarantined", NOW),
        },
    }
    matches: list[dict[str, Any]] = []
    for case_index, (left, right) in enumerate((
        ("Alpha United", "Alpha FC"),
        ("Stale United", "Stale FC"),
        ("Quarantined United", "Quarantined FC"),
    )):
        for book, home in (("mbet", left), ("wwin", right)):
            matches.append(listing(
                book,
                home,
                "Beta City",
                "Premijer Liga BiH",
                [market("1x2", ["1", "X", "2"], [2.10, 3.30, 3.40])],
                event=f"ledger-{case_index}-{book}",
                kickoff=f"2030-01-01T18:{case_index:02d}:00",
            ))
    return scenario(
        "mapping-ledger-modes",
        "prematch",
        matches,
        state={"mapping_evidence": ledger},
        settings={"auto_learn": False},
    )


def candidate_review() -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    cases = [
        ("alias", "Alpha United", "Alpha FC", "Premijer Liga BiH", "Premijer Liga BiH", "2030-01-01T18:00:00", "", ""),
        ("provider", "Same Provider Home", "Same Provider Away", "Premijer Liga BiH", "Premijer Liga BiH", "2030-01-01T18:05:00", "br:candidate:left", "br:candidate:right"),
        ("kickoff", "Clock Home", "Clock Away", "Premijer Liga BiH", "Premijer Liga BiH", "2030-01-01T18:10:00", "", ""),
        ("league", "League Home", "League Away", "Premijer Liga BiH", "Bundesliga", "2030-01-01T18:15:00", "", ""),
    ]
    for case_index, (name, left_home, right_home, left_league, right_league, kickoff, left_id, right_id) in enumerate(cases):
        for side, (book, home, league, provider) in enumerate((
            ("mbet", left_home, left_league, left_id),
            ("wwin", right_home, right_league, right_id),
        )):
            actual_kickoff = kickoff
            if name == "kickoff" and side == 1:
                actual_kickoff = "2030-01-01T18:25:00"
            matches.append(listing(
                book,
                home,
                f"{name} Away",
                league,
                [market("1x2", ["1", "X", "2"], [2.10, 3.30, 3.40])],
                event=f"candidate-{case_index}-{side}",
                betradar=provider,
                kickoff=actual_kickoff,
                proof=True,
            ))
    return scenario("review-candidate-diagnostics", "prematch", matches)


def closing_capture() -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    for book_index, book in enumerate(("mbet", "wwin", "sportplus")):
        matches.append(listing(
            book,
            "Closing Home",
            "Closing Away",
            "Premijer Liga BiH",
            [market("1x2", ["1", "X", "2"], adjusted([2.10, 3.30, 3.40], book_index))],
            event=f"closing-{book_index}",
            betradar="br:closing",
        ))

    def leg(book: str, label: str, **extra: Any) -> dict[str, Any]:
        return {
            "bookmaker": book,
            "outcome_label": label,
            "market_type": "1x2",
            "line": "",
            "settlement": "full_time",
            "period": "full_time",
            "stake": 30.0,
            "odds": 2.0,
            **extra,
        }

    bets = [
        {
            "id": "bet-capture",
            "created_at": "2030-01-01T16:00:00",
            "status": "open",
            "mode": "prematch",
            "sport": "football",
            "event_key": "betradar:br:closing",
            "kickoff": KICKOFF,
            "home_team": "closing home",
            "away_team": "closing away",
            "market_type": "1x2",
            "legs": [leg("mbet", "1")],
        },
        {
            "id": "bet-manual",
            "created_at": "2030-01-01T16:01:00",
            "status": "open",
            "mode": "prematch",
            "sport": "football",
            "event_key": "betradar:br:closing",
            "kickoff": KICKOFF,
            "home_team": "closing home",
            "away_team": "closing away",
            "market_type": "1x2",
            "legs": [leg("mbet", "1", closing_odds=1.95, closing_source="manual", closing_reason="")],
        },
        {
            "id": "bet-settled",
            "created_at": "2030-01-01T16:02:00",
            "status": "settled",
            "mode": "prematch",
            "sport": "football",
            "event_key": "betradar:br:closing",
            "kickoff": KICKOFF,
            "home_team": "closing home",
            "away_team": "closing away",
            "market_type": "1x2",
            "legs": [leg("mbet", "1")],
        },
    ]
    return scenario("closing-line-capture", "prematch", matches, state={"bets": bets})


def closing_capture_cutoff() -> dict[str, Any]:
    """The same bets with a cutoff that has already passed (60 min to kickoff).

    Pins that `CLOSING_CAPTURE_CUTOFF_MINUTES` reaches the Rust core: with a
    90-minute cutoff the open bet must not be captured.
    """
    payload = closing_capture()
    payload["name"] = "closing-line-cutoff"
    payload["settings"]["closing_capture_cutoff_minutes"] = 90
    return payload


def pairing_trend_continuity() -> dict[str, Any]:
    """A scan appends to the server's in-memory pairing trend, per mode."""
    payload = closing_capture()
    payload["name"] = "pairing-trend-continuity"
    point = {
        "scan_time": "2030-01-01T16:50:00",
        "matches": 4,
        "strict_misses": 1,
        "strict_miss_rate": 0.25,
        "strict_miss_group_count": 1,
        "top_groups": [{"book_pair": "mbet+wwin", "league": "x", "count": 1, "share": 1.0}],
    }
    payload["state"] = {
        "pairing_trend": {
            "prematch": [point],
            "live": [{**point, "scan_time": "2030-01-01T16:55:00"}],
        }
    }
    return payload


def stale_peer_movement() -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    for book, values in (("mbet", [2.00, 2.00]), ("wwin", [1.90, 2.10])):
        matches.append(listing(
            book,
            "Peer Movement Home",
            "Peer Movement Away",
            "Premijer Liga BiH",
            [market("btts", ["GG", "NG"], values)],
            event=f"peer-movement-{book}",
            betradar="br:peer-movement",
        ))

    def observation(book: str, label: str, price: float, unchanged: int) -> dict[str, Any]:
        event = "betradar:br:peer-movement"
        board = f"{event}|btts|full_time|full_time|{label}"
        return {
            "board": board,
            "bookmaker": book,
            "event": event,
            "fetched_at": "2030-01-01T16:59:00",
            "label": label,
            "last_changed_at": "2030-01-01T16:00:00",
            "last_price": price,
            "last_seen_at": "2030-01-01T16:59:00",
            "market": "btts",
            "match": "peer movement home - peer movement away",
            "period": "full_time",
            "price_source": book,
            "settlement": "full_time",
            "source_updated_at": "",
            "unchanged_scans": unchanged,
            "unchanged_since": "2030-01-01T16:00:00",
        }

    rows = {
        "mbet|betradar:br:peer-movement|btts|full_time|full_time|GG": observation("mbet", "GG", 2.00, 2),
        "mbet|betradar:br:peer-movement|btts|full_time|full_time|NG": observation("mbet", "NG", 2.00, 2),
        "wwin|betradar:br:peer-movement|btts|full_time|full_time|GG": observation("wwin", "GG", 1.80, 0),
        "wwin|betradar:br:peer-movement|btts|full_time|full_time|NG": observation("wwin", "NG", 2.20, 0),
    }
    state = {
        "stale_price_state": {
            "stores": {"prematch": rows, "live": {}},
            "evidence": {"prematch": [], "live": []},
            "checked_at": {"prematch": "2030-01-01T16:59:00", "live": ""},
        }
    }
    return scenario("stale-peer-movement", "prematch", matches, state=state)


def measured_twins() -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    for index in range(100):
        for book in ("maxbet", "wwin"):
            matches.append(listing(
                book,
                f"X{index}Q",
                f"Y{index}Z",
                "Twin League",
                [market("btts", ["GG", "NG"], [2.00, 2.00])],
                event=f"twin-{index}-{book}",
                betradar=f"br:twin:{index}",
            ))
    # Before the measured twin is registered these three books can price a
    # 1X2 arbitrage. Afterwards maxbet+wwin are one source, so the board lacks a
    # third independent leg and must disappear.
    for book, values in (
        ("maxbet", [3.20, 3.20, 1.20]),
        ("wwin", [3.20, 3.20, 1.20]),
        ("mbet", [1.20, 1.20, 3.20]),
    ):
        matches.append(listing(
            book,
            "Measured Twin Home",
            "Measured Twin Away",
            "Twin League",
            [market("1x2", ["1", "X", "2"], values)],
            event=f"measured-special-{book}",
            betradar="br:measured-special",
        ))
    return scenario("measured-price-source-twins", "prematch", matches)


def measured_twin_merge() -> dict[str, Any]:
    """A measured twin with one book of a declared feed merges into that feed.

    `admiralbet|wwin` measured as twins used to move Admiralbet off `nsoft` and
    leave MDShop on it, so MDShop GG + WWIN NG priced a 1.75 % BTTS "surebet"
    across what is one NSoft feed. Both engines must now refuse it.
    """
    matches = [
        listing(
            book,
            "Merged Feed Home",
            "Merged Feed Away",
            "Twin League",
            [market("btts", ["GG", "NG"], values)],
            event=f"merged-feed-{book}",
            betradar="br:merged-feed",
        )
        for book, values in (("mdshop", [2.05, 1.85]), ("wwin", [1.95, 2.02]))
    ]
    return scenario(
        "measured-twin-merge",
        "prematch",
        matches,
        settings={"measured_twins": [["admiralbet", "wwin"]]},
    )


def measured_source_map() -> dict[str, Any]:
    """The server's form: the effective book -> source map, used as sent.

    The server used to send `[book, source]` pairs, which the core read as two
    books, so a twin measured in an earlier scan reached Rust as two sources.
    """
    payload = measured_twin_merge()
    payload["name"] = "measured-price-source-map"
    payload["settings"] = {
        **{k: v for k, v in payload["settings"].items() if k != "measured_twins"},
        "measured_price_sources": {"admiralbet": "nsoft", "mdshop": "nsoft", "wwin": "nsoft"},
    }
    return payload


def duplicate_outcome_markets() -> dict[str, Any]:
    """One listing quoting one outcome in two markets of one type is not priced.

    Python drops the type for that listing (two bets under one name); Rust used
    to skip the check for asian_handicap and the half totals and priced
    mdshop 2.15 + mbet 1.95 as a 2.26 % surebet.
    """
    matches = [
        listing(
            "mdshop",
            "Duplicate Home",
            "Duplicate Away",
            "Test League",
            [
                market("asian_handicap", ["1 -0.5", "2 0.5"], [2.15, 1.62]),
                market("asian_handicap", ["1 -0.5", "2 0.5"], [1.83, 1.91]),
                market("first_half_ou", ["Over 1.5", "Under 1.5"], [2.40, 1.55], period="first_half"),
                market("first_half_ou", ["Over 1.5", "Under 1.5"], [1.70, 2.10], period="first_half"),
            ],
            event="duplicate-mdshop",
            betradar="br:duplicate",
        ),
        listing(
            "mbet",
            "Duplicate Home",
            "Duplicate Away",
            "Test League",
            [
                market("asian_handicap", ["1 -0.5", "2 0.5"], [1.80, 1.95]),
                market("first_half_ou", ["Over 1.5", "Under 1.5"], [1.75, 2.05], period="first_half"),
            ],
            event="duplicate-mbet",
            betradar="br:duplicate",
        ),
    ]
    return scenario("duplicate-outcome-markets", "prematch", matches)


def integrity_recovery() -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    for book in ("mbet", "wwin", "maxbet", "sportplus"):
        values = [2.00, 3.40, 3.60]
        matches.append(listing(
            book,
            "Recovery Home",
            "Recovery Away",
            "Premijer Liga BiH",
            [market("1x2", ["1", "X", "2"], values)],
            event=f"recovery-{book}",
            betradar="br:recovery",
        ))
    previous = {
        "prematch": {
            "wwin": {
                "state": "quarantined",
                "consecutive_healthy_scans": 0,
                "consecutive_unhealthy_scans": 2,
            },
            "maxbet": {
                "state": "quarantined",
                "consecutive_healthy_scans": 3,
                "consecutive_unhealthy_scans": 0,
            },
        },
        "live": {},
    }
    return scenario(
        "feed-integrity-recovery",
        "prematch",
        matches,
        state={"feed_integrity": previous},
        settings={"price_guard": False},
    )


def guard_precision() -> dict[str, Any]:
    """C1 and F6 (2026-12-11): the stricter/more precise guard rules.

    - maxbet is recovering and misses a family two peers publish
      (``missing_markets`` only): the scan counts, it recovers to ``degraded``.
    - A one-sided third book (wwin DC "1X" alone) does not lift the
      two-source cap on an 11.5 % cross-market DC edge.
    - Two fixtures share the team names; the cup tie's sportplus outlier must
      not drop the league fixture's surebet (price guard keyed by event).
    - Two books list the same half-time lines in opposite order; every line
      is compared in the skin measurement.
    """
    matches: list[dict[str, Any]] = []
    for book, markets in (
        ("mbet", [market("1x2", ["1", "X", "2"], [2.00, 3.40, 3.60]), market("btts", ["GG", "NG"], [1.90, 1.90])]),
        ("wwin", [market("1x2", ["1", "X", "2"], [2.00, 3.40, 3.60]), market("btts", ["GG", "NG"], [1.90, 1.90])]),
        ("sportplus", [market("1x2", ["1", "X", "2"], [2.00, 3.40, 3.60]), market("btts", ["GG", "NG"], [1.90, 1.90])]),
        ("maxbet", [market("1x2", ["1", "X", "2"], [2.00, 3.40, 3.60])]),
    ):
        matches.append(listing(
            book, "Recovery Home", "Recovery Away", "Premijer Liga BiH", markets,
            event=f"c1-recovery-{book}", betradar="br:c1-recovery", kickoff="2030-01-01T18:00:00",
        ))
    for book, markets in (
        ("mdshop", [market("1x2", ["1", "X", "2"], [2.70, 3.40, 2.80])]),
        ("mbet", [market("double_chance", ["1X", "12", "X2"], [1.45, 1.25, 1.90])]),
        ("wwin", [market("double_chance", ["1X"], [1.40])]),
    ):
        matches.append(listing(
            book, "Partition Home", "Partition Away", "Test League", markets,
            event=f"f6-dc-{book}", betradar="br:f6-dc", kickoff="2030-01-01T18:20:00",
        ))
    for league, kickoff, tag, rows in (
        ("Test Cup", "2030-01-01T18:45:00", "cup", (
            ("mbet", [2.00, 3.40, 3.60]), ("wwin", [2.05, 3.30, 3.50]), ("sportplus", [1.20, 6.00, 12.00]),
        )),
        ("Test League", "2030-01-01T21:45:00", "league", (
            ("mbet", [2.25, 3.30, 3.40]), ("wwin", [2.10, 3.60, 3.50]), ("sportplus", [2.10, 3.40, 4.00]),
        )),
    ):
        for book, values in rows:
            matches.append(listing(
                book, "Same Name Home", "Same Name Away", league,
                [market("1x2", ["1", "X", "2"], values)],
                event=f"f6-guard-{tag}-{book}", betradar=f"br:f6-guard-{tag}", kickoff=kickoff,
            ))
    low = market("first_half_ou", ["Over 0.5", "Under 0.5"], [1.40, 2.80], period="first_half")
    high = market("first_half_ou", ["Over 1.5", "Under 1.5"], [2.90, 1.38], period="first_half")
    for book, markets in (("evlbet", [low, high]), ("formula", [high, low])):
        matches.append(listing(
            book, "Half Lines Home", "Half Lines Away", "Test League", copy.deepcopy(markets),
            event=f"f6-half-{book}", betradar="br:f6-half", kickoff="2030-01-01T19:00:00",
        ))
    previous = {
        "prematch": {
            "maxbet": {
                "state": "quarantined",
                "reasons": ["recovering"],
                "consecutive_healthy_scans": 2,
                "consecutive_unhealthy_scans": 0,
            },
        },
        "live": {},
    }
    return scenario(
        "guard-precision-c1-f6",
        "prematch",
        matches,
        state={"feed_integrity": previous},
    )


def price_changed_at() -> dict[str, Any]:
    """B1 (2026-12-11): a leg carries its own price's change time, display only.

    MaxBet's 1X2 legs carry ``price_changed_at`` per outcome (millisecond
    precision, as ``updateDate`` arrives); "X" carries none. Each stake must
    get its exact outcome's value; no guard reads it, so the surebet is priced
    although every stamp is hours older than the TTL.
    """
    maxbet_1x2 = market("1x2", ["1", "X", "2"], [2.25, 3.30, 3.40])
    maxbet_1x2["odds"][0]["price_changed_at"] = "2029-12-31T21:14:12.123000"
    maxbet_1x2["odds"][2]["price_changed_at"] = "2029-12-31T08:00:00"
    matches = [
        listing(
            book, "Changed Home", "Changed Away", "Test League", markets,
            event=f"b1-changed-{book}", betradar="br:b1-changed", kickoff="2030-01-01T21:45:00",
        )
        for book, markets in (
            ("maxbet", [maxbet_1x2]),
            ("wwin", [market("1x2", ["1", "X", "2"], [2.10, 3.60, 3.50])]),
            ("sportplus", [market("1x2", ["1", "X", "2"], [2.10, 3.40, 4.00])]),
        )
    ]
    return scenario("price-changed-at-b1", "prematch", matches)


def live() -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    for book_index, book in enumerate(("mbet", "wwin", "sportplus")):
        matches.append(
            listing(
                book,
                "Live Home",
                "Live Away",
                "Test League",
                [market("1x2", ["1", "X", "2"], adjusted([2.10, 3.30, 3.40], book_index))],
                event=f"live-{book_index}",
                betradar="br:live",
                kickoff="2030-01-01T16:30:00",
            )
        )
    payload = scenario("live-end-to-end", "live", matches)
    payload["now"] = "2030-01-01T17:00:00"
    for match in payload["matches"]:
        match["is_live"] = True
        match["fetched_at"] = "2030-01-01T17:00:00"
    return payload


def late_phase_clocks() -> dict[str, Any]:
    """Rows the scan start would price are refused by the later phase clocks."""
    matches: list[dict[str, Any]] = []
    for book, values in (
        ("mbet", [3.20, 1.20, 1.20]),
        ("wwin", [1.20, 3.20, 1.20]),
        ("sportplus", [1.20, 1.20, 3.20]),
    ):
        matches.append(
            listing(
                book,
                "Late Clock Home",
                "Late Clock Away",
                "Test League",
                [market("1x2", ["1", "X", "2"], values)],
                event=f"late-clock-{book}",
                betradar="br:late-clock",
                kickoff="2030-01-01T16:30:00",
            )
        )
    payload = scenario(
        "late-phase-clocks-stale",
        "live",
        matches,
        clocks={
            "integrity_now": "2030-01-01T17:02:00",
            "pricing_now": "2030-01-01T17:03:00",
        },
        settings={
            "live_odds_ttl_seconds": 60,
            "odds_ttl_seconds": 60,
            "price_guard": False,
        },
    )
    for match in payload["matches"]:
        match["is_live"] = True
    return payload


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    payloads = [
        all_football(),
        link_states(),
        false_merges(),
        guards(),
        rounding(),
        ledger_modes(),
        candidate_review(),
        closing_capture(),
        closing_capture_cutoff(),
        pairing_trend_continuity(),
        stale_peer_movement(),
        measured_twins(),
        measured_twin_merge(),
        measured_source_map(),
        duplicate_outcome_markets(),
        integrity_recovery(),
        guard_precision(),
        price_changed_at(),
        live(),
        late_phase_clocks(),
    ]
    for payload in payloads:
        path = OUT / f"{payload['name']}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(path.relative_to(ROOT))


if __name__ == "__main__":
    main()
