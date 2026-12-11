from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class MarketType(StrEnum):
    MATCH_RESULT = "1x2"
    OVER_UNDER_1_5 = "over_under_1_5"
    OVER_UNDER_2_5 = "over_under_2_5"
    OVER_UNDER_3_5 = "over_under_3_5"
    BTTS = "btts"
    DOUBLE_CHANCE = "double_chance"
    FIRST_HALF_1X2 = "first_half_1x2"
    FIRST_HALF_OU = "first_half_ou"
    # Second-half goals only (goals scored after half-time). Its own market:
    # never paired with a full-time or first-half total.
    SECOND_HALF_OU = "second_half_ou"
    ASIAN_HANDICAP = "asian_handicap"
    # Extra football total lines admitted from measured cross-book offers.
    OVER_UNDER_0_5 = "over_under_0_5"
    OVER_UNDER_4_5 = "over_under_4_5"
    OVER_UNDER_5_5 = "over_under_5_5"


class Sport(StrEnum):
    """Canonical sport identity. The value is persisted in the cache and API.

    Football is the only sport the scanner prices (operator decision,
    2026-12-11: basketball and tennis removed). A listing parsed with any
    other sport is refused before it can reach a group.
    """

    FOOTBALL = "football"


class OddsValue(BaseModel):
    """Single named odds value."""
    label: str          # e.g., "1", "X", "2", "Over 2.5", "Under 2.5", "GG", "NG"
    value: float        # Decimal odds, e.g., 1.85
    # When the BOOK says this price last moved, as naive UTC. Distinct from
    # ``Match.fetched_at`` (when we collected it); empty when the feed publishes
    # no timestamp. Never filled from the scan clock (N0-2).
    source_updated_at: datetime | None = None
    # When the book says it last changed this price (naive UTC), shown to the
    # operator as "price last changed …" only. No guard reads it: a prematch
    # price can stand unchanged for hours and still be on offer (MaxBet's
    # ``updateDate``, B1, operator decision 2026-12-11).
    price_changed_at: datetime | None = None
    # Set by the frozen-price quarantine when this row may not be priced.
    stale_price: bool = False
    stale_reason: str = ""


class Market(BaseModel):
    """A single betting market with its odds."""
    market_type: MarketType
    odds: list[OddsValue]
    # The book's own source id when the parser knows it. Additive: the registry
    # and the generated-market path use it to attribute a discovered mapping.
    source_id: str = ""
    # Book-specific identifiers needed to build a ticket-prefill URL without a
    # second request. NSoft (MDShop/Admiralbet) needs sport/region/competition
    # and bet ids; other books leave this empty.
    source_context: dict[str, str] = {}
    # Canonical outcome label -> the book's own outcome id. Only a parser that
    # read the id from the payload fills this; it is never guessed.
    outcome_ids: dict[str, str] = {}
    # What the market settles on. Two markets may only be paired when these
    # match: "full_time" is the only settlement football markets price under.
    # A mismatch is not a naming difference; it is a different bet.
    settlement: str = "full_time"
    period: str = "full_time"
    # A feed that publishes one update time for the whole market may carry it
    # here; per-outcome ``OddsValue.source_updated_at`` wins when both are set.
    source_updated_at: datetime | None = None
    # Set when at least one outcome in this market is refused as stale. The
    # whole market is dropped for that book, never just the winning side.
    stale_price: bool = False
    stale_reason: str = ""


