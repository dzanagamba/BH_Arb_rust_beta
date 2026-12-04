"""SR12-1: spellings of one club that the gate already accepts reach it in one form.

Every spelling below is taken from the 2026-11-18 03:01 UTC prematch scan. The
matcher tests use MBet, SportPlus and WWIN, which declare no per-event route
(conftest keeps MDShop/AdmiralBet as route-declaring examples).
"""

from __future__ import annotations

from datetime import datetime

import pytest

from engine.certainty import CertaintyGate
from engine.mapping_evidence import Evidence, MappingLedger, team_alias_key
from engine.matcher import MatchMatcher
from engine.normalizer import canonicalize_fixture
from models.schemas import Market, MarketType, Match, OddsValue

KICKOFF = datetime(2026, 11, 20, 19, 0)


def _match(book: str, home: str, away: str, league: str, event_id: str) -> Match:
    return Match(
        bookmaker=book,
        home_team=home,
        away_team=away,
        league=league,
        kickoff=KICKOFF,
        event_id=event_id,
        markets=[
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=[
                    OddsValue(label="1", value=2.1),
                    OddsValue(label="X", value=3.4),
                    OddsValue(label="2", value=3.3),
                ],
            )
        ],
    )


def _matcher(tmp_path) -> MatchMatcher:
    return MatchMatcher(evidence_path=tmp_path / "evidence.json")


# ─── canonical spelling ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("home", "away", "book"),
    [
        # Premier's bare "B" is a city initial; its reserves are "[B]".
        ("Jagiellonia B", "Anderlecht", "premier_kladionica"),
        ("Roma", "Slovan B", "premier_kladionica"),
        # Every book writes a city initial with a dot.
        ("Roma", "Slovan B.", "sportplus"),
        ("Steaua B.", "Chindia Tar.", "sportplus"),
        ("Termalica B B.", "Polonia B.", "sportplus"),
        # A lower-case "b" or a "B" that is the whole name is not a marker.
        ("Club b", "Other", "maxbet"),
    ],
)
def test_a_city_initial_b_stays_a_senior_club(home, away, book):
    result = canonicalize_fixture(home, away, "x", bookmaker=book)
    assert (result.home, result.away, result.tags) == (home, away, ())


def test_an_unknown_book_keeps_a_bare_b():
    result = canonicalize_fixture("Sevilla B", "Estepona", "x")
    assert (result.home, result.tags) == ("Sevilla B", ())


def test_jong_is_only_a_leading_word():
    result = canonicalize_fixture("Jongeneel", "De Jong FC", "x", bookmaker="mbet")
    assert (result.home, result.away, result.tags) == ("Jongeneel", "De Jong FC", ())


def test_an_age_marks_the_reserve_side_only_where_the_caller_says_so():
    for name in ("Gent U23", "Gent/21"):
        belgian = canonicalize_fixture(name, "Francs Borains", "x", reserve_by_age=True)
        assert (belgian.home, belgian.tags) == ("Gent II", ("Reserve",))
    italian = canonicalize_fixture("Inter U23", "Potenza", "x")
    assert (italian.home, italian.tags) == ("Inter U23", ("U23",))
    # A youth competition keeps its age even where the flag is set.
    youth = canonicalize_fixture("Gent", "Brugge", "Liga mladi U19", reserve_by_age=True)
    assert youth.tags == ("U19",)


def test_a_dot_joined_ii_is_a_reserve_marker():
    result = canonicalize_fixture("FAC Wien", "Austria W.II", "AUSTRIJA  2", bookmaker="mozzartbet")
    assert (result.away, result.tags) == ("Austria W. II", ("Reserve",))


# ─── grouping ───────────────────────────────────────────────────────────────


def test_jong_and_ii_and_2_are_one_reserve_fixture(tmp_path):
    groups = _matcher(tmp_path).group_matches([
        _match("mbet", "FC Volendam", "Jong Ajax", "NETHERLANDS 2", "1"),
        _match("sportplus", "Volendam", "Ajax 2", "NIZOZEMSKA - 2.LIGA", "2"),
        _match("wwin", "Volendam", "Ajax II", "Holandija - Eerste Divisie", "3"),
    ])
    assert len(groups) == 1
    assert {m.bookmaker for m in groups[0].matches} == {"mbet", "sportplus", "wwin"}
    assert all(m.category_tags == ["Reserve"] for m in groups[0].matches)


