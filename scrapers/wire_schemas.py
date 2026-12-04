"""SR4-3: strict wire schemas at the adapter boundary, one book at a time.

MDShop was the first book: direct HTTP, one JSON envelope
(``{"events": [...]}``) and no browser session.  SR4-3b added Mozzartbet, a
Playwright hybrid whose capture freezes the odds rows rather than an event
envelope.  SR4-3c reuses the NSoft models for Admiralbet after its own dated
captures proved the same shape.  SR4-3d added Betole, whose "price row" is a
``{pick_code: price}`` map rather than a price field.  SR4-3e added MBet, whose
odds map holds either a typed entry object or a bare number.  SR4-3f added
SportPlus, whose fixtures freeze a match's ``markets[]`` array.  SR4-3h added
Premier Kladionica, whose PrSync rows are positional arrays.  SR4-3i added
WWIN, whose fixtures freeze an event's ``bets[]`` rows.  SR4-3j added MaxBet,
whose fixtures freeze a match's ``odds[]`` array.  The pattern the remaining
books follow, one per session:

1. Model the *raw* response (envelope, event and leaf price row) with pydantic
   ``strict=True`` and ``extra="allow"``.  Strict means a price served as a
   string, a boolean or a renamed field is a validation error, never a silent
   coercion.  ``extra="allow"`` means an added field does not break a book.
2. Keep an explicit allow-list of the keys the parser consumes.  Any other key
   is counted in ``bh_wire_unknown_keys_total`` and logged, never fatal.
3. Validate immediately after ``response.json()`` and raise
   ``ScrapeError(ScrapeKind.SCHEMA_DRIFT)`` on failure.  The adapter already
   re-raises ``ScrapeError``, so the book drops out of the scan (fail closed)
   instead of contributing zero legs as if the feed were merely empty.

The ``NSoft*`` models serve MDShop and Admiralbet (and later its sibling NSoft
books), the ``Mozzart*`` models serve Mozzartbet, the ``Betole*`` models serve
Betole's two ExeFeed envelopes, the ``Mbet*`` models serve MBet's
``events_cached`` envelope, the ``Sportplus*`` models serve SportPlus's
prematch and live offers, the ``Premier*`` models serve Premier
Kladionica's positional PrSync tables, and the ``Wwin*`` models serve WWIN's
prematch and live ``bets[]`` rows, and the ``Maxbet*`` models serve MaxBet's
match ``odds[]`` rows.  SR12-6 added the ``MozzartBa*`` models for the
Bosnian Mozzart portal API that the mozzartbet adapter now reads.  Each
follow-up row still needs its own fixture-backed test before it may reuse a
model.
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from scrapers.errors import ScrapeError, ScrapeKind
from server.observability import metrics

logger = logging.getLogger(__name__)

MODEL_CONFIG = ConfigDict(strict=True, extra="allow")

METRIC_UNKNOWN_KEYS = "bh_wire_unknown_keys_total"


class NSoftOutcome(BaseModel):
    """One price row. ``odd`` is required and must already be a number."""

    model_config = MODEL_CONFIG

    name: str
    odd: float
    orderNo: int | None = None


class NSoftBet(BaseModel):
    """One market block inside an event.

    The live feed sent ``sBV`` and the current one sends ``sbv``; the parser
    reads both spellings, so both are modelled here and neither counts as an
    unknown key (SR8-2).
    """

    model_config = MODEL_CONFIG

    betTypeId: int
    betTypeName: str | None = None
    sBV: str | None = None
    sbv: str | None = None
    betOutcomes: list[NSoftOutcome] = Field(default_factory=list)


class NSoftEvent(BaseModel):
    """One event. The fields below are the ones a parser reads."""

    model_config = MODEL_CONFIG

    bets: list[NSoftBet] = Field(default_factory=list)
    id: int | str | None = None
    name: str | None = None
    dateTime: str | None = None
    sportId: int | None = None
    regionId: int | None = None
    regionName: str | None = None
    competitionId: int | None = None
    competitionName: str | None = None
    groupName: str | None = None
    categoryName: str | None = None
    betRadarEventId: int | str | None = None
    externalEventId: int | str | None = None
    isInOffer: bool | None = None
    isPlayable: bool | None = None


class NSoftResponse(BaseModel):
    """The NSoft ``getwebevents`` envelope."""

    model_config = MODEL_CONFIG

    events: list[NSoftEvent]


# The allow-lists. They mirror the model fields exactly, so adding a consumed
# key is one edit: a new field on the model and its entry here.
_RESPONSE_FIELDS = frozenset({"events"})
_EVENT_FIELDS = frozenset(NSoftEvent.model_fields)
_BET_FIELDS = frozenset(NSoftBet.model_fields)
_OUTCOME_FIELDS = frozenset(NSoftOutcome.model_fields)

_BETS_ADAPTER = TypeAdapter(list[NSoftBet])


def _count_unknown(
    value: Any,
    allowed: frozenset[str],
    level: str,
    counts: Counter[str],
) -> None:
    if not isinstance(value, dict):
        return
    for key in value:
        if key not in allowed:
            counts[f"{level}.{key}"] += 1


def _count_bets_unknown(bets: Any, counts: Counter[str]) -> None:
    """Count unknown keys in a ``bets`` array, without its event shell."""
    if not isinstance(bets, list):
        return
    for bet in bets:
        _count_unknown(bet, _BET_FIELDS, "bet", counts)
        outcomes = bet.get("betOutcomes") if isinstance(bet, dict) else None
        if not isinstance(outcomes, list):
            continue
        for outcome in outcomes:
            _count_unknown(outcome, _OUTCOME_FIELDS, "outcome", counts)


def unknown_key_counts(payload: Any) -> Counter[str]:
    """Unknown keys in a NSoft response, as ``level.key -> occurrences``.

    A level is ``root``, ``event``, ``bet`` or ``outcome``.  The walk is
    defensive: a malformed branch simply yields no counts, because validation
    reports the structural failure separately.
    """
    counts: Counter[str] = Counter()
    _count_unknown(payload, _RESPONSE_FIELDS, "root", counts)
    events = payload.get("events") if isinstance(payload, dict) else None
    if not isinstance(events, list):
        return counts
    for event in events:
        _count_unknown(event, _EVENT_FIELDS, "event", counts)
        _count_bets_unknown(
            event.get("bets") if isinstance(event, dict) else None, counts
        )
    return counts


def _record_unknown_keys(counts: Counter[str], *, book: str) -> None:
    """Publish unknown keys as a counter and one log line, never a failure."""
    if not counts:
        return
    for path, count in sorted(counts.items()):
        level, _, field = path.partition(".")
        metrics.inc(METRIC_UNKNOWN_KEYS, count, book=book, level=level, field=field)
    logger.info(
        "[%s] unknown wire keys (kept, not fatal): %s", book, dict(counts)
    )


def _drift_message(label: str, exc: ValidationError) -> str:
    first = exc.errors()[0]
    location = ".".join(str(part) for part in first.get("loc", ()))
    return f"{label} schema drift at {location or 'payload'}: {first.get('msg', 'invalid')}"


def _validate(model: type[BaseModel], payload: Any, *, book: str, label: str) -> Any:
    counts = unknown_key_counts(payload)
    _record_unknown_keys(counts, book=book)
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        message = _drift_message(label, exc)
        logger.warning("[%s] %s", book, message)
        raise ScrapeError(ScrapeKind.SCHEMA_DRIFT, message) from exc


def validate_response(payload: Any, *, book: str = "mdshop") -> NSoftResponse:
    """Validate one book's NSoft response envelope (MDShop or Admiralbet)."""
    return _validate(NSoftResponse, payload, book=book, label=f"{book} response")


# ---- Mozzartbet (SR4-3b) --------------------------------------------------
#
# Mozzartbet is a Playwright hybrid: the adapter reads the ``betting/matches``
# JSON envelope (``items`` + ``totalPages``) and one ``betting/match/{id}``
# response per event (``match.odds``).  The dated fixtures freeze the odds
# array (``bets``), so that is the row the allow-list below is proved against;
# the list-item shell itself has no capture yet and stays unmodelled, which is
# recorded in ``docs/WIRE_SCHEMAS.md``.


