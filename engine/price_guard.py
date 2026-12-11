"""Drop a surebet whose leg is a price outlier against the other books.

A mapping mistake, a swapped label or a book's genuinely broken line can make a
surebet look real. The engine already refuses implausible margins; this guard
checks each leg against the other books' de-vigged price for the same market and
drops the opportunity when the leg is an outlier. The scan reports the drop
instead of showing a bet that cannot be placed.
"""

from __future__ import annotations

from engine.market_consensus import find_outliers
from engine.opportunity_metrics import event_identity


def _leg_matches(row: dict, stake) -> bool:
    """Whether an outlier row describes exactly this stake's market.

    The display label carries the line for a line market ("1 -1" cannot collide
    with "1 -0.5"), but it does not carry the settlement or the period. Those
    are compared when both sides know them, so a regulation total cannot drop a
    surebet on the overtime-inclusive total that shares the label
    "Over 221.5" (M9-10). A leg whose settlement was never attached keeps
    matching on label and bookmaker alone, which is the old behaviour.
    """
    if stake.outcome_label != row.get("label"):
        return False
    if stake.bookmaker not in str(row.get("bookmaker", "")).split("+"):
        return False
    for field in ("settlement", "period"):
        stake_value = getattr(stake, field, "") or ""
        row_value = row.get(field) or ""
        if stake_value and row_value and stake_value != row_value:
            return False
    return True


def filter_price_outliers(surebets, groups, threshold: float = 0.10) -> tuple[list, list[dict]]:
    """Return (kept, dropped) where dropped carries the outlier row.

    F6: an outlier row is matched to a surebet through the event identity
    (``event_identity``, the same key the arbitrage engine writes into
    ``Surebet.event_key``), not only the "home - away" display name, so a
    second fixture with the same team names (another competition or kickoff)
    can neither drop nor clear this one. A surebet whose ``event_key`` is empty
    or names none of these groups fails safe: it keeps the old name-only match
    against every row, so the guard is never looser than before.
    """
    outliers_by_event: dict[str, list[dict]] = {}
    outliers: list[dict] = []
    for group in groups:
        # find_outliers works group by group, so one call per group yields
        # the same rows, in the same order, as one call over all groups.
        rows, _ = find_outliers([group], threshold)
        outliers.extend(rows)
        outliers_by_event.setdefault(event_identity(group), []).extend(rows)
    if not outliers:
        return list(surebets), []

    kept = []
    dropped = []
    for surebet in surebets:
        match = f"{surebet.home_team} - {surebet.away_team}"
        event_key = getattr(surebet, "event_key", "") or ""
        candidates = outliers_by_event.get(event_key)
        if candidates is None:
            candidates = outliers
        reason = None
        for row in candidates:
            if row["match"] != match or row["market"] != surebet.market_type.value:
                continue
            for stake in surebet.stakes:
                if _leg_matches(row, stake):
                    reason = row
                    break
            if reason:
                break
        if reason:
            dropped.append({"surebet": surebet, "outlier": reason})
        else:
            kept.append(surebet)
    return kept, dropped
