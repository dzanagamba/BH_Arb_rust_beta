"""M9-13: the matcher's open-league kickoff index prunes only pairs the scorer
would reject anyway (kickoffs more than KICKOFF_WINDOW_MINUTES apart).

An unmapped football league used to be offered every group; it is now offered
the groups in its kickoff window bucket and the two neighbours, plus groups with
no kickoff. These tests sit on the bucket edges, where a wrong index would split
a fixture the old full scan grouped.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from engine import matcher as matcher_module
from engine.matcher import MatchMatcher, _kickoff_window
from models.schemas import Market, MarketType, Match, OddsValue

WINDOW = float(matcher_module.KICKOFF_WINDOW_MINUTES)


def _listing(bookmaker: str, kickoff: datetime | None, index: int = 0) -> Match:
    return Match(
        bookmaker=bookmaker,
        home_team=f"Zzyzx Rovers {index}",
        away_team=f"Qwerty Athletic {index}",
        league="Some Unmapped Cup 7",
        kickoff=kickoff,
        event_id=f"{bookmaker}-{index}",
        url=f"https://example.test/{bookmaker}/{index}",
        deep_link_verified=True,
        markets=[
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=[
                    OddsValue(label="1", value=2.10),
                    OddsValue(label="X", value=3.20),
                    OddsValue(label="2", value=2.90),
                ],
            )
        ],
    )


def _bucket_edge() -> datetime:
    """A kickoff exactly on a window bucket boundary."""
    base = datetime(2030, 1, 1)
    bucket = _kickoff_window(base, WINDOW)
    assert bucket is not None
    return datetime(1970, 1, 1) + timedelta(minutes=(bucket + 1) * WINDOW)


def test_two_kickoffs_in_neighbouring_buckets_still_meet() -> None:
    edge = _bucket_edge()
    before, after = edge - timedelta(minutes=1), edge + timedelta(minutes=1)
    assert _kickoff_window(before, WINDOW) != _kickoff_window(after, WINDOW)

    groups = MatchMatcher().group_matches(
        [_listing("mbet", before), _listing("wwin", after)]
    )

    assert len(groups) == 1
    assert {m.bookmaker for m in groups[0].matches} == {"mbet", "wwin"}


def test_any_two_kickoffs_inside_the_window_are_in_adjacent_buckets() -> None:
    edge = _bucket_edge()
    for start in range(-int(WINDOW) - 2, int(WINDOW) + 2, 7):
        left = edge + timedelta(minutes=start)
        right = left + timedelta(minutes=WINDOW)
        left_bucket = _kickoff_window(left, WINDOW)
        right_bucket = _kickoff_window(right, WINDOW)
        assert left_bucket is not None and right_bucket is not None
        assert abs(left_bucket - right_bucket) <= 1


def test_a_listing_without_kickoff_is_still_offered_every_group() -> None:
    edge = _bucket_edge()
    with_kickoff = MatchMatcher().group_matches(
        [_listing("mbet", edge), _listing("wwin", None)]
    )
    reverse = MatchMatcher().group_matches(
        [_listing("mbet", None), _listing("wwin", edge)]
    )
    # Whatever the gate decides on a missing kickoff, the index must not change
    # it: the answer is the same in both orders (the old full scan's answer).
    assert len(with_kickoff) == len(reverse)


def test_far_apart_kickoffs_never_group() -> None:
    edge = _bucket_edge()
    groups = MatchMatcher().group_matches(
        [_listing("mbet", edge), _listing("wwin", edge + timedelta(minutes=3 * WINDOW))]
    )
    assert groups == []


def test_no_window_disables_the_index() -> None:
    assert _kickoff_window(datetime(2030, 1, 1), 0) is None
    assert _kickoff_window(None, WINDOW) is None
