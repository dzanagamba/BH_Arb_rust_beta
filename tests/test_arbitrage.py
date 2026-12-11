"""Tests for arbitrage detection math and the one-bet-per-bookmaker rule."""

from datetime import UTC, datetime, timedelta

from engine.arbitrage import ArbitrageEngine
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue


def _future_kickoff():
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=2)

def _group(bookie_odds, kickoff=None, events=None):
    """Build a MatchGroup where each bookmaker provides a BTTS (GG/NG) market."""
    kickoff = kickoff or _future_kickoff()
    events = events or {}
    matches = []
    for bookie, (gg, ng) in bookie_odds.items():
        matches.append(Match(
            bookmaker=bookie,
            home_team="Sarajevo",
            away_team="Željezničar",
            league="BiH - Premier Liga",
            kickoff=kickoff,
            event_id=events.get(bookie, ""),
            markets=[Market(
                market_type=MarketType.BTTS,
                odds=[OddsValue(label="GG", value=gg), OddsValue(label="NG", value=ng)],
            )],
        ))
    return MatchGroup(
        status="verified",
        canonical_home="Sarajevo",
        canonical_away="Zeljeznicar",
        league="premier_liga_bih",
        kickoff=kickoff,
        matches=matches,
    )


def test_surebet_detected():
    group = _group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)})
    engine = ArbitrageEngine()
    surebets = engine.find_surebets([group], min_profit=0.5, investment=100.0)
    assert len(surebets) == 1
    assert surebets[0].profit_percent > 0.5


def test_no_surebet_when_implied_ge_one():
    group = _group({"mdshop": (1.90, 1.90), "mbet": (1.85, 1.95)})
    engine = ArbitrageEngine()
    surebets = engine.find_surebets([group], min_profit=0.5, investment=100.0)
    assert len(surebets) == 0


def test_min_profit_threshold():
    # Tiny margin (profit ~0.49%) — below the 0.5% floor
    group = _group({"mdshop": (2.03, 1.97), "mbet": (2.01, 1.99)})
    engine = ArbitrageEngine()
    surebets = engine.find_surebets([group], min_profit=0.5, investment=100.0)
    assert len(surebets) == 0


def test_stake_calculation_equal_return():
    group = _group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)})
    engine = ArbitrageEngine()
    surebets = engine.find_surebets([group], min_profit=0.5, investment=100.0)
    sb = surebets[0]
    returns = [s.potential_return for s in sb.stakes]
    assert max(returns) - min(returns) < 0.5  # equalized returns
    assert abs(sum(s.stake for s in sb.stakes) - 100.0) < 1.0


def test_one_bet_per_bookmaker_rule():
    # Best odds for BOTH outcomes sit at bookie A — same-bookie arb must be rejected
    group = _group({"mdshop": (2.50, 2.00), "mbet": (1.80, 1.60)})
    engine = ArbitrageEngine()
    surebets = engine.find_surebets([group], min_profit=0.5, investment=100.0)
    assert len(surebets) == 0


def test_books_on_one_feed_are_one_price_source():
    # mdshop and admiralbet both run on NSoft: GG at one and NG at the other is
    # not two independent prices, however good it looks.
    group = _group({"mdshop": (2.40, 1.50), "admiralbet": (1.50, 2.40)})
    engine = ArbitrageEngine()
    assert engine.find_surebets([group], min_profit=0.5, investment=100.0) == []


def test_a_nsoft_book_still_pairs_with_an_independent_book():
    # A modest edge: two skins of one feed are one price source, so a >=10 %
    # edge here would be (rightly) refused by the two-source guard (M9-2).
    group = _group({"mdshop": (2.10, 1.50), "admiralbet": (2.10, 1.50), "mbet": (1.50, 2.10)})
    engine = ArbitrageEngine()
    surebets = engine.find_surebets([group], min_profit=0.5, investment=100.0)
    assert len(surebets) == 1
    assert {s.bookmaker for s in surebets[0].stakes} in ({"mdshop", "mbet"}, {"admiralbet", "mbet"})


def test_expired_match_skipped():
    past = datetime(2020, 1, 1, 12, 0)
    group = _group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)}, kickoff=past)
    engine = ArbitrageEngine()
    surebets = engine.find_surebets([group], min_profit=0.5, investment=100.0)
    assert len(surebets) == 0


