"""P2-7: a measured twin cannot manufacture an arb between its own books."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from config.settings import (
    price_source,
    register_price_source_twin,
    reset_measured_price_sources,
)
from engine.arbitrage import ArbitrageEngine
from engine.skin_detection import (
    apply_measured_twins,
    declared_twin_warnings,
    measure_price_agreement,
)
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue


@pytest.fixture(autouse=True)
def _reset_twins():
    reset_measured_price_sources()
    yield
    reset_measured_price_sources()


def _group(left: str, right: str, left_odds, right_odds) -> MatchGroup:
    kickoff = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=2)
    matches = []
    for book, (gg, ng) in [(left, left_odds), (right, right_odds)]:
        matches.append(
            Match(
                bookmaker=book,
                home_team="Sarajevo",
                away_team="Zeljeznicar",
                league="Premier Liga",
                kickoff=kickoff,
                markets=[
                    Market(
                        market_type=MarketType.BTTS,
                        odds=[
                            OddsValue(label="GG", value=gg),
                            OddsValue(label="NG", value=ng),
                        ],
                    )
                ],
            )
        )
    return MatchGroup(
        status="verified",
        canonical_home="Sarajevo",
        canonical_away="Zeljeznicar",
        league="premier_liga_bih",
        kickoff=kickoff,
        matches=matches,
    )


def test_identical_prices_are_a_twin_when_the_sample_is_enough():
    matrix = measure_price_agreement(
        [_group("maxbet", "wwin", (2.40, 1.90), (2.40, 1.90))], min_shared=2
    )

    row = matrix["maxbet|wwin"]
    assert row["classification"] == "twin"
    assert row["shared_outcomes"] == 2
    assert row["identical_rate"] == 1.0


def test_different_prices_are_independent():
    matrix = measure_price_agreement(
        [_group("maxbet", "wwin", (2.40, 1.90), (1.90, 2.40))], min_shared=2
    )

    assert matrix["maxbet|wwin"]["classification"] == "independent"


def test_too_little_shared_data_is_not_silently_independent():
    matrix = measure_price_agreement(
        [_group("maxbet", "wwin", (2.40, 1.90), (2.40, 1.90))], min_shared=200
    )

    assert matrix["maxbet|wwin"]["classification"] == "insufficient_data"
    assert matrix["maxbet|wwin"]["shared_outcomes"] == 2


def _half_total(line: str, over: float, under: float) -> Market:
    return Market(
        market_type=MarketType.FIRST_HALF_OU,
        odds=[
            OddsValue(label=f"Over {line}", value=over),
            OddsValue(label=f"Under {line}", value=under),
        ],
    )


def test_every_half_time_line_is_compared_not_only_the_first():
    """F6: a half-time total is one Market per line, and ``Market`` has no
    ``line`` field. Keyed without the line, each book kept only its first
    half-time market, so books listing the lines in a different order shared
    nothing and a real twin was never measured."""
    group = _group("maxbet", "wwin", (2.40, 1.90), (2.40, 1.90))
    group.matches[0].markets = [_half_total("0.5", 1.40, 2.80), _half_total("1.5", 2.90, 1.38)]
    group.matches[1].markets = [_half_total("1.5", 2.90, 1.38), _half_total("0.5", 1.40, 2.80)]

    matrix = measure_price_agreement([group], min_shared=4)

    row = matrix["maxbet|wwin"]
    assert row["shared_outcomes"] == 4
    assert row["identical_outcomes"] == 4
    assert row["classification"] == "twin"


def test_a_measured_twin_is_one_price_source_and_cannot_price_an_arb():
    group = _group("maxbet", "wwin", (2.40, 1.90), (2.40, 1.90))
    engine = ArbitrageEngine()
    assert engine.find_surebets([group], min_profit=0.5, investment=100.0)

    matrix = measure_price_agreement([group], min_shared=2)
    registered = apply_measured_twins(matrix)

    assert registered == [("maxbet", "wwin")]
    assert price_source("maxbet") == price_source("wwin")
    assert engine.find_surebets([group], min_profit=0.5, investment=100.0) == []


def test_a_measured_twin_joins_a_declared_feed_instead_of_splitting_it():
    """Invariant 8: one measured `admiralbet|wwin` twin used to move Admiralbet
    off `nsoft` and leave MDShop on it, so the two NSoft skins could price
    against each other (here a 1.75 % BTTS "surebet")."""
    group = _group("mdshop", "admiralbet", (2.05, 1.85), (1.95, 2.02))
    engine = ArbitrageEngine()
    assert engine.find_surebets([group], min_profit=0.5, investment=100.0) == []

    matrix = measure_price_agreement(
        [_group("admiralbet", "wwin", (2.40, 1.90), (2.40, 1.90))], min_shared=2
    )
    assert apply_measured_twins(matrix) == [("admiralbet", "wwin")]

    assert price_source("admiralbet") == price_source("mdshop") == "nsoft"
    assert price_source("wwin") == "nsoft"
    assert price_source("mbet") == "mbet"
    assert engine.find_surebets([group], min_profit=0.5, investment=100.0) == []


def test_chained_twins_merge_into_one_source():
    """Rows sorting a|b, a|c, b|c used to leave `a` on its own source."""
    assert register_price_source_twin("maxbet", "mbet") == "twin:maxbet|mbet"
    assert register_price_source_twin("maxbet", "sportplus") == "twin:maxbet|mbet|sportplus"
    assert register_price_source_twin("mbet", "sportplus") == "twin:maxbet|mbet|sportplus"
    assert price_source("maxbet") == price_source("mbet") == price_source("sportplus")


def test_a_declared_twin_that_measures_independent_gets_a_warning():
    matrix = measure_price_agreement(
        [_group("mdshop", "admiralbet", (2.40, 1.90), (1.90, 2.40))],
        min_shared=2,
    )

    warnings = declared_twin_warnings(matrix)

    assert any(
        row["left"] == "admiralbet"
        and row["right"] == "mdshop"
        and row["measured"] == "independent"
        for row in warnings
    )


def test_health_exposes_the_measured_matrix(monkeypatch):
    from fastapi.testclient import TestClient

    from server import api
    from server.app import app

    matrix = {"maxbet|wwin": {"left": "maxbet", "right": "wwin", "classification": "twin"}}
    monkeypatch.setattr(
        api,
        "_skin_detection",
        {
            "prematch": {"matrix": matrix, "summary": {"twin": 1}, "warnings": [], "new_twins": []},
            "live": {},
        },
    )

    body = TestClient(app).get("/api/health").json()

    assert body["skin_detection"]["prematch"]["matrix"] == matrix
