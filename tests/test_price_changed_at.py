"""B1: each surebet leg carries the book's own "price last changed" time.

MaxBet publishes ``updateDate`` per outcome: when it last changed that price.
The operator chose (2026-12-11) to show it, not to refuse on it: 96.5 % of
MaxBet's prices are unchanged for longer than the 10-minute TTL. So the value
travels on ``OddsValue.price_changed_at`` to ``SurebetStake.price_changed_at``
for the exact outcome the leg priced, and no guard reads it. The Rust core
mirrors the copy (``src/destinations.rs``); the differential scenario
``price-changed-at-b1`` proves the two engines equal.
"""

from __future__ import annotations

from datetime import datetime

from engine.destinations import attach_destinations
from engine.stale_price import evaluate_stale_prices
from models.schemas import (
    Market,
    MarketType,
    Match,
    MatchGroup,
    OddsValue,
    Surebet,
    SurebetStake,
)

NOW = datetime(2030, 1, 1, 12, 0, 0)
HOURS_AGO = datetime(2030, 1, 1, 7, 0, 0)


def _match(book: str, odds: list[OddsValue]) -> Match:
    return Match(
        bookmaker=book,
        home_team="Home",
        away_team="Away",
        league="Test League",
        kickoff=datetime(2030, 1, 2, 18, 0),
        event_id=f"{book}-1",
        markets=[Market(market_type=MarketType.MATCH_RESULT, odds=odds)],
        fetched_at=NOW,
    )


def _group() -> MatchGroup:
    return MatchGroup(
        canonical_home="Home",
        canonical_away="Away",
        status="verified",
        matches=[
            _match("maxbet", [
                OddsValue(label="1", value=2.25, price_changed_at=HOURS_AGO),
                OddsValue(label="X", value=3.30),
                OddsValue(label="2", value=3.40, price_changed_at=datetime(2030, 1, 1, 1, 0)),
            ]),
            _match("wwin", [
                OddsValue(label="1", value=2.10),
                OddsValue(label="X", value=3.60),
                OddsValue(label="2", value=3.50),
            ]),
        ],
    )


def test_each_leg_gets_its_own_outcomes_change_time():
    surebet = Surebet(
        id="s",
        home_team="Home",
        away_team="Away",
        market_type=MarketType.MATCH_RESULT,
        profit_percent=1.0,
        total_margin=0.99,
        found_at=NOW,
        stakes=[
            SurebetStake(bookmaker="maxbet", outcome_label="1", odds=2.25, stake=40, potential_return=90),
            SurebetStake(bookmaker="wwin", outcome_label="X", odds=3.60, stake=30, potential_return=108),
        ],
    )

    attach_destinations(surebet, _group())

    by_book = {stake.bookmaker: stake for stake in surebet.stakes}
    # The "1" stamp, not the "2" one on the same market.
    assert by_book["maxbet"].price_changed_at == HOURS_AGO
    assert by_book["wwin"].price_changed_at is None


def test_no_guard_refuses_a_price_for_its_change_time():
    """Five hours unchanged against a 10-minute TTL: nothing is marked stale."""
    group = _group()

    result = evaluate_stale_prices([group], {}, now=NOW, ttl_sec=600)

    assert result.evidence == []
    assert not any(
        odd.stale_price for match in group.matches for market in match.markets for odd in market.odds
    )