def test_a_match_that_kicked_off_is_not_priced_as_prematch():
    ten_minutes_ago = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)
    group = _group(
        {"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)}, kickoff=ten_minutes_ago
    )
    engine = ArbitrageEngine()
    assert engine.find_surebets([group], min_profit=0.5, investment=100.0) == []


def test_a_later_member_kickoff_keeps_the_group_alive():
    ten_minutes_ago = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)
    in_five_minutes = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=5)
    group = _group(
        {"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)}, kickoff=ten_minutes_ago
    )
    group.matches[1].kickoff = in_five_minutes
    engine = ArbitrageEngine()
    assert len(engine.find_surebets([group], min_profit=0.5, investment=100.0)) == 1


def test_a_started_match_is_never_priced():
    """Live (in-play) pricing was removed (2026-12): a started match is expired."""
    ten_minutes_ago = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)
    group = _group(
        {"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)}, kickoff=ten_minutes_ago
    )
    engine = ArbitrageEngine()
    assert engine.find_surebets([group], min_profit=0.5, investment=100.0) == []


def test_expiry_uses_utc_not_local_time():
    # Naive-UTC kickoff 90 minutes from now must NOT be expired on any machine,
    # even one whose local clock is ahead of UTC (old code expired it ~2h early).
    kickoff = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=90)
    assert ArbitrageEngine._is_expired(kickoff) is False
    # But a kickoff 2h in the past must be expired
    past = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
    assert ArbitrageEngine._is_expired(past) is True


def _dc_group():
    """1X2 from bookie A, Double Chance from bookie B — same real-world match."""
    kickoff = _future_kickoff()
    m_a = Match(
        bookmaker="mdshop", home_team="Sarajevo", away_team="Željezničar",
        league="BiH - Premier Liga", kickoff=kickoff,
        markets=[Market(market_type=MarketType.MATCH_RESULT, odds=[
            OddsValue(label="1", value=2.90),
            OddsValue(label="X", value=3.10),
            OddsValue(label="2", value=2.60),
        ])],
    )
    m_b = Match(
        bookmaker="mbet", home_team="Sarajevo", away_team="Zeljeznicar",
        league="Premijer Liga BiH", kickoff=kickoff,
        markets=[Market(market_type=MarketType.DOUBLE_CHANCE, odds=[
            OddsValue(label="1X", value=1.40),
            OddsValue(label="12", value=1.35),
            OddsValue(label="X2", value=1.60),
        ])],
    )
    return MatchGroup(
        status="verified",
        canonical_home="Sarajevo", canonical_away="Zeljeznicar",
        league="premier_liga_bih", kickoff=kickoff, matches=[m_a, m_b],
    )


def test_cross_market_dc_surebet():
    engine = ArbitrageEngine()
    surebets = engine.find_surebets([_dc_group()], min_profit=0.5, investment=100.0)
    dc = [s for s in surebets if s.market_type == MarketType.DOUBLE_CHANCE]
    assert len(dc) == 1
    assert {s.outcome_label for s in dc[0].stakes} == {"1", "X2"}
    # Distinct bookmakers — never both legs with the same bookmaker
    assert len({s.bookmaker for s in dc[0].stakes}) == 2
    assert dc[0].profit_percent > 0.5


def test_every_crossing_dc_partition_is_served():
    """B4: two crossing DC partitions of one group are two surebets, not one."""
    group = _dc_group()
    # X @ 4.00 makes the (X, 12) partition cross too:
    # 1/4.00 + 1/1.35 = 0.9907 (~0.94%), alongside (1, X2) at 1/2.90 + 1/1.60.
    group.matches[0].markets[0].odds[1].value = 4.00

    engine = ArbitrageEngine()
    surebets = engine.find_surebets([group], min_profit=0.5, investment=100.0)

    dc = [s for s in surebets if s.market_type == MarketType.DOUBLE_CHANCE]
    assert {frozenset(s.outcome_label for s in sb.stakes) for sb in dc} == {
        frozenset({"1", "X2"}),
        frozenset({"X", "12"}),
    }
    # Distinct bets: distinct ids, and each keeps one leg per bookmaker.
    assert len({sb.id for sb in dc}) == 2
    assert all(len({s.bookmaker for s in sb.stakes}) == 2 for sb in dc)


def _half_ou_group():
    kickoff = _future_kickoff()

    def match(bookie, over, under):
        return Match(
            bookmaker=bookie, home_team="Sarajevo", away_team="Željezničar",
            league="BiH - Premier Liga", kickoff=kickoff,
            markets=[
                Market(market_type=MarketType.FIRST_HALF_OU, odds=[
                    OddsValue(label="Over 0.5", value=over),
                    OddsValue(label="Under 0.5", value=under),
                ]),
                Market(market_type=MarketType.FIRST_HALF_OU, odds=[
                    OddsValue(label="Over 1.5", value=over),
                    OddsValue(label="Under 1.5", value=under),
                ]),
            ],
        )

    return MatchGroup(
        status="verified",
        canonical_home="Sarajevo", canonical_away="Zeljeznicar",
        league="premier_liga_bih", kickoff=kickoff,
        matches=[match("mdshop", 2.10, 1.70), match("mbet", 1.70, 2.10)],
    )


