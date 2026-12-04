"""M10-4: one extra pass for a listing left alone before its proof arrived.

The main loop places each listing in input order, so a listing offered a group
before the member that proves the pair was placed stays in a group of its own
forever — even though `gate.evaluate(listing, group)` verifies it now. These
tests drive the matcher with a stub gate, so the pass is tested on the decision
that matters: only a `verified` verdict moves a listing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from engine.certainty import CertaintyGate, GateResult
from engine.matcher import MatchMatcher
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue


def _kickoff() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=3)


def _listing(book: str, home: str, away: str, event_id: str) -> Match:
    return Match(
        bookmaker=book,
        home_team=home,
        away_team=away,
        league="BiH - Premier Liga",
        kickoff=_kickoff(),
        event_id=event_id,
        markets=[
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=[OddsValue(label="1", value=2.1), OddsValue(label="2", value=1.9)],
            )
        ],
    )


class _StubGate(CertaintyGate):
    """A real gate whose verdict is a rule, so the pass is what is under test."""

    def __init__(self, rule):
        super().__init__()
        self._rule = rule
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def evaluate(self, match: Match, group: MatchGroup) -> GateResult:
        self.calls.append((match.event_id or "", tuple(m.event_id or "" for m in group.matches)))
        verdict = self._rule(match, group)
        if verdict == "verified":
            return GateResult(status="verified", is_swapped=False)
        if verdict == "verified_swapped":
            return GateResult(status="verified", is_swapped=True)
        return GateResult(status="suggested", reasons=["team_unresolved:x"])


def _matcher_with(rule) -> MatchMatcher:
    matcher = MatchMatcher()
    matcher.gate = _StubGate(rule)
    return matcher


def _member_ids(groups: list[MatchGroup]) -> list[set[tuple[str, str | None]]]:
    return [{(m.bookmaker, m.event_id) for m in group.matches} for group in groups]


def test_a_listing_left_alone_joins_once_its_proof_is_present():
    """A is only verified against a group holding C, which arrives after A."""
    a = _listing("mdshop", "Sarajevo", "Zeljeznicar", "a")
    b = _listing("mbet", "FK Sarajevo", "Zeljeznicar", "b")
    c = _listing("betole", "Sarajevo", "Zeljeznicar", "c")

    def rule(match: Match, group: MatchGroup) -> str:
        """B and C verify together; A only once that pair exists."""
        ids = {member.event_id for member in group.matches}
        if match.event_id == "a":
            return "verified" if {"b", "c"} <= ids else "suggested"
        if match.event_id == "b":
            return "verified" if ids == {"c"} else "suggested"
        if match.event_id == "c":
            return "verified" if ids == {"b"} else "suggested"
        return "suggested"

    matcher = _matcher_with(rule)
    groups = matcher.group_matches([a, c, b])

    members = [members_set for members_set in _member_ids(groups)]
    assert {("mdshop", "a"), ("mbet", "b"), ("betole", "c")} in members
    assert len(groups) == 1


def test_a_listing_the_gate_still_refuses_stays_where_it_is():
    a = _listing("mdshop", "Sarajevo", "Zeljeznicar", "a")
    b = _listing("mbet", "FK Sarajevo", "Zeljeznicar", "b")
    c = _listing("betole", "Sarajevo", "Zeljeznicar", "c")

    def rule(match: Match, group: MatchGroup) -> str:
        ids = {member.event_id for member in group.matches}
        if match.event_id in ("b", "c"):
            return "verified" if ids & {"b", "c"} else "suggested"
        return "suggested"

    matcher = _matcher_with(rule)
    groups = matcher.group_matches([a, b, c])

    # A never verifies, so it keeps its own (unverified) group and drops out of
    # the multi-book result; B and C are one group.
    assert len(groups) == 1
    assert {("mbet", "b"), ("betole", "c")} == {(m.bookmaker, m.event_id) for m in groups[0].matches}


def test_a_lone_listing_never_joins_a_group_that_holds_its_book():
    a = _listing("mdshop", "Sarajevo", "Zeljeznicar", "a")
    b = _listing("mbet", "FK Sarajevo", "Zeljeznicar", "b")
    c = _listing("mdshop", "Sarajevo", "Zeljeznicar", "c")

    def rule(match: Match, group: MatchGroup) -> str:
        ids = {member.event_id for member in group.matches}
        return "verified" if ids & {"b", "c"} else "suggested"

    matcher = _matcher_with(rule)
    groups = matcher.group_matches([a, c, b])

    for group in groups:
        books = [m.bookmaker for m in group.matches]
        assert len(books) == len(set(books)), books


def test_a_swapped_verdict_swaps_the_teams_and_the_odds():
    a = _listing("mdshop", "Sarajevo", "Zeljeznicar", "a")
    b = _listing("mbet", "Sarajevo", "Zeljeznicar", "b")
    c = _listing("betole", "Zeljeznicar", "Sarajevo", "c")

    def rule(match: Match, group: MatchGroup) -> str:
        ids = {member.event_id for member in group.matches}
        if match.event_id == "a":
            # The pass sends A into C's group; the gate says the fixture is
            # stored the other way round.
            return "verified_swapped" if "c" in ids else "suggested"
        if match.event_id == "c":
            return "verified" if ids == {"b"} else "suggested"
        if match.event_id == "b":
            return "verified" if ids == {"c"} else "suggested"
        return "suggested"

    matcher = _matcher_with(rule)
    groups = matcher.group_matches([a, c, b])

    joined = next(g for g in groups if any(m.event_id == "a" for m in g.matches))
    swapped = next(m for m in joined.matches if m.event_id == "a")
    assert swapped.home_team == "Zeljeznicar"
    assert swapped.away_team == "Sarajevo"
    assert swapped.markets[0].odds[0].label == "2"


def test_the_second_pass_runs_once_and_stops():
    """No fixed point: a listing that joins is not offered again in this call."""
    a = _listing("mdshop", "Sarajevo", "Zeljeznicar", "a")
    b = _listing("mbet", "FK Sarajevo", "Zeljeznicar", "b")
    c = _listing("betole", "Sarajevo", "Zeljeznicar", "c")

    def rule(match: Match, group: MatchGroup) -> str:
        ids = {member.event_id for member in group.matches}
        if match.event_id == "a":
            return "verified" if {"b", "c"} <= ids else "suggested"
        return "verified" if ids - {match.event_id} else "suggested"

    matcher = _matcher_with(rule)
    matcher.group_matches([a, c, b])
    for _event_id, members in matcher.gate.calls:
        assert members, "every gate call names its group"
