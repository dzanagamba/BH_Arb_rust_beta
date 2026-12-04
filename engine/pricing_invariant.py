"""Raw-price and stake-rounding invariants (P1-7).

The dashboard must be recomputable from the odds the API served. This module is
the one place that derives the implied sum and the difference between exact and
realized profit, so the engine, the recalculate endpoint and tests cannot drift
into three subtly different formulas.

It is a consistency layer, not a new pricing model: the stake split and the
arbitrage decision still belong to ``engine.arbitrage``.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from engine.ah_labels import parse_ah_label
from models.schemas import MarketType

RoundingMode = Literal["exact", "1", "5"]


def implied_sum(odds: Sequence[float]) -> float:
    """Exact ``sum(1/odds)`` for the served legs."""
    return sum(1.0 / float(value) for value in odds)


def exact_profit_percent(odds: Sequence[float]) -> float:
    """Profit percent implied by the served odds, before stake rounding."""
    margin = implied_sum(odds)
    if margin <= 0:
        return 0.0
    return (1.0 / margin - 1.0) * 100.0


def round_stake(value: float, rounding: RoundingMode | str = "exact") -> float:
    """Round a stake with the same three modes the dashboard offers."""
    if rounding == "1":
        return float(round(value))
    if rounding == "5":
        return float(round(value / 5.0) * 5)
    return round(value, 2)


_OUT_MARKETS = frozenset({
    MarketType.OVER_UNDER_0_5,
    MarketType.OVER_UNDER_1_5,
    MarketType.OVER_UNDER_2_5,
    MarketType.OVER_UNDER_3_5,
    MarketType.OVER_UNDER_4_5,
    MarketType.OVER_UNDER_5_5,
    MarketType.FIRST_HALF_OU,
    MarketType.SECOND_HALF_OU,
    MarketType.TOTAL,
})
_HANDICAP_MARKETS = frozenset({MarketType.ASIAN_HANDICAP, MarketType.HANDICAP})
_LINE_MARKETS = _OUT_MARKETS | _HANDICAP_MARKETS


def _row_field(row: Any, name: str, default: Any = None) -> Any:
    """Read one stake field from a pydantic model, dict or plain object."""
    if isinstance(row, Mapping):
        return row.get(name, default)
    return getattr(row, name, default)


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _settled_return(stake: float, odds: float, adjusted_margin: float) -> float:
    """Money returned for one leg at a handicap/total-adjusted margin.

    ``adjusted_margin`` is ``outcome - line`` for the side the stake backs.
    It is a multiple of 0.25 because the outcome is an integer and supported
    lines are whole, half or quarter numbers:

    * ``>= +0.5``: full win, ``stake × odds``;
    * ``+0.25``: half win, half of the stake wins and half is refunded;
    * ``0``: push, the stake is refunded;
    * ``-0.25``: half loss, half the stake is lost and half is refunded;
    * ``<= -0.5``: full loss, nothing is returned.
    """
    quarter = int(round(adjusted_margin * 4.0))
    if quarter >= 2:
        return stake * odds
    if quarter == 1:
        return stake * odds / 2.0 + stake / 2.0
    if quarter == 0:
        return stake
    if quarter == -1:
        return stake / 2.0
    return 0.0


def _stake_rows(stakes: Sequence[Any]) -> list[tuple[str, float, float]]:
    rows: list[tuple[str, float, float]] = []
    for row in stakes:
        odds = _as_float(_row_field(row, "odds"))
        amount = _as_float(_row_field(row, "stake")) or 0.0
        label = str(_row_field(row, "outcome_label") or "")
        if odds is None or odds <= 0 or amount < 0:
            continue
        rows.append((label, amount, odds))
    return rows


def _total_leg(label: str, fallback_line: float | None) -> tuple[str, float] | None:
    low = label.strip().lower()
    if low.startswith("over"):
        line = _as_float(label[4:].strip())
        line = fallback_line if line is None else line
        return ("over", line) if line is not None else None
    if low.startswith("under"):
        line = _as_float(label[5:].strip())
        line = fallback_line if line is None else line
        return ("under", line) if line is not None else None
    return None


def _handicap_leg(label: str, fallback_line: float | None) -> tuple[str, float] | None:
    parsed = parse_ah_label(label)
    if parsed is not None:
        return parsed
    if label.strip() in ("1", "2") and fallback_line is not None:
        idx = label.strip()
        return idx, fallback_line if idx == "1" else -fallback_line
    return None


def _fallback_return(rows: Sequence[tuple[str, float, float]]) -> list[float]:
    if not rows:
        return [0.0]
    return [min(amount * odds for _label, amount, odds in rows)]


def outcome_returns(
    market_type: MarketType | str,
    line: float | str | None,
    stakes: Sequence[Any],
) -> list[float]:
    """The money returned by the whole stake set for every possible result.

    This is the settlement-aware companion to ``min(stake × odds)``. It models
    only the two-way markets whose label carries the line (Asian handicap,
    handicap, first-half and full totals) and enumerates the integer outcomes
    around that line. Whole lines can push, quarter lines can half-win or
    half-lose, and half lines always settle as a full win or loss. For any
    other market type the old decisive-outcome return is returned unchanged.

    ``line`` is the canonical home line for a handicap or the total line for an
    over/under; labels normally carry it already and are the primary source.
    """
    try:
        typed = market_type if isinstance(market_type, MarketType) else MarketType(market_type)
    except ValueError:
        return _fallback_return(_stake_rows(stakes))

    rows = _stake_rows(stakes)
    if not rows:
        return [0.0]
    if typed not in _LINE_MARKETS:
        return _fallback_return(rows)
    canonical = _as_float(line)

    if typed in _OUT_MARKETS:
        legs: list[tuple[str, float, float, float]] = []
        for label, amount, odds in rows:
            parsed = _total_leg(label, canonical)
            if parsed is None:
                return _fallback_return(rows)
            side, leg_line = parsed
            legs.append((side, leg_line, amount, odds))
        line_values = [leg_line for _side, leg_line, _amount, _odds in legs]
        low = max(0, math.floor(min(line_values)) - 2)
        high = math.ceil(max(line_values)) + 2
        returns: list[float] = []
        for total in range(low, high + 1):
            total_return = 0.0
            for side, leg_line, amount, odds in legs:
                adjusted = total - leg_line if side == "over" else leg_line - total
                total_return += _settled_return(amount, odds, adjusted)
            returns.append(total_return)
        return returns

    handicap_legs: list[tuple[str, float, float, float]] = []
    for label, amount, odds in rows:
        parsed = _handicap_leg(label, canonical)
        if parsed is None:
            return _fallback_return(rows)
        idx, leg_line = parsed
        handicap_legs.append((idx, leg_line, amount, odds))
    line_values = [leg_line for _idx, leg_line, _amount, _odds in handicap_legs]
    low = math.floor(min(line_values)) - 2
    high = math.ceil(max(line_values)) + 2
    returns = []
    for margin in range(low, high + 1):
        total_return = 0.0
        for idx, leg_line, amount, odds in handicap_legs:
            adjusted = (margin if idx == "1" else -margin) + leg_line
            total_return += _settled_return(amount, odds, adjusted)
        returns.append(total_return)
    return returns


_STEPS = {"1": 1.0, "5": 5.0}
# 2**12 combinations is still instant; above that each leg simply rounds.
_MAX_SEARCH_LEGS = 12


def leg_payout(result: str, stake: float, odds: float) -> float:
    """Money returned by one leg for a settlement result (M10-10).

    A quarter-line leg settles in halves: ``half_won`` pays the stake at the
    odds for one half and returns the other half's stake, ``half_lost`` returns
    half the stake. The formulas are the ones `outcome_returns` uses for a
    quarter line, kept in one place so the bet log cannot drift from the
    engine's own math.
    """
    if result == "won":
        return stake * odds
    if result == "half_won":
        return stake * odds / 2 + stake / 2
    if result == "half_lost":
        return stake / 2
    if result == "void":
        return stake
    return 0.0


def rounded_stakes(
    odds: Sequence[float],
    investment: float,
    rounding: RoundingMode | str = "exact",
) -> list[float]:
    """Stakes on the rounding grid with the best guaranteed return (M9-4).

    Rounding every leg to its nearest whole KM on its own can turn a thin
    arbitrage into a sure loss: the worst outcome is decided by the one leg
    that happened to round down. Each leg is instead tried at the grid point
    just below and just above its exact share, and the combination with the
    highest worst-case profit percent wins; a tie goes to the total closest to
    the requested investment, then to the smaller total. Only the split moves:
    the odds, the legs and the decision that this is an arbitrage do not.

    ``exact`` keeps the cent split. A leg is never staked below one grid step,
    so every outcome stays covered.
    """
    prices = [float(value) for value in odds]
    margin = implied_sum(prices) if prices else 0.0
    if not prices or margin <= 0:
        return []
    exact = [investment * (1.0 / price) / margin for price in prices]
    step = _STEPS.get(str(rounding))
    if step is None:
        return [round(value, 2) for value in exact]
    if len(prices) > _MAX_SEARCH_LEGS:
        return [max(step, round_stake(value, rounding)) for value in exact]

    choices: list[list[float]] = []
    for value in exact:
        low = max(step, math.floor(value / step) * step)
        high = max(step, math.ceil(value / step) * step)
        choices.append([low] if low == high else [low, high])

    best: tuple[float, float, float] | None = None
    best_split: list[float] = []
    for split in itertools.product(*choices):
        total = sum(split)
        worst = min(stake * prices[index] for index, stake in enumerate(split))
        key = (worst / total - 1.0, -abs(total - investment), -total)
        if best is None or key > best:
            best = key
            best_split = [float(stake) for stake in split]
    return best_split


def rounding_summary(
    stakes: Sequence[Mapping[str, Any]],
    *,
    investment: float | None = None,
    rounding: RoundingMode | str = "exact",
) -> dict[str, float | str]:
    """Describe exact and realized profit for the served stake rows.

    ``exact`` is the return if the requested investment were split
    proportionally with no rounding. ``realized`` is the worst actual return of
    the rounded stakes, minus what those stakes cost. On a two-way line market
    that worst case includes the settlement of the line itself: a whole line
    can push (both stakes refunded) and a quarter line can half-win/half-lose.
    ``settlement_shortfall`` isolates that part; ``rounding_loss`` remains
    ``exact_profit - realized_profit`` (so it includes both effects) and can be
    negative when rounding happens to help.
    """
    rows = [row for row in stakes if float(row.get("odds") or 0) > 0]
    odds = [float(row["odds"]) for row in rows]
    amounts = [float(row.get("stake") or 0) for row in rows]
    margin = implied_sum(odds) if odds else 0.0
    stake_total = sum(amounts)
    exact_base = float(investment) if investment is not None else stake_total
    exact_return = exact_base / margin if margin > 0 else 0.0
    exact_profit = exact_return - exact_base
    exact_percent = (exact_return / exact_base - 1.0) * 100.0 if exact_base else 0.0
    worst_return = (
        min(amount * odds[index] for index, amount in enumerate(amounts))
        if amounts
        else 0.0
    )
    settlement_shortfall = 0.0
    market_type = next(
        (str(value) for value in (_row_field(row, "market_type") for row in rows) if value),
        "",
    )
    if market_type:
        line_value = next(
            (
                _as_float(_row_field(row, "line"))
                for row in rows
                if _row_field(row, "line") not in (None, "")
            ),
            None,
        )
        outcome_returns_value = outcome_returns(market_type, line_value, rows)
        if outcome_returns_value:
            settled_worst = min(outcome_returns_value)
            settlement_shortfall = max(0.0, worst_return - settled_worst)
            worst_return = settled_worst
    realized_profit = worst_return - stake_total
    realized_percent = (
        (worst_return / stake_total - 1.0) * 100.0 if stake_total else 0.0
    )
    return {
        "stake_total": round(stake_total, 2),
        "exact_return": round(exact_return, 2),
        "exact_profit": round(exact_profit, 2),
        "exact_profit_percent": round(exact_percent, 4),
        "worst_case_return": round(worst_return, 2),
        "settlement_shortfall": round(settlement_shortfall, 2),
        "realized_profit": round(realized_profit, 2),
        "realized_profit_percent": round(realized_percent, 4),
        "rounding_loss": round(exact_profit - realized_profit, 2),
        "rounding": str(rounding),
    }