def test_every_crossing_half_total_line_is_served():
    """B4: each crossing half-total line is its own surebet (never paired across lines)."""
    engine = ArbitrageEngine()
    surebets = engine.find_surebets([_half_ou_group()], min_profit=0.5, investment=100.0)

    half = [s for s in surebets if s.market_type == MarketType.FIRST_HALF_OU]
    assert {s.stakes[0].line for s in half} == {"0.5", "1.5"}
    assert len({s.id for s in half}) == 2
    for sb in half:
        # One line per board: both legs carry that board's line.
        assert len({s.line for s in sb.stakes}) == 1
        assert len({s.bookmaker for s in sb.stakes}) == 2


def test_cross_market_dc_rejects_same_bookmaker_both_legs():
    kickoff = _future_kickoff()
    # Bookie A holds the BEST odds for BOTH "1" and "X2" — same-bookie combo must be rejected
    m_a = Match(
        bookmaker="mdshop", home_team="Sarajevo", away_team="Željezničar",
        league="BiH - Premier Liga", kickoff=kickoff,
        markets=[
            Market(market_type=MarketType.MATCH_RESULT, odds=[
                OddsValue(label="1", value=2.90),
                OddsValue(label="X", value=3.10),
                OddsValue(label="2", value=2.60),
            ]),
            Market(market_type=MarketType.DOUBLE_CHANCE, odds=[
                OddsValue(label="1X", value=1.40),
                OddsValue(label="12", value=1.35),
                OddsValue(label="X2", value=1.60),
            ]),
        ],
    )
    m_b = Match(
        bookmaker="mbet", home_team="Sarajevo", away_team="Zeljeznicar",
        league="Premijer Liga BiH", kickoff=kickoff,
        markets=[
            Market(market_type=MarketType.MATCH_RESULT, odds=[
                OddsValue(label="1", value=2.20),
                OddsValue(label="X", value=3.00),
                OddsValue(label="2", value=2.80),
            ]),
            Market(market_type=MarketType.DOUBLE_CHANCE, odds=[
                OddsValue(label="1X", value=1.45),
                OddsValue(label="12", value=1.30),
                OddsValue(label="X2", value=1.55),
            ]),
        ],
    )
    group = MatchGroup(
        status="verified",
        canonical_home="Sarajevo", canonical_away="Zeljeznicar",
        league="premier_liga_bih", kickoff=kickoff, matches=[m_a, m_b],
    )
    engine = ArbitrageEngine()
    surebets = engine.find_surebets([group], min_profit=0.5, investment=100.0)
    dc = [s for s in surebets if s.market_type == MarketType.DOUBLE_CHANCE]
    assert dc, "expected a cross-market surebet via distinct bookmakers"
    assert len({s.bookmaker for s in dc[0].stakes}) == 2
    # The optimal-but-forbidden A+A combo (margin 0.9698) must not be used
    assert dc[0].total_margin >= 0.99


def test_an_unverified_group_is_never_priced():
    """The engine enforces the gate itself: only `verified` groups are priced."""
    group = _group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)})
    engine = ArbitrageEngine()
    assert engine.find_surebets([group], min_profit=0.0)
    assert engine.evaluate_market(group, MarketType.BTTS) is not None
    for status in ("suggested", "rejected"):
        unproven = group.model_copy(update={"status": status})
        assert engine.find_surebets([unproven], min_profit=0.0) == []
        assert engine.evaluate_market(unproven, MarketType.BTTS) is None


def _ou(over, under):
    return Market(
        market_type=MarketType.OVER_UNDER_2_5,
        odds=[OddsValue(label="Over 2.5", value=over), OddsValue(label="Under 2.5", value=under)],
    )