class MozzartGame(BaseModel):
    """One market group ("Konačan ishod", "Ukupno golova", ...).

    The three fields are required (but may be null): the dated captures always
    carry them, so a renamed ``id``/``name``/``shortName`` is drift rather than
    a row that quietly disappears.
    """

    model_config = MODEL_CONFIG

    id: int | str | None
    name: str | None
    shortName: str | None


class MozzartSubgame(BaseModel):
    """One pick inside a market group ("1", "X", "3+", "0-2", ...)."""

    model_config = MODEL_CONFIG

    name: str | None


class MozzartOdd(BaseModel):
    """One price row.

    ``value`` is null while a pick is suspended, and the live feed leaves the
    key out entirely for such a pick (measured 2026-11-08: 105 of one offer's
    518 rows omit it, with the same keys otherwise; SR4-10). ``game`` and
    ``subgame`` stay required, and a number stays a number: a string price is
    still schema drift. A renamed ``value`` is caught on the list page, where a
    page always carries priced rows.
    """

    model_config = MODEL_CONFIG

    game: MozzartGame | None
    subgame: MozzartSubgame | None
    value: float | None = None


class MozzartNamed(BaseModel):
    """A ``{"id", "name"}`` object of the per-event offer (team, competition, sport)."""

    model_config = MODEL_CONFIG

    id: int | None = None
    name: str | None = None


class MozzartOfferFilter(BaseModel):
    """The offer's echo of its own query; ``offerType`` is ``PRE_MATCH`` prematch."""

    model_config = MODEL_CONFIG

    offerType: str | None = None


class MozzartMatch(BaseModel):
    """The ``match`` object of the per-event offer.

    SR11-3: the whole-response capture of 2026-11-18
    (``tests/fixtures/event_offers/mozzartbet_prematch_offer.json``) carries the
    event shell next to ``odds``. The shell fields are typed but optional: the
    scan reads only ``odds`` here, so a missing shell never drops a scan, while a
    shell of the wrong type is drift. ``MozzartbetScraper.refresh_events``
    requires them present.
    """

    model_config = MODEL_CONFIG

    id: int | None = None
    startTime: int | None = None
    home: MozzartNamed | None = None
    visitor: MozzartNamed | None = None
    competition: MozzartNamed | None = None
    sport: MozzartNamed | None = None
    filter: MozzartOfferFilter | None = None
    odds: list[MozzartOdd] = Field(default_factory=list)


class MozzartOffer(BaseModel):
    """The ``POST /betting/match/{id}`` response; a per-event error has no match."""

    model_config = MODEL_CONFIG

    match: MozzartMatch | None = None


class MozzartMatchesPage(BaseModel):
    """The ``POST /betting/matches`` list envelope.

    ``items`` keeps the raw item dicts: the item shell (teams, kickoff,
    competition) has no dated capture, so it is deliberately not typed yet.
    """

    model_config = MODEL_CONFIG

    items: list[dict[str, Any]] = Field(default_factory=list)
    totalPages: int | None = None


_MOZZART_ODD_FIELDS = frozenset(MozzartOdd.model_fields)
_MOZZART_GAME_FIELDS = frozenset(MozzartGame.model_fields)
_MOZZART_SUBGAME_FIELDS = frozenset(MozzartSubgame.model_fields)
_MOZZART_OFFER_FIELDS = frozenset(MozzartOffer.model_fields)
_MOZZART_MATCH_FIELDS = frozenset(MozzartMatch.model_fields)
_MOZZART_PAGE_FIELDS = frozenset(MozzartMatchesPage.model_fields)

_MOZZART_ODDS_ADAPTER = TypeAdapter(list[MozzartOdd])


def _mozzart_page_carries_a_price(items: Any) -> bool:
    """Whether at least one list row carries a numeric ``value``.

    A missing ``value`` is a suspended pick (SR4-10), so one such row must not
    fail. If a whole list page (hundreds of rows) has no price at all, the price
    field was renamed or removed: that is schema drift for the book.
    """
    if not isinstance(items, list):
        return True
    rows = 0
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("odds"), list):
            continue
        for row in item["odds"]:
            if not isinstance(row, dict):
                continue
            rows += 1
            value = row.get("value")
            if isinstance(value, int | float) and not isinstance(value, bool):
                return True
    return rows == 0


def _count_mozzart_odds(rows: Any, counts: Counter[str]) -> None:
    """Count unknown keys in one odds array (levels ``odd``, ``game``, ``subgame``)."""
    if not isinstance(rows, list):
        return
    for row in rows:
        _count_unknown(row, _MOZZART_ODD_FIELDS, "odd", counts)
        if not isinstance(row, dict):
            continue
        _count_unknown(row.get("game"), _MOZZART_GAME_FIELDS, "game", counts)
        _count_unknown(row.get("subgame"), _MOZZART_SUBGAME_FIELDS, "subgame", counts)


def _drift(book: str, label: str, exc: ValidationError | ValueError) -> ScrapeError:
    if isinstance(exc, ValidationError):
        message = _drift_message(label, exc)
    else:
        message = f"{label}: {exc}"
    logger.warning("[%s] %s", book, message)
    metrics.inc("bh_schema_drift_total", 1, book=book)
    return ScrapeError(ScrapeKind.SCHEMA_DRIFT, message)


def validate_mozzart_odds(
    rows: Any, *, book: str = "mozzartbet"
) -> list[MozzartOdd]:
    """Validate one Mozzartbet odds array (the capture's ``bets``)."""
    counts: Counter[str] = Counter()
    _count_mozzart_odds(rows, counts)
    _record_unknown_keys(counts, book=book)
    try:
        return _MOZZART_ODDS_ADAPTER.validate_python(rows, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} odds", exc) from exc


def validate_mozzart_offer(payload: Any, *, book: str = "mozzartbet") -> MozzartOffer:
    """Validate the per-event ``{"match": {"odds": [...]}}`` response.

    A per-event error payload (``{"error": ...}``) validates with ``match`` set
    to ``None``: the event keeps its list odds rather than dropping the book.
    A drifted odds row is schema drift and does drop the book.
    """
    counts: Counter[str] = Counter()
    _count_unknown(payload, _MOZZART_OFFER_FIELDS, "root", counts)
    match = payload.get("match") if isinstance(payload, dict) else None
    _count_unknown(match, _MOZZART_MATCH_FIELDS, "match", counts)
    if isinstance(match, dict):
        _count_mozzart_odds(match.get("odds"), counts)
    _record_unknown_keys(counts, book=book)
    try:
        return MozzartOffer.model_validate(payload)
    except ValidationError as exc:
        raise _drift(book, f"{book} offer", exc) from exc


def validate_mozzart_page(
    payload: Any, *, book: str = "mozzartbet"
) -> MozzartMatchesPage:
    """Validate the ``betting/matches`` list envelope and each item's odds.

    The item shell (teams, kickoff, competition) is not modelled until a capture
    freezes it; its keys are therefore neither rejected nor counted.  An item
    that carries an ``odds`` array gets the same row schema as the offer.
    """
    counts: Counter[str] = Counter()
    _count_unknown(payload, _MOZZART_PAGE_FIELDS, "root", counts)
    items = payload.get("items") if isinstance(payload, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("odds"), list):
                _count_mozzart_odds(item["odds"], counts)
    if not _mozzart_page_carries_a_price(items):
        raise _drift(
            book, f"{book} matches page", ValueError("no odds row carries a value")
        )
    _record_unknown_keys(counts, book=book)
    try:
        page = MozzartMatchesPage.model_validate(payload)
        for item in page.items:
            odds = item.get("odds")
            if isinstance(odds, list):
                _MOZZART_ODDS_ADAPTER.validate_python(odds, strict=True)
        return page
    except ValidationError as exc:
        raise _drift(book, f"{book} matches page", exc) from exc