class Match(BaseModel):
    """A match scraped from a single bookmaker."""
    bookmaker: str
    # Hard identity key. A football listing and a listing of any other sport
    # can never share a match group, whatever their names look like.
    sport: str = "football"
    home_team: str
    away_team: str
    home_team_normalized: str = ""
    away_team_normalized: str = ""
    # The book's own spelling, kept when canonicalization rewrote home_team /
    # away_team ("U21/Millwall" -> "Millwall U21"); the bet slip shows it,
    # since it is what the book's search finds. Empty when nothing changed.
    home_team_source: str = ""
    away_team_source: str = ""
    league: str = ""
    league_normalized: str = ""
    country: str = ""
    country_normalized: str = ""
    kickoff: datetime | None = None
    markets: list[Market] = []
    url: str = ""
    match_code: str = ""
    event_id: str = ""
    # Betradar match id, when the book's feed carries one. Books on the same id
    # list the same real match, whatever they call the teams.
    betradar_id: str = ""
    # Optional leg marker for a doubleheader/rematch (e.g. "1"/"2"). Empty when
    # the feed cannot say. A present mismatch is a hard reject; it is never
    # guessed from names.
    leg: str = ""
    # Book-specific event context used only to build a destination URL (region,
    # competition and the book's own event name). Never used for identity.
    source_context: dict[str, str] = {}
    deep_link_verified: bool = False
    category_tags: list[str] = []
    is_swapped: bool = False
    fetched_at: datetime | None = None  # naive UTC wall-clock when odds were fetched (P0-1)
    # When the book last moved its prices, when its feed publishes that fact.
    # Never inferred from ``fetched_at`` or the scan clock (N0-2).
    source_updated_at: datetime | None = None


MatchEventStatus = Literal["verified", "suggested", "rejected"]


class MatchEvidence(BaseModel):
    """One reason why a match group was grouped, or why a candidate was rejected."""
    rule: str
    source: Literal["rule", "ai", "human", "allowlist", "ledger"]
    confidence: float = 0.0
    reason: str = ""
    league_pair: list[str] = []
    kickoff_delta_minutes: float | None = None
    allowlist_entries: list[str] = []
    evidence_keys: list[str] = []


class PairSide(BaseModel):
    """One bookmaker's raw claim inside a candidate pair.

    A candidate exists because two books disagree about the same fixture, so a
    reviewable claim has to carry BOTH sides. One side alone cannot be turned
    into a team alias — that would alias a club against its own opponent.

    ``league`` is the raw label the book served and ``league_normalized`` the
    gate's form of it. A league-mapping proposal is made from the normalized
    pair, because that is the form the ledger and the gate compare.
    """

    bookmaker: str
    event_ref: str = ""
    home_team: str
    away_team: str
    league: str = ""
    league_normalized: str = ""
    link_verified: bool = False


class TeamPositionPair(BaseModel):
    """One team slot as the two bookmakers spell it, in the agreed orientation.

    ``team_a``/``team_b`` are the two raw names of the SAME club, which is what
    a reviewed allowlist entry is made of. The orientation is decided once, when
    the candidate is built, so approval never has to re-derive it.
    """

    position: Literal["home", "away"]
    team_a: str
    team_b: str


class RemediationProposal(BaseModel):
    """One ranked mapping suggestion for a queued candidate.

    A proposal is a diagnostic, never an approval. It names the exact allowlist
    or league-equivalence entry that would be needed, states what the evidence
    ledger already says about that entry, and stays inert: nothing in the
    product applies it.
    """

    kind: Literal["team_alias", "league_equivalence"]
    entry: str
    left: str
    right: str
    confidence: float = 0.0
    # The ledger's own verdict on this entry: absent, accepted, quarantined or
    # rejected. `accepted` does not mean the candidate is verified; it says this
    # particular mapping is already trusted.
    ledger_status: str = "absent"
    ledger_confidence: float = 0.0
    ledger_evidence: list[str] = []
    proposal_only: bool = True
    applied: bool = False


class CandidateRemediation(BaseModel):
    """What a reviewer could do about a candidate, and what no action clears.

    ``action`` answers "which mapping would close it" as a proposal:
    ``alias`` (team spellings), ``league`` (a league equivalence alone),
    ``alias+league`` (both are needed) or ``none``. ``gate_reasons`` are the
    exact codes the certainty gate emitted, never a paraphrase.
    """

    action: Literal["alias", "league", "alias+league", "none"] = "none"
    closeable: bool = False
    gate_reasons: list[str] = []
    proposals: list[RemediationProposal] = []
    label: str = "proposal"
    notes: list[str] = []


