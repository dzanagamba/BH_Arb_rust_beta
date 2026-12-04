"""The learner turns shared fixtures into evidence, never into guesses."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from engine.mapping_evidence import MappingLedger, league_equivalence_key, team_alias_key
from engine.mapping_learner import learn
from models.schemas import Market, MarketType, Match, OddsValue

K = datetime(2026, 11, 7, 18, 0)


def _m(
    book: str,
    home: str,
    away: str,
    league: str,
    *,
    kickoff: datetime = K,
    betradar_id: str = "",
    event_id: str = "1",
) -> Match:
    return Match(
        bookmaker=book,
        home_team=home,
        away_team=away,
        league=league,
        kickoff=kickoff,
        event_id=event_id,
        betradar_id=betradar_id,
        deep_link_verified=True,
        markets=[
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=[
                    OddsValue(label="1", value=2.0),
                    OddsValue(label="X", value=3.0),
                    OddsValue(label="2", value=3.0),
                ],
            )
        ],
    )


def _ledger(tmp_path: Path) -> MappingLedger:
    return MappingLedger(tmp_path / "evidence.json")


def test_shared_betradar_id_accepts_aliases_and_league(tmp_path):
    a = _m("mdshop", "Man. City", "Arsenal", "Liga Evrope", betradar_id="111")
    b = _m("wwin", "Manchester City FC", "Arsenal London", "Liga Konferencija", betradar_id="111")
    ledger, report = learn([a, b], _ledger(tmp_path), scan="s1")

    for left, right in (("Man. City", "Manchester City FC"), ("Arsenal", "Arsenal London")):
        claim = ledger.get("team_alias", team_alias_key(left, right))
        assert claim is not None
        assert claim.status == "accepted", (left, right, claim.reason)
        assert claim.evidence[0].type == "betradar_shared_id"

    league = ledger.get("league_equivalence", league_equivalence_key("europa_league", "conference_league"))
    assert league is not None
    assert league.status == "accepted"
    assert report.accepted


def test_exact_shared_fixture_accepts_the_differing_slot(tmp_path):
    a = _m("mdshop", "Alpha", "Beta United", "Liga Evrope")
    b = _m("mbet", "Alpha", "Beta Utd", "Liga Konferencija")
    ledger, _ = learn([a, b], _ledger(tmp_path), scan="s1")

    claim = ledger.get("team_alias", team_alias_key("Beta United", "Beta Utd"))
    assert claim is not None
    assert claim.status == "accepted"
    assert claim.evidence[0].type == "exact_shared_fixture"
    assert claim.evidence[0].detail["other_slot_exact"] is True

    league = ledger.get("league_equivalence", league_equivalence_key("europa_league", "conference_league"))
    assert league is not None
    assert league.status == "accepted"


def test_similarity_alone_is_quarantined(tmp_path):
    a = _m("mdshop", "Manchester United", "Arsenal", "England 1")
    b = _m("wwin", "Man United", "Arsenal FC", "Premier League")
    ledger, _ = learn([a, b], _ledger(tmp_path), scan="s1")

    claim = ledger.get("team_alias", team_alias_key("Manchester United", "Man United"))
    assert claim is not None
    assert claim.status == "quarantined"
    assert claim.reason == "similarity_only"
    assert not ledger.is_accepted("team_alias", team_alias_key("Manchester United", "Man United"))


def test_an_opponent_pair_cannot_become_an_alias(tmp_path):
    a = _m("mdshop", "Alpha", "Beta", "Test League")
    b = _m("mbet", "Alpha", "Gamma", "Test League")
    c = _m("wwin", "Beta", "Gamma", "Test League")
    ledger, report = learn([a, b, c], _ledger(tmp_path), scan="s1")

    claim = ledger.get("team_alias", team_alias_key("Beta", "Gamma"))
    assert claim is not None
    assert claim.status == "rejected"
    assert "opponent_contradiction" in claim.contradictions
    assert any("team_alias" in key for key in report.rejected)


def test_an_ambiguous_league_name_is_quarantined(tmp_path):
    a = _m("mdshop", "Alpha", "Beta", "Serija A")
    b = _m("mbet", "Alpha", "Beta", "Italy 1")
    c = _m("mdshop", "Gamma", "Delta", "Serija A")
    d = _m("mbet", "Gamma", "Delta", "Brazil 1")
    ledger, _ = learn([a, b, c, d], _ledger(tmp_path), scan="s1")

    first = ledger.get("league_equivalence", league_equivalence_key("serija a", "serie_a"))
    second = ledger.get("league_equivalence", league_equivalence_key("serija a", "brazil_serie_a"))
    assert first is not None and first.status == "quarantined"
    assert second is not None and second.status == "quarantined"
    assert first.reason == "ambiguous_league_name"


def test_generic_leagues_are_not_mapped(tmp_path):
    a = _m("mdshop", "Alpha", "Beta", "Football")
    b = _m("mbet", "Alpha", "Beta", "Premier League")
    ledger, _ = learn([a, b], _ledger(tmp_path), scan="s1")
    assert not any(
        claim.kind == "league_equivalence" for claim in ledger.claims.values()
    )


def test_evidence_carries_scan_and_books(tmp_path):
    a = _m("mdshop", "Alpha", "Beta United", "Test League")
    b = _m("mbet", "Alpha", "Beta Utd", "Test League")
    ledger, _ = learn([a, b], _ledger(tmp_path), scan="scan-42")
    claim = ledger.get("team_alias", team_alias_key("Beta United", "Beta Utd"))
    evidence = claim.evidence[0]
    assert evidence.scan == "scan-42"
    assert evidence.books == ("mdshop", "mbet")
    assert evidence.detail["kickoff"]


def test_a_repeated_scan_merges_evidence(tmp_path):
    a = _m("mdshop", "Alpha", "Beta United", "Test League")
    b = _m("mbet", "Alpha", "Beta Utd", "Test League")
    ledger = _ledger(tmp_path)
    learn([a, b], ledger, scan="s1")
    learn([a, b], ledger, scan="s2")
    claim = ledger.get("team_alias", team_alias_key("Beta United", "Beta Utd"))
    assert len(claim.evidence) == 2


def test_different_betradar_ids_learn_nothing(tmp_path):
    a = _m("mdshop", "Man. City", "Arsenal", "England 1", betradar_id="111")
    b = _m("wwin", "Manchester City FC", "Arsenal London", "Premier League", betradar_id="222")
    ledger, report = learn([a, b], _ledger(tmp_path), scan="s1")
    assert not ledger.claims
    assert report.pairs_considered == 1


def test_a_kickoff_outside_the_window_learns_nothing(tmp_path):
    a = _m("mdshop", "Sarajevo", "Željezničar", "BiH - Premier Liga")
    b = _m(
        "mbet", "Sarajevo", "Zeljeznicar", "Premijer Liga BiH",
        kickoff=K + timedelta(minutes=16),
    )
    ledger, _ = learn([a, b], _ledger(tmp_path), scan="s1")
    assert not ledger.claims


def test_a_six_minute_gap_is_too_wide_for_an_alias(tmp_path):
    a = _m("mdshop", "Alpha", "Beta United", "Test League")
    b = _m(
        "mbet", "Alpha", "Beta Utd", "Test League",
        kickoff=K + timedelta(minutes=6),
    )
    ledger, _ = learn([a, b], _ledger(tmp_path), scan="s1")
    assert not [claim for claim in ledger.claims.values() if claim.kind == "team_alias"]


def test_an_ambiguous_one_sided_alias_needs_corroboration(tmp_path):
    a = _m("mdshop", "Alpha", "Yokohama", "Test League")
    b = _m("mbet", "Alpha", "Yokohama FC", "Test League")
    ledger, _ = learn([a, b], _ledger(tmp_path), scan="s1")
    claim = ledger.get("team_alias", team_alias_key("Yokohama", "Yokohama FC"))
    assert claim is not None
    assert claim.status == "quarantined"
    assert claim.reason == "needs_corroboration"

    # A second independent book pair in a later scan corroborates it.
    c = _m("wwin", "Alpha", "Yokohama FC", "Test League", event_id="3")
    learn([a, c], ledger, scan="s2")
    assert ledger.get("team_alias", team_alias_key("Yokohama", "Yokohama FC")).status == "accepted"


def test_a_shared_betradar_id_skips_corroboration(tmp_path):
    a = _m("mdshop", "Alpha", "Yokohama", "Test League", betradar_id="111")
    b = _m("mbet", "Alpha", "Yokohama FC", "Test League", betradar_id="111")
    ledger, _ = learn([a, b], _ledger(tmp_path), scan="s1")
    claim = ledger.get("team_alias", team_alias_key("Yokohama", "Yokohama FC"))
    assert claim is not None
    assert claim.status == "accepted"


def test_a_normal_spelling_variation_needs_only_one_observation(tmp_path):
    a = _m("mdshop", "Alpha", "Manchester United", "Test League")
    b = _m("mbet", "Alpha", "Man United", "Test League")
    ledger, _ = learn([a, b], _ledger(tmp_path), scan="s1")
    claim = ledger.get("team_alias", team_alias_key("Manchester United", "Man United"))
    assert claim is not None
    assert claim.status == "accepted"


# --- M10-17: the learner visits only pairs inside its kickoff window --------


def _full_loop_pairs(matches: list[Match]) -> list[tuple[int, int]]:
    """The pairs the old n²/2 loop let past ``_learn_pair``'s first checks."""
    from engine.mapping_learner import ALIAS_WINDOW_MINUTES

    pairs = []
    for i, left in enumerate(matches):
        for j in range(i + 1, len(matches)):
            right = matches[j]
            if not left.kickoff or not right.kickoff:
                continue
            delta = abs((left.kickoff - right.kickoff).total_seconds()) / 60.0
            if delta <= ALIAS_WINDOW_MINUTES:
                pairs.append((i, j))
    return pairs


