"""A surebet with an outlier leg is dropped, not shown."""

from __future__ import annotations

from types import SimpleNamespace

from engine.market_consensus import find_outliers
from engine.price_guard import filter_price_outliers
from models.schemas import Market, MarketType, Match, OddsValue


def _match(book: str, odds: tuple[float, float, float]) -> Match:
    return Match(
        bookmaker=book,
        home_team="Alpha",
        away_team="Beta",
        league="Test League",
        event_id=book,
        deep_link_verified=True,
        markets=[
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=[
                    OddsValue(label="1", value=odds[0]),
                    OddsValue(label="X", value=odds[1]),
                    OddsValue(label="2", value=odds[2]),
                ],
            )
        ],
    )


def _surebet(book: str) -> SimpleNamespace:
    return SimpleNamespace(
        home_team="alpha",
        away_team="beta",
        market_type=MarketType.MATCH_RESULT,
        stakes=[SimpleNamespace(bookmaker=book, outcome_label="1")],
    )


def test_an_outlier_leg_drops_the_surebet():
    group = SimpleNamespace(
        canonical_home="alpha",
        canonical_away="beta",
        league="test league",
        matches=[
            _match("mbet", (2.0, 3.4, 3.6)),
            _match("wwin", (2.05, 3.3, 3.5)),
            _match("sportplus", (1.2, 6.0, 12.0)),
        ],
    )
    outliers, _ = find_outliers([group], 0.10)
    assert outliers
    kept, dropped = filter_price_outliers([_surebet("sportplus")], [group])
    assert kept == []
    assert len(dropped) == 1
    assert dropped[0]["outlier"]["bookmaker"] == "sportplus"


def test_a_consistent_leg_is_kept():
    group = SimpleNamespace(
        canonical_home="alpha",
        canonical_away="beta",
        league="test league",
        matches=[
            _match("mbet", (2.0, 3.4, 3.6)),
            _match("wwin", (2.05, 3.3, 3.5)),
            _match("sportplus", (1.95, 3.5, 3.7)),
        ],
    )
    kept, dropped = filter_price_outliers([_surebet("mbet")], [group])
    assert len(kept) == 1
    assert dropped == []


# ─── M9-10: one match, several markets of the same type ────────────────────
# Labels are fixed per market type, so a regulation winner market and an
# overtime-inclusive one are indistinguishable by type and label. They are
# different bets and must not share one comparison.


def _winner_3way(book: str, odds: tuple[float, float, float], settlement: str) -> Match:
    return Match(
        bookmaker=book,
        home_team="Alpha",
        away_team="Beta",
        league="Test League",
        sport="ice_hockey",
        event_id=book,
        deep_link_verified=True,
        markets=[
            Market(
                market_type=MarketType.MONEYLINE_3WAY,
                settlement=settlement,
                odds=[
                    OddsValue(label="1", value=odds[0]),
                    OddsValue(label="X", value=odds[1]),
                    OddsValue(label="2", value=odds[2]),
                ],
            )
        ],
    )


def _two_settlements(regulation_third: tuple[float, float, float]) -> SimpleNamespace:
    return SimpleNamespace(
        canonical_home="alpha",
        canonical_away="beta",
        league="test league",
        matches=[
            _winner_3way("mbet", regulation_third, "regulation"),
            _winner_3way("wwin", (2.05, 3.3, 3.5), "regulation"),
            _winner_3way("sportplus", (2.1, 3.2, 3.4), "regulation"),
            _winner_3way("mbet", (2.1, 3.3, 3.5), "full_time_incl_ot"),
            _winner_3way("wwin", (2.05, 3.3, 3.5), "full_time_incl_ot"),
            _winner_3way("sportplus", (2.1, 3.2, 3.4), "full_time_incl_ot"),
        ],
    )


def test_the_same_label_in_two_settlements_is_not_one_comparison():
    group = _two_settlements(regulation_third=(1.2, 6.0, 12.0))

    outliers, compared = find_outliers([group], 0.10)
    regulation = [row for row in outliers if row["settlement"] == "regulation"]
    inclusive = [row for row in outliers if row["settlement"] == "full_time_incl_ot"]

    assert compared == 2, "each settlement is its own comparison"
    assert regulation and regulation[0]["bookmaker"] == "mbet"
    assert inclusive == [], "the healthy market must not be judged on the broken one"


def test_a_leg_from_another_settlement_is_not_dropped():
    group = _two_settlements(regulation_third=(1.2, 6.0, 12.0))
    overtime_leg = SimpleNamespace(
        home_team="alpha",
        away_team="beta",
        market_type=MarketType.MONEYLINE_3WAY,
        stakes=[
            SimpleNamespace(
                bookmaker="mbet",
                outcome_label="1",
                settlement="full_time_incl_ot",
                period="full_time",
            )
        ],
    )

    kept, dropped = filter_price_outliers([overtime_leg], [group])

    assert dropped == [], "the settlement must separate the leg from the outlier"
    assert kept == [overtime_leg]


def test_a_leg_of_the_matching_settlement_is_still_dropped():
    group = _two_settlements(regulation_third=(1.2, 6.0, 12.0))
    regulation_leg = SimpleNamespace(
        home_team="alpha",
        away_team="beta",
        market_type=MarketType.MONEYLINE_3WAY,
        stakes=[
            SimpleNamespace(
                bookmaker="mbet",
                outcome_label="1",
                settlement="regulation",
                period="full_time",
            )
        ],
    )

    kept, dropped = filter_price_outliers([regulation_leg], [group])

    assert kept == []
    assert len(dropped) == 1
    assert dropped[0]["outlier"]["settlement"] == "regulation"


def test_a_leg_without_a_settlement_still_matches_on_the_label():
    """Legs that never got a destination keep the old label-only match."""
    group = _two_settlements(regulation_third=(1.2, 6.0, 12.0))
    unlabelled_leg = SimpleNamespace(
        home_team="alpha",
        away_team="beta",
        market_type=MarketType.MONEYLINE_3WAY,
        stakes=[SimpleNamespace(bookmaker="mbet", outcome_label="1")],
    )

    _kept, dropped = filter_price_outliers([unlabelled_leg], [group])

    assert len(dropped) == 1