def test_belgian_u23_and_b_are_one_reserve_fixture(tmp_path):
    groups = _matcher(tmp_path).group_matches([
        _match("mbet", "Gent U23", "Francs Borains", "BELGIUM 2", "1"),
        _match("sportplus", "Gent B", "Francs Borains", "BELGIJA - 2.LIGA", "2"),
        _match("wwin", "Gent II", "Francs Borains", "Belgija - Challenger Pro League", "3"),
    ])
    assert len(groups) == 1
    assert len(groups[0].matches) == 3


def test_a_senior_side_still_never_pairs_with_its_reserve_side(tmp_path):
    groups = _matcher(tmp_path).group_matches([
        _match("mbet", "Ajax", "Volendam", "NETHERLANDS 2", "1"),
        _match("sportplus", "Jong Ajax", "Volendam", "NIZOZEMSKA - 2.LIGA", "2"),
    ])
    assert groups == []


def test_an_apostrophe_is_not_an_identity_difference(tmp_path):
    groups = _matcher(tmp_path).group_matches([
        _match("mbet", "O'Higgins", "U. De Chile", "CHILE 1", "1"),
        _match("sportplus", "O Higgins", "U. De Chile", "ČILE - 1.LIGA", "2"),
    ])
    assert len(groups) == 1
    assert len(groups[0].matches) == 2


def test_raw_equal_names_still_need_the_same_canonical_letters():
    gate = CertaintyGate()
    assert gate._same_canonical("o higgins", "ohiggins")
    assert not gate._same_canonical("o higgins", "o higginz")


# ─── ledger key ─────────────────────────────────────────────────────────────


def _ledger_with(tmp_path, left: str, right: str) -> MappingLedger:
    ledger = MappingLedger(tmp_path / "evidence.json")
    ledger.accept(
        "team_alias",
        team_alias_key(left, right),
        [Evidence(type="exact_shared_fixture", scan="s1", books=("mbet", "wwin"))],
        "one exact slot and one differing slot",
    )
    return ledger


def test_an_alias_learned_on_the_books_spellings_proves_the_canonical_pair(tmp_path):
    """The learner keys "Pr.Munster/Ž"; the gate compares "Pr.Munster (W)"."""
    ledger = _ledger_with(tmp_path, "Pr.Munster/Ž", "Preussen Munster Wom.")
    gate = CertaintyGate(evidence=ledger)
    matcher = MatchMatcher(evidence_path=tmp_path / "unused.json")
    a, b = matcher.normalize_matches([
        _match("wwin", "Hoffenheim/Ž", "Pr.Munster/Ž", "Njemačka - Bundesliga (Ž)", "1"),
        _match("mbet", "Hoffenheim Wom.", "Preussen Munster Wom.", "GERMANY 1 Women", "2"),
    ])
    assert a.away_team == "Pr.Munster (W)" and a.away_team_source == "Pr.Munster/Ž"
    assert b.away_team == "Preussen Munster (W)"
    # The canonical key was never learned; only the books' spellings were.
    assert not ledger.is_accepted("team_alias", team_alias_key(a.away_team, b.away_team))

    ok, source = gate._team_pair_details(
        a.away_team, a.away_team_normalized, b.away_team, b.away_team_normalized,
        "football", a.away_team_source, b.away_team_source,
    )
    assert (ok, source) == (True, "ledger")


def test_a_source_key_never_proves_a_different_pair(tmp_path):
    ledger = _ledger_with(tmp_path, "Pr.Munster/Ž", "Preussen Munster Wom.")
    gate = CertaintyGate(evidence=ledger)
    assert gate._ledger_alias(
        "Pr.Munster (W)", "Preussen Munster (W)", "Pr.Munster/Ž", "Preussen Munster Wom."
    )
    assert not gate._ledger_alias(
        "Pr.Munster (W)", "Arminia Bielefeld (W)", "Pr.Munster/Ž", "Arminia Bielefeld Wom."
    )
    # Without a ledger nothing is proven.
    assert not CertaintyGate()._ledger_alias("a", "b", "c", "d")
