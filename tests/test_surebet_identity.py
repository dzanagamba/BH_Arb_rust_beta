"""A surebet's id is what the bet *is*, so a rescan cannot orphan an open slip.

The dashboard keys the bet slip (`slipState`), the verify verdict and the link
check on this id, and the bet log stores it as `surebet_id`. Before M10-1 every
scan minted a fresh `uuid4`, so a scheduled scan in the middle of placing a bet
closed the slip and forgot which legs were already placed.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from engine.arbitrage import ArbitrageEngine
from engine.opportunity_metrics import surebet_identity
from models.schemas import Market, MarketType, Match, MatchGroup, OddsValue


def _kickoff() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=2)


def _group(
    bookie_odds: dict[str, tuple[float, float]],
    *,
    market_type: MarketType = MarketType.BTTS,
    labels: tuple[str, str] = ("GG", "NG"),
    kickoff: datetime | None = None,
) -> MatchGroup:
    """A verified group where each book quotes both sides of one market."""
    kickoff = kickoff or _kickoff()
    matches = []
    for bookie, (first, second) in bookie_odds.items():
        matches.append(
            Match(
                bookmaker=bookie,
                home_team="Sarajevo",
                away_team="Željezničar",
                league="BiH - Premier Liga",
                kickoff=kickoff,
                markets=[
                    Market(
                        market_type=market_type,
                        odds=[
                            OddsValue(label=labels[0], value=first),
                            OddsValue(label=labels[1], value=second),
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


def _priced(groups: list[MatchGroup]):
    return ArbitrageEngine().find_surebets(groups, min_profit=0.5, investment=100.0)


def test_two_passes_over_the_same_groups_give_the_same_ids():
    groups = [_group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)})]

    first = [s.id for s in _priced(groups)]
    second = [s.id for s in _priced(groups)]

    assert first and first == second


def test_an_odds_move_keeps_the_id():
    before = _priced([_group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)})])[0]
    # Same event, same legs, same books: only the prices moved.
    after = _priced([_group({"mdshop": (2.55, 1.80), "mbet": (2.30, 1.78)})])[0]

    assert after.id == before.id
    assert after.stakes[0].odds != before.stakes[0].odds


def test_a_changed_book_line_or_market_changes_the_id():
    base = _priced([_group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)})])[0]

    other_book = _priced([_group({"mdshop": (2.40, 1.90), "betole": (2.20, 1.85)})])[0]
    other_line = _priced(
        [
            _group(
                {"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)},
                market_type=MarketType.OVER_UNDER_2_5,
                labels=("Over 2.5", "Under 2.5"),
            )
        ]
    )[0]
    assert str(other_line.stakes[0].line) == "2.5"
    other_market = _priced(
        [
            _group(
                {"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)},
                market_type=MarketType.DOUBLE_CHANCE,
                labels=("1X", "12"),
            )
        ]
    )
    assert other_book.id != base.id
    assert other_line.id != base.id
    assert all(surebet.id != base.id for surebet in other_market)


def test_ids_are_unique_inside_one_pass():
    groups = [
        _group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)}),
        _group(
            {"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)},
            kickoff=_kickoff() + timedelta(days=1),
        ),
    ]

    surebets = _priced(groups)

    ids = [s.id for s in surebets]
    assert len(ids) == len(set(ids))
    assert len(ids) == 2


def test_the_identity_is_the_bet_not_the_prices():
    surebet = _priced([_group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)})])[0]

    assert surebet_identity(surebet) == surebet.id
    # A pure function of event + market + legs: prices and profit never enter.
    payload = json.dumps(
        [
            surebet.event_key,
            surebet.market_type.value,
            sorted(
                [s.bookmaker, s.outcome_label, s.line, s.settlement, s.period]
                for s in surebet.stakes
            ),
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    import hashlib

    assert surebet.id == hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    assert len(surebet.id) == 12


def test_the_same_bet_twice_in_one_pass_gets_a_suffix(caplog):
    """Two identical groups would price the same bet twice; the second is `-2`."""
    kickoff = _kickoff()
    group = _group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)}, kickoff=kickoff)
    twin = _group({"mdshop": (2.40, 1.90), "mbet": (2.20, 1.85)}, kickoff=kickoff)

    with caplog.at_level("WARNING"):
        surebets = _priced([group, twin])

    ids = [s.id for s in surebets]
    assert ids == [ids[0], f"{ids[0]}-2"]
    assert "duplicate surebet id" in caplog.text