# ---- Mozzart.ba portal API (SR12-6) ---------------------------------------
#
# The Bosnian Mozzart portal (www.mozzart.ba) serves the same book as
# www.mozzartbet.ba over an unauthenticated JSON API, so the mozzartbet
# adapter reads it there (SR12-6: every shared fixture carries the same
# numeric event id and a close-in-time A/B found identical odds; the dated
# captures are under ``tests/fixtures/mozzart_ba/``).  Three shapes are
# frozen: the ``betOffer2`` fixture page, the ``getAllGames`` catalog and one
# ``getBettingOdds`` batch.  The portal's price row is a *string* decimal
# (``"1.38"``), which is this feed's frozen convention rather than drift; the
# adapter floats it exactly where the platform's own parser always did.


class MozzartBaParticipant(BaseModel):
    """One team of a fixture row."""

    model_config = MODEL_CONFIG

    id: int | None = None
    name: str | None = None
    shortName: str | None = None
    description: str | None = None


class MozzartBaCompetition(BaseModel):
    """The league block of a fixture row; display metadata stays raw."""

    model_config = MODEL_CONFIG

    id: int | None = None
    name: str | None = None
    shortName: str | None = None
    priority: int | None = None
    priorityByGroupation: dict[str, Any] | None = None
    sport: dict[str, Any] | None = None
    country: dict[str, Any] | None = None


class MozzartBaMatch(BaseModel):
    """One ``betOffer2`` fixture row (no odds on this row: odds are batched).

    ``mainMatch`` is the portal's own ``"YES"``/``"NO"`` marker and
    ``specialType`` its promo grouping; the adapter reads ``id``,
    ``startTime``, ``participants`` and ``competition`` only.
    """

    model_config = MODEL_CONFIG

    id: int
    startTime: int | None = None
    matchNumber: int | str | None = None
    oddsCount: int | None = None
    countKodds: int | None = None
    competition_name_bs: str | None = None
    mainMatch: str | None = None
    specialType: int | str | None = None
    participants: list[MozzartBaParticipant] = Field(default_factory=list)
    competition: MozzartBaCompetition | None = None
    gameCounts: dict[str, Any] | None = None


class MozzartBaListPage(BaseModel):
    """The ``betOffer2`` envelope; ``total`` bounds the offset walk.

    The match dicts are kept raw (the ``MbetResponse`` pattern): the typed
    ``MozzartBaMatch`` check runs per row inside the validator, while the
    adapter's parse keeps working on plain dicts. ``total`` and ``matches``
    are required: a renamed key is drift instead of a plausible empty page.
    """

    model_config = MODEL_CONFIG

    total: int
    matches: list[dict[str, Any]]


class MozzartBaGameGroup(BaseModel):
    """One catalog group; ids are hex strings here.

    The header/priority lists are the portal's own display metadata, frozen
    with the 2026-11-21 capture; the adapter reads only ``name`` and
    ``subgameIds``.
    """

    model_config = MODEL_CONFIG

    id: str
    name: str | None = None
    subgameIds: list[int] = Field(default_factory=list)
    prioritySubgameIds: list[Any] = Field(default_factory=list)
    priorityHeaders: list[Any] = Field(default_factory=list)
    regularHeaders: list[Any] = Field(default_factory=list)


class MozzartBaOdd(BaseModel):
    """One ``getBettingOdds`` price cell.

    ``value`` is the portal's string decimal (a number stays acceptable);
    ``winStatus`` decides whether the pick is offered at all, and ``subGame``
    carries the label metadata the adapter reads.
    """

    model_config = MODEL_CONFIG

    value: str | int | float | None = None
    winStatus: str | None = None
    specialOddValue: str | int | float | None = None
    id: int | None = None
    matchId: int | None = None
    subGame: dict[str, Any] | None = None


class MozzartBaOddsRow(BaseModel):
    """One match of a ``getBettingOdds`` batch, keyed by subgame id.

    A requested subgame the portal does not currently price arrives as a
    ``null`` cell (the batch form of the platform's suspended pick, SR4-10):
    legitimate, and skipped by the adapter's synthesis. The 50-match batches
    also echo the fixture's ``gameCounts`` per row; the adapter ignores it.
    ``id`` and ``kodds`` are required: a renamed key is drift instead of a
    row that quietly carries no prices.
    """

    model_config = MODEL_CONFIG

    id: int
    gameCounts: dict[str, Any] | None = None
    kodds: dict[str, MozzartBaOdd | None]


_MOZZART_BA_LIST_FIELDS = frozenset(MozzartBaListPage.model_fields)
_MOZZART_BA_MATCH_FIELDS = frozenset(MozzartBaMatch.model_fields)
_MOZZART_BA_PARTICIPANT_FIELDS = frozenset(MozzartBaParticipant.model_fields)
_MOZZART_BA_ODD_FIELDS = frozenset(MozzartBaOdd.model_fields)
_MOZZART_BA_ROW_FIELDS = frozenset(MozzartBaOddsRow.model_fields)
_MOZZART_BA_GAME_GROUP_FIELDS = frozenset(MozzartBaGameGroup.model_fields)

_MOZZART_BA_CATALOG_ADAPTER = TypeAdapter(dict[str, list[MozzartBaGameGroup]])
_MOZZART_BA_ODDS_ADAPTER = TypeAdapter(list[MozzartBaOddsRow])


def _count_mozzart_ba_matches(matches: Any, counts: Counter[str]) -> None:
    if not isinstance(matches, list):
        return
    for match in matches:
        _count_unknown(match, _MOZZART_BA_MATCH_FIELDS, "match", counts)
        if not isinstance(match, dict):
            continue
        participants = match.get("participants")
        if isinstance(participants, list):
            for participant in participants:
                _count_unknown(participant, _MOZZART_BA_PARTICIPANT_FIELDS, "participant", counts)


def validate_mozzart_ba_list(
    payload: Any, *, book: str = "mozzartbet"
) -> MozzartBaListPage:
    """Validate one ``betOffer2`` page (SR12-6).

    ``total`` must be an ``int >= 0``: it bounds the offset walk, so a renamed
    or missing total is drift instead of a walk that never knows it stopped
    short (SR11-7). Every match row is typed through ``MozzartBaMatch`` (a
    renamed ``id``/``startTime``/``participants`` is drift, not a row that
    quietly disappears); the returned page keeps the rows as raw dicts for the
    adapter's parse.
    """
    counts: Counter[str] = Counter()
    _count_unknown(payload, _MOZZART_BA_LIST_FIELDS, "root", counts)
    matches = payload.get("matches") if isinstance(payload, dict) else None
    _count_mozzart_ba_matches(matches, counts)
    _record_unknown_keys(counts, book=book)
    try:
        page = MozzartBaListPage.model_validate(payload)
        for match in page.matches:
            MozzartBaMatch.model_validate(match)
    except ValidationError as exc:
        raise _drift(book, f"{book} betOffer2 page", exc) from exc
    if page.total < 0:
        raise _drift(book, f"{book} betOffer2 page", ValueError("negative total"))
    return page


def validate_mozzart_ba_catalog(
    payload: Any, *, book: str = "mozzartbet"
) -> dict[str, list[dict[str, Any]]]:
    """Validate the ``getAllGames`` catalog: sport-id keys to group lists.

    The typed check alarms on a renamed ``id``/``name``/``subgameIds``; the
    returned catalog keeps the groups as raw dicts for the adapter's
    family resolver.
    """
    counts: Counter[str] = Counter()
    if isinstance(payload, dict):
        for groups in payload.values():
            if isinstance(groups, list):
                for group in groups:
                    _count_unknown(group, _MOZZART_BA_GAME_GROUP_FIELDS, "gamegroup", counts)
    _record_unknown_keys(counts, book=book)
    try:
        _MOZZART_BA_CATALOG_ADAPTER.validate_python(payload, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} getAllGames catalog", exc) from exc
    return payload if isinstance(payload, dict) else {}


def validate_mozzart_ba_odds(
    payload: Any, *, book: str = "mozzartbet"
) -> list[dict[str, Any]]:
    """Validate one ``getBettingOdds`` batch.

    An empty list is legitimate (the batch's matches are all unofferable), so
    the batch carries no price guard; the adapter reports a batch that returns
    fewer rows than it asked for through its scrape note. The typed check
    alarms on a renamed row/odd key; the returned rows stay raw dicts.
    """
    counts: Counter[str] = Counter()
    if isinstance(payload, list):
        for row in payload:
            _count_unknown(row, _MOZZART_BA_ROW_FIELDS, "oddsrow", counts)
            if not isinstance(row, dict):
                continue
            kodds = row.get("kodds")
            if isinstance(kodds, dict):
                for odd in kodds.values():
                    _count_unknown(odd, _MOZZART_BA_ODD_FIELDS, "baodd", counts)
    _record_unknown_keys(counts, book=book)
    try:
        _MOZZART_BA_ODDS_ADAPTER.validate_python(payload, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} getBettingOdds batch", exc) from exc
    return payload if isinstance(payload, list) else []


