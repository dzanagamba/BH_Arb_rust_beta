"""D5: a price-sanity consensus per leg, display only.

Each surebet leg carries the de-vigged consensus odds for the same
market/outcome from the OTHER price sources in its group
(``engine.market_consensus.leg_consensus_odds``), stamped server-side after
pricing so both engines serve it. The field is never read by a guard, gate
or pricing pass: it exists so the slip can warn "EVLBet GG 4.10, market
≈ 2.30: likely error" before the operator places a bet a book may void.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from engine.market_consensus import attach_leg_consensus, leg_consensus_odds
from engine.opportunity_metrics import event_identity
from models.schemas import (
    Market,
    MarketType,
    Match,
    MatchGroup,
    OddsValue,
    Surebet,
    SurebetStake,
)


def _btts(book: str, gg: float, ng: float) -> Match:
    return Match(
        bookmaker=book,
        home_team="Alpha",
        away_team="Beta",
        league="Test League",
        markets=[
            Market(
                market_type=MarketType.BTTS,
                odds=[OddsValue(label="GG", value=gg), OddsValue(label="NG", value=ng)],
            )
        ],
    )


def _leg(book: str, odds: float = 4.10, label: str = "GG") -> SurebetStake:
    return SurebetStake(
        bookmaker=book,
        outcome_label=label,
        odds=odds,
        stake=10,
        potential_return=41,
        market_type="btts",
        settlement="full_time",
        period="full_time",
    )


# De-vigged GG probabilities: wwin 0.4737, mbet 0.4286, sportplus 0.4545.
# Median 0.4545... -> fair odds 2.20.
_OTHERS = [
    _btts("wwin", 2.00, 1.80),
    _btts("mbet", 2.20, 1.65),
    _btts("sportplus", 2.10, 1.75),
]


def test_consensus_is_the_median_fair_odds_of_the_other_books():
    matches = [_btts("evlbet", 4.10, 1.25), *_OTHERS]

    assert leg_consensus_odds(matches, _leg("evlbet")) == pytest.approx(2.20)


def test_the_legs_own_book_and_its_skin_are_excluded():
    # mdshop and admiralbet are one price source (nsoft): neither counts
    # against a leg on the other, and admiralbet's wild GG must not move
    # the median of the three genuine others.
    matches = [
        _btts("mdshop", 4.10, 1.25),
        _btts("admiralbet", 9.00, 1.05),
        *_OTHERS,
    ]

    assert leg_consensus_odds(matches, _leg("mdshop")) == pytest.approx(2.20)


def test_fewer_than_two_other_sources_is_no_consensus():
    matches = [_btts("evlbet", 4.10, 1.25), _btts("wwin", 2.00, 1.80)]

    assert leg_consensus_odds(matches, _leg("evlbet")) is None


def test_an_incomplete_other_market_does_not_count():
    lone = Match(
        bookmaker="mbet",
        home_team="Alpha",
        away_team="Beta",
        league="Test League",
        markets=[
            Market(
                market_type=MarketType.BTTS,
                odds=[OddsValue(label="GG", value=2.20)],
            )
        ],
    )
    matches = [_btts("evlbet", 4.10, 1.25), _btts("wwin", 2.00, 1.80), lone]

    # Only wwin's complete market remains: one other source is no reference.
    assert leg_consensus_odds(matches, _leg("evlbet")) is None


def test_a_leg_with_no_source_market_has_no_consensus():
    matches = [_btts("wwin", 2.00, 1.80), _btts("mbet", 2.20, 1.65)]

    assert leg_consensus_odds(matches, _leg("evlbet")) is None


def test_the_field_defaults_to_none_and_stamps_dict_legs():
    """Rust canonical output carries no such key; the default fills it."""
    stake = SurebetStake(bookmaker="evlbet", outcome_label="GG", odds=4.10, stake=10, potential_return=41)
    assert stake.consensus_odds is None

    payload = {
        "stakes": [
            {"bookmaker": "evlbet", "outcome_label": "GG", "odds": 4.10,
             "market_type": "btts", "settlement": "full_time", "period": "full_time"},
            {"bookmaker": "premier", "outcome_label": "NG", "odds": 1.25,
             "market_type": "btts", "settlement": "full_time", "period": "full_time"},
        ]
    }
    matches = [_btts("evlbet", 4.10, 1.25), _btts("premier", 2.00, 1.80), *_OTHERS]

    stamped = attach_leg_consensus(payload, matches)

    assert stamped == 2
    # Four other sources here (premier included): median GG probability is
    # the mean of 0.4545 and 0.4737 -> fair odds ≈ 2.1546.
    assert payload["stakes"][0]["consensus_odds"] == pytest.approx(2.1546)
    # NG median of the others' devigged NG probabilities -> ≈ 1.79.
    assert payload["stakes"][1]["consensus_odds"] == pytest.approx(1.79, abs=0.02)


def _kickoff_match(book: str, gg: float, ng: float, kickoff) -> Match:
    match = _btts(book, gg, ng)
    match.kickoff = kickoff
    return match


def test_the_python_server_stamp_keys_groups_by_event_identity():
    from server import api

    group = MatchGroup(
        canonical_home="Alpha",
        canonical_away="Beta",
        league="Test League",
        status="verified",
        matches=[_btts("evlbet", 4.10, 1.25), *_OTHERS],
    )
    surebet = Surebet(
        id="s",
        home_team="Alpha",
        away_team="Beta",
        market_type=MarketType.BTTS,
        profit_percent=1.0,
        total_margin=0.99,
        found_at=datetime(2030, 1, 1),
        stakes=[_leg("evlbet")],
    )
    surebet.event_key = event_identity(group)

    api._stamp_leg_consensus([surebet], [group])

    assert surebet.stakes[0].consensus_odds == pytest.approx(2.20)


def test_the_rust_payload_stamp_reconstructs_matches_from_listings():
    from server import api

    kickoff = datetime(2030, 1, 2, 18, 0)
    all_matches = [
        _kickoff_match("evlbet", 4.10, 1.25, kickoff),
        _kickoff_match("wwin", 2.00, 1.80, kickoff),
        _kickoff_match("mbet", 2.20, 1.65, kickoff),
        _kickoff_match("sportplus", 2.10, 1.75, kickoff),
    ]
    iso = kickoff.isoformat()

    def listing(home: str, away: str) -> dict:
        return {"home": home, "away": away, "league": "Test League", "kickoff": iso}

    payload = {
        "listings": {
            "evlbet": listing("Alpha", "Beta"),
            # wwin is listed in the swapped orientation the group priced it in.
            "wwin": listing("Beta", "Alpha"),
            "mbet": listing("Alpha", "Beta"),
            "sportplus": listing("Alpha", "Beta"),
        },
        "stakes": [
            {"bookmaker": "evlbet", "outcome_label": "GG", "odds": 4.10,
             "market_type": "btts", "settlement": "full_time", "period": "full_time"},
        ],
    }

    api._stamp_rust_leg_consensus([payload], all_matches)

    # With a swapped wwin counted, the median fair odds are 2.20; without
    # it (mbet+sportplus only) they would be ≈2.27.
    assert payload["stakes"][0]["consensus_odds"] == pytest.approx(2.20)


def test_attach_leaves_no_consensus_when_there_are_too_few_others():
    stake = _leg("evlbet")

    class _Surebet:
        stakes = [stake]

    attach_leg_consensus(_Surebet(), [_btts("evlbet", 4.10, 1.25)])

    assert stake.consensus_odds is None