def test_a_market_type_quoted_twice_in_one_listing_is_not_priced():
    """The 2026-10-19 live fake: NSoft sent the match total and the home team's
    total both as O/U 2.5, and the better of the two made a 13.2% "surebet"."""
    group = _group({"mdshop": (2.0, 1.8), "mbet": (1.9, 1.9)})
    mdshop, mbet = group.matches
    mdshop.markets = [_ou(3.05, 1.34), _ou(1.83, 1.91)]
    mbet.markets = [_ou(1.88, 1.80)]
    engine = ArbitrageEngine()

    assert engine.find_surebets([group], min_profit=0.0, investment=100.0) == []
    assert engine.evaluate_market(group, MarketType.OVER_UNDER_2_5) is None
    assert engine.evaluate_market(
        group, MarketType.OVER_UNDER_2_5, labels=["Over 2.5", "Under 2.5"]
    ) is None


def test_the_duplicate_guard_leaves_other_market_types_priced():
    group = _group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)})
    mdshop = group.matches[0]
    mdshop.markets = [*mdshop.markets, _ou(3.05, 1.34), _ou(1.83, 1.91)]
    surebets = ArbitrageEngine().find_surebets([group], min_profit=0.5, investment=100.0)
    assert [s.market_type for s in surebets] == [MarketType.BTTS]


# ─── M10-6: verify pins the settlement it is asked about ─────────────────────


def _settled_group(settlements: dict[str, tuple[str, float, float]]) -> MatchGroup:
    """One BTTS market per book: (settlement, GG price, NG price)."""
    kickoff = _future_kickoff()
    matches = []
    for bookie, (settlement, first, second) in settlements.items():
        matches.append(Match(
            bookmaker=bookie,
            home_team="Sarajevo",
            away_team="Zeljeznicar",
            league="BiH - Premier Liga",
            kickoff=kickoff,
            event_id=bookie,
            markets=[Market(
                market_type=MarketType.BTTS,
                settlement=settlement,
                odds=[OddsValue(label="GG", value=first), OddsValue(label="NG", value=second)],
            )],
        ))
    return MatchGroup(
        status="verified",
        canonical_home="Sarajevo",
        canonical_away="Zeljeznicar",
        league="premier_liga_bih",
        kickoff=kickoff,
        matches=matches,
    )


def test_verify_prices_only_the_settlement_it_is_pinned_to():
    group = _settled_group({
        "mdshop": ("regulation", 2.10, 1.90),
        "mbet": ("full_time_incl_ot", 3.20, 1.35),
        "maxbet": ("regulation", 2.05, 1.95),
    })
    engine = ArbitrageEngine()

    regulation = engine.evaluate_market(
        group, MarketType.BTTS, labels=["GG", "NG"], settlement="regulation"
    )
    overtime = engine.evaluate_market(
        group, MarketType.BTTS, labels=["GG", "NG"], settlement="full_time_incl_ot"
    )

    assert {entry["bookmaker"] for entry in regulation["odds"].values()} <= {"mdshop", "maxbet"}
    # Only one book prices the overtime settlement, so the pair cannot be
    # completed: the pin excluded the two regulation books, which is the point.
    assert overtime is None


def test_verify_with_no_settlement_keeps_the_old_behaviour():
    from engine.arbitrage import DEFAULT_INVESTMENT  # noqa: F401  (documents the default path)

    group = _settled_group({
        "mdshop": ("regulation", 2.10, 1.90),
        "mbet": ("full_time_incl_ot", 3.20, 1.35),
        "maxbet": ("regulation", 2.05, 1.95),
    })
    engine = ArbitrageEngine()

    unpinned = engine.evaluate_market(group, MarketType.BTTS, labels=["GG", "NG"])

    # Unpinned, the best "GG" price is the overtime book's 3.20 — today's behaviour.
    assert unpinned["odds"]["GG"]["bookmaker"] == "mbet"


def test_an_unpinned_verify_keeps_the_settlement_most_books_agree_on():
    """M10-18: without pinned labels the verify path mixed settlements.

    ``_check_market`` keeps the settlement most books agree on; the unpinned
    ``evaluate_market`` branch took the best price of any settlement, so an
    overtime "1" could pair with a regulation "2".
    """
    group = _settled_group({
        "mdshop": ("regulation", 2.10, 1.90),
        "mbet": ("full_time_incl_ot", 3.20, 1.35),
        "maxbet": ("regulation", 2.05, 1.95),
    })

    result = ArbitrageEngine().evaluate_market(group, MarketType.BTTS)

    assert result is not None
    assert {entry["bookmaker"] for entry in result["odds"].values()} <= {"mdshop", "maxbet"}