# ---- Betole (SR4-3d) ------------------------------------------------------
#
# Betole is plain HTTP on the ExeFeed platform.  Its "price row" is not an
# object with a price field but a ``{pick_code: price}`` map, and the two
# endpoints wrap that map differently: the desk listing is
# ``{"esMatches": [event, ...]}`` (each event carries ``odds``) and the batched
# full offer is a list of ``{"id": ..., "odds": {...}}`` rows.  The dated
# fixture freezes one event's odds map, so that is what the map schema is
# proved against; the desk event shell has no capture yet and stays unmodelled.


class BetoleDeskPage(BaseModel):
    """The desk listing envelope; the event dicts are kept raw.

    ``esMatches`` is required: a renamed envelope key must fail the schema
    instead of reading as an empty (and therefore plausible) page.
    """

    model_config = MODEL_CONFIG

    esMatches: list[dict[str, Any]]


class BetoleOfferRow(BaseModel):
    """One row of the batched full-offer response."""

    model_config = MODEL_CONFIG

    id: int | str
    odds: dict[str, float | None]


_BETOLE_DESK_FIELDS = frozenset(BetoleDeskPage.model_fields)
_BETOLE_OFFER_ROW_FIELDS = frozenset(BetoleOfferRow.model_fields)

_BETOLE_ODDS_ADAPTER = TypeAdapter(dict[str, float | None])
_BETOLE_OFFERS_ADAPTER = TypeAdapter(list[BetoleOfferRow])


def validate_betole_offer_map(
    odds: Any, *, book: str = "betole"
) -> dict[str, float | None]:
    """Validate one event's ``{pick_code: price}`` map (the fixture's ``bets``).

    The keys are pick codes, not field names, so they are data rather than an
    allow-list: every code the feed serves is accepted and the parser decides
    which ones it can price.  The values are the pricing surface, so they must
    already be numbers (a string or a boolean price is drift).
    """
    try:
        return _BETOLE_ODDS_ADAPTER.validate_python(odds, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} odds", exc) from exc


def validate_betole_desk(payload: Any, *, book: str = "betole") -> BetoleDeskPage:
    """Validate the desk listing envelope and every event's odds map.

    The desk *event* shell (teams, kickoff, live flags) has no dated capture, so
    it is deliberately not modelled: its keys are neither rejected nor counted.
    A renamed team field still drops that event silently; SR4-4/SR5-1 own the
    structural drift alarm.
    """
    counts: Counter[str] = Counter()
    _count_unknown(payload, _BETOLE_DESK_FIELDS, "root", counts)
    _record_unknown_keys(counts, book=book)
    try:
        page = BetoleDeskPage.model_validate(payload)
        for event in page.esMatches:
            odds = event.get("odds")
            if odds is not None:
                _BETOLE_ODDS_ADAPTER.validate_python(odds, strict=True)
        return page
    except ValidationError as exc:
        raise _drift(book, f"{book} desk page", exc) from exc


def validate_betole_offers(
    payload: Any, *, book: str = "betole"
) -> list[BetoleOfferRow]:
    """Validate the batched full-offer response (a list of ``id``/``odds`` rows)."""
    counts: Counter[str] = Counter()
    if isinstance(payload, list):
        for row in payload:
            _count_unknown(row, _BETOLE_OFFER_ROW_FIELDS, "row", counts)
    _record_unknown_keys(counts, book=book)
    try:
        return _BETOLE_OFFERS_ADAPTER.validate_python(payload, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} offers", exc) from exc


# ---- MBet (SR4-3e) --------------------------------------------------------
#
# MBet is plain HTTP on the Alea platform.  The envelope is
# ``{"events": [...]}`` and an event's ``odds`` is a map whose keys are
# oddtype keys (data, like Betole's pick codes) and whose values are either the
# entry object below or a bare number.  The dated fixtures freeze one event's
# odds map, so that is what the entry schema is proved against; the event shell
# has no capture yet and stays unmodelled.


class MbetOdd(BaseModel):
    """One priced oddtype entry.

    The capture writes all five fields for every key (values may be null), so
    they are required: a renamed ``value`` or status field is drift instead of
    an odd the parser silently reads as suspended.
    """

    model_config = MODEL_CONFIG

    value: float | None
    market_key: str | None
    oddtype_key: str | None
    market_status: str | None
    oddtype_status: int | None


class MbetResponse(BaseModel):
    """The ``events_cached`` envelope; the event dicts are kept raw."""

    model_config = MODEL_CONFIG

    events: list[dict[str, Any]]


_MBET_RESPONSE_FIELDS = frozenset(MbetResponse.model_fields)
_MBET_ODD_FIELDS = frozenset(MbetOdd.model_fields)

_MBET_ODDS_ADAPTER: TypeAdapter[dict[str, MbetOdd | float | None]] = TypeAdapter(
    dict[str, MbetOdd | float | None]
)
_MBET_ODD_ADAPTER: TypeAdapter[MbetOdd | float | None] = TypeAdapter(
    MbetOdd | float | None
)


def _count_mbet_odds(odds: Any, counts: Counter[str]) -> None:
    """Count unknown keys in one odds map; keys themselves are oddtype data."""
    if not isinstance(odds, dict):
        return
    for entry in odds.values():
        _count_unknown(entry, _MBET_ODD_FIELDS, "odd", counts)


def validate_mbet_odds(
    odds: Any, *, book: str = "mbet"
) -> dict[str, MbetOdd | float | None]:
    """Validate one event's ``odds`` map (the fixture's ``bets``).

    The keys are oddtype keys, not field names, so they are data: every key is
    accepted and the parser decides which ones it can price.  A value may be
    the entry object or a bare number; a string price is rejected.
    """
    counts: Counter[str] = Counter()
    _count_mbet_odds(odds, counts)
    _record_unknown_keys(counts, book=book)
    try:
        return _MBET_ODDS_ADAPTER.validate_python(odds, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} odds", exc) from exc


def validate_mbet_response(payload: Any, *, book: str = "mbet") -> MbetResponse:
    """Validate the ``events_cached`` envelope and every event's odds map.

    The event shell (sport id, competitors, kickoff, tournament) has no dated
    capture and stays unmodelled: its keys are neither rejected nor counted, so
    a renamed team field still drops that event silently (SR4-4/SR5-1 close it).
    """
    counts: Counter[str] = Counter()
    _count_unknown(payload, _MBET_RESPONSE_FIELDS, "root", counts)
    events = payload.get("events") if isinstance(payload, dict) else None
    if isinstance(events, list):
        for event in events:
            if isinstance(event, dict):
                _count_mbet_odds(event.get("odds"), counts)
    _record_unknown_keys(counts, book=book)
    try:
        response = MbetResponse.model_validate(payload)
        for event in response.events:
            odds = event.get("odds")
            if isinstance(odds, dict):
                for entry in odds.values():
                    _MBET_ODD_ADAPTER.validate_python(entry, strict=True)
        return response
    except ValidationError as exc:
        raise _drift(book, f"{book} events page", exc) from exc


# ---- SportPlus (SR4-3f) ---------------------------------------------------
#
# SportPlus is plain HTTP.  The dated fixtures freeze one match's ``markets[]``
# array: each block has ``id``, ``name`` and an ``odds`` list of
# ``{"alias", "value"}`` rows.  The prematch envelope is ``{"matches": [...]}``
# (sometimes double-serialised as a JSON string) and the live one is
# ``{"sports": [{"name": ..., "matches": [...]}]}``; the match shells have no
# capture yet and stay unmodelled.


class SportplusOdd(BaseModel):
    """One ``{"alias", "value"}`` price row."""

    model_config = MODEL_CONFIG

    alias: str | None
    value: float | None


