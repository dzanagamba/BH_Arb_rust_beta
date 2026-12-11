"""M10-5: every price outlier is classified, never excused.

The price guard drops a board whose book disagrees with the other books. These
tests pin the five explanations the operator reads: a swapped home/away, a book
that is the only one out, a shared feed (a skin twin with the same price), a
stale fetch time and a mis-mapped line.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue
from scripts.price_check import explain_outliers

KICKOFF = datetime(2026, 11, 13, 18, 0)


def _match(book: str, labels: dict[str, float], *, fetched_at=None, market_type=MarketType.MATCH_RESULT,
           updated_at=None, home="Sarajevo", away="Zeljeznicar") -> Match:
    return Match(
        bookmaker=book,
        home_team=home,
        away_team=away,
        league="BiH - Premier Liga",
        kickoff=KICKOFF,
        event_id=book,
        fetched_at=fetched_at or KICKOFF,
        markets=[
            Market(
                market_type=market_type,
                odds=[OddsValue(label=label, value=value) for label, value in labels.items()],
                source_updated_at=updated_at,
            )
        ],
    )


def _group(matches: list[Match]) -> MatchGroup:
    return MatchGroup(
        status="verified",
        canonical_home="Sarajevo",
        canonical_away="Zeljeznicar",
        league="premier_liga_bih",
        kickoff=KICKOFF,
        matches=matches,
    )


def _flags(rows, book: str) -> list[str]:
    """Flags for a book's rows; `[]` when the book is not an outlier at all."""
    found: list[str] = []
    for row in rows:
        if row["bookmaker"] == book:
            found.extend(flag for flag in row["flags"] if flag not in found)
    return found


def test_a_clean_board_produces_no_rows():
    rows = explain_outliers(
        [_group([
            _match("mdshop", {"1": 2.0, "X": 3.4, "2": 2.0}),
            _match("mbet", {"1": 2.0, "X": 3.4, "2": 2.0}),
            _match("betole", {"1": 2.0, "X": 3.4, "2": 2.0}),
        ])]
    )
    assert rows == []


def test_a_swapped_home_away_is_flagged():
    out = _match("mbet", {"1": 1.4, "X": 3.4, "2": 6.0})
    rows = explain_outliers([_group([
        out,
        _match("mdshop", {"1": 6.0, "X": 3.4, "2": 1.4}),
        _match("betole", {"1": 6.1, "X": 3.4, "2": 1.4}),
    ])])
    assert "swap_suspect" in _flags(rows, "mbet")
    # The clean books carry no flag on their own labels.
    assert _flags(rows, "mdshop") == []


def test_a_lone_outlier_is_flagged_and_two_outliers_are_not():
    lone = explain_outliers([_group([
        _match("mbet", {"1": 1.4, "X": 3.4, "2": 6.0}),
        _match("mdshop", {"1": 2.5, "X": 3.4, "2": 2.5}),
        _match("betole", {"1": 2.5, "X": 3.4, "2": 2.5}),
    ])])
    assert "lone_source" in _flags(lone, "mbet")

    both = explain_outliers([_group([
        _match("mbet", {"1": 1.4, "X": 3.4, "2": 6.0}),
        _match("maxbet", {"1": 1.4, "X": 3.4, "2": 6.0}),
        _match("betole", {"1": 2.5, "X": 3.4, "2": 2.5}),
    ])])
    assert "lone_source" not in _flags(both, "mbet")


def test_a_skin_twin_on_the_same_feed_is_flagged():
    # mdshop and admiralbet are one NSoft source with one price feed.
    rows = explain_outliers([_group([
        _match("mdshop", {"1": 1.4, "X": 3.4, "2": 6.0}),
        _match("admiralbet", {"1": 1.4, "X": 3.4, "2": 6.0}),
        _match("betole", {"1": 2.5, "X": 3.4, "2": 2.5}),
        _match("mbet", {"1": 2.5, "X": 3.4, "2": 2.5}),
    ])])
    assert "twin_agrees" in _flags(rows, "mdshop")


def test_an_old_fetch_time_is_flagged_as_stale():
    old = KICKOFF - timedelta(minutes=5)
    rows = explain_outliers([_group([
        _match("mbet", {"1": 1.4, "X": 3.4, "2": 6.0}, fetched_at=old),
        _match("mdshop", {"1": 2.5, "X": 3.4, "2": 2.5}, fetched_at=KICKOFF),
        _match("betole", {"1": 2.5, "X": 3.4, "2": 2.5}, fetched_at=KICKOFF),
    ])])
    assert "stale_suspect" in _flags(rows, "mbet")


def test_a_price_that_matches_the_adjacent_line_is_flagged():
    rows = explain_outliers([_group([
        # MBet prices the 2.5 line at the level the other books use for 3.5.
        _match("mbet", {"Over 2.5": 2.10, "Under 2.5": 1.60},
               market_type=MarketType.OVER_UNDER_2_5),
        _match("mdshop", {"Over 2.5": 3.40, "Under 2.5": 1.22},
               market_type=MarketType.OVER_UNDER_2_5),
        _match("betole", {"Over 2.5": 3.40, "Under 2.5": 1.22},
               market_type=MarketType.OVER_UNDER_2_5),
        # The same book prices 3.5 at the level the others use for 2.5: a line mix-up.
        _match("mbet", {"Over 3.5": 2.10, "Under 3.5": 1.60},
               market_type=MarketType.OVER_UNDER_3_5),
        _match("mdshop", {"Over 3.5": 2.10, "Under 3.5": 1.60},
               market_type=MarketType.OVER_UNDER_3_5),
        _match("betole", {"Over 3.5": 2.10, "Under 3.5": 1.60},
               market_type=MarketType.OVER_UNDER_3_5),
    ])])
    mbet_25 = next(
        row for row in rows if row["bookmaker"] == "mbet" and row["market"] == "over_under_2_5"
    )
    assert "line_suspect" in mbet_25["flags"]