class CandidateReview(BaseModel):
    """An ambiguous pairing awaiting human resolution."""
    id: str
    home_team: str
    away_team: str
    league: str
    kickoff: datetime | None = None
    bookmakers: list[str] = []
    # The cross-bookmaker claim. `home_team`/`away_team` above stay for display
    # (side A's fixture); approval reads the positions, never those two fields.
    side_a: PairSide | None = None
    side_b: PairSide | None = None
    team_positions: list[TeamPositionPair] = []
    # True when the certainty gate answers `verified` for this pair once the
    # aliases implied by team_positions are granted and both links are proven —
    # measured with `_what_if_gate`, configured exactly as the gate the scan
    # decides with, so the answer is the verdict the reviewer will actually get.
    # A kickoff, a league or a name pair no alias can carry is not something an
    # approval clears, and leaves this False.
    alias_actionable: bool = False
    # True when the gate refused partly because a deep link is unproven. That is
    # a system check, so an approval cannot clear it.
    link_blocked: bool = False
    rule_rejections: list[str] = []
    # Ranked proposals and the exact gate reasons. Computed at collection time
    # from the raw spellings, the ledger and the hypothetical gate verdict; it
    # can never approve, apply or upgrade a pairing.
    remediation: CandidateRemediation | None = None
    status: Literal["pending", "approved", "rejected"] = "pending"
    created_at: datetime
    resolved_at: datetime | None = None
    resolved_by: str = ""


class MatchGroup(BaseModel):
    """Same real-world match found across multiple bookmakers."""
    canonical_home: str
    canonical_away: str
    sport: str = "football"
    league: str = ""
    kickoff: datetime | None = None
    matches: list[Match] = []
    status: MatchEventStatus = "suggested"
    evidence: list[MatchEvidence] = []


class TicketFill(BaseModel):
    """What the dashboard hands the ticket-filler bookmarklet for one leg.

    ``leg`` is plain data (ids, the book's spelling, the pick and its odds); the
    dashboard adds the planned stake. The bookmarklet puts the pick on the
    book's slip and types the stake; it never places the bet (invariant 9).
    ``engine.destinations.build_fill`` only returns one for a market whose
    proof in ``config/bookmaker_destinations.json`` saw the pick on the slip.
    """
    url: str
    stake_supported: bool = False
    leg: dict[str, Any] = Field(default_factory=dict)
    proof_checked_at: str = ""
    proof_summary: str = ""


class LegDestination(BaseModel):
    """Where a surebet leg can actually be reached, and what the link really does.

    ``kind`` is the honest rung of the ladder: a populated ticket, a match page,
    a search, or a competition page. It is never inferred from the presence of a
    URL; ``engine.destinations`` only returns ``ticket_filled`` or ``match_page``
    when the dated spot check in ``config/bookmaker_destinations.json`` proves
    the fixture (and, for a ticket, the populated selection).
    """
    kind: Literal["ticket_filled", "match_page", "search", "competition"]
    label: str
    url: str = ""
    search_text: str = ""
    identifier: str = ""
    identifier_source: str = ""
    selection: str = ""
    line: str = ""
    market: str = ""
    proof_checked_at: str = ""
    proof_summary: str = ""
    fallback_reason: str = ""
    ticket_stake_supported: bool = False
    # SportPlus keeps its ticket in localStorage, not in a URL. This is a
    # copyable, manual prefill script (not a link) and is labelled as such.
    ticket_script: str = ""
    ticket_script_label: str = ""
    # The ticket filler (bookmarklet) for this leg, when its book, mode and
    # market have a dated populated-slip proof. Data only; never a bet.
    fill: TicketFill | None = None