class SportplusMarket(BaseModel):
    """One market block.  ``odds`` is required but nullable: the parser already
    treats a block with no odds as empty, while a renamed ``odds`` key is drift.
    """

    model_config = MODEL_CONFIG

    id: int | str | None
    name: str | None
    odds: list[SportplusOdd] | None


class SportplusPrematchPage(BaseModel):
    """The prematch offer envelope; the match dicts are kept raw."""

    model_config = MODEL_CONFIG

    matches: list[dict[str, Any]]


class SportplusLivePage(BaseModel):
    """The live offer envelope; the sport and match dicts are kept raw.

    ``date`` is carried by the feed but never read, so it is declared without a
    type claim (``Any``) purely to keep it out of the unknown-key telemetry.
    """

    model_config = MODEL_CONFIG

    sports: list[dict[str, Any]]
    date: Any = None


_SPORTPLUS_MARKET_FIELDS = frozenset(SportplusMarket.model_fields)
_SPORTPLUS_ODD_FIELDS = frozenset(SportplusOdd.model_fields)
_SPORTPLUS_PREMATCH_FIELDS = frozenset(SportplusPrematchPage.model_fields)
_SPORTPLUS_LIVE_FIELDS = frozenset(SportplusLivePage.model_fields)

_SPORTPLUS_MARKETS_ADAPTER = TypeAdapter(list[SportplusMarket])


def _count_sportplus_markets(markets: Any, counts: Counter[str]) -> None:
    """Count unknown keys in a ``markets[]`` array (levels ``market``, ``odd``)."""
    if not isinstance(markets, list):
        return
    for market in markets:
        _count_unknown(market, _SPORTPLUS_MARKET_FIELDS, "market", counts)
        if not isinstance(market, dict):
            continue
        odds = market.get("odds")
        if isinstance(odds, list):
            for odd in odds:
                _count_unknown(odd, _SPORTPLUS_ODD_FIELDS, "odd", counts)


def _check_sportplus_markets(markets: Any, *, book: str, label: str) -> None:
    """Validate a ``markets[]`` array; the caller has already counted keys."""
    try:
        _SPORTPLUS_MARKETS_ADAPTER.validate_python(markets, strict=True)
    except ValidationError as exc:
        raise _drift(book, label, exc) from exc


def validate_sportplus_markets(
    markets: Any, *, book: str = "sportplus"
) -> list[SportplusMarket]:
    """Validate one match's ``markets[]`` array (the fixtures' ``bets``)."""
    counts: Counter[str] = Counter()
    _count_sportplus_markets(markets, counts)
    _record_unknown_keys(counts, book=book)
    try:
        return _SPORTPLUS_MARKETS_ADAPTER.validate_python(markets, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} markets", exc) from exc


def validate_sportplus_prematch(
    payload: Any, *, book: str = "sportplus"
) -> SportplusPrematchPage:
    """Validate the prematch ``{"matches": [...]}`` envelope and every market."""
    counts: Counter[str] = Counter()
    _count_unknown(payload, _SPORTPLUS_PREMATCH_FIELDS, "root", counts)
    matches = payload.get("matches") if isinstance(payload, dict) else None
    if isinstance(matches, list):
        for match in matches:
            if isinstance(match, dict):
                _count_sportplus_markets(match.get("markets"), counts)
    _record_unknown_keys(counts, book=book)
    try:
        page = SportplusPrematchPage.model_validate(payload)
    except ValidationError as exc:
        raise _drift(book, f"{book} prematch page", exc) from exc
    for match in page.matches:
        _check_sportplus_markets(
            match.get("markets"), book=book, label=f"{book} markets"
        )
    return page


def validate_sportplus_live(
    payload: Any, *, book: str = "sportplus"
) -> SportplusLivePage:
    """Validate the live ``{"sports": [...]}`` envelope and every market."""
    counts: Counter[str] = Counter()
    _count_unknown(payload, _SPORTPLUS_LIVE_FIELDS, "root", counts)
    sports = payload.get("sports") if isinstance(payload, dict) else None
    if isinstance(sports, list):
        for sport in sports:
            matches = sport.get("matches") if isinstance(sport, dict) else None
            if isinstance(matches, list):
                for match in matches:
                    if isinstance(match, dict):
                        _count_sportplus_markets(match.get("markets"), counts)
    _record_unknown_keys(counts, book=book)
    try:
        page = SportplusLivePage.model_validate(payload)
    except ValidationError as exc:
        raise _drift(book, f"{book} live page", exc) from exc
    for sport in page.sports:
        matches = sport.get("matches")
        if not isinstance(matches, list):
            continue
        for match in matches:
            if isinstance(match, dict):
                _check_sportplus_markets(
                    match.get("markets"), book=book, label=f"{book} markets"
                )
    return page


# ---- Premier Kladionica (SR4-3h) -----------------------------------------
#
# PrSync answers with ``[sections]`` where every section is a list of rows and a
# column's meaning is its index.  The dated fixtures freeze two of those
# tables: the dogTipK odds rows (``bets``) and the setTip/setTipVar/setTipTip
# definition rows (``lookup``).  "Unknown keys" has no per-field meaning here,
# so the counter reports *unknown sections* (slots past the fifteen the parser
# documents) instead.

_PREMIER_ODD_COLUMNS = (
    "dog_id",
    "grupa_tip_id",
    "set_tip_id",
    "var_id",
    "tip_id",
    "koef",
    "na_pon",
    "dobitni",
    "koef1",
)


class PremierOddRow(BaseModel):
    """One dogTipK odds row; ``koef`` (column 5) is the price."""

    model_config = MODEL_CONFIG

    dog_id: int
    grupa_tip_id: int
    set_tip_id: int
    var_id: int
    tip_id: int
    koef: float
    na_pon: int | str
    dobitni: str | int | None
    koef1: str | int | None

    @model_validator(mode="before")
    @classmethod
    def _from_columns(cls, value: Any) -> Any:
        if not isinstance(value, list):
            raise ValueError("odds row must be a list of columns")
        if len(value) < len(_PREMIER_ODD_COLUMNS):
            raise ValueError(
                f"odds row has {len(value)} columns, expected at least "
                f"{len(_PREMIER_ODD_COLUMNS)}"
            )
        return dict(zip(_PREMIER_ODD_COLUMNS, value, strict=False))


class PremierSetTip(BaseModel):
    """One setTip row: ``[sport, setTipID, name, ...]``."""

    model_config = MODEL_CONFIG

    sport_id: int
    set_tip_id: int
    name: str

    @model_validator(mode="before")
    @classmethod
    def _from_columns(cls, value: Any) -> Any:
        if not isinstance(value, list):
            raise ValueError("setTip row must be a list of columns")
        if len(value) < 3:
            raise ValueError(f"setTip row has {len(value)} columns, expected at least 3")
        return dict(zip(("sport_id", "set_tip_id", "name"), value, strict=False))


class PremierSetTipVar(BaseModel):
    """One setTipVar row; the line specifier is column 9."""

    model_config = MODEL_CONFIG

    sport_id: int
    set_tip_id: int
    var_id: int
    line: str | None

    @model_validator(mode="before")
    @classmethod
    def _from_columns(cls, value: Any) -> Any:
        if not isinstance(value, list):
            raise ValueError("setTipVar row must be a list of columns")
        if len(value) < 10:
            raise ValueError(
                f"setTipVar row has {len(value)} columns, expected at least 10"
            )
        return {
            "sport_id": value[0],
            "set_tip_id": value[1],
            "var_id": value[2],
            "line": value[9],
        }


class PremierSetTipTip(BaseModel):
    """One setTipTip row; the outcome code is column 4."""

    model_config = MODEL_CONFIG

    sport_id: int
    set_tip_id: int
    tip_id: int
    code: str | None

    @model_validator(mode="before")
    @classmethod
    def _from_columns(cls, value: Any) -> Any:
        if not isinstance(value, list):
            raise ValueError("setTipTip row must be a list of columns")
        if len(value) < 5:
            raise ValueError(
                f"setTipTip row has {len(value)} columns, expected at least 5"
            )
        return {
            "sport_id": value[0],
            "set_tip_id": value[1],
            "tip_id": value[2],
            "code": value[4],
        }