def test_the_window_pairs_are_the_full_loops_pairs_in_the_same_order():
    from engine.mapping_learner import ALIAS_WINDOW_MINUTES, _window_pairs

    offsets = [0, 299, 300, 301, 4 * 60 + 59, 5 * 60, 5 * 60 + 1, -300, -301, 3600, 3601, 3900]
    matches = [
        _m(f"book{index % 3}", f"Home {index}", f"Away {index}", "Liga", kickoff=K + timedelta(seconds=offset))
        for index, offset in enumerate(offsets)
    ]
    # Out of kickoff order on purpose, plus one listing without a kickoff.
    matches.insert(4, _m("book9", "No", "Kickoff", "Liga").model_copy(update={"kickoff": None}))
    matches.reverse()

    got = _window_pairs(matches, ALIAS_WINDOW_MINUTES)
    want = _full_loop_pairs(matches)
    # Every pair the full loop accepted is visited, in the same (i, j) order;
    # the pre-filter may add pairs one spare second outside the window, which
    # `_learn_pair` then refuses itself.
    assert [pair for pair in got if pair in set(want)] == want
    assert all(i < j for i, j in got)
    assert len(got) == len(set(got))
    no_kickoff = next(index for index, match in enumerate(matches) if match.kickoff is None)
    assert all(no_kickoff not in pair for pair in got)