class SurebetStake(BaseModel):
    """Optimal stake for one outcome of a surebet."""
    bookmaker: str
    outcome_label: str
    odds: float
    stake: float
    potential_return: float
    market_type: str = ""
    selection: str = ""
    line: str = ""
    # The settlement/period of the exact market this leg's price came from.
    # Closing-line capture compares these rather than assuming full_time (N0-4).
    settlement: str = ""
    period: str = ""
    # When this leg's price was collected (naive UTC). The freshness block on
    # /api/results is summarised per book; this keeps the age attached to the
    # exact leg a reviewer is about to place.
    fetched_at: datetime | None = None
    # When the book's own feed says the price last moved, when it publishes one.
    # Kept separate from ``fetched_at`` so a fresh collection of a frozen price
    # is visible as such (N0-2).
    source_updated_at: datetime | None = None
    # The exact leg price's own ``OddsValue.price_changed_at`` (display only).
    price_changed_at: datetime | None = None
    # D5: the other price sources' de-vigged consensus fair odds for this
    # market/outcome (``engine.market_consensus.leg_consensus_odds``), stamped
    # server-side after pricing so both engines serve it. Display only: no
    # guard, gate or pricing pass reads it. None when fewer than two other
    # sources priced the complete market, and in Rust canonical output (the
    # core carries null; the server stamps the applied dicts).
    consensus_odds: float | None = None
    destination: LegDestination | None = None
    # SR11-1: the winning listing's own event id, so `/api/verify` can ask that
    # book for this one event instead of re-scraping its whole feed. Empty when
    # the book publishes none or the group listed the book twice under two ids.
    event_id: str = ""


class RoundingSummary(BaseModel):
    """Exact versus realized profit for the displayed rounded stakes.

    ``exact_*`` is the profit if the investment were split proportionally with
    no stake rounding. ``realized_*`` is the worst outcome of the rounded
    stakes, including a whole-line push or a quarter-line half result on a
    two-way line market. ``settlement_shortfall`` isolates that settlement part
    from ``rounding_loss``, which makes the exact-to-realized difference
    explicit instead of hiding it behind a single profit number.
    """
    stake_total: float
    exact_return: float
    exact_profit: float
    exact_profit_percent: float
    worst_case_return: float
    settlement_shortfall: float = 0.0
    realized_profit: float

    realized_profit_percent: float
    rounding_loss: float
    rounding: str = "exact"


class Surebet(BaseModel):
    """A detected arbitrage opportunity."""
    id: str
    sport: str = "football"
    home_team: str
    away_team: str
    league: str = ""
    kickoff: datetime | None = None
    market_type: MarketType
    profit_percent: float
    # Exact sum(1/odds) for the served legs. ``total_margin`` carries the same
    # value for backward compatibility; ``raw_margin`` exists so a reviewer can
    # see that the displayed number is not a rounded derivation.
    total_margin: float
    raw_margin: float = 0.0
    realized: RoundingSummary | None = None
    stakes: list[SurebetStake]
    # How each book in the group lists the fixture, so the operator can find it
    # on a site that has no per-event page: bookmaker -> {home, away, league, kickoff}.
    listings: dict[str, dict[str, str]] = {}
    # Why the certainty gate trusts that every leg is the same match, in words.
    evidence: list[str] = []
    # Stable event identity across scans (N0-4). Closing-line capture uses this
    # exact key; it is never inferred from a team-name similarity at capture time.
    event_key: str = ""
    odds_fetched_at: datetime | None = None  # oldest leg's fetch time (naive UTC)
    odds_source_updated_at: datetime | None = None  # oldest feed update time, when published
    found_at: datetime
    # When this surebet id was first served (M12-1). Display only: nothing that
    # prices, pairs or guards reads it. None = unknown (an old cached surebet).
    first_seen_at: datetime | None = None


class ScanStatus(BaseModel):
    """Current status of the scanning process."""
    mode: str = "prematch"  # the one feed since live was removed (2026-12)
    is_scanning: bool = False
    current_bookmaker: str = ""
    bookmakers_done: list[str] = []
    bookmaker_progress: dict[str, str] = {}  # bookmaker_id -> scraping|done|error|skipped
    total_matches: int = 0
    surebets_found: int = 0
    # M10-8: per-stage wall time of the last scan, in seconds. A stage with
    # no mark is absent; the keys are stable so a dashboard can chart them.
    stage_seconds: dict[str, float] = {}
    errors: list[str] = []
    # Not failures: what the scan did to protect the operator (a price-guard
    # drop, a wide odds-age spread). The dashboard shows these as information so
    # "some bookmakers failed" stays a statement about bookmakers (M8-3).
    notes: list[str] = []
    last_scan_time: datetime | None = None