PREMIER_SECTION_COUNT = 15

_PREMIER_ODDS_ADAPTER = TypeAdapter(list[PremierOddRow])
_PREMIER_SET_TIP_ADAPTER = TypeAdapter(list[PremierSetTip])
_PREMIER_SET_TIP_VAR_ADAPTER = TypeAdapter(list[PremierSetTipVar])
_PREMIER_SET_TIP_TIP_ADAPTER = TypeAdapter(list[PremierSetTipTip])


def _premier_odds_shape(row: Any) -> bool:
    """Whether a delta row has the dogTipK odds shape (SR4-13).

    The delta response is positional but its empty sections are omitted, so a
    section index cannot identify the odds table. Shape does: a dogTipK row has
    the event/set ids in columns 0/2/3/4, the price in column 5, and the result
    columns 7/8 numeric. The other tables in the envelope fail at least one of
    those: execRes is 5 columns, dogVar carries strings in columns 6-10, and
    dogLiveScore has no price.
    """
    if not isinstance(row, list) or len(row) < len(_PREMIER_ODD_COLUMNS):
        return False
    if not all(isinstance(row[index], int) for index in (0, 2, 3, 4)):
        return False
    if isinstance(row[5], bool) or not isinstance(row[5], int | float):
        return False
    return isinstance(row[7], int | float) and not isinstance(row[7], bool)


def validate_premier_odds(
    rows: Any, *, book: str = "premier_kladionica"
) -> list[PremierOddRow]:
    """Validate one event's dogTipK rows (the fixtures' ``bets``)."""
    try:
        return _PREMIER_ODDS_ADAPTER.validate_python(rows, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} odds rows", exc) from exc


def validate_premier_lookup(
    set_tip: Any,
    set_tip_var: Any,
    set_tip_tip: Any,
    *,
    book: str = "premier_kladionica",
) -> tuple[list[PremierSetTip], list[PremierSetTipVar], list[PremierSetTipTip]]:
    """Validate the three definition tables (the fixtures' ``lookup``)."""
    try:
        return (
            _PREMIER_SET_TIP_ADAPTER.validate_python(set_tip, strict=True),
            _PREMIER_SET_TIP_VAR_ADAPTER.validate_python(set_tip_var, strict=True),
            _PREMIER_SET_TIP_TIP_ADAPTER.validate_python(set_tip_tip, strict=True),
        )
    except ValidationError as exc:
        raise _drift(book, f"{book} lookup rows", exc) from exc


def validate_premier_sync(
    payload: Any, *, kind: str, book: str = "premier_kladionica"
) -> list:
    """Validate one PrSync response and return its raw ``sections`` list.

    ``kind`` is ``"full"`` (definitions + events) or ``"delta"`` (the changed
    tables).  Only capture-backed tables are typed: the setTip/setTipVar/setTipTip
    rows on a full sync, and the odds sections on a delta.  A delta is
    positional but its empty sections are omitted, so the odds table is found
    by row shape rather than by index (SR4-13): every section that contains a
    dogTipK-shaped row is validated in full, so a truncated or mistyped odds row
    in it still drifts.  The execRes, dogVar, dogLiveScore and scalar sections
    have no dated capture and stay unmodelled, like the full-sync event tables.
    """
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], list):
        raise ScrapeError(
            ScrapeKind.SCHEMA_DRIFT,
            f"{book} sync response is not [[sections]]",
        )
    sections = payload[0]
    if kind == "full" and len(sections) < 10:
        raise ScrapeError(
            ScrapeKind.SCHEMA_DRIFT,
            f"{book} full sync has {len(sections)} sections, expected at least 10",
        )
    counts: Counter[str] = Counter()
    for index in range(PREMIER_SECTION_COUNT, len(sections)):
        counts[f"section.{index}"] += 1
    _record_unknown_keys(counts, book=book)
    try:
        for index, rows in enumerate(sections):
            if rows is None:
                continue
            if not isinstance(rows, list):
                raise ValueError(f"section {index} is not a list of rows")
            if kind == "full":
                premier_adapters: dict[int, TypeAdapter[Any]] = {
                    7: _PREMIER_SET_TIP_ADAPTER,
                    8: _PREMIER_SET_TIP_VAR_ADAPTER,
                    9: _PREMIER_SET_TIP_TIP_ADAPTER,
                }
                adapter = premier_adapters.get(index)
                if adapter is not None:
                    adapter.validate_python(rows, strict=True)
            elif any(_premier_odds_shape(row) for row in rows):
                # SR4-13: the delta has several tables and omits empty sections,
                # so identify the odds table by shape and validate all of it.
                # One malformed row in a recognised odds section still drifts.
                _PREMIER_ODDS_ADAPTER.validate_python(rows, strict=True)
    except (ValidationError, ValueError) as exc:
        raise _drift(book, f"{book} {kind} sync", exc) from exc
    return sections


# ---- WWIN (SR4-3i) --------------------------------------------------------
#
# WWIN is a Playwright hybrid.  Its dated fixtures freeze the ``bets[]`` array
# the parser reads (``idBt``, ``spec`` and ``odds``), not the event shell around
# it, and the same bet row arrives in two envelopes: prematch events
# (``{"p": [...]}`` / ``{"events": [...]}``) and live ``headerBets``
# (``{"bets": [{"<eventId>": bet}]}``).  The event shell (teams, kickoff,
# competition) has no dated capture and stays unmodelled, like Mozzartbet's
# list item.


class WwinOdd(BaseModel):
    """One price row. ``va`` is required and must already be a number."""

    model_config = MODEL_CONFIG

    t: str
    va: float
    isv: int | None = None


class WwinBet(BaseModel):
    """One market block. ``idBt`` and ``spec`` identify the market and line."""

    model_config = MODEL_CONFIG

    idBt: int
    spec: str
    odds: list[WwinOdd] = Field(default_factory=list)


class WwinEventsPage(BaseModel):
    """A prematch or live events page; the event dicts are kept raw.

    The parser accepts both ``p`` and ``events`` for prematch and only
    ``events`` for live, so both keys are optional here and the validator
    requires the right one per mode.
    """

    model_config = MODEL_CONFIG

    p: list[dict[str, Any]] | None = None
    events: list[dict[str, Any]] | None = None


class WwinHeaderBetsPage(BaseModel):
    """The live ``headerBets`` envelope: one bet per (event, market) pair."""

    model_config = MODEL_CONFIG

    bets: list[dict[str, WwinBet]]


_WWIN_ODD_FIELDS = frozenset(WwinOdd.model_fields)
_WWIN_BET_FIELDS = frozenset(WwinBet.model_fields)
_WWIN_EVENTS_PAGE_FIELDS = frozenset({"p", "events", "categories"})
_WWIN_LIVE_PAGE_FIELDS = frozenset({"events", "categories"})
_WWIN_HEADER_BETS_FIELDS = frozenset(WwinHeaderBetsPage.model_fields)

_WWIN_BETS_ADAPTER = TypeAdapter(list[WwinBet])
_WWIN_BET_ADAPTER = TypeAdapter(WwinBet)


def _count_wwin_bets(bets: Any, counts: Counter[str]) -> None:
    """Count unknown keys in one ``bets`` array (levels ``bet`` and ``odd``)."""
    if not isinstance(bets, list):
        return
    for bet in bets:
        _count_unknown(bet, _WWIN_BET_FIELDS, "bet", counts)
        odds = bet.get("odds") if isinstance(bet, dict) else None
        if isinstance(odds, list):
            for odd in odds:
                _count_unknown(odd, _WWIN_ODD_FIELDS, "odd", counts)


def validate_wwin_bets(bets: Any, *, book: str = "wwin") -> list[WwinBet]:
    """Validate one event's ``bets[]`` array (the fixtures' ``bets``)."""
    counts: Counter[str] = Counter()
    _count_wwin_bets(bets, counts)
    _record_unknown_keys(counts, book=book)
    try:
        return _WWIN_BETS_ADAPTER.validate_python(bets, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} bets", exc) from exc


