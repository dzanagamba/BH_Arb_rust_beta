"""Sport identity for the football-only scanner.

Football is the only sport BH_Arb prices (operator decision, 2026-12-11:
basketball and tennis were removed). This module keeps the canonical sport
key every listing, group and surebet carries, and the feed-label mapping
parsers use to recognise a football event. A label that is not a football
alias normalizes to ``""`` — a parser therefore cannot accidentally publish
a non-football listing as football, and the certainty gate's sport check
stays the outermost hard boundary for anything constructed by hand.

Nothing here guesses. A sport a parser cannot prove is left out; a market
whose settlement differs from another book's is not comparable, even when
the labels look identical.
"""

from __future__ import annotations

from models.schemas import MarketType, Sport

FOOTBALL = Sport.FOOTBALL.value

# Book feed names -> canonical sport. A name absent here is not football and
# is never guessed into it.
SPORT_ALIASES: dict[str, str] = {
    "football": FOOTBALL,
    "soccer": FOOTBALL,
    "fudbal": FOOTBALL,
    "nogomet": FOOTBALL,
}

_DISPLAY = {
    FOOTBALL: "Football",
}


def normalize_sport(value: object) -> str:
    """Map a feed's sport label to the canonical key, or ``""`` if not football."""
    text = " ".join(str(value or "").strip().casefold().replace("_", " ").split())
    return SPORT_ALIASES.get(text, "")


def display_name(sport: str) -> str:
    return _DISPLAY.get(sport, sport.replace("_", " ").title())


def settlement_for(sport: str, market_type: MarketType) -> str:
    """The settlement every football market prices under.

    Kept as the one settlement lookup the admissibility audit reports from;
    football has exactly one settlement, ``full_time``.
    """
    return "full_time"
