"""Cross-book price consensus for a candidate market mapping.

A wrong market id or a swapped label does not raise an error; it makes one
book's odds disagree with the others for the same real match. This module is the
reusable half of ``scripts/price_check.py``: remove each book's margin, compare
the candidate with the median of at least two other books, and accept only when
every outcome is inside the threshold.

It is evidence, not a vote: one outlier on one fixture is a warning; a mapping is
rejected only when the caller sees the pattern across its sample.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from config.settings import price_source
from engine.ah_labels import ah_label, parse_ah_label
from models.schemas import Market, MarketType

_COMPLETE: dict[MarketType, tuple[frozenset[str], int]] = {
    MarketType.MATCH_RESULT: (frozenset({"1", "X", "2"}), 1),
    MarketType.DOUBLE_CHANCE: (frozenset({"1X", "12", "X2"}), 2),
    MarketType.BTTS: (frozenset({"GG", "NG"}), 1),
    MarketType.OVER_UNDER_0_5: (frozenset({"Over 0.5", "Under 0.5"}), 1),
    MarketType.OVER_UNDER_1_5: (frozenset({"Over 1.5", "Under 1.5"}), 1),
    MarketType.OVER_UNDER_2_5: (frozenset({"Over 2.5", "Under 2.5"}), 1),
    MarketType.OVER_UNDER_3_5: (frozenset({"Over 3.5", "Under 3.5"}), 1),
    MarketType.OVER_UNDER_4_5: (frozenset({"Over 4.5", "Under 4.5"}), 1),
    MarketType.OVER_UNDER_5_5: (frozenset({"Over 5.5", "Under 5.5"}), 1),
    MarketType.FIRST_HALF_1X2: (frozenset({"1", "X", "2"}), 1),
}


# Half-time totals: one Market per line, labels "Over <line>" / "Under <line>".
HALF_OU_TYPES = frozenset({MarketType.FIRST_HALF_OU, MarketType.SECOND_HALF_OU})
HALF_OU_LINES = ("0.5", "1.5", "2.5")



def market_line(market: Market) -> str:
    """The line a line-embedded market is quoted at, else ``""``.

    A half-time total is complete only as one exact Over/Under pair of one
    supported line; an Asian handicap (draw no bet included, B5) only as one
    exact complementary pair ("1 -0.5"/"2 +0.5", "1 0"/"2 0"). Anything else
    (a lone side, two lines in one market) has no line and is never compared
    or counted as complete. The AH line is the signed HOME line, normalised
    the way the arbitrage engine keys it ("0", never "-0").
    """
    labels = {item.label for item in market.odds}
    if market.market_type in HALF_OU_TYPES:
        for line in HALF_OU_LINES:
            if labels == {f"Over {line}", f"Under {line}"}:
                return line
        return ""
    if market.market_type is MarketType.ASIAN_HANDICAP:
        if len(labels) != 2:
            return ""
        parsed = [parse_ah_label(label) for label in labels]
        if any(item is None for item in parsed):
            return ""
        sides = {item[0] for item in parsed if item is not None}
        home_lines = {
            item[1] if item[0] == "1" else -item[1] for item in parsed if item is not None
        }
        if sides != {"1", "2"} or len(home_lines) != 1:
            return ""
        home_line = home_lines.pop()
        return "0" if home_line == 0 else f"{home_line:g}"
    return ""


def market_complete_spec(market: Market) -> tuple[frozenset[str], int] | None:
    """The complete label set for this market, including half-time lines."""
    if market.market_type in HALF_OU_TYPES:
        line = market_line(market)
        if not line:
            return None
        return frozenset({f"Over {line}", f"Under {line}"}), 1
    if market.market_type is MarketType.ASIAN_HANDICAP:
        line = market_line(market)
        if not line and line != "0":
            return None
        home = float(line)
        return frozenset({ah_label("1", home), ah_label("2", -home)}), 1
    return _COMPLETE.get(market.market_type)


def devigged(market: Market) -> dict[str, float] | None:
    """True probability per outcome, or None when the set is not complete."""
    spec = market_complete_spec(market)
    if spec is None:
        return None
    labels, winners = spec
    odds = {item.label: item.value for item in market.odds}
    if set(odds) != labels or any(value < 1.01 for value in odds.values()):
        return None
    total = sum(1 / value for value in odds.values())
    return {label: (1 / value) / total * winners for label, value in odds.items()}


def _market_key(market: Market) -> tuple[MarketType, str, str, str]:
    """The comparison identity ``find_outliers`` keys by: type, settlement,
    period and (for half-time totals) the exact line."""
    return (
        market.market_type,
        market.settlement or "full_time",
        market.period or "full_time",
        market_line(market),
    )


def _leg_field(leg: Any, name: str) -> Any:
    """One stake field, whether the leg is a ``SurebetStake`` or a dict.

    The server stamps consensus onto the Python surebets (objects) and onto
    the Rust canonical surebets (dicts) through this one helper, so both
    shapes read the same way.
    """
    if isinstance(leg, dict):
        return leg.get(name)
    return getattr(leg, name, None)


def leg_consensus_odds(matches: Sequence[Any], leg: Any) -> float | None:
    """De-vigged consensus fair odds for one leg from the OTHER books (D5).

    ``matches`` are one surebet's group listings (``Match`` objects, in the
    orientation the leg's label was priced in) and ``leg`` is the stake: its
    book, outcome label and, when attached, the source market's type,
    settlement, period and price identify the exact market. Each other
    price source (``config.settings.price_source``, so a skin counts with
    its feed, never twice) contributes its devigged probability for the
    label from its complete market of the same identity; the consensus is
    the reciprocal of the median probability. Returns None with fewer than
    two other sources, when the leg's source market cannot be identified
    uniquely, or when no complete market matches — a median of one other
    book is no reference, the same rule ``find_outliers`` already keeps.

    Display only (D5): nothing that prices, pairs or guards reads the
    result, and the caller stamps it after pricing, never before.
    """
    bookmaker = _leg_field(leg, "bookmaker") or ""
    label = _leg_field(leg, "outcome_label") or ""
    if not bookmaker or not label:
        return None
    own_source = price_source(bookmaker)

    candidates = [
        market
        for match in matches
        if match.bookmaker == bookmaker
        for market in match.markets
        if any(odd.label == label for odd in market.odds)
    ]
    if not candidates:
        return None
    # Narrow by what the leg itself knows about its source market (the
    # destination stamp sets type/settlement/period); a field the leg does
    # not know never narrows, and a narrowing that empties the set is
    # ignored rather than inventing a market.
    for field in ("settlement", "period"):
        wanted = _leg_field(leg, field) or ""
        if wanted:
            narrowed = [m for m in candidates if (getattr(m, field) or "") == wanted]
            if narrowed:
                candidates = narrowed
    market_type = _leg_field(leg, "market_type")
    if market_type:
        wanted_type = str(getattr(market_type, "value", market_type))
        narrowed = [m for m in candidates if m.market_type.value == wanted_type]
        if narrowed:
            candidates = narrowed
    leg_odds = _leg_field(leg, "odds")
    if leg_odds is not None:
        try:
            wanted_odds = float(leg_odds)
        except (TypeError, ValueError):
            wanted_odds = None
        if wanted_odds is not None:
            narrowed = [
                m
                for m in candidates
                if any(
                    odd.label == label and abs(odd.value - wanted_odds) < 1e-9
                    for odd in m.odds
                )
            ]
            if narrowed:
                candidates = narrowed
    keys = {_market_key(market) for market in candidates}
    if len(keys) != 1:
        return None
    key = keys.pop()

    per_source: dict[str, float] = {}
    for match in matches:
        source = price_source(match.bookmaker)
        if source == own_source or source in per_source:
            continue
        for market in match.markets:
            if _market_key(market) != key:
                continue
            probs = devigged(market)
            if probs is not None and label in probs:
                per_source[source] = probs[label]
                break
    if len(per_source) < 2:
        return None
    return round(1.0 / statistics.median(per_source.values()), 4)


def attach_leg_consensus(surebet: Any, matches: Sequence[Any]) -> int:
    """Stamp ``consensus_odds`` on every stake of one surebet; return the count set.

    Accepts a ``Surebet`` (object legs) or a Rust canonical surebet (dict
    legs) — the server stamps both engines' output through here after
    pricing. A leg with no consensus gets None, never a guessed price.
    """
    stakes = surebet.get("stakes") if isinstance(surebet, dict) else getattr(surebet, "stakes", None)
    stamped = 0
    for stake in stakes or []:
        value = leg_consensus_odds(matches, stake)
        if isinstance(stake, dict):
            stake["consensus_odds"] = value
        else:
            stake.consensus_odds = value
        if value is not None:
            stamped += 1
    return stamped


def find_outliers(groups, threshold: float = 0.10) -> tuple[list[dict], int]:
    """Return (outliers, group/market comparisons) for verified groups.

    A group needs at least three distinct price sources: a median of one other
    book is no reference. NSoft's two books count once.
    """
    outliers: list[dict] = []
    compared = 0
    for group in groups:
        # M9-10: the comparison key carries the whole market identity, not just
        # the type. Labels are fixed per type, so a regulation winner market and
        # an overtime-inclusive one look identical by type and label; keying on
        # the type alone kept whichever came first (`setdefault`), and the
        # outlier of one could be read as the price of the other. Settlement and
        # period are part of the key, so only like markets are compared.
        by_market: dict[
            tuple[MarketType, str, str, str], dict[str, dict[str, float]]
        ] = defaultdict(dict)
        names: dict[str, list[str]] = defaultdict(list)
        for match in group.matches:
            if match.bookmaker not in names[price_source(match.bookmaker)]:
                names[price_source(match.bookmaker)].append(match.bookmaker)
        for match in group.matches:
            for market in match.markets:
                probs = devigged(market)
                if probs is not None:
                    # A half-time total is one market per line, so the line is
                    # part of the identity; "" for every other type.
                    key = (
                        market.market_type,
                        market.settlement,
                        market.period,
                        market_line(market),
                    )
                    by_market[key].setdefault(price_source(match.bookmaker), probs)
        for market_key, per_book in by_market.items():
            market_type, settlement, period, _line = market_key
            if len(per_book) < 3:
                continue
            compared += 1
            for book, probs in per_book.items():
                for label, probability in probs.items():
                    others = [
                        other[label]
                        for source, other in per_book.items()
                        if source != book and label in other
                    ]
                    if len(others) < 2:
                        # A median of one other book is no reference.
                        continue
                    gap = probability - statistics.median(others)
                    if abs(gap) > threshold:
                        outliers.append(
                            {
                                "match": f"{group.canonical_home} - {group.canonical_away}",
                                "league": group.league,
                                "market": market_type.value,
                                "settlement": settlement,
                                "period": period,
                                "bookmaker": "+".join(names[book]),
                                "label": label,
                                "prob": round(probability, 3),
                                "median_others": round(statistics.median(others), 3),
                                "gap": round(gap, 3),
                            }
                        )
    return outliers, compared