def test_cross_market_dc_never_pairs_two_settlements():
    """M10-18: the 1X2 + Double Chance pairing ignored settlement entirely."""
    group = _dc_group()
    group.matches[1].markets[0].settlement = "full_time_incl_ot"
    kickoff = group.kickoff
    group.matches.append(Match(
        bookmaker="maxbet", home_team="Sarajevo", away_team="Zeljeznicar",
        league="BiH - Premier Liga", kickoff=kickoff,
        markets=[Market(market_type=MarketType.MATCH_RESULT, odds=[
            OddsValue(label="1", value=2.00),
            OddsValue(label="X", value=3.00),
            OddsValue(label="2", value=3.50),
        ])],
    ))
    engine = ArbitrageEngine()

    surebets = engine.find_surebets([group], min_profit=0.5, investment=100.0)

    assert [s for s in surebets if s.market_type == MarketType.DOUBLE_CHANCE] == []
    assert engine.evaluate_market(group, MarketType.DOUBLE_CHANCE) is None


def test_verify_pins_the_period_too():
    kickoff = _future_kickoff()
    def match(book: str, period: str, odds: tuple[float, float]) -> Match:
        return Match(
            bookmaker=book,
            home_team="Sarajevo",
            away_team="Zeljeznicar",
            league="BiH - Premier Liga",
            kickoff=kickoff,
            markets=[Market(
                market_type=MarketType.BTTS,
                period=period,
                odds=[OddsValue(label="GG", value=odds[0]), OddsValue(label="NG", value=odds[1])],
            )],
        )

    group = MatchGroup(
        status="verified",
        canonical_home="Sarajevo",
        canonical_away="Zeljeznicar",
        league="premier_liga_bih",
        kickoff=kickoff,
        matches=[match("mdshop", "full_time", (2.10, 1.90)),
                 match("mbet", "first_half", (3.20, 1.35)),
                 match("maxbet", "full_time", (2.05, 1.95))],
    )
    engine = ArbitrageEngine()

    pinned = engine.evaluate_market(
        group, MarketType.BTTS, labels=["GG", "NG"], period="full_time"
    )

    assert {entry["bookmaker"] for entry in pinned["odds"].values()} <= {"mdshop", "maxbet"}


def test_every_stake_carries_its_own_listings_event_id():
    """SR11-1: the event id travels with the leg a verify must refresh."""
    group = _group(
        {"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)},
        events={"mdshop": "ev-mdshop", "mbet": "ev-mbet"},
    )

    surebets = ArbitrageEngine().find_surebets([group], min_profit=0.0)

    assert surebets
    assert {stake.bookmaker: stake.event_id for stake in surebets[0].stakes} == {
        "mdshop": "ev-mdshop",
        "mbet": "ev-mbet",
    }


def test_a_book_listed_under_two_ids_leaves_its_legs_id_empty():
    """An ambiguous book cannot say which event priced the leg, so it says none."""
    group = _group(
        {"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)},
        events={"mdshop": "ev-a", "mbet": "ev-b"},
    )
    twin = group.matches[0].model_copy(deep=True)
    twin.event_id = "ev-c"
    group.matches.append(twin)

    surebets = ArbitrageEngine().find_surebets([group], min_profit=0.0)

    assert surebets
    by_book = {stake.bookmaker: stake.event_id for stake in surebets[0].stakes}
    assert by_book["mdshop"] == ""
    assert by_book["mbet"] == "ev-b"


def test_recorded_boards_carry_the_group_names():
    """M10-12: a board observation names its teams, league, kickoff and sport."""
    from engine.opportunity_metrics import ScanMetrics

    metrics = ScanMetrics()
    ArbitrageEngine().find_surebets(
        [_group({"mbet": (2.0, 2.0), "wwin": (2.0, 2.0)})],
        min_profit=0.5,
        investment=100.0,
        metrics=metrics,
    )

    assert metrics.boards
    for board in metrics.boards:
        assert board.home_team and board.away_team
        assert board.league and board.sport and board.kickoff


def test_a_settlement_mismatch_is_never_paired():
    """Two settlements are different bets at the same label (invariant 7)."""
    group = _group({"sportplus": (2.10, 1.80), "mbet": (1.85, 2.15)})
    group.matches[1].markets[0].settlement = "regulation"
    assert ArbitrageEngine().find_surebets([group], min_profit=0.0) == []


def test_a_suggested_group_is_never_priced():
    group = _group({"sportplus": (2.10, 1.80), "mbet": (1.85, 2.15)})
    group.status = "suggested"
    assert ArbitrageEngine().find_surebets([group], min_profit=0.0) == []


def test_a_huge_two_source_edge_is_rejected_as_stale():
    group = _group({"maxbet": (6.75, 1.10), "betole": (1.60, 2.40)})
    assert ArbitrageEngine().find_surebets([group], min_profit=0.0) == []