def test_the_learner_result_matches_the_full_loop(tmp_path, monkeypatch):
    import engine.mapping_learner as learner

    matches = [
        _m("mdshop", "Man. City", "Arsenal", "Engleska 1", kickoff=K, betradar_id="7"),
        _m("wwin", "Manchester City", "Arsenal", "Premier League", kickoff=K + timedelta(minutes=2), betradar_id="7"),
        _m("maxbet", "Man City", "Arsenal", "England 1", kickoff=K + timedelta(minutes=5)),
        _m("betole", "Manchester City", "Arsenal FC", "England, Premier League", kickoff=K + timedelta(minutes=6)),
        _m("mbet", "Chelsea", "Spurs", "ENGLAND 1", kickoff=K + timedelta(hours=2)),
        _m("sportplus", "Chelsea FC", "Spurs", "ENGLESKA 1", kickoff=K + timedelta(hours=2, minutes=1)),
    ]

    _, windowed = learn(matches, _ledger(tmp_path / "a"), scan="s")
    monkeypatch.setattr(
        learner,
        "_window_pairs",
        lambda listed, _window: [(i, j) for i in range(len(listed)) for j in range(i + 1, len(listed))],
    )
    _, full = learn(matches, _ledger(tmp_path / "b"), scan="s")

    assert windowed.to_dict() == full.to_dict()
    assert windowed.pairs_considered == full.pairs_considered > 0


def test_the_learner_leaves_the_callers_markets_untouched(tmp_path):
    a = _m("mdshop", "Man. City", "Arsenal", "Liga Evrope", betradar_id="111")
    b = _m("wwin", "Manchester City FC", "Arsenal London", "Liga Konferencija", betradar_id="111")
    before = [match.model_dump() for match in (a, b)]

    learn([a, b], _ledger(tmp_path), scan="s1")

    assert [match.model_dump() for match in (a, b)] == before
