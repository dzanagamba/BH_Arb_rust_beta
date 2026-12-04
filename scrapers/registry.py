"""Lazy adapter registry derived from the single bookmaker declaration (SR6-1).

``config.bookmakers.DECLARATIONS`` names each adapter's module and class as
strings. This registry resolves them on first access, so importing the server,
a probe script or this module does not import nine scraper modules (or
Playwright). It is a ``MutableMapping`` so tests can still substitute a fake
class with ``monkeypatch.setitem``, and ``del`` / ``clear()`` take a declared
book out of the scan's view (M10-18) without touching the declaration.

The registry deliberately does not define its own list of books: keys come from
the declaration, and an unknown key raises ``KeyError`` exactly like the old
hand-written dict.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator, MutableMapping
from typing import Any, cast

from config.bookmakers import DECLARATIONS, AdapterDeclaration
from scrapers.protocol import AdapterClass


class ScraperRegistry(MutableMapping[str, Any]):
    """``bookmaker -> adapter class``, imported only when read."""

    def __init__(self, declarations: dict[str, AdapterDeclaration] | None = None) -> None:
        self._declarations = dict(declarations or DECLARATIONS)
        self._loaded: dict[str, Any] = {}
        # Test substitution target; never used by production reads unless a
        # test explicitly sets it.
        self._overrides: dict[str, Any] = {}
        # Declared books taken out with ``del`` or ``clear()`` (M10-18): a test
        # or a seeded dashboard can stop the scan reaching a book. Setting the
        # key again puts it back; ``declared`` still lists every book.
        self._removed: set[str] = set()

    def _is_live(self, bookmaker: object) -> bool:
        return bookmaker in self._declarations and bookmaker not in self._removed

    def __getitem__(self, bookmaker: str) -> AdapterClass:
        if bookmaker in self._overrides:
            return cast("AdapterClass", self._overrides[bookmaker])
        if not self._is_live(bookmaker):
            raise KeyError(bookmaker)
        if bookmaker in self._loaded:
            return cast("AdapterClass", self._loaded[bookmaker])
        spec = self._declarations[bookmaker]
        module = importlib.import_module(spec.module)
        adapter = getattr(module, spec.class_name)
        self._loaded[bookmaker] = adapter
        return cast("AdapterClass", adapter)

    def __setitem__(self, bookmaker: str, adapter: Any) -> None:
        self._overrides[bookmaker] = adapter
        self._removed.discard(bookmaker)

    def __delitem__(self, bookmaker: str) -> None:
        # Deleting a test override shows the declared class again, which is
        # what ``monkeypatch`` relies on when it undoes a substitution.
        if bookmaker in self._overrides:
            del self._overrides[bookmaker]
        elif self._is_live(bookmaker):
            self._removed.add(bookmaker)
        else:
            raise KeyError(bookmaker)

    def clear(self) -> None:
        """Take every book out, without importing an adapter on the way."""
        self._overrides.clear()
        self._removed.update(self._declarations)

    def __iter__(self) -> Iterator[str]:
        for bookmaker in self._declarations:
            if bookmaker not in self._removed:
                yield bookmaker
        for bookmaker in self._overrides:
            if bookmaker not in self._declarations:
                yield bookmaker

    def __len__(self) -> int:
        return len((set(self._declarations) - self._removed) | set(self._overrides))

    def __contains__(self, bookmaker: object) -> bool:
        return bookmaker in self._overrides or self._is_live(bookmaker)

    def declaration(self, bookmaker: str) -> AdapterDeclaration:
        """The declaration for a book; ``KeyError`` when it is unknown."""
        return self._declarations[bookmaker]

    def adapter(self, bookmaker: str) -> AdapterClass | None:
        """The declared adapter class, typed against ``BookAdapter`` (SR6-2).

        ``None`` for an unknown book, exactly like ``dict.get``; a known book
        resolves (and caches) its class on first read. Production call sites use
        this rather than ``get()`` so mypy checks ``scrape()`` against the
        protocol instead of ``Any``.
        """
        if bookmaker not in self:
            return None
        return self[bookmaker]

    @property
    def declared(self) -> frozenset[str]:
        """The declared book ids, without importing any adapter."""
        return frozenset(self._declarations)


# The process-wide map the scan, canary and probe scripts read. Keys match
# ``settings.BOOKMAKERS`` because both come from the same declaration.
SCRAPERS: ScraperRegistry = ScraperRegistry()


__all__ = ["SCRAPERS", "ScraperRegistry"]