def validate_wwin_events(
    payload: Any, *, live: bool = False, book: str = "wwin"
) -> list[dict[str, Any]]:
    """Validate an events page and every event's ``bets`` array.

    Prematch answers ``{"p": [...]}`` (historically also ``{"events": [...]}``)
    and live answers ``{"events": [...]}``.  A missing page key, a non-list
    page, a non-dict event or a drifted bet row is schema drift, so the book
    drops out instead of reading a renamed envelope as an empty page.
    """
    if not isinstance(payload, dict):
        raise ScrapeError(
            ScrapeKind.SCHEMA_DRIFT, f"{book} events response is not an object"
        )
    if live:
        events = payload.get("events")
        allowed = _WWIN_LIVE_PAGE_FIELDS
    else:
        events = payload["p"] if "p" in payload else payload.get("events")
        allowed = _WWIN_EVENTS_PAGE_FIELDS
    if not isinstance(events, list):
        raise ScrapeError(
            ScrapeKind.SCHEMA_DRIFT,
            f"{book} events response has no {'events' if live else 'p/events'} list",
        )
    counts: Counter[str] = Counter()
    _count_unknown(payload, allowed, "root", counts)
    for event in events:
        if not isinstance(event, dict):
            raise ScrapeError(
                ScrapeKind.SCHEMA_DRIFT,
                f"{book} events response holds a non-object event",
            )
        _count_wwin_bets(event.get("bets"), counts)
    _record_unknown_keys(counts, book=book)
    try:
        for event in events:
            _WWIN_BETS_ADAPTER.validate_python(event.get("bets", []), strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} events", exc) from exc
    return events


def validate_wwin_header_bets(
    payload: Any, *, book: str = "wwin"
) -> list[dict[str, Any]]:
    """Validate the live ``headerBets`` envelope and every bet row.

    Each item maps one event id to one bet.  The id is data, not a field name,
    so only the bet row is typed and counted.  The raw rows are returned so the
    adapter keeps reading the same dicts it always did.
    """
    if not isinstance(payload, dict):
        raise ScrapeError(
            ScrapeKind.SCHEMA_DRIFT, f"{book} headerBets response is not an object"
        )
    rows = payload.get("bets")
    if not isinstance(rows, list):
        raise ScrapeError(
            ScrapeKind.SCHEMA_DRIFT, f"{book} headerBets response has no bets list"
        )
    counts: Counter[str] = Counter()
    _count_unknown(payload, _WWIN_HEADER_BETS_FIELDS, "root", counts)
    for item in rows:
        if not isinstance(item, dict):
            raise ScrapeError(
                ScrapeKind.SCHEMA_DRIFT, f"{book} headerBets item is not an object"
            )
        for bet in item.values():
            _count_wwin_bets([bet], counts)
    _record_unknown_keys(counts, book=book)
    try:
        page = WwinHeaderBetsPage.model_validate(payload)
        for item in page.bets:
            for bet in item.values():
                _WWIN_BET_ADAPTER.validate_python(bet, strict=True)
        return rows
    except ValidationError as exc:
        raise _drift(book, f"{book} headerBets", exc) from exc


# ---- MaxBet (SR4-3j) ------------------------------------------------------
#
# MaxBet (Singular sportsbook) is plain HTTP.  Its dated fixtures freeze one
# match's ``odds[]`` array — a market block is ``id``/``name``/``specifiers``/
# ``outcomes`` and an outcome is ``outcome``/``outcomeId``/``status``/
# ``oddValue``/``marketAvailableForBetting``.  The event shell (teams, kickoff,
# league, external ids) has no dated capture and stays unmodelled.


class MaxbetSpecifiers(BaseModel):
    """A market's line specifiers; ``total``/``hcp`` are strings in the feed."""

    model_config = MODEL_CONFIG

    total: str | None = None
    hcp: str | None = None


class MaxbetOutcome(BaseModel):
    """One price row. ``oddValue`` is nullable but the key must be present.

    ``outcomeId`` names the outcome *type* (``1001`` = home win); ``id`` is this
    row's own id and is what ``?outcome=<id>`` needs to prefill the slip. The
    list feed carries both; a capture that trims ``id`` cannot fill a ticket.
    """

    model_config = MODEL_CONFIG

    outcome: str
    outcomeId: str
    id: int | None = None
    status: int
    oddValue: float | None
    marketAvailableForBetting: bool | None


class MaxbetMarket(BaseModel):
    """One odd type of a match; ``specifiers`` is absent on line-less markets."""

    model_config = MODEL_CONFIG

    id: int
    name: str
    specifiers: MaxbetSpecifiers | None = None
    outcomes: list[MaxbetOutcome] = Field(default_factory=list)


_MAXBET_MARKET_FIELDS = frozenset(MaxbetMarket.model_fields)
_MAXBET_SPECIFIER_FIELDS = frozenset(MaxbetSpecifiers.model_fields)
_MAXBET_OUTCOME_FIELDS = frozenset(MaxbetOutcome.model_fields)

_MAXBET_ODDS_ADAPTER = TypeAdapter(list[MaxbetMarket])


def _count_maxbet_odds(rows: Any, counts: Counter[str]) -> None:
    """Count unknown keys in one ``odds`` array (levels ``market``, ``outcome``)."""
    if not isinstance(rows, list):
        return
    for row in rows:
        _count_unknown(row, _MAXBET_MARKET_FIELDS, "market", counts)
        if not isinstance(row, dict):
            continue
        specifiers = row.get("specifiers")
        if isinstance(specifiers, dict):
            _count_unknown(specifiers, _MAXBET_SPECIFIER_FIELDS, "specifiers", counts)
        outcomes = row.get("outcomes")
        if isinstance(outcomes, list):
            for outcome in outcomes:
                _count_unknown(outcome, _MAXBET_OUTCOME_FIELDS, "outcome", counts)


def validate_maxbet_odds(
    rows: Any, *, book: str = "maxbet"
) -> list[MaxbetMarket]:
    """Validate one match's ``odds[]`` array (the fixtures' ``bets``)."""
    counts: Counter[str] = Counter()
    _count_maxbet_odds(rows, counts)
    _record_unknown_keys(counts, book=book)
    try:
        return _MAXBET_ODDS_ADAPTER.validate_python(rows, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} odds", exc) from exc


def validate_maxbet_events(
    payload: Any, *, book: str = "maxbet"
) -> list[dict[str, Any]]:
    """Validate the matches response and every event's ``odds`` array.

    The feed answers with a bare list of events.  A non-list body, a non-dict
    event or a drifted market/outcome row is schema drift, so the book drops
    out instead of reading a renamed response as an empty list.
    """
    if not isinstance(payload, list):
        raise ScrapeError(
            ScrapeKind.SCHEMA_DRIFT, f"{book} matches response is not a list"
        )
    counts: Counter[str] = Counter()
    for event in payload:
        if not isinstance(event, dict):
            raise ScrapeError(
                ScrapeKind.SCHEMA_DRIFT,
                f"{book} matches response holds a non-object event",
            )
        _count_maxbet_odds(event.get("odds"), counts)
    _record_unknown_keys(counts, book=book)
    try:
        for event in payload:
            odds = event.get("odds")
            if odds is not None:
                _MAXBET_ODDS_ADAPTER.validate_python(odds, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} matches", exc) from exc
    return payload


# ---- Formula.ba (NSoft sports-sm distribution API) ------------------------
#
# The events list is served with one-letter keys (``shortProps=1``) and its own
# ``_mapping``; ``scrapers.formula.decode_events`` expands it first, so these
# models name the full fields. The meta catalogue is the source of category and
# tournament names. Captured 2026-11-28
# (docs/evidence/2026-11-28-formula-evlbet-capture/).


class FormulaOutcome(BaseModel):
    """One price row: ``outcomeId`` is the type (6 = "1"), ``id`` this row."""

    model_config = MODEL_CONFIG

    id: int
    outcomeId: int
    active: int | bool
    name: str
    odd: float | None


class FormulaMarket(BaseModel):
    model_config = MODEL_CONFIG

    id: int
    marketId: int
    active: int | bool
    outcomes: list[FormulaOutcome] = Field(default_factory=list)


class FormulaCompetitor(BaseModel):
    """``type`` 1 is home and 2 is away; list order is not."""

    model_config = MODEL_CONFIG

    type: int
    name: str


