"""The adapter contract every bookmaker scraper implements (SR6-2).

``config.bookmakers`` declares each adapter as a module and class name, because
``scrapers.registry`` imports the module lazily; mypy cannot see through those
strings. ``BookAdapter`` is the shape those classes must have, so the registry
can type a resolved class as ``AdapterClass`` and mypy checks the ``scrape()``
call sites (and a deliberately broken adapter in the suite) against it.

The signature is the widest one the scan uses: ``run_scan`` passes both
keywords (``scan_time`` and ``sports_wanted``; the ``live`` flag went with live
matches, 2026-12). An adapter that has no use for ``sports_wanted`` still accepts it and
ignores it, exactly as the old ``TypeError`` fallback in ``server/api.py`` made
it run before this module existed, so no feed asks for fewer events.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, TypeAlias, runtime_checkable

from models.schemas import Match


@runtime_checkable
class BookAdapter(Protocol):
    """One bookmaker's scraper: no-argument construction, async ``scrape()``."""

    def __init__(self) -> None: ...

    async def scrape(
        self,
        *,
        scan_time: datetime | None = None,
        sports_wanted: tuple[str, ...] | list[str] | None = None,
    ) -> list[Match]: ...


#: What ``scrapers.registry`` resolves a declaration to.
AdapterClass: TypeAlias = type[BookAdapter]


@runtime_checkable
class EventRefresher(Protocol):
    """An adapter that can re-read one event instead of the whole feed (SR11-1).

    **Optional**: ``BookAdapter`` is unchanged, so a fake and every book that
    has no proven per-event payload keep working. ``verify_surebet`` uses this
    only when the surebet's leg carries an ``event_id``.

    An implementation must call an endpoint its own ``scrape()`` already calls,
    with the same headers, wire schema, ``observe(...)`` and parser, and raise
    ``ScrapeError`` on any failure — never return cached or partial odds. It must
    take the event's identity from the payload, not from the served cache.
    """

    async def refresh_events(
        self, event_ids: list[str], *, scan_time: datetime
    ) -> list[Match]: ...


__all__ = ["AdapterClass", "BookAdapter", "EventRefresher"]
