"""M9-1 / M9-2: swap provenance, non-finite odds and the two-source guard."""

from datetime import UTC, datetime, timedelta

from engine.arbitrage import ArbitrageEngine
from engine.matcher import swap_match_teams_and_odds
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue

KICKOFF = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=3)


def _match(bookmaker: str, markets: list[Market]) -> Match:
    return Match(
        bookmaker=bookmaker,
        home_team="Sarajevo",
        away_team="Željezničar",
        league="BiH - Premier Liga",
        kickoff=KICKOFF,
        markets=markets,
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


def _ou(over: float | None, under: float | None) -> Market:
    odds = []
    if over is not None:
        odds.append(OddsValue(label="Over 2.5", value=over))
    if under is not None:
        odds.append(OddsValue(label="Under 2.5", value=under))
    return Market(market_type=MarketType.OVER_UNDER_2_5, odds=odds)


# ─── M9-1: a swapped listing keeps the right ids and its provenance ──────────


def test_swap_flips_asian_handicap_outcome_ids_with_their_labels():
    # Book orientation: "1 -0.5" is the book's home team at -0.5 (id A) and
    # "2 -0.5" the book's away team at -0.5 (id D). After the swap the canonical
    # away team is the book's home team, so the label "2 -0.5" must carry id A.
    market = Market(
        market_type=MarketType.ASIAN_HANDICAP,
        odds=[
            OddsValue(label="1 -0.5", value=2.10),
            OddsValue(label="2 +0.5", value=1.80),
            OddsValue(label="1 +0.5", value=1.40),
            OddsValue(label="2 -0.5", value=3.00),
        ],
        outcome_ids={"1 -0.5": "A", "2 +0.5": "B", "1 +0.5": "C", "2 -0.5": "D"},
    )
    flipped = swap_match_teams_and_odds(_match("maxbet", [market]))
    (fm,) = flipped.markets
    price = {o.label: o.value for o in fm.odds}
    # The price and the id travel together: the 2.10 selection is still id A.
    assert price["2 -0.5"] == 2.10
    assert fm.outcome_ids["2 -0.5"] == "A"
    assert price["1 +0.5"] == 1.80
    assert fm.outcome_ids["1 +0.5"] == "B"
    assert fm.outcome_ids["2 +0.5"] == "C"
    assert fm.outcome_ids["1 -0.5"] == "D"


def test_swap_flips_1x2_outcome_ids():
    market = Market(
        market_type=MarketType.MATCH_RESULT,
        odds=[
            OddsValue(label="1", value=1.5),
            OddsValue(label="X", value=4.0),
            OddsValue(label="2", value=6.0),
        ],
        outcome_ids={"1": "home", "X": "draw", "2": "away"},
    )
    (fm,) = swap_match_teams_and_odds(_match("maxbet", [market])).markets
    assert fm.outcome_ids == {"2": "home", "X": "draw", "1": "away"}
    assert {o.label: o.value for o in fm.odds}["2"] == 1.5


def test_swap_keeps_row_provenance():
    updated = datetime(2026, 11, 12, 10, 0)
    market = Market(
        market_type=MarketType.MATCH_RESULT,
        odds=[
            OddsValue(label="1", value=1.5, source_updated_at=updated),
            OddsValue(label="X", value=4.0, stale_price=True, stale_reason="frozen"),
            OddsValue(label="2", value=6.0),
        ],
    )
    (fm,) = swap_match_teams_and_odds(_match("mbet", [market])).markets
    by_label = {o.label: o for o in fm.odds}
    assert by_label["2"].source_updated_at == updated
    assert by_label["X"].stale_price is True
    assert by_label["X"].stale_reason == "frozen"


# ─── M9-2: a non-finite price never reaches pricing ──────────────────────────


def test_infinite_odds_do_not_crash_and_are_not_priced():
    group = _group([
        _match("mdshop", [_ou(float("inf"), float("inf"))]),
        _match("mbet", [_ou(float("inf"), float("inf"))]),
    ])
    assert ArbitrageEngine().find_surebets([group], min_profit=0.5, investment=100.0) == []


def test_a_nan_row_drops_that_market_for_the_listing():
    group = _group([
        _match("mdshop", [_ou(2.30, float("nan"))]),
        _match("mbet", [_ou(1.80, 2.30)]),
    ])
    # mdshop's market is dropped as a whole, so only one book remains.
    assert ArbitrageEngine().find_surebets([group], min_profit=0.5, investment=100.0) == []


# ─── M9-2: the two-source guard counts complete sets per price source ───────


def test_a_one_sided_third_book_does_not_rescue_a_two_source_edge():
    # a and b alone: a 15.9 % edge from two sources, refused. c quotes only the
    # Over; it is not an independent price for the whole market.
    base = [
        _match("mdshop", [_ou(2.24, 1.60)]),
        _match("mbet", [_ou(1.90, 2.40)]),
    ]
    engine = ArbitrageEngine()
    assert engine.find_surebets([_group(base)], min_profit=0.5, investment=100.0) == []
    third = _match("wwin", [_ou(2.30, None)])
    assert engine.find_surebets(
        [_group([*base, third])], min_profit=0.5, investment=100.0
    ) == []


def test_three_complete_sources_still_allow_a_large_edge():
    group = _group([
        _match("mdshop", [_ou(2.24, 1.60)]),
        _match("mbet", [_ou(1.90, 2.40)]),
        _match("wwin", [_ou(2.00, 1.80)]),
    ])
    surebets = ArbitrageEngine().find_surebets([group], min_profit=0.5, investment=100.0)
    assert len(surebets) == 1
    assert surebets[0].profit_percent > 10


def _market(market_type: MarketType, odds: dict[str, float]) -> Market:
    return Market(
        market_type=market_type,
        odds=[OddsValue(label=label, value=value) for label, value in odds.items()],
    )


def _dc_edge_base() -> list[Match]:
    # mdshop "1" 2.70 + mbet "X2" 1.90: 1/2.7 + 1/1.9 = 0.897, an 11.5 % edge
    # from two sources (over MAX_TWO_SOURCE_PROFIT_PERCENT).
    return [
        _match("mdshop", [_market(MarketType.MATCH_RESULT, {"1": 2.70, "X": 3.40, "2": 2.80})]),
        _match("mbet", [_market(MarketType.DOUBLE_CHANCE, {"1X": 1.45, "12": 1.25, "X2": 1.90})]),
    ]


def test_a_one_sided_third_book_does_not_rescue_a_two_source_dc_edge():
    """F6: the cross-market DC cap counts only complete partitions.

    wwin quotes Double Chance "1X" alone: not a complete 1X2 or DC set, so
    not an independent price, and the 11.5 % two-source edge stays refused.
    The old count took any book quoting a 1X2/DC market as a third source.
    """
    engine = ArbitrageEngine()
    base = _dc_edge_base()
    assert engine.find_surebets([_group(base)], min_profit=0.5, investment=100.0) == []
    one_sided = _match("wwin", [_market(MarketType.DOUBLE_CHANCE, {"1X": 1.40})])
    assert engine.find_surebets(
        [_group([*base, one_sided])], min_profit=0.5, investment=100.0
    ) == []


def test_a_complete_third_dc_partition_still_allows_the_edge():
    # The control: wwin quotes a complete 1X2 set, so three sources support
    # the edge and it is served.
    complete = _match(
        "wwin",
        [
            _market(MarketType.MATCH_RESULT, {"1": 2.30, "X": 3.30, "2": 3.10}),
            _market(MarketType.DOUBLE_CHANCE, {"X2": 1.70}),
        ],
    )
    surebets = ArbitrageEngine().find_surebets(
        [_group([*_dc_edge_base(), complete])], min_profit=0.5, investment=100.0
    )
    dc = [bet for bet in surebets if bet.market_type == MarketType.DOUBLE_CHANCE]
    assert len(dc) == 1
    assert dc[0].profit_percent > 10


def test_two_skins_of_one_feed_are_one_source_for_the_guard():
    # mdshop and admiralbet both run on NSoft: with mbet that is two sources.
    group = _group([
        _match("mdshop", [_ou(2.24, 1.60)]),
        _match("admiralbet", [_ou(2.24, 1.60)]),
        _match("mbet", [_ou(1.90, 2.40)]),
    ])
    assert ArbitrageEngine().find_surebets([group], min_profit=0.5, investment=100.0) == []
