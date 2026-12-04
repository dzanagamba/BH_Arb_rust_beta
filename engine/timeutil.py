"""The one engine clock and the one aware-to-naive-UTC conversion (M9-13, M10-7).

The engine and the scrapers compare kickoffs and fetch times as naive UTC, and
27 modules used to spell "now, naive UTC" out themselves — a place a test could
not freeze and a shape the server could drift from. `utcnow()` is that clock for
the engine, the scrapers and (re-exported) the server; `naive_utc()` is the one
conversion. `engine/timeutil.py` is the only file allowed to write
`now(UTC).replace(tzinfo=None)` (`tests/test_clock.py`).
"""

from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    """Now as a naive UTC datetime — the shape every store and comparison holds."""
    return datetime.now(UTC).replace(tzinfo=None)


def naive_utc(value: datetime) -> datetime:
    """Normalize an aware datetime to naive UTC; a naive one is returned as is."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def aware_utc(value: datetime | None) -> datetime:
    """The scan clock as an *aware* UTC datetime (M10-19 item 7).

    A naive value is read as UTC — the scan clock is wall-clock UTC — and
    ``None`` means "now". Five NSoft scrapers used to spell this ternary out
    inline; this is that one expression.
    """
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value
