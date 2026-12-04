"""One fixture split into two multi-book groups is joined by the merge pass.

The main loop places listings in order and the second pass (M10-4) only moves
lone listings, so a fixture could stay as two verified groups, each priced on
its own. The merge pass moves a whole group into another one, and only when
the gate verifies every one of its listings against the target. These tests
use a stub gate so the pass, not the gate, is what is under test.
"""

from __future__ import annotations

from engine.matcher import MatchMatcher
from models.schemas import Match, MatchGroup
from tests.test_matcher_second_pass import _listing, _matcher_with, _member_ids


def _four() -> list[Match]:
    return [
        _listing("mdshop", "Sarajevo", "Zeljeznicar", "a"),
        _listing("mbet", "Sarajevo", "Zeljeznicar", "b"),
        _listing("betole", "Sarajevo", "Zeljeznicar", "c"),
        _listing("maxbet", "Sarajevo", "Zeljeznicar", "d"),
    ]


def _ids(group: MatchGroup) -> set[str]:
    return {member.event_id or "" for member in group.matches}


def test_a_split_fixture_becomes_one_group_when_every_listing_verifies():
    def rule(match: Match, group: MatchGroup) -> str:
        ids = _ids(group)
        if match.event_id in ("a", "b"):
            # Own pair, or the finished other half — never a half-built one.
            return "verified" if ids <= {"a", "b"} or {"c", "d"} <= ids else "suggested"
        return "verified" if ids <= {"c", "d"} else "suggested"

    groups = _matcher_with(rule).group_matches(_four())

    assert len(groups) == 1
    assert _member_ids(groups) == [
        {("mdshop", "a"), ("mbet", "b"), ("betole", "c"), ("maxbet", "d")}
    ]


def test_a_group_does_not_move_unless_all_of_it_verifies():
    def rule(match: Match, group: MatchGroup) -> str:
        ids = _ids(group)
        if match.event_id == "a":
            return "verified" if ids <= {"a", "b"} or {"c", "d"} <= ids else "suggested"
        if match.event_id == "b":
            return "verified" if ids <= {"a", "b"} else "suggested"
        return "verified" if ids <= {"c", "d"} else "suggested"

    groups = _matcher_with(rule).group_matches(_four())

    assert sorted(map(sorted, _member_ids(groups))) == sorted(
        map(sorted, [{("mdshop", "a"), ("mbet", "b")}, {("betole", "c"), ("maxbet", "d")}])
    )


def test_groups_that_share_a_bookmaker_are_never_merged():
    listings = _four()
    listings[2] = _listing("mdshop", "Sarajevo", "Zeljeznicar", "c")
    listings.append(_listing("betole", "Sarajevo", "Zeljeznicar", "e"))

    def rule(match: Match, group: MatchGroup) -> str:
        ids = _ids(group)
        if match.event_id in ("a", "b"):
            # Would verify against the finished other group; only the shared
            # bookmaker (mdshop is in both) keeps the two apart.
            return "verified" if ids <= {"a", "b"} or {"c", "d", "e"} <= ids else "suggested"
        return "verified" if ids <= {"c", "d", "e"} else "suggested"

    matcher: MatchMatcher = _matcher_with(rule)
    groups = matcher.group_matches(listings)

    assert len(groups) == 2
    for group in groups:
        books = [member.bookmaker for member in group.matches]
        assert len(books) == len(set(books)), books


def test_the_football_scorer_reads_every_member_not_only_the_anchor():
    """The gate proves a candidate against any member, so the scorer must not
    prune it on the anchor's spelling alone ("Chiba" beside "JEF Utd")."""
    matcher = MatchMatcher()
    anchor = _listing("mdshop", "Kashiwa Reysol", "Chiba", "1")
    member = _listing("wwin", "Kashiwa Reysol", "JEF United", "2")
    candidate = _listing("mozzartbet", "Kashiwa Reysol", "JEF United", "3")
    for listing in (anchor, member, candidate):
        listing.league = "Japan 1"
    anchor, member, candidate = matcher.normalize_matches([anchor, member, candidate])
    group = MatchGroup(
        canonical_home=anchor.home_team_normalized,
        canonical_away=anchor.away_team_normalized,
        sport="football",
        league=anchor.league_normalized,
        kickoff=anchor.kickoff,
        matches=[anchor],
    )
    alone, _ = matcher._calculate_confidence(candidate, group)
    group.matches.append(member)
    with_member, swapped = matcher._calculate_confidence(candidate, group)

    assert alone < 0.8
    assert with_member >= 0.8
    assert swapped is False