class FormulaEvent(BaseModel):
    model_config = MODEL_CONFIG

    id: int
    sportId: int
    categoryId: int
    tournamentId: int
    name: str
    active: int | bool
    startsAt: str | None
    rootEventId: str | None
    markets: list[FormulaMarket] = Field(default_factory=list)
    competitors: list[FormulaCompetitor] = Field(default_factory=list)


class FormulaCatalogueEntry(BaseModel):
    """A category (country) or tournament row of the meta catalogue."""

    model_config = MODEL_CONFIG

    id: int
    name: str


_FORMULA_EVENT_FIELDS = frozenset(FormulaEvent.model_fields)
_FORMULA_MARKET_FIELDS = frozenset(FormulaMarket.model_fields)
_FORMULA_OUTCOME_FIELDS = frozenset(FormulaOutcome.model_fields)
_FORMULA_EVENTS_ADAPTER = TypeAdapter(list[FormulaEvent])
_FORMULA_CATALOGUE_ADAPTER = TypeAdapter(dict[str, FormulaCatalogueEntry])


def validate_formula_events(
    events: Any, *, book: str = "formula"
) -> list[dict[str, Any]]:
    """Validate the decoded events list; drift drops the book."""
    if not isinstance(events, list):
        raise ScrapeError(ScrapeKind.SCHEMA_DRIFT, f"{book} events is not a list")
    counts: Counter[str] = Counter()
    for event in events:
        _count_unknown(event, _FORMULA_EVENT_FIELDS, "event", counts)
        for market in (event.get("markets") or []) if isinstance(event, dict) else []:
            _count_unknown(market, _FORMULA_MARKET_FIELDS, "market", counts)
            for outcome in (market.get("outcomes") or []) if isinstance(market, dict) else []:
                _count_unknown(outcome, _FORMULA_OUTCOME_FIELDS, "outcome", counts)
    _record_unknown_keys(counts, book=book)
    try:
        _FORMULA_EVENTS_ADAPTER.validate_python(events, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} events", exc) from exc
    return events


def validate_formula_meta(
    payload: Any, *, book: str = "formula"
) -> dict[str, dict[str, dict[str, Any]]]:
    """The meta catalogue's id-keyed categories and tournaments."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise ScrapeError(ScrapeKind.SCHEMA_DRIFT, f"{book} meta response has no data object")
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for key in ("categories", "tournaments"):
        rows = data.get(key)
        if not isinstance(rows, dict):
            raise ScrapeError(
                ScrapeKind.SCHEMA_DRIFT, f"{book} meta {key} is not an id-keyed object"
            )
        try:
            _FORMULA_CATALOGUE_ADAPTER.validate_python(rows, strict=True)
        except ValidationError as exc:
            raise _drift(book, f"{book} meta {key}", exc) from exc
        out[key] = rows
    return out


# ---- EVLBet (SportsOfferApi v3) --------------------------------------------
#
# One page of ``/v3/sports/offer``: sport -> category -> league -> match, each
# match with the 1X2 ``BasicOffer`` and the one market its ``BetTypeKey`` pass
# asked for. Captured 2026-11-28 (docs/evidence/2026-11-28-formula-evlbet-capture/).
# A match row has ~70 display and live-score keys the parser never reads, so
# unknown keys are not counted here.


class EvlbetOdd(BaseModel):
    """One price; ``UofKey`` is Betradar's outcome key and the mapping key."""

    model_config = MODEL_CONFIG

    Id: int
    Name: str
    Odd: float | None
    Active: bool
    UofKey: str | None


class EvlbetOffer(BaseModel):
    model_config = MODEL_CONFIG

    Id: int
    BetTypeKey: str
    Active: bool
    Sbv: str | None
    Odds: list[EvlbetOdd] = Field(default_factory=list)


class EvlbetMatch(BaseModel):
    """``BetxId`` is the stable key; ``TrackerId`` the Betradar id when linked."""

    model_config = MODEL_CONFIG

    BetxId: int
    Id: int
    SportId: int
    EventType: int
    IsBlocked: bool
    TeamHome: str
    TeamAway: str
    MatchStartTime: str | None
    LeagueName: str
    CategoryName: str
    EventCode: str | None
    TrackerId: str | int | None
    TrackerSportId: int | None
    BasicOffer: EvlbetOffer | None
    Offers: list[EvlbetOffer] = Field(default_factory=list)


class EvlbetLeague(BaseModel):
    model_config = MODEL_CONFIG

    Matches: list[EvlbetMatch] = Field(default_factory=list)


class EvlbetCategory(BaseModel):
    model_config = MODEL_CONFIG

    Leagues: list[EvlbetLeague] = Field(default_factory=list)


class EvlbetSport(BaseModel):
    model_config = MODEL_CONFIG

    Id: int
    Categories: list[EvlbetCategory] = Field(default_factory=list)


class EvlbetPage(BaseModel):
    model_config = MODEL_CONFIG

    Count: int
    Response: list[EvlbetSport]


def validate_evlbet_page(payload: Any, *, book: str = "evlbet") -> dict[str, Any]:
    """Validate one offer page; drift (or the header-less ``[]``) drops the book."""
    if not isinstance(payload, dict):
        raise ScrapeError(
            ScrapeKind.SCHEMA_DRIFT,
            f"{book} offer page is not an object (the API answers [] without its app headers)",
        )
    try:
        EvlbetPage.model_validate(payload, strict=True)
    except ValidationError as exc:
        raise _drift(book, f"{book} offer page", exc) from exc
    return payload


def validate_bets(bets: Any, *, book: str = "mdshop") -> list[NSoftBet]:
    """Validate just the ``events[*].bets`` array a captured fixture holds.

    The dated fixtures freeze the bets array, not the event shell around it, so
    this is the entry point that proves a capture still satisfies the schema.
    """
    counts: Counter[str] = Counter()
    _count_bets_unknown(bets, counts)
    _record_unknown_keys(counts, book=book)
    try:
        return _BETS_ADAPTER.validate_python(bets, strict=True)
    except ValidationError as exc:
        message = _drift_message(f"{book} bets", exc)
        logger.warning("[%s] %s", book, message)
        raise ScrapeError(ScrapeKind.SCHEMA_DRIFT, message) from exc


__all__ = [
    "METRIC_UNKNOWN_KEYS",
    "BetoleDeskPage",
    "BetoleOfferRow",
    "EvlbetMatch",
    "EvlbetOdd",
    "EvlbetOffer",
    "EvlbetPage",
    "FormulaCompetitor",
    "FormulaEvent",
    "FormulaMarket",
    "FormulaOutcome",
    "MaxbetMarket",
    "MaxbetOutcome",
    "MaxbetSpecifiers",
    "MbetOdd",
    "MbetResponse",
    "MozzartGame",
    "MozzartMatch",
    "MozzartMatchesPage",
    "MozzartOdd",
    "MozzartOffer",
    "MozzartSubgame",
    "NSoftBet",
    "NSoftEvent",
    "NSoftOutcome",
    "NSoftResponse",
    "PremierOddRow",
    "PremierSetTip",
    "PremierSetTipTip",
    "PremierSetTipVar",
    "SportplusLivePage",
    "SportplusMarket",
    "SportplusOdd",
    "SportplusPrematchPage",
    "WwinBet",
    "WwinEventsPage",
    "WwinHeaderBetsPage",
    "WwinOdd",
    "unknown_key_counts",
    "validate_bets",
    "validate_betole_desk",
    "validate_betole_offer_map",
    "validate_betole_offers",
    "validate_evlbet_page",
    "validate_formula_events",
    "validate_formula_meta",
    "validate_maxbet_events",
    "validate_maxbet_odds",
    "validate_mbet_odds",
    "validate_mbet_response",
    "validate_mozzart_odds",
    "validate_mozzart_offer",
    "validate_mozzart_page",
    "validate_premier_lookup",
    "validate_premier_odds",
    "validate_premier_sync",
    "validate_response",
    "validate_sportplus_live",
    "validate_sportplus_markets",
    "validate_sportplus_prematch",
    "validate_wwin_bets",
    "validate_wwin_events",
    "validate_wwin_header_bets",
]
