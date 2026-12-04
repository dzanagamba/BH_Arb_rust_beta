"""Per-bookmaker market registry — the single source of truth for market IDs."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import threading
from dataclasses import dataclass, field
from math import isclose
from typing import Any

from models.schemas import MarketType

REGISTRY_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "config", "bookmaker_markets.json")
)
GENERATED_REGISTRY_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "config", "generated", "bookmaker_markets.json")
)

# Unknown source IDs are process-wide diagnostics.  Keeping this at module scope
# lets scrapers loaded independently by the API and worker processes publish the
# same health signal without threading a mutable counter through every parser.
unmapped_markets: dict[str, int] = {}
# SR8-3 (option A): the subset of `unmapped_markets` met while resolving a market
# family the registry prices for that book and mode. Mapping coverage divides by
# these rows only; an ID seen while walking a book's full offer has no target
# family and stays in the diagnostics list without depressing the ratio.
unmapped_in_family: dict[str, int] = {}
# SR11-2: adapters parse in worker threads, so the two counters above are
# incremented from more than one thread. One lock guards both read-modify-writes.
_UNMAPPED_LOCK = threading.Lock()
EXCLUDED_MARKETS: dict[str, set[str]] = {}


def _normalise_exclusion(value: object) -> str:
    return str(value).strip().casefold()


class _CompiledExclusions:
    """One book's exclusion patterns, split for a fast membership test.

    `record_unmapped` runs once per unknown outcome row, ~900k times in a real
    prematch scan, on the event loop. Matching every value against every
    pattern with `fnmatch` cost ~35 s of a 150 s scan (M9-13 profile). Exact
    patterns become a set lookup, the wildcard ones one compiled regex, and the
    verdict per value is memoised. The answer is identical to the old
    `any(fnmatchcase(value, pattern) for pattern in patterns)`.
    """

    __slots__ = ("source", "size", "exact", "wildcard", "verdicts")
    _MAX_VERDICTS = 50_000

    def __init__(self, patterns: set[str]) -> None:
        # Holding `source` keeps its id from being reused by a new set, so the
        # identity-and-size check in `_compiled_for` cannot be fooled by a
        # replaced set of the same length.
        self.source = patterns
        self.size = len(patterns)
        self.exact = {p for p in patterns if not _WILDCARD_CHARS & set(p)}
        wildcards = sorted(patterns - self.exact)
        self.wildcard = (
            re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in wildcards))
            if wildcards
            else None
        )
        self.verdicts: dict[str, bool] = {}

    def matches(self, normalized: str) -> bool:
        verdict = self.verdicts.get(normalized)
        if verdict is None:
            verdict = normalized in self.exact or bool(
                self.wildcard is not None and self.wildcard.match(normalized)
            )
            if len(self.verdicts) >= self._MAX_VERDICTS:
                self.verdicts.clear()
            self.verdicts[normalized] = verdict
        return verdict


_WILDCARD_CHARS = frozenset("*?[")
_compiled_exclusions: dict[str, _CompiledExclusions] = {}


def _compiled_for(bookmaker: str, patterns: set[str]) -> _CompiledExclusions:
    """Return the compiled form of `patterns`, rebuilt when the set changed.

    The registry only ever adds to a book's set (`update` on load) or a test
    replaces the set; both change the identity or the size, so either rebuilds.
    """
    compiled = _compiled_exclusions.get(bookmaker)
    if compiled is None or compiled.source is not patterns or compiled.size != len(patterns):
        compiled = _CompiledExclusions(patterns)
        _compiled_exclusions[bookmaker] = compiled
    return compiled


def _matches_exclusion(
    value: int | str, patterns: set[str], bookmaker: str | None = None
) -> bool:
    normalized = _normalise_exclusion(value)
    if bookmaker is None:
        return any(fnmatch.fnmatchcase(normalized, pattern) for pattern in patterns)
    return _compiled_for(bookmaker, patterns).matches(normalized)


def _is_excluded(
    bookmaker: str,
    source_id: int | str,
    context: int | str | None = None,
) -> bool:
    patterns = EXCLUDED_MARKETS.get(bookmaker)
    if not patterns:
        return False
    if _matches_exclusion(source_id, patterns, bookmaker):
        return True
    return context is not None and _matches_exclusion(context, patterns, bookmaker)


def record_unmapped(
    bookmaker: str,
    source_id: int | str,
    context: int | str | None = None,
    *,
    mode: str | None = None,
    market_type: MarketType | None = None,
) -> None:
    """Record a genuinely unknown source ID, ignoring declared exclusions.

    ``mode``/``market_type`` mark the observation as one made while resolving a
    *family the registry prices* for that book. Those rows are the only ones
    mapping coverage divides by (SR8-3 option A); an ID met while walking a
    book's full offer carries no target family, so it stays visible in
    ``unmapped_markets`` and the diagnostics list without depressing the ratio.
    """
    if _is_excluded(bookmaker, source_id, context):
        return
    key = f"{bookmaker}:{source_id}"
    in_family = mode is not None and _in_priced_family(
        bookmaker, mode, source_id, market_type
    )
    with _UNMAPPED_LOCK:
        unmapped_markets[key] = unmapped_markets.get(key, 0) + 1
        if in_family:
            unmapped_in_family[key] = unmapped_in_family.get(key, 0) + 1


def _in_priced_family(
    bookmaker: str,
    mode: str,
    source_id: int | str,
    market_type: MarketType | None,
) -> bool:
    """Whether this unknown row belongs to a family the registry prices.

    A resolver that knows the type it wanted answers directly. A book whose
    market keys are namespaced (MBet's ``ofb:``/``lfb:``) is attributed by that
    namespace: the book prices families in it, so a new key there is a real gap.
    Anything else (MBet's numeric IDs, Betole's numeric codes) cannot be
    attributed from the ID alone and stays diagnostics-only.
    """
    current = registry()
    if market_type is not None:
        prices = getattr(current, "prices_type", None)
        return bool(prices(bookmaker, mode, market_type)) if prices else False
    text = str(source_id)
    if ":" not in text:
        return False
    namespace = text.split(":", 1)[0] + ":"
    prices = getattr(current, "prices_namespace", None)
    return bool(prices(bookmaker, mode, namespace)) if prices else False


def unmapped_by_book() -> dict[str, dict[str, int]]:
    """Group the process-wide unmapped IDs by bookmaker.

    The flat counter is what the scraper writes; this view answers the health
    question "which book's market coverage is actually failing?" without making
    the operator parse `book:id` strings.
    """
    grouped: dict[str, dict[str, int]] = {}
    with _UNMAPPED_LOCK:
        snapshot = dict(unmapped_markets)
    for key, count in snapshot.items():
        book, _, source_id = key.partition(":")
        grouped.setdefault(book or "unknown", {})[source_id] = count
    return dict(sorted(grouped.items()))


_DEFAULT_LABELS: dict[MarketType, set[str]] = {
    MarketType.MATCH_RESULT: {"1", "X", "2"},
    MarketType.DOUBLE_CHANCE: {"1X", "12", "X2"},
    MarketType.BTTS: {"GG", "NG"},
    MarketType.OVER_UNDER_0_5: {"Over 0.5", "Under 0.5"},
    MarketType.OVER_UNDER_1_5: {"Over 1.5", "Under 1.5"},
    MarketType.OVER_UNDER_2_5: {"Over 2.5", "Under 2.5"},
    MarketType.OVER_UNDER_3_5: {"Over 3.5", "Under 3.5"},
    MarketType.OVER_UNDER_4_5: {"Over 4.5", "Under 4.5"},
    MarketType.OVER_UNDER_5_5: {"Over 5.5", "Under 5.5"},
}


@dataclass
class MarketSpec:
    """The rules and source IDs for one bookmaker/mode/market entry."""

    bookmaker: str
    mode: str
    market_type: MarketType
    ids: set[int | str] = field(default_factory=set)
    labels: set[str] = field(default_factory=set)
    min_legs: int = 3
    line: float | None = None
    settlement: str = "full_time"
    # The only specifier value this market may be read at. NSoft's live
    # "rest of match" markets (1X2 id 6, BTTS id 995) carry the current score as
    # their specifier, and settle like the full-time market only from 0-0.
    requires_sbv: str | None = None
    # Machine-written rows carry the evidence that proved them. Hand-written
    # rows have an empty provenance.
    provenance: dict[str, Any] = field(default_factory=dict)
    generated: bool = False


class MarketRegistry:
    """Load market IDs and resolve them without embedding bookmaker constants."""

    def __init__(
        self,
        path: str = REGISTRY_PATH,
        generated_path: str | None = None,
    ) -> None:
        self.path = path
        self.generated_path = generated_path or GENERATED_REGISTRY_PATH
        self.generated_rows: set[str] = set()
        # A source ID can legitimately identify more than one market (for
        # example, NSoft's 137/138 total-goals IDs are shared by all lines and
        # MBet/SportPlus may use one block for several outcome families).  Keep
        # all candidates so line/type-aware callers can select the right one.
        self._index: dict[tuple[str, str, str], list[MarketSpec]] = {}
        self._by_type: dict[tuple[str, str, str], set[int | str]] = {}
        self._modes: set[tuple[str, str]] = set()
        # Expose the same process-wide counter as the module-level API.  The
        # alias is intentional: /api/health and diagnostic callers should see
        # records made through any registry instance.
        self.unmapped = unmapped_markets

        with open(path, encoding="utf-8") as file:
            data: Any = json.load(file)
        if not isinstance(data, dict):
            raise ValueError("market registry must contain a JSON object")

        raw_excluded = data.get("_excluded", {})
        if not isinstance(raw_excluded, dict):
            raise ValueError("registry _excluded must be an object")
        self.excluded: dict[str, set[str]] = {}
        for bookmaker, values in raw_excluded.items():
            if not isinstance(values, list):
                raise ValueError(f"excluded IDs for {bookmaker!r} must be a list")
            normalized = {_normalise_exclusion(value) for value in values}
            self.excluded[str(bookmaker)] = normalized
            EXCLUDED_MARKETS.setdefault(str(bookmaker), set()).update(normalized)

        for bookmaker, modes in data.items():
            if str(bookmaker).startswith("_"):
                continue
            if not isinstance(modes, dict):
                raise ValueError(f"registry modes for {bookmaker!r} must be an object")
            for mode, markets in modes.items():
                self._modes.add((str(bookmaker), str(mode)))
                if not isinstance(markets, dict):
                    raise ValueError(
                        f"registry markets for {bookmaker}/{mode} must be an object"
                    )
                for market_type_value, raw_spec in markets.items():
                    if not isinstance(raw_spec, dict):
                        raise ValueError(
                            f"registry market {bookmaker}/{mode}/{market_type_value} "
                            "must be an object"
                        )
                    market_type = MarketType(market_type_value)
                    raw_line = raw_spec.get("line")
                    line = None if raw_line is None else float(raw_line)
                    labels = {
                        str(label) for label in raw_spec.get("labels", [])
                    }
                    if not labels:
                        labels = set(_DEFAULT_LABELS.get(market_type, set()))
                    spec = MarketSpec(
                        bookmaker=str(bookmaker),
                        mode=str(mode),
                        market_type=market_type,
                        ids=set(raw_spec.get("ids", [])),
                        labels=labels,
                        min_legs=int(raw_spec.get("min_legs", 3)),
                        line=line,
                        settlement=str(raw_spec.get("settlement", "full_time")),
                        requires_sbv=(
                            None
                            if raw_spec.get("requires_sbv") is None
                            else str(raw_spec["requires_sbv"])
                        ),
                    )
                    for source_id in spec.ids:
                        key = (str(bookmaker), str(mode), str(source_id))
                        self._index.setdefault(key, []).append(spec)
                    type_key = (str(bookmaker), str(mode), market_type.value)
                    self._by_type.setdefault(type_key, set()).update(spec.ids)

        self._load_generated()

    def _load_generated(self) -> None:
        """Merge machine-written rows, but only rows that carry provenance."""
        if not os.path.exists(self.generated_path):
            return
        try:
            with open(self.generated_path, encoding="utf-8") as file:
                data: Any = json.load(file)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for bookmaker, modes in data.items():
            if str(bookmaker).startswith("_") or not isinstance(modes, dict):
                continue
            for mode, markets in modes.items():
                if not isinstance(markets, dict):
                    continue
                self._modes.add((str(bookmaker), str(mode)))
                for market_type_value, raw_spec in markets.items():
                    if not isinstance(raw_spec, dict):
                        continue
                    provenance = raw_spec.get("_provenance")
                    if not isinstance(provenance, dict) or not provenance:
                        continue
                    try:
                        market_type = MarketType(market_type_value)
                    except ValueError:
                        continue
                    raw_line = raw_spec.get("line")
                    try:
                        line = None if raw_line is None else float(raw_line)
                    except (TypeError, ValueError):
                        line = None
                    labels = {
                        str(label) for label in raw_spec.get("labels", [])
                    } or set(_DEFAULT_LABELS.get(market_type, set()))
                    spec = MarketSpec(
                        bookmaker=str(bookmaker),
                        mode=str(mode),
                        market_type=market_type,
                        ids=set(raw_spec.get("ids", [])),
                        labels=labels,
                        min_legs=int(raw_spec.get("min_legs", 3)),
                        line=line,
                        settlement=str(raw_spec.get("settlement", "full_time")),
                        requires_sbv=(
                            None
                            if raw_spec.get("requires_sbv") is None
                            else str(raw_spec["requires_sbv"])
                        ),
                        provenance=provenance,
                        generated=True,
                    )
                    for source_id in spec.ids:
                        key = (str(bookmaker), str(mode), str(source_id))
                        # A generated row is inserted first so `lookup` prefers
                        # the machine-proven mapping over the hand-written one.
                        self._index.setdefault(key, []).insert(0, spec)
                        self.generated_rows.add(f"{bookmaker}/{mode}/{source_id}")
                    type_key = (str(bookmaker), str(mode), market_type.value)
                    self._by_type.setdefault(type_key, set()).update(spec.ids)

    def prices_type(self, bookmaker: str, mode: str, market_type: MarketType) -> bool:
        """Return whether any registered row prices this market type."""
        return bool(self._by_type.get((bookmaker, mode, market_type.value)))

    def prices_namespace(self, bookmaker: str, mode: str, namespace: str) -> bool:
        """Return whether any registered ID starts with a string namespace."""
        return any(
            isinstance(source_id, str) and source_id.startswith(namespace)
            for (book, feed, _type), ids in self._by_type.items()
            if (book, feed) == (bookmaker, mode)
            for source_id in ids
        )

    def has_mode(self, bookmaker: str, mode: str) -> bool:
        """Return whether the registry explicitly defines this book/mode."""
        return (bookmaker, mode) in self._modes

    def has_source_id(self, bookmaker: str, mode: str, source_id: int | str) -> bool:
        """Return whether an ID is registered for this bookmaker/mode."""
        return (bookmaker, mode, str(source_id)) in self._index

    def specs_for(
        self, bookmaker: str, mode: str, source_id: int | str
    ) -> list[MarketSpec]:
        """Return all registry specs associated with a source ID."""
        return list(self._index.get((bookmaker, mode, str(source_id)), ()))

    def lookup(
        self,
        bookmaker: str,
        mode: str,
        source_id: int | str,
        line: float | None = None,
    ) -> MarketSpec | None:
        """Look up a source ID, optionally disambiguating a shared O/U ID."""
        specs = self.specs_for(bookmaker, mode, source_id)
        if not specs:
            return None
        if line is not None:
            for spec in specs:
                if spec.line is not None and isclose(float(spec.line), float(line)):
                    return spec
            for spec in specs:
                if spec.line is None:
                    return spec
        # Without a line, return the first declaration.  Callers handling a
        # market type with shared IDs should use specs_for/lookup_type instead.
        return specs[0]

    def lookup_type(
        self,
        bookmaker: str,
        mode: str,
        source_id: int | str,
        market_type: MarketType,
        line: float | None = None,
    ) -> MarketSpec | None:
        """Look up a source ID within a specific market type."""
        specs = [
            spec
            for spec in self.specs_for(bookmaker, mode, source_id)
            if spec.market_type == market_type
        ]
        if not specs:
            return None
        if line is not None:
            for spec in specs:
                if spec.line is None or isclose(float(spec.line), float(line)):
                    return spec
            return None
        return specs[0]

    def ids_for(
        self, bookmaker: str, mode: str, market_type: MarketType
    ) -> set[int | str]:
        """Return the source IDs registered for one market type."""
        return set(self._by_type.get((bookmaker, mode, market_type.value), set()))


def registry() -> MarketRegistry:
    """Return the shared registry, resolved at call time.

    Every lookup goes through this accessor or one of the helpers below rather
    than importing ``MARKET_REGISTRY`` into another module. An imported name is a
    second binding that captures the object at import time, so the test seam that
    replaces ``engine.market_registry.MARKET_REGISTRY`` could not reach it: the
    parser kept querying the original registry while the test's fake sat unused.
    Resolving here makes one replacement cover every parser.
    """
    return MARKET_REGISTRY


def has_source_id(bookmaker: str, mode: str, source_id: int | str) -> bool:
    """Return whether an ID is registered for this bookmaker/mode."""
    return registry().has_source_id(bookmaker, mode, source_id)


def specs_for(
    bookmaker: str, mode: str, source_id: int | str
) -> list[MarketSpec]:
    """Return all registry specs associated with a source ID."""
    return registry().specs_for(bookmaker, mode, source_id)


def lookup_type(
    bookmaker: str,
    mode: str,
    source_id: int | str,
    market_type: MarketType,
    line: float | None = None,
) -> MarketSpec | None:
    """Look up a source ID within a specific market type."""
    return registry().lookup_type(
        bookmaker, mode, source_id, market_type, line=line
    )


def ids_for(
    bookmaker: str, mode: str, market_type: MarketType
) -> set[int | str]:
    """Return the source IDs registered for one market type."""
    return registry().ids_for(bookmaker, mode, market_type)


def prices_type(bookmaker: str, mode: str, market_type: MarketType) -> bool:
    """Whether the registry prices any source ID as this market type (SR8-3)."""
    return registry().prices_type(bookmaker, mode, market_type)


def prices_namespace(bookmaker: str, mode: str, namespace: str) -> bool:
    """Whether a registered source ID sits in this string namespace (SR8-3)."""
    return registry().prices_namespace(bookmaker, mode, namespace)


def registered_spec(
    bookmaker: str,
    mode: str,
    source_id: int | str,
    market_type: MarketType,
    line: float | None = None,
) -> MarketSpec | None:
    """Resolve a source ID for one market type, recording a genuinely unknown ID.

    An ID that is registered for another market type is known: the book simply
    does not offer this market, which is not a coverage failure. Only an ID the
    registry has never seen is counted as unmapped.
    """
    current = registry()
    spec = current.lookup_type(bookmaker, mode, source_id, market_type, line=line)
    if spec is None:
        known = getattr(current, "has_source_id", None)
        if known is None or not known(bookmaker, mode, source_id):
            record_unmapped(
                bookmaker, source_id, mode=mode, market_type=market_type
            )
    return spec


MARKET_REGISTRY = MarketRegistry()
