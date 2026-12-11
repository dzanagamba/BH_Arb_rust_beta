"""FastAPI route handlers for the scanner, mounted under ``/api``.

This module is not an exhaustive route index: the running server documents every
route, its parameters and its response at ``/docs`` (OpenAPI). Read-only
diagnostics include ``/api/health``, ``/api/results``, ``/api/groups``,
``/api/candidates``, ``/api/history``, ``/api/mapping/coverage``,
``/api/debug/report`` and the ``/api/bets/*`` report views.
"""

import asyncio
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NamedTuple, get_args

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from config.bookmakers import BROWSER_BOOKMAKERS, DECLARATIONS
from config.settings import (
    API_KEY,
    APP_VERSION,
    AUTO_LEARN_MAPPINGS,
    AUTO_SCAN_PREMATCH_MINUTES,
    BOOK_BACKOFF_AFTER_FAILURES,
    BOOK_BACKOFF_MAX_MINUTES,
    BOOK_STAKE_LIMITS,
    BOOKMAKERS,
    BROWSER_CONCURRENCY,
    CACHE_DIR,
    CACHE_SIZE_BUDGET_BYTES,
    CLOSING_CAPTURE_CUTOFF_MINUTES,
    COVERAGE_ALERT_CONSECUTIVE_SCANS,
    COVERAGE_FLAG_ALERT_THRESHOLD,
    DEEP_LINK_VERIFY_RATE_LIMIT,
    DEEPLINK_DECLARATION_MAX_AGE_DAYS,
    DEFAULT_INVESTMENT,
    DUST_PROFIT_PERCENT,
    ENABLED_MARKETS,
    ENABLED_SPORTS,
    EXPERIMENTAL_MARKETS,
    FEED_INTEGRITY_RECOVERY_SCANS,
    HEALTH_CACHE_SECONDS,
    LIVE_ODDS_TTL_SECONDS,
    MAPPING_COVERAGE_FLOOR,
    MAPPING_COVERAGE_MIN_ROWS,
    MIN_LEARN_MATCHES,
    MIN_PROFIT_PERCENT,
    ODDS_TTL_SECONDS,
    PREMATCH_HORIZON_DAYS,
    PRICE_GUARD_ENABLED,
    RATE_LIMIT_WINDOW_SECONDS,
    RSS_BUDGET_MB,
    SCAN_RATE_LIMIT,
    SCRAPER_SCAN_TIMEOUT_SECONDS,
    STALE_PRICE_UNCHANGED_SCANS,
    SUREBET_LINK_CHECK_MIN_INTERVAL_SECONDS,
    VERIFY_RATE_LIMIT,
    book_risk_profile,
)
from engine.admissibility import health_summary as admissibility_health
from engine.arbitrage import ArbitrageEngine
from engine.candidate_remediation import (
    LINK_REJECTION_REASONS,
    blocker_counts,
    group_candidates,
    remediation_counts,
    remediation_summary,
)
from engine.certainty import CertaintyGate
from engine.coverage_budget import (
    cardinality_book_reasons as cardinality_quarantine_reasons,
)
from engine.coverage_budget import (
    cardinality_snapshot,
    evaluate_cardinality,
    push_cardinality_history,
)
from engine.coverage_budget import (
    evaluate as evaluate_coverage_budget,
)
from engine.coverage_budget import (
    mapping_coverage as evaluate_mapping_coverage,
)
from engine.coverage_budget import (
    push_history as push_coverage_history,
)
from engine.coverage_budget import (
    snapshot as coverage_snapshot,
)
from engine.deeplinks import (
    declaration_audit,
    deeplink_declaration_source,
    effective_deeplink_declarations,
    settle_link,
)
from engine.feed_integrity import (
    compute_feed_integrity,
    lift_recovery,
    priceable_groups,
    quarantined_books,
)
from engine.mapping_evidence import MappingLedger, share_saved
from engine.mapping_learner import learn
from engine.market_registry import unmapped_by_book, unmapped_in_family, unmapped_markets
from engine.matcher import MatchMatcher
from engine.opportunity_metrics import (
    ScanMetrics,
    lifetime_distribution,
    near_misses,
    summarize_scan,
    update_first_seen,
    update_lifetimes,
)
from engine.parser_contracts import contract_health
from engine.price_guard import filter_price_outliers
from engine.pricing_invariant import (
    implied_sum,
    rounded_stakes,
    rounding_summary,
)
from engine.skin_detection import (
    apply_measured_twins,
    declared_twin_warnings,
    measure_price_agreement,
)
from engine.skin_detection import (
    summary as skin_summary,
)
from engine.stale_price import REASON_LABEL as STALE_PRICE_LABEL
from engine.stale_price import evaluate_stale_prices
from engine.structural_drift import begin_scan as begin_structural_drift_scan
from models.schemas import (
    CandidateReview,
    MarketType,
    Match,
    MatchGroup,
    PairSide,
    ScanStatus,
    Surebet,
)
from scrapers.breaker import CLOSED, HALF_OPEN, OPEN, BookCircuitBreaker, breaker_for
from scrapers.browser_pool import browser_pool
from scrapers.cost import (
    begin_book,
    build_scan_report,
    current_parse_skipped,
    finish_book,
    parse_skip_note,
)
from scrapers.errors import (
    ScrapeKind,
    classify_exception,
    classify_scrape,
    is_local_setup_failure,
    legacy_outcome,
)
from scrapers.protocol import BookAdapter, EventRefresher
from scrapers.registry import SCRAPERS
from scrapers.transport import policy_for, transport_pool
from server import candidate_review as review
from server import feed_views as views
from server.alerts import (
    Alert,
    AlertManager,
    book_failure_alert,
    configured_alert_manager,
    coverage_drop_alerts,
    current_rss_mb,
    feed_alerts,
    mapping_coverage_alert,
    quarantine_alerts,
    resource_alerts,
    zero_result_alert,
)
from server.api_models import (
    ApiKeyCreateRequest,
    BalanceUpdateRequest,
    BetClosingRequest,
    BetCreateRequest,
    BetSettlementRequest,
    LinkSweepReport,
    RecalculateRequest,
    ScheduleMinutes,
    ScheduleUpdateRequest,
    VerifyRequest,
)
from server.auth import SCOPES, KeyStoreError, api_key_store, resolve_api_key
from server.bets import BetStore
from server.book_health import build_book_health
from server.candidate_scoring import (
    FoundPair,
    TeamTokens,
    candidate_id,
    canonical_pair_key,
    kickoff_bucket,
    kickoff_delta_minutes,
    match_event_ref,
    match_side_key,
    pair_priority,
    team_similarity,
)
from server.json_store import atomic_write_json, read_json
from server.maintenance import maintenance_running, retention_health
from server.mapping_coverage import build_coverage, load_ledger
from server.observability import (
    metrics,
    new_request_id,
    reset_scan_id,
    set_scan_id,
)
from server.pairing_audit import audit as audit_pairing
from server.scan_cost import book_failure_rates
from server.storage import Storage, default_storage_path
from server.timeutil import iso_now, utcnow
from server.timeutil import naive_utc as _naive_utc

logger = logging.getLogger(__name__)
router = APIRouter()


def _alert_dedupe_path() -> str:
    """The dedupe record's path, read at call time (D4).

    The constant is defined with the other cache files below, and the tests
    redirect it, so the manager must not capture its import-time value.
    """
    return _ALERT_DEDUPE_FILE


alert_manager: AlertManager = configured_alert_manager(state_path=_alert_dedupe_path)

# The two independent feeds. A query parameter typed with this is validated by
# FastAPI (422 on anything else) instead of silently falling back to prematch.
ScanMode = Literal["prematch", "live"]

# Live (in-play) matches were removed from the app (2026-12): no endpoint,
# scheduler or dashboard control starts a live scan, checks live links or
# serves a live cache any more. Only prematch (upcoming) matches are scraped,
# priced and shown. The engine still takes a `mode` so the prematch path is
# unchanged; "live" is refused at every entry point with this message.
LIVE_REMOVED_DETAIL = (
    "Live (in-play) matches were removed; only prematch matches are scanned"
)


def _refuse_live(mode: str) -> None:
    """Refuse a request that names the removed live feed (HTTP 400)."""
    if mode == "live":
        raise HTTPException(status_code=400, detail=LIVE_REMOVED_DETAIL)


def _require_api_key(
    request: Request,
    x_api_key: str = Header(default=""),
) -> None:
    """Resolve the env bootstrap key or a named hashed key into request state.

    The `api_key_guard` middleware normally does this for every /api route; this
    dependency reuses its result and only resolves on its own when a route is
    exercised without the middleware (a direct call in a test). With neither key
    configured the historic local-only behaviour remains: the request gets every
    scope, which is safe only because the documented default bind is loopback.
    """
    if getattr(request.state, "api_key_scopes", None) is not None:
        return
    if not API_KEY and not api_key_store.has_any_keys():
        request.state.api_key_id = ""
        request.state.api_key_scopes = set(SCOPES)
        return
    resolved = resolve_api_key(x_api_key, env_key=API_KEY, store=api_key_store)
    if resolved is None:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key header")
    request.state.api_key_id = resolved.key_id
    request.state.api_key_scopes = set(resolved.scopes)


def _require_scope(scope: str) -> Any:
    """FastAPI dependency factory for a named-key/admin scope."""

    def dependency(
        request: Request,
        _auth: None = Depends(_require_api_key),
    ) -> None:
        if scope not in getattr(request.state, "api_key_scopes", set()):
            raise HTTPException(
                status_code=403,
                detail=f"This API key lacks the {scope!r} scope",
            )

    return dependency

def _save_quietly(
    path: str,
    payload: object,
    prefix: str,
    indent: int | None = 2,
    *,
    what: str,
) -> None:
    """Write one runtime JSON store; a failure is logged, never raised.

    Every diagnostic and toggle store has the same contract: a failed write must
    not stop a scan or a request, and the next save rewrites the whole document.
    """
    try:
        atomic_write_json(path, payload, prefix, indent)
    except Exception as exc:
        logger.warning("%s save failed: %s", what, exc)


# ─── In-memory bookmaker enabled overrides ──────────────────────────────
# Start with settings.py defaults, modifiable via /api/config/toggle/<id>
# and persisted to a JSON state file so toggles survive restarts.
_BOOKMAKER_STATE_FILE = os.path.join(CACHE_DIR, "bookmaker_state.json")
_bookmaker_enabled: dict[str, bool] = {bid: bool(cfg.get("enabled", True)) for bid, cfg in BOOKMAKERS.items()}
# M12-5: balances are numbers the operator types in and keeps true. The
# scanner never reads a bookmaker account (Rejected table) and no program
# path — Log bet, settle, cancel — ever changes one.
_BOOK_BALANCES_FILE = os.path.join(CACHE_DIR, "book_balances.json")
_book_balances: dict[str, dict[str, Any]] = {}
# M12-6: the dashboard's prematch schedule override. `None` = no override,
# the `.env` value rules; the loop reads the effective value each turn.
_SCHEDULE_FILE = os.path.join(CACHE_DIR, "schedule_state.json")
_schedule_override: int | None = None
# The one allowed set, taken from the route's own request model so the
# restore filter can never accept a value the route would refuse.
_SCHEDULE_ALLOWED: frozenset[int] = frozenset(get_args(ScheduleMinutes))
# Per-mode locks — prematch and live scans run independently (P0-7).
# The lock guards *claiming* a feed: `start_scan_if_idle` and `/api/scan` take
# it briefly to set `is_scanning`, and a verify call holds it for its scrape.
# `run_scan` itself never holds it; what keeps a second scan out is the
# `is_scanning` flag (M9-10).
_prematch_lock = asyncio.Lock()
_live_lock = asyncio.Lock()
_browser_sem = asyncio.Semaphore(BROWSER_CONCURRENCY)
# SR2-5: after the scan deadline cancels the books still running, wait only this
# long for their cleanup (a browser close). A wedged Playwright close must not
# turn the deadline into a second hang; the transport pool closes the HTTP
# clients regardless.
_DEADLINE_CLEANUP_SECONDS = 30.0

# SR6-1: derived from config/bookmakers.py, never a second list.
PLAYWRIGHT_BOOKIES = BROWSER_BOOKMAKERS

def _lock_for(mode: str) -> asyncio.Lock:
    return _live_lock if mode == "live" else _prematch_lock

# ─── Experimental market toggles ────────────────────────────────────────
# The markets in EXPERIMENTAL_MARKETS are OFF by default and only detected
# while checked in the dashboard (persisted to cache/market_state.json).
_MARKET_STATE_FILE = os.path.join(CACHE_DIR, "market_state.json")
_market_enabled: dict[str, bool] = {m: False for m in EXPERIMENTAL_MARKETS}


def _load_market_state() -> None:
    """Restore runtime experimental-market toggles from the state file."""
    global _market_enabled
    try:
        saved = read_json(_MARKET_STATE_FILE)
        if saved is not None:
            for market, state in saved.items():
                if market in _market_enabled and isinstance(state, bool):
                    _market_enabled[market] = state
            logger.info(f"Restored experimental market toggles: {_market_enabled}")
    except Exception as e:
        logger.warning(f"Market state load failed: {e}")


def _save_market_state() -> None:
    """Persist runtime experimental-market toggles to the state file."""
    _save_quietly(_MARKET_STATE_FILE, _market_enabled, "market_state", what="Market state")


def _enabled_markets() -> set[str]:
    """Markets the engine should detect: ENABLED_MARKETS + toggled experimental."""
    return set(ENABLED_MARKETS) | {m for m, on in _market_enabled.items() if on}


def _load_bookmaker_state() -> None:
    """Restore runtime bookmaker toggles from the state file on startup."""
    global _bookmaker_enabled
    try:
        saved = read_json(_BOOKMAKER_STATE_FILE)
        if saved is not None:
            for bid, state in saved.items():
                if bid in _bookmaker_enabled and isinstance(state, bool):
                    _bookmaker_enabled[bid] = state
            logger.info(f"Restored bookmaker toggles: {_bookmaker_enabled}")
    except Exception as e:
        logger.warning(f"Bookmaker state load failed: {e}")


def _save_bookmaker_state() -> None:
    """Persist runtime bookmaker toggles to the state file."""
    _save_quietly(_BOOKMAKER_STATE_FILE, _bookmaker_enabled, "bookmaker_state", what="Bookmaker state")


def _load_book_balances() -> None:
    """Restore the operator's typed-in book balances from the state file."""
    global _book_balances
    try:
        saved = read_json(_BOOK_BALANCES_FILE)
        if saved is not None:
            for book_id, entry in saved.items():
                if (
                    book_id in BOOKMAKERS
                    and isinstance(entry, dict)
                    and isinstance(entry.get("amount"), (int, float))
                    and not isinstance(entry.get("amount"), bool)
                ):
                    _book_balances[book_id] = {
                        "amount": float(entry["amount"]),
                        "updated_at": str(entry.get("updated_at", "")),
                    }
            logger.info(f"Restored book balances: {sorted(_book_balances)}")
    except Exception as e:
        logger.warning(f"Book balance load failed: {e}")


def _save_book_balances() -> None:
    """Persist the typed-in book balances to the state file."""
    _save_quietly(_BOOK_BALANCES_FILE, _book_balances, "book_balances", what="Book balances")


def prematch_schedule_minutes() -> int:
    """The effective prematch interval: a dashboard override, else the env value."""
    if _schedule_override is not None:
        return _schedule_override
    return AUTO_SCAN_PREMATCH_MINUTES


def _load_schedule_state() -> None:
    """Restore the dashboard's prematch schedule override from the state file.

    A missing, corrupt or off-list value is ignored: the `.env` value rules
    until the operator sets a schedule again.
    """
    global _schedule_override
    try:
        saved = read_json(_SCHEDULE_FILE)
        if (
            isinstance(saved, dict)
            and isinstance(saved.get("prematch_minutes"), int)
            and not isinstance(saved.get("prematch_minutes"), bool)
            and saved["prematch_minutes"] in _SCHEDULE_ALLOWED
        ):
            _schedule_override = saved["prematch_minutes"]
            logger.info("Restored prematch schedule override: %s min", _schedule_override)
    except Exception as e:
        logger.warning(f"Schedule state load failed: {e}")


def _save_schedule_state() -> None:
    """Persist the dashboard's prematch schedule override."""
    _save_quietly(
        _SCHEDULE_FILE,
        {"prematch_minutes": _schedule_override},
        "schedule_state",
        what="Schedule state",
    )


def _is_enabled(bookie_id: str) -> bool:
    """Check if a bookmaker is enabled (respects runtime toggles)."""
    return _bookmaker_enabled.get(bookie_id, True)

# ---------------------------------------------------------------------------
# Global state (in-memory for MVP)
# ---------------------------------------------------------------------------
# Two independent result sets: prematch (future matches) and live (in-play).
scan_status = ScanStatus()               # prematch scans
live_status = ScanStatus(mode="live")    # live scans
cached_surebets: list[dict] = []
cached_matches: list[dict] = []
cached_match_groups_report: list[dict] = []
_pairing_summary: dict[str, dict[str, Any]] = {}
# N2-3: bounded per-scan strict-miss trend, newest last. Each point carries the
# numerator and denominator of the scan it describes, so a drop cannot be read
# without its sample size.
_pairing_trend: dict[str, list[dict[str, Any]]] = {"prematch": [], "live": []}
_PAIRING_TREND_MAX = 100
# N2-3: bounded per-scan candidate blocker groups, newest last. A group is a
# review-work ranking, never a coverage-progress claim.
_candidate_blocker_trend: dict[str, list[dict[str, Any]]] = {
    "prematch": [],
    "live": [],
}
_CANDIDATE_TREND_MAX = 100
cached_per_bookie: dict[str, int] = {}  # bookmaker_id -> match count
cached_live_surebets: list[dict] = []
cached_live_matches: list[dict] = []
cached_live_match_groups_report: list[dict] = []
cached_live_per_bookie: dict[str, int] = {}
scan_history: list[dict] = []           # recent scan entries (newest first)

# One review queue per feed: a live scan rebuilds only the live queue, so it can
# no longer wipe the prematch queue a reviewer is working through.
pending_candidates: dict[str, CandidateReview] = {}        # prematch
pending_live_candidates: dict[str, CandidateReview] = {}   # live
# M2-4: the found/retained/dropped numbers of the last scan, per feed. The
# retained queue alone cannot answer "how many were found", and the cap must not
# be silent, so these are kept next to it.
candidate_totals: dict[str, dict[str, int]] = {}


def _candidates_for(mode: str) -> dict[str, CandidateReview]:
    return pending_live_candidates if mode == "live" else pending_candidates


last_learning_report: dict[str, Any] = {}
# Scheduled-scan per-book state lives in the SR2-6 breakers
# (`scrapers.breaker.breaker_for`); manual scans ignore it.
# Candidates a human has already decided on, keyed by the deterministic pair id.
# Without this a decided pair is rebuilt into the queue on every scan and can be
# approved again forever, so the review loop could never converge. The store is
# read-only since M5-3 removed the decisions route: the records below are the
# operator's history and are still honoured (M9-12 deleted the dead writer).
SUPPRESSED_CANDIDATES_FILE = os.path.join(CACHE_DIR, "suppressed_candidates.json")
_suppressed_candidates: dict[str, str] = {}
# The system-owned state each decision above was made on, so a record stops
# applying when the system moves that state on its own. See `review.decision_premise`.
_suppressed_premises: dict[str, str] = {}


def _using_default_decision_store() -> bool:
    """True when the process uses the shipped decision file, not a test temp."""
    return _storage is not None and os.path.abspath(SUPPRESSED_CANDIDATES_FILE) == os.path.abspath(
        os.path.join(CACHE_DIR, "suppressed_candidates.json")
    )


def _load_suppressed_candidates() -> dict[str, str]:
    """Return decided candidate ids mapped to the decision ("approved"/"rejected")."""
    if _using_default_decision_store():
        try:
            stored = _storage.decisions() if _storage is not None else {}
        except Exception as exc:
            logger.warning("Decision SQLite read failed: %s", exc)
        else:
            if stored:
                return stored
    data = read_json(SUPPRESSED_CANDIDATES_FILE)
    decisions = data.get("decisions") if isinstance(data, dict) else None
    if not isinstance(decisions, dict):
        # A file written before premises existed: a flat id -> decision map.
        decisions = data
    if not isinstance(decisions, dict):
        return {}
    return {
        candidate_id: decision
        for candidate_id, decision in decisions.items()
        if isinstance(candidate_id, str) and decision in ("approved", "rejected")
    }


def _load_suppressed_premises() -> dict[str, str]:
    """Return the premise each recorded decision was made on, where one was kept.

    Empty for a file written before premises existed, and such a record is then
    honoured exactly as it was written.
    """
    if _using_default_decision_store():
        try:
            stored = _storage.decision_premises() if _storage is not None else {}
        except Exception as exc:
            logger.warning("Decision premise SQLite read failed: %s", exc)
        else:
            if stored:
                return stored
    data = read_json(SUPPRESSED_CANDIDATES_FILE)
    premises = data.get("premises") if isinstance(data, dict) else None
    if not isinstance(premises, dict):
        return {}
    return {
        candidate_id: premise
        for candidate_id, premise in premises.items()
        if isinstance(candidate_id, str) and isinstance(premise, str)
    }


_HISTORY_FILE = os.path.join(CACHE_DIR, "scan_history.json")
_HISTORY_MAX = 50
# P3-1: SQLite is the query store; the JSON files stay compatibility exports.
_storage: Storage | None = None
_bet_store: BetStore | None = None
# N0-4: last scan's closing-line capture counts, per feed.
_closing_capture: dict[str, dict[str, Any]] = {"prematch": {}, "live": {}}
_LINK_SWEEP_FILE = os.path.join(CACHE_DIR, "link_sweeps.json")
_LINK_SWEEP_MAX = 200
_PREMATCH_CACHE_FILE = os.path.join(CACHE_DIR, "last_scan.json")
_LIVE_CACHE_FILE = os.path.join(CACHE_DIR, "last_live_scan.json")
# P0-6: compact per-scan aggregates plus the bounded crossing-key store. The
# full board remains in the scan cache; this file never duplicates it.
_OPPORTUNITY_METRICS_FILE = os.path.join(CACHE_DIR, "opportunity_metrics.json")
_opportunity_by_mode: dict[str, dict] = {}
# M10-12: display-only near-miss rows for the last scan per mode (not persisted).
_near_misses_by_mode: dict[str, list[dict[str, Any]]] = {}
_crossing_lifetimes: dict[str, dict[str, dict]] = {"prematch": {}, "live": {}}
# M12-1: when each served surebet id was first seen, per mode, keyed by the
# stable id (M10-1). Display only; persisted with the lifetimes.
_first_seen: dict[str, dict[str, dict]] = {"prematch": {}, "live": {}}
# P0-7: per-book integrity state, one scorecard per feed, with bounded history.
_FEED_INTEGRITY_FILE = os.path.join(CACHE_DIR, "feed_integrity.json")
_COVERAGE_BUDGET_FILE = os.path.join(CACHE_DIR, "coverage_budget.json")
# N1-3: bounded per-scan per-book cost history. Counts/durations only.
_SCAN_COST_FILE = os.path.join(CACHE_DIR, "scan_cost.json")
# D4: the surebet-alert dedupe record, so a restart does not re-send what the
# operator already got. `alert_manager` reads this name at call time.
_ALERT_DEDUPE_FILE: str = os.path.join(CACHE_DIR, "alert_dedupe.json")
# N0-2: bounded per-book price observations and the rows refused this scan.
_STALE_PRICE_FILE = os.path.join(CACHE_DIR, "stale_price_state.json")
_stale_price_store: dict[str, dict[str, dict]] = {"prematch": {}, "live": {}}
_stale_price_evidence: dict[str, list[dict]] = {"prematch": [], "live": []}
_stale_price_checked_at: dict[str, str] = {"prematch": "", "live": ""}
_coverage_budget: dict[str, dict[str, Any]] = {"prematch": {}, "live": {}}
_coverage_history: dict[str, list[dict[str, int]]] = {
    "prematch": [],
    "live": [],
}
_COVERAGE_HISTORY_MAX = 20
# SR4-5: event/market cardinality per book+sport, with the same bounded
# rolling history. A flag quarantines through feed integrity; never a second
# trust gate.
_cardinality: dict[str, dict[str, Any]] = {"prematch": {}, "live": {}}
_cardinality_history: dict[str, list[dict[str, dict[str, int]]]] = {
    "prematch": [],
    "live": [],
}
# N1-2: per-scan mapping coverage, the bounded trend and the consecutive
# zero-result counters. These are diagnostics, never trust inputs.
_mapping_coverage: dict[str, dict[str, Any]] = {"prematch": {}, "live": {}}
_coverage_trend: dict[str, list[dict[str, Any]]] = {"prematch": [], "live": []}
_COVERAGE_TREND_MAX = 30
_zero_result_streaks: dict[str, dict[str, int]] = {"prematch": {}, "live": {}}
_ZERO_RESULT_ALERT_REASONS = frozenset({"stale_data", "no_priced_boards"})
# N1-3: current scan cost per mode and a bounded newest-first history.
_scan_cost: dict[str, dict[str, Any]] = {"prematch": {}, "live": {}}
_scan_cost_history: list[dict[str, Any]] = []
_SCAN_COST_HISTORY_MAX = 500
_feed_integrity: dict[str, dict[str, dict]] = {"prematch": {}, "live": {}}
# P2-7: the measured price-agreement matrix and its config-mismatch warnings.
_skin_detection: dict[str, dict[str, Any]] = {"prematch": {}, "live": {}}
# Aggregates only, one compact row per completed scan. The cap is a storage
# bound, not a retention promise; the 7-day report filters by scan_time.
_OPPORTUNITY_HISTORY_MAX = 2_000
_opportunity_history: list[dict] = []


class FeedState(NamedTuple):
    """Everything one feed's last scan left in memory (M3-1 stage 2).

    The five values always travel together and every route answers for exactly
    one feed, so they are one named object rather than an anonymous tuple. A
    NamedTuple keeps tuple unpacking working for the scripts and tests written
    before this type existed, while new code reads `state.matches` directly.
    """

    status: ScanStatus
    surebets: list[dict]
    matches: list[dict]
    report: list[dict]
    per_bookie: dict[str, int]


def verified_kickoffs(mode: str) -> list[datetime]:
    """The verified report rows' kickoffs, naive UTC (M10-11).

    Read-only and conservative: a row that is not `verified`, a missing
    kickoff or one that does not parse is skipped, never guessed — the
    scheduler treats an empty list as "unknown slate" and keeps its interval.
    """
    kickoffs: list[datetime] = []
    for row in _state_for(mode).report:
        if str(row.get("status") or "") != "verified":
            continue
        raw = row.get("kickoff")
        if not isinstance(raw, str) or not raw:
            continue
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            continue
        kickoffs.append(_naive_utc(parsed) if parsed.tzinfo else parsed)
    return kickoffs


def _state_for(mode: str) -> FeedState:
    """Return the state of one feed: status, results and per-book counts."""
    if mode == "live":
        return FeedState(
            live_status,
            cached_live_surebets,
            cached_live_matches,
            cached_live_match_groups_report,
            cached_live_per_bookie,
        )
    return FeedState(
        scan_status,
        cached_surebets,
        cached_matches,
        cached_match_groups_report,
        cached_per_bookie,
    )


def _bet_store_or_init() -> BetStore:
    """Return the manual bet log, initializing it on first use."""
    global _bet_store
    if _bet_store is None:
        _bet_store = BetStore(default_storage_path())
        _bet_store.initialize()
    return _bet_store


# ---------------------------------------------------------------------------
# Deep-link verifications (Task 12)
#
# `deep_link_verified` is the only flag that lets a pair reach `verified`, and
# it may only be set from a real check. The check itself costs a browser
# navigation per event, so it is on-demand and never part of a scan; its RESULT
# is stored here so the next scan's gate can see it without scraping again.
#
# A scan rebuilds every match from the scrapers, which all hardcode
# `deep_link_verified=False`, so a write into the cached matches alone would be
# wiped by the next scan within minutes. The store is therefore the durable
# record, keyed per mode (a live event id is not a prematch one) and bounded by
# a TTL: a bookmaker can retire an event at any time, and a dead link must stop
# unblocking `verified` on its own.
#
# TWO STORES, because the check answers two different questions and the sweep
# needs both:
#
# * `_deep_link_verifications` — PROOFS. "This link served this event." A
#   completed check that found nothing DELETES the entry, which is how a stale
#   proof is cleared. So this store cannot answer "did we look at it?", only
#   "did it pass?".
# * `_deep_link_decisions` — DECISIONS. "We looked at this event and reached a
#   verdict", including a verdict of `verified=False`. Without it, a book whose
#   links do not verify stores nothing at all and the sweep re-checks its first
#   `limit` events forever — the defect this store exists to close.
#
# Both are keyed `bookmaker|event_id`, both expire — on DIFFERENT clocks, and
# asymmetrically, because they are not the same kind of claim (see the lifetimes
# below) — and neither may be written from an ERRORED check: a navigation that
# never completed is neither a proof nor a failure, and treating it as either
# would drop an event that still needs checking.
# ---------------------------------------------------------------------------
DEEP_LINK_VERIFICATIONS_FILE = os.path.join(CACHE_DIR, "deep_link_verifications.json")
DEEP_LINK_DECISIONS_FILE = os.path.join(CACHE_DIR, "deep_link_decisions.json")
# A stored record may only keep unblocking `verified` while it is inside its
# lifetime, and BOTH lifetimes below are chosen against ONE measured number: how
# long a full pass over a book costs.
#
# THE MEASUREMENT (2026-09-26, from the live store): mozzartbet published 1,236
# prematch events with per-event ids; the sweep decided exactly 20 per call across
# 21 calls; the gap between one call finishing and the next had a median of 89.6s
# and spanned 83.6s-302.2s, the top two being operator pauses. So a pass is ~92
# minutes, and at 02:44 the newest of 412 stored proofs was 75 minutes old. Both
# lifetimes were then 60 minutes. A pass therefore could not hold its own result:
# the first proof a pass wrote died 32 minutes before the pass ended, the last
# proof died 32 minutes after, and at every moment in between no book held a
# complete set — so no group could reach `verified` and no surebet could exist.
# The pipeline was correct and unreachable.
#
# So the requirement is the same for both stores and it is not negotiable: one
# pass must fit inside the lifetime of what that pass writes. Both are stated in
# hours because the fact being certified — "this book still serves a per-event
# route for this id" — is a structural fact about a bookmaker's site, not a
# per-minute market reading, and it is the only thing either lifetime is guarding.
#
#   decision 6h  — a decision carries no verdict, only "a check completed", so it
#                  needs to outlive one pass and nothing more. It has a hard
#                  functional cost when it is too short: `_decided_event_ids`
#                  reads it, so a book whose first decisions expire mid-pass is
#                  offered them again before the pass reaches the back, and the
#                  sweep walks in circles and never reports itself converged. It
#                  has no safety cost at any length, because granting nothing is
#                  what a decision does.
#   proof     24h  — a proof is a POSITIVE fact and outlives the decision that
#                  produced it by 4x. A book's routes changing is a site change,
#                  not a market tick; a day is the order of magnitude, and it is
#                  15.6x the measured pass, so it absorbs a book growing to ~19,000
#                  events before it stops being true. The sweep, not the TTL, is
#                  what keeps this honest: a book that is being swept has its
#                  whole decision set expire every 6h, so a route that dies is
#                  caught within one decision lifetime plus one pass, and the 24h
#                  ceiling only ever binds on a book nobody has swept.
#
# What this does NOT buy, stated plainly: for a book nobody sweeps, a proof that
# has stopped being true can keep a group `verified` for up to 24h where it was
# 1h. The four things that stay in place are what keep that from being a wrong
# bet rather than a dead link — a retired event drops out of the feed on the next
# scan, a completed check that finds nothing POPS the proof, `?recheck=1` is the
# way back to a decided event, and the surebet itself is separately bounded by
# `EXPIRY_BUFFER_MINUTES` on kickoff and by `ODDS_TTL_SECONDS` on every leg.
DEEP_LINK_VERIFICATION_TTL_SECONDS = 24 * 3600
DEEP_LINK_DECISION_TTL_SECONDS = 6 * 3600
DEEP_LINK_VERIFY_DEFAULT_LIMIT = 5
DEEP_LINK_VERIFY_MAX_LIMIT = 20
_deep_link_verifications: dict[str, dict[str, dict]] = {}
_deep_link_decisions: dict[str, dict[str, dict]] = {}
_DEEP_LINK_LOCK = threading.Lock()
# One browser at a time: the check is the most expensive thing this server does.
# Serialising is not throttling, hence DEEP_LINK_VERIFY_RATE_LIMIT as well.
_deep_link_check_lock = asyncio.Lock()
# Per-client-IP window for the deep-link check, separate from the scan's.
_verify_link_request_times: dict[str, list[float]] = {}


def _deep_link_key(bookmaker: str, event_id: str) -> str:
    """Return the store key for one bookmaker's one event."""
    return f"{bookmaker}|{event_id}"


def _deep_link_record_is_fresh(record: dict | None, now: datetime | None = None) -> bool:
    """Return whether a stored verification is still inside its TTL.

    `None` is accepted so a caller may pass a lookup that missed without
    pre-checking it: a missing record is not a fresh record, and that is the
    whole answer.
    """
    if not isinstance(record, dict) or record.get("verified") is not True:
        return False
    raw = record.get("checked_at")
    if not isinstance(raw, str):
        return False
    try:
        checked_at = datetime.fromisoformat(raw)
    except ValueError:
        return False
    if checked_at.tzinfo is not None:
        checked_at = _naive_utc(checked_at)
    reference = now or utcnow()
    age = (reference - checked_at).total_seconds()
    return 0 <= age <= DEEP_LINK_VERIFICATION_TTL_SECONDS


def _load_deep_link_verifications() -> dict[str, dict[str, dict]]:
    """Load the store, dropping entries that are malformed or past their TTL."""
    state: dict[str, dict[str, dict]] = {}
    data = read_json(DEEP_LINK_VERIFICATIONS_FILE)
    if not isinstance(data, dict):
        return state
    for mode, entries in data.items():
        if not isinstance(mode, str) or not isinstance(entries, dict):
            continue
        fresh = {k: v for k, v in entries.items() if isinstance(k, str)
                 and _deep_link_record_is_fresh(v)}
        if fresh:
            state[mode] = fresh
    return state


def _save_deep_link_verifications(state: dict[str, dict[str, dict]]) -> None:
    atomic_write_json(DEEP_LINK_VERIFICATIONS_FILE, state, "deep_link_verifications")


def _record_deep_link_outcomes(mode: str, bookmaker: str, outcomes: list) -> None:
    """Store what a verification run proved, per mode.

    A proven link is recorded with a timestamp. A COMPLETED check that found
    nothing removes the entry, which is how a stale verification is cleared. A
    check that errored is ignored: absence of evidence is not evidence of
    absence, so a timeout must never revoke a proof.
    """
    now = utcnow().isoformat()
    with _DEEP_LINK_LOCK:
        entries = _deep_link_verifications.setdefault(mode, {})
        for outcome in outcomes:
            if outcome.error:
                continue
            if outcome.verified:
                entries[_deep_link_key(bookmaker, outcome.event_id)] = {
                    "verified": True,
                    "checked_at": now,
                    "url": outcome.url,
                }
            else:
                key = _deep_link_key(bookmaker, outcome.event_id)
                entries.pop(key, None)
        _save_deep_link_verifications(_deep_link_verifications)


def _deep_link_decision_is_fresh(record: dict, now: datetime | None = None) -> bool:
    """Return whether a stored DECISION is still inside its TTL.

    A decision carries no verdict, so there is nothing to check but the
    timestamp — the point of the record is that a check COMPLETED, and that is
    only true for as long as the operator is expected to trust it.
    """
    if not isinstance(record, dict):
        return False
    raw = record.get("checked_at")
    if not isinstance(raw, str):
        return False
    try:
        checked_at = datetime.fromisoformat(raw)
    except ValueError:
        return False
    if checked_at.tzinfo is not None:
        checked_at = _naive_utc(checked_at)
    reference = now or utcnow()
    age = (reference - checked_at).total_seconds()
    return 0 <= age <= DEEP_LINK_DECISION_TTL_SECONDS


def _load_deep_link_decisions() -> dict[str, dict[str, dict]]:
    """Load the decision store, dropping entries that are malformed or past TTL."""
    state: dict[str, dict[str, dict]] = {}
    data = read_json(DEEP_LINK_DECISIONS_FILE)
    if not isinstance(data, dict):
        return state
    for mode, entries in data.items():
        if not isinstance(mode, str) or not isinstance(entries, dict):
            continue
        fresh = {k: v for k, v in entries.items() if isinstance(k, str)
                 and _deep_link_decision_is_fresh(v)}
        if fresh:
            state[mode] = fresh
    return state


def _save_deep_link_decisions(state: dict[str, dict[str, dict]]) -> None:
    atomic_write_json(DEEP_LINK_DECISIONS_FILE, state, "deep_link_decisions")


def _record_deep_link_decisions(mode: str, bookmaker: str, outcomes: list) -> None:
    """Record which events a run reached a VERDICT on, per mode.

    Completed checks only. An errored check is recorded nowhere, which is what
    keeps the event eligible: a navigation that never completed decided nothing,
    so the next call must offer it again.

    Expired decisions are dropped on the way out, so a long-lived server's file
    cannot grow without bound.
    """
    now = utcnow()
    now_iso = now.isoformat()
    with _DEEP_LINK_LOCK:
        entries = _deep_link_decisions.setdefault(mode, {})
        for outcome in outcomes:
            if outcome.error:
                continue
            entries[_deep_link_key(bookmaker, outcome.event_id)] = {"checked_at": now_iso}
        fresh = {k: v for k, v in entries.items() if _deep_link_decision_is_fresh(v, now)}
        if len(fresh) != len(entries):
            entries.clear()
            entries.update(fresh)
        _save_deep_link_decisions(_deep_link_decisions)


def _decided_event_ids(
    mode: str, bookmaker: str, now: datetime | None = None
) -> set[str]:
    """Return the event ids this book has already been CHECKED on, in one mode.

    Read from the DECISION store and from nothing else — deliberately. A proof
    says the check passed, but the sweep's question is "did we look at it?", and
    conflating the two takes away a capability the store depends on: a link that
    has been proven can only STOP unblocking a `verified` group if it can be
    checked again and fail, so a decided event must be re-offered deliberately
    (`?recheck=1`) rather than being unable to be re-checked at all. The two
    stores now expire on different clocks, and that is no reason to read both:
    a completed check writes both, so the decision store alone still knows
    everything the sweep needs.

    Book-scoped (`bookmaker|event_id`), per mode, and TTL-filtered: another
    book's decisions, another mode's, and anything stale are all absent. The TTL
    is also what makes a pass finishable — see `DEEP_LINK_DECISION_TTL_SECONDS`,
    which is longer than a measured pass for exactly this reason.
    """
    reference = now or utcnow()
    prefix = f"{bookmaker}|"
    return {
        key[len(prefix):]
        for key, record in (_deep_link_decisions.get(mode) or {}).items()
        if key.startswith(prefix) and _deep_link_decision_is_fresh(record, reference)
    }


def _apply_deep_link_verifications(
    matches: list, mode: str, now: datetime | None = None
) -> int:
    """Mark matches whose link has a fresh stored verification; return the count.

    Only ever SETS the flag. Clearing happens where a completed check said the
    link is dead, so an unrelated stale store entry can never silently demote a
    match that a check has just proven. Entries that have aged past their TTL
    are pruned here, so a proof cannot outlive its window just because the
    server stayed up.
    """
    reference = now or utcnow()
    with _DEEP_LINK_LOCK:
        entries = _deep_link_verifications.get(mode)
        if not entries:
            return 0
        fresh = {k: v for k, v in entries.items() if _deep_link_record_is_fresh(v, reference)}
        pruned = len(fresh) != len(entries)
        entries.clear()
        entries.update(fresh)
    applied = 0
    for match in matches:
        is_dict = isinstance(match, dict)
        bookmaker = match.get("bookmaker") if is_dict else getattr(match, "bookmaker", "")
        raw_id = match.get("event_id") if is_dict else getattr(match, "event_id", "")
        event_id = "" if raw_id is None else str(raw_id)
        if not bookmaker or not event_id:
            continue
        record = fresh.get(_deep_link_key(str(bookmaker), event_id))
        if record is None:
            continue
        current = bool(match.get("deep_link_verified") if is_dict
                       else getattr(match, "deep_link_verified", False))
        if current:
            continue
        if is_dict:
            match["deep_link_verified"] = True
        else:
            match.deep_link_verified = True
        applied += 1
    if pruned:
        _save_deep_link_verifications(_deep_link_verifications)
    return applied


async def _run_link_verification(
    bookmaker: str,
    matches: list,
    mode: str = "prematch",
    live: bool = False,
    limit: int | None = None,
    offset: int = 0,
    settled: set[str] | frozenset[str] = frozenset(),
) -> Any:
    """Run the Playwright deep-link check. The endpoint's only browser seam."""
    from server.deeplink_verifier import verify_bookmaker

    return await verify_bookmaker(
        bookmaker, matches, mode=mode, live=live, limit=limit, offset=offset, settled=settled
    )


def _load_history() -> None:
    """Restore scan history, migrating the JSON store into SQLite once."""
    global scan_history, _storage, _bet_store
    try:
        if _bet_store is None:
            _bet_store = BetStore(default_storage_path())
            _bet_store.initialize()
        if _storage is None:
            _storage = Storage(default_storage_path())
            _storage.initialize()
            migrated = _storage.migrate_json(
                history_path=_HISTORY_FILE,
                decisions_path=SUPPRESSED_CANDIDATES_FILE,
            )
            logger.info(
                "Storage ready: %s scan rows, %s decisions migrated",
                migrated["scans"],
                migrated["decisions"],
            )
        rows = _storage.list_scans(limit=_HISTORY_MAX)
        if rows:
            scan_history = rows
        elif os.path.exists(_HISTORY_FILE):
            loaded = read_json(_HISTORY_FILE)
            if isinstance(loaded, list):
                scan_history = loaded
        logger.info("Loaded %s scan history entries", len(scan_history))
    except Exception as e:
        logger.warning(f"History load failed: {e}")


def _save_history() -> None:
    """Persist the JSON compatibility export."""
    _save_quietly(_HISTORY_FILE, scan_history, "scan_history", what="History")


def _append_history(num_groups: int, mode: str) -> None:
    """Record the completed scan in history (newest first)."""
    state = _state_for(mode)
    entry = {
        "mode": mode,
        "scan_time": state.status.last_scan_time.isoformat() if state.status.last_scan_time else utcnow().isoformat(),
        "total_matches": state.status.total_matches,
        "match_groups": num_groups,
        "surebets_found": state.status.surebets_found,
        "per_bookie": dict(state.per_bookie),
        "errors": list(state.status.errors),
        # M2-4: `candidate_queue` keeps its old meaning — every pair the walk
        # found, not the capped queue — so old and new rows stay comparable. The
        # retained split lives in `candidate_retained` (JSON export; the SQLite
        # schema keeps its fixed columns).
        "candidate_queue": int(
            (candidate_totals.get(mode) or {}).get("found")
            or len(_candidates_for(mode))
        ),
        "candidate_actionable": int(
            (candidate_totals.get(mode) or {}).get("actionable_found")
            or sum(
                1
                for candidate in _candidates_for(mode).values()
                if candidate.alias_actionable
            )
        ),
        "candidate_retained": len(_candidates_for(mode)),
    }
    scan_history.insert(0, entry)
    del scan_history[_HISTORY_MAX:]
    if _storage is not None:
        try:
            _storage.append_scan(entry)
        except Exception as exc:  # the JSON export still carries the row
            logger.warning("Scan history SQLite append failed: %s", exc)
    _save_history()


# ---------------------------------------------------------------------------
# Candidate generation
# ---------------------------------------------------------------------------
# A candidate is a same-event claim the certainty gate refused. It is queued for
# a human reviewer; nothing in this section can approve one, and no model is
# consulted to order the queue.

CANDIDATE_KICKOFF_WINDOW_MIN = 30   # wider than verified (15) so near-misses become review items
CANDIDATE_TEAM_SIM_MIN = 70
# The queue can hold five figures after a full scan and the review tab polls
# every 30s, so the endpoint serves a bounded page. 100 cards is a payload a
# browser re-renders comfortably, and because the queue is ordered by
# actionability the first page is the part a reviewer actually works through.
CANDIDATE_PAGE_SIZE = 100
CANDIDATE_PAGE_MAX = 500
# M2-4: the RETAINED queue is capped. The operator's history peaked at 14,249
# pairs of which at most 473 were actionable, and every poll walked all of them.
# The cap keeps the top N in the existing priority order and the found/retained/
# dropped numbers are reported, so nothing is trimmed silently. 0 disables it.
CANDIDATE_QUEUE_MAX = int(os.getenv("CANDIDATE_QUEUE_MAX", "2000"))
# The pair walk trims its transient list to this multiple of the cap, so a
# 14k-pair scan does not have to hold every Pair before it is trimmed once. The
# trim uses the same total order, so the final top N is identical.
CANDIDATE_TRIM_FACTOR = 4





def _decision_still_stands(candidate_id: str, link_blocked: bool) -> bool:
    """Whether a recorded decision still describes the claim the pair makes now.

    A record with no premise was written before this check existed; it is honoured
    exactly as it was.
    """
    recorded = _suppressed_premises.get(candidate_id)
    return recorded is None or recorded == review.decision_premise(link_blocked)


def _verified_group_index(groups: list[MatchGroup]) -> dict[str, int]:
    """Map each match the matcher verified to the group that verified it."""
    index: dict[str, int] = {}
    for number, group in enumerate(groups):
        for match in group.matches:
            index.setdefault(match_side_key(match), number)
    return index


















def _mismatched_league_pair(
    left: Match, right: Match, reasons: list[str]
) -> tuple[str, str] | None:
    """The two league labels, ordered, when the gate refused the pair on league."""
    league_labels = (
        left.league_normalized or left.league,
        right.league_normalized or right.league,
    )
    if (
        "league_mismatch" in reasons
        and all(league_labels)
        and league_labels[0] != league_labels[1]
    ):
        return (
            (league_labels[0], league_labels[1])
            if league_labels[0] < league_labels[1]
            else (league_labels[1], league_labels[0])
        )
    return None


def _pair_side(match: Match) -> PairSide:
    """The card's view of one listing."""
    return PairSide(
        bookmaker=match.bookmaker,
        event_ref=match_event_ref(match),
        home_team=match.home_team,
        away_team=match.away_team,
        league=match.league,
        league_normalized=match.league_normalized,
        link_verified=match.deep_link_verified,
    )


def _kickoff_buckets(all_matches: list[Match]) -> dict[int, list[Match]]:
    """Matches by kickoff bucket; a listing without a kickoff is in none."""
    buckets: dict[int, list[Match]] = {}
    for match in all_matches:
        bucket = kickoff_bucket(match)
        if bucket is not None:
            buckets.setdefault(bucket, []).append(match)
    return buckets


def _build_candidates(
    all_matches: list[Match],
    matcher: MatchMatcher,
    groups: list[MatchGroup] | None = None,
) -> tuple[dict[str, CandidateReview], list[FoundPair], dict[str, int]]:
    """Find plausible same-event pairs the matcher could not verify (M2-1).

    Pure CPU over the scan's matches, so `_collect_candidates` runs it in a
    worker thread: the pair walk and the gate calls were part of the ~100 s
    block that used to hold the event loop. Returns the retained queue, the
    ordered `FoundPair`s it was cut from (ordered so the pairs a reviewer could
    close come first), and the found/retained/dropped numbers the cap must report
    (M2-4).

    Pairs are discovered with a kickoff-bucket index (not an O(n^2) sweep) and a
    cheap team-token prefilter before the full gate runs. A pair a human already
    decided on is not re-queued while the state that decision was taken on still
    holds.
    """
    gate = CertaintyGate(
        kickoff_window_minutes=CANDIDATE_KICKOFF_WINDOW_MIN,
        league_equivalences=getattr(matcher, "_equivalences", set()),
    )
    # Second gate, reused for the "would an approval fix this?" question. Built by
    # `review.what_if_gate` so it decides with the verified window, not this wider one.
    what_if_gate = review.what_if_gate(matcher)
    # The declared equivalences are the base every hypothetical resets to; the
    # gate object is reused, so a proposal can never leak into the next pair.
    base_equivalences = set(what_if_gate.league_equivalences)
    ledger = getattr(matcher, "_ledger", None)
    gate.normalize(all_matches)

    buckets = _kickoff_buckets(all_matches)
    # SR12-6: one token set per match for the whole walk — a match in bucket N
    # is scored both as a "here" member and as the next bucket's "following"
    # member, so building it per appearance did the same work twice.
    tokens_by_id: dict[int, TeamTokens] = {}

    def pair(match: Match) -> tuple[Match, TeamTokens]:
        teams = tokens_by_id.get(id(match))
        if teams is None:
            teams = tokens_by_id[id(match)] = TeamTokens.of(match)
        return match, teams

    # The candidate gate carries no alias allowlist on purpose: an allowlisted
    # alias is already proven, so those pairs must not come back for review.
    verified_in_group = _verified_group_index(groups or [])
    decided = set(_suppressed_candidates)
    seen_pairs: set[str] = set()
    found: list[FoundPair] = []
    # M2-4: how many pairs the walk produced versus how many survive the cap.
    # Counted as pairs are found, because the transient list may be trimmed.
    found_count = 0
    actionable_found = 0
    closeable_found = 0
    cap = CANDIDATE_QUEUE_MAX

    for index in sorted(buckets):
        # Same and next bucket only: every pair inside the 30-minute candidate
        # window lands in the same or an adjacent bucket, and this compares each
        # adjacent pair exactly once.
        here = [pair(match) for match in buckets[index]]
        following = [pair(match) for match in buckets.get(index + 1, [])]
        # SR12-6: one pooled list per bucket: iterating `pool[position+1:]` by
        # index replaces the fresh `here[position+1:] + following` list that
        # used to be built for every left listing.
        pool = here + following
        for position, (left, left_teams) in enumerate(here):
            left_book = left.bookmaker
            for right_index in range(position + 1, len(pool)):
                right, right_teams = pool[right_index]
                if left_book == right.bookmaker:
                    continue
                similarity = team_similarity(left_teams, right_teams)
                if similarity < CANDIDATE_TEAM_SIM_MIN:
                    continue
                pair_key = canonical_pair_key(left, right)
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                review_id = candidate_id(pair_key)
                left_group = verified_in_group.get(match_side_key(left))
                if left_group is not None and left_group == verified_in_group.get(
                    match_side_key(right)
                ):
                    continue  # the matcher already proved this pairing
                result = gate.evaluate_pair(left, right)
                if result.status == "verified":
                    continue  # already handled by the matcher's verified group
                # Read the premise off the verdict rather than off the card, so a
                # decided pair is judged on the same facts the card showed.
                link_blocked = bool(set(result.reasons) & LINK_REJECTION_REASONS)
                if review_id in decided and _decision_still_stands(
                    review_id, link_blocked
                ):
                    continue  # a human already decided this exact pair
                positions = review.team_positions(left, right)
                entries = review.alias_entries(positions)
                actionable = review.alias_actionable(
                    result.reasons, positions, left, right, what_if_gate
                )
                league_pair = _mismatched_league_pair(left, right, result.reasons)
                action = review.what_if_action(
                    result.reasons,
                    entries,
                    league_pair,
                    left,
                    right,
                    what_if_gate,
                    alias_actionable=actionable,
                    base_equivalences=base_equivalences,
                )
                remediation = review.build_remediation(
                    reasons=result.reasons,
                    entries=entries,
                    league_pair=league_pair,
                    action=action,
                    left=left,
                    right=right,
                    ledger=ledger,
                    confidence=similarity / 100.0,
                )
                found.append(FoundPair(
                    candidate=CandidateReview(
                        id=review_id,
                        home_team=left.home_team,
                        away_team=left.away_team,
                        league=left.league,
                        kickoff=left.kickoff,
                        bookmakers=sorted([left.bookmaker, right.bookmaker]),
                        side_a=_pair_side(left),
                        side_b=_pair_side(right),
                        team_positions=positions,
                        alias_actionable=actionable,
                        link_blocked=link_blocked,
                        rule_rejections=result.reasons,
                        remediation=remediation,
                        created_at=utcnow(),
                    ),
                    alias_actionable=actionable,
                    closeable=remediation.closeable,
                    human_blockers=len(
                        [r for r in result.reasons if r not in LINK_REJECTION_REASONS]
                    ),
                    kickoff_delta_minutes=kickoff_delta_minutes(left, right),
                    team_similarity=similarity,
                    left=left,
                    right=right,
                ))
                found_count += 1
                if actionable:
                    actionable_found += 1
                if remediation.closeable:
                    closeable_found += 1
                # M2-4: bound the transient list while walking, with the same
                # total order the final cut uses, so a five-figure scan does not
                # hold every pair at once. A total order makes the trim exact:
                # an entry dropped here can never be in the final top N.
                if cap > 0 and len(found) > cap * CANDIDATE_TRIM_FACTOR:
                    found.sort(key=pair_priority)
                    del found[cap:]

    # What a reviewer can act on first, then the fewest remaining blockers, then
    # the tightest kickoff and closest names. The cap is taken from the top of
    # this order, so it lands on pairs a human could actually close.
    found.sort(key=pair_priority)
    kept = found[:cap] if cap > 0 else found
    candidates = {pair.candidate.id: pair.candidate for pair in kept}
    logger.info(
        f"Review candidates: {len(candidates)} retained of {found_count} unverified "
        f"pairs from {len(all_matches)} matches "
        f"({actionable_found} alias-actionable, {closeable_found} closeable by a "
        f"proposed mapping, {len(decided)} suppressed by earlier decisions, "
        f"cap {cap or 'off'})"
    )
    stats = {
        "found": found_count,
        "retained": len(kept),
        "dropped": found_count - len(kept),
        "cap": cap,
        "actionable_found": actionable_found,
        "closeable_found": closeable_found,
    }
    return candidates, kept, stats


async def _collect_candidates(
    all_matches: list[Match],
    matcher: MatchMatcher,
    groups: list[MatchGroup] | None = None,
    *,
    stats: dict[str, int] | None = None,
) -> dict[str, CandidateReview]:
    """Build the review queue off the event loop (M2-1, M11-5).

    The pair walk is CPU, so it runs in a worker thread; nothing here touches the
    network. ``stats`` receives the found/retained/dropped numbers (M2-4) when the
    caller has somewhere to keep them; it is optional so the offline callers and
    the tests that only care about the queue stay unchanged.
    """
    candidates, kept, build_stats = await asyncio.to_thread(
        _build_candidates, all_matches, matcher, groups
    )
    if stats is not None:
        stats.update(build_stats)
    return candidates


# ---------------------------------------------------------------------------
# Background scan task
# ---------------------------------------------------------------------------

def _book_backoff_interval(mode: str) -> int:
    """The effective scan interval in minutes, never zero.

    The dashboard's schedule override wins over the env value
    (`prematch_schedule_minutes`); reading the env constant alone gave a
    5-minute cooldown under a 10-minute dashboard schedule, so an open breaker
    was closed again before the next scheduled scan instead of skipping it.
    A disabled schedule still needs a positive base cooldown: the breaker
    opens when a manual scan keeps failing too.
    """
    del mode  # one schedule since live (in-play) matches were removed
    return prematch_schedule_minutes() or 5


def _breaker(mode: str, bookmaker: str) -> BookCircuitBreaker:
    """The process-wide SR2-6 breaker for one feed of one book.

    The base cooldown is the mode's scan interval, so an open breaker skips the
    next scheduled scans rather than firing between them; it doubles on every
    consecutive open and caps at `BOOK_BACKOFF_MAX_MINUTES`.

    `breaker_for` applies options only when it creates the breaker, so the
    base cooldown is re-applied here: a schedule changed from the dashboard
    takes effect on the breaker's next trip.
    """
    open_seconds = _book_backoff_interval(mode) * 60.0
    breaker = breaker_for(
        mode,
        bookmaker,
        failure_threshold=BOOK_BACKOFF_AFTER_FAILURES,
        open_seconds=open_seconds,
        max_open_seconds=BOOK_BACKOFF_MAX_MINUTES * 60.0,
    )
    breaker.open_seconds = open_seconds
    return breaker


def _breaker_snapshots(mode: str) -> dict[str, dict[str, Any]]:
    """Every book's breaker state for one feed, keyed by book id."""
    return {book: _breaker(mode, book).snapshot() for book in BOOKMAKERS}


def _record_book_result(mode: str, bookmaker: str, kind: ScrapeKind) -> None:
    """Feed one completed attempt's kind to the book's breaker."""
    _breaker(mode, bookmaker).record(kind)


def _record_breaker_metrics(mode: str) -> None:
    """Publish every book's breaker state as gauges after a scan.

    One gauge per (book, state) with value 1 for the current state and 0 for
    the others, so a dashboard can alert on `state="open"` without decoding
    numbers. The failure and cooldown gauges are diagnostics.
    """
    for book, snapshot in _breaker_snapshots(mode).items():
        for state in (CLOSED, OPEN, HALF_OPEN):
            metrics.set_gauge(
                "bh_book_breaker_state",
                1.0 if snapshot["state"] == state else 0.0,
                mode=mode,
                book=book,
                state=state,
            )
        metrics.set_gauge(
            "bh_book_breaker_failures",
            snapshot["consecutive_failures"],
            mode=mode,
            book=book,
        )
        metrics.set_gauge(
            "bh_book_breaker_cooldown_seconds",
            snapshot["cooldown_remaining_seconds"],
            mode=mode,
            book=book,
        )


def _metric_book(
    mode: str,
    bookmaker: str,
    kind: ScrapeKind,
    *,
    legacy: str | None = None,
) -> None:
    """Count one book's result in both the old outcome and the new kind.

    ``bh_book_results_total`` keeps its historical ``outcome`` label so
    existing dashboards do not change meaning; ``bh_book_kinds_total`` is the
    SR2-1 taxonomy. An exception is still counted as ``outcome="error"`` in the
    old metric while its exact kind is ``timeout``, ``blocked`` and so on.
    """
    metrics.inc(
        "bh_book_results_total",
        mode=mode,
        book=bookmaker,
        outcome=legacy or legacy_outcome(kind),
    )
    metrics.inc("bh_book_kinds_total", mode=mode, book=bookmaker, kind=kind.value)


def _metric_browser_opened(delta: int) -> None:
    """Track how many browser slots are in use against BROWSER_CONCURRENCY."""
    metrics.add_gauge("bh_browser_slots_in_use", delta)


def _init_metric_baseline() -> None:
    """Publish zero-valued series so a fresh process is scrapable immediately.

    Without this, a counter that has not been touched yet is absent from the
    exposition, and an alert expression cannot distinguish "zero" from "this
    build never registered the metric".
    """
    for metric_mode in ("prematch", "live"):
        metrics.inc("bh_scans_started_total", 0, mode=metric_mode)
        metrics.inc("bh_scans_completed_total", 0, mode=metric_mode)
        metrics.inc("bh_scans_failed_total", 0, mode=metric_mode)
        metrics.inc("bh_scan_seconds_total", 0, mode=metric_mode)
        metrics.set_gauge("bh_scan_duration_seconds", 0, mode=metric_mode)
        metrics.inc("bh_surebets_found_total", 0, mode=metric_mode)
        metrics.set_gauge("bh_surebets_found", 0, mode=metric_mode)
        metrics.inc(
            "bh_surebets_dropped_total", 0, mode=metric_mode, reason="price_outlier"
        )
        metrics.set_gauge("bh_candidate_queue_size", 0, mode=metric_mode)
        metrics.set_gauge("bh_candidates_found", 0, mode=metric_mode)
        metrics.set_gauge("bh_coverage_flags", 0, mode=metric_mode)
        metrics.inc("bh_coverage_flags_total", 0, mode=metric_mode)
        metrics.set_gauge("bh_cardinality_flags", 0, mode=metric_mode)
        metrics.inc("bh_cardinality_flags_total", 0, mode=metric_mode)
        metrics.set_gauge("bh_mapping_coverage_ratio", 0, mode=metric_mode)
        metrics.inc("bh_unmapped_market_rows_total", 0, mode=metric_mode)
    for book in BOOKMAKERS:
        for metric_mode in ("prematch", "live"):
            metrics.set_gauge(
                "bh_book_last_success_timestamp_seconds",
                0,
                mode=metric_mode,
                book=book,
            )
    metrics.set_gauge("bh_browser_slots_in_use", 0)
    metrics.set_gauge("bh_cache_budget_bytes", CACHE_SIZE_BUDGET_BYTES)


_init_metric_baseline()


def _record_coverage_metrics(
    mode: str,
    coverage_report: dict[str, Any],
    mapping_report: dict[str, Any],
    cardinality_report: dict[str, Any],
) -> None:
    """Publish the coverage-budget, mapping and cardinality series for one scan."""
    flags = int(coverage_report.get("flag_count") or 0)
    metrics.set_gauge("bh_coverage_flags", flags, mode=mode)
    metrics.inc("bh_coverage_flags_total", flags, mode=mode)
    cardinality_flags = int(cardinality_report.get("flag_count") or 0)
    metrics.set_gauge("bh_cardinality_flags", cardinality_flags, mode=mode)
    metrics.inc("bh_cardinality_flags_total", cardinality_flags, mode=mode)
    ratio = mapping_report.get("coverage")
    metrics.set_gauge(
        "bh_mapping_coverage_ratio",
        float(ratio) if ratio is not None else 0.0,
        mode=mode,
    )
    metrics.inc(
        "bh_unmapped_market_rows_total",
        int(mapping_report.get("unmapped_total") or 0),
        mode=mode,
    )


def _track_zero_result(mode: str, reason: str) -> int:
    """Count consecutive scans with a watched zero-result reason."""
    streaks = _zero_result_streaks.setdefault(mode, {})
    for key in list(streaks):
        if key != reason:
            streaks[key] = 0
    if reason in _ZERO_RESULT_ALERT_REASONS:
        streaks[reason] = streaks.get(reason, 0) + 1
        return streaks[reason]
    return 0


def _record_scan_cost_metrics(report: dict[str, Any]) -> None:
    """Publish per-book cost gauges; an unmeasured value is absent, not zero."""
    mode = str(report.get("mode") or "")
    rates = book_failure_rates(_scan_cost_history, mode)
    for book, record in (report.get("books") or {}).items():
        if not isinstance(record, dict):
            continue
        metrics.set_gauge(
            "bh_book_seconds",
            float(record.get("wall_seconds") or 0.0),
            mode=mode,
            book=book,
        )
        for field, metric in (
            ("browser_seconds", "bh_book_browser_seconds"),
            ("requests", "bh_book_requests"),
            ("bytes", "bh_book_bytes"),
        ):
            value = record.get(field)
            if value is not None:
                metrics.set_gauge(metric, float(value), mode=mode, book=book)
        rate = rates.get(book)
        if rate is not None:
            metrics.set_gauge(
                "bh_book_failure_rate", float(rate), mode=mode, book=book
            )


def learn_scan_mappings(
    matches: list[Match],
    scan: str,
    ledger_path: str | None = None,
) -> dict[str, Any]:
    """Learn from one real scan and persist the ledger before matching.

    The matcher is constructed after this call, so the aliases learned from this
    very scan are available to it. A failure is reported to the caller and never
    stops the scan.
    """
    ledger = MappingLedger(ledger_path).load() if ledger_path else MappingLedger().load()
    ledger, report = learn(matches, ledger, scan=scan)
    ledger.prune()
    ledger.save()
    # SR12-8: the grouping matcher that follows reads this very version, so
    # it is offered instead of parsed again; nothing mutates it from here.
    share_saved(ledger)
    return report.to_dict()


def _setup_only_failures(state: "_ScrapeState") -> set[str]:
    """Books that failed on this machine before any request (SR11-6).

    Both halves must hold: the failure is a ``LocalSetupError`` and the book's
    cost record observed no request. A failure after a request keeps today's
    recovery rule.
    """
    return {
        book
        for book in state.setup_failed
        if not (state.scan_costs.get(book) or {}).get("requests")
        and not state.per_bookie.get(book)
    }


async def _integrity_stage(
    mode: str,
    is_live: bool,
    groups: list[MatchGroup],
    all_matches: list[Match],
    status: ScanStatus,
    per_bookie: dict[str, int],
    now: datetime,
    not_observed: set[str] | None = None,
) -> tuple[Any, set[str]]:
    """Refuse frozen prices, score the feeds, and name the quarantined books.

    M10-9 stage. N0-2: the per-book price observations are updated and frozen
    rows refused *before* the scorecard and the pricing pass read the groups.
    P0-7: the scorecard quarantines stale, empty, broken-set or high-outlier
    books, and those books are removed from the copies given to the engine and
    the price guard. Returns the stale-price result (for the scan's notes) and
    the quarantined bookmaker set.
    """
    stale_result = await asyncio.to_thread(
        evaluate_stale_prices,
        groups,
        _stale_price_store.get(mode) or {},
        mode=mode,
        now=now,
        ttl_sec=LIVE_ODDS_TTL_SECONDS if is_live else ODDS_TTL_SECONDS,
    )
    _stale_price_store[mode] = stale_result.store
    _stale_price_evidence[mode] = stale_result.evidence
    _stale_price_checked_at[mode] = stale_result.checked_at.isoformat()
    if stale_result.evidence:
        logger.warning(
            "Frozen-price quarantine: %s row(s) refused (%s)",
            len(stale_result.evidence),
            ", ".join(
                f"{book}={count}"
                for book, count in sorted(stale_result.by_book.items())
            ),
        )
    enabled_bookmakers = {
        bookmaker: str(config["name"])
        for bookmaker, config in BOOKMAKERS.items()
        if _is_enabled(bookmaker)
    }
    _feed_integrity[mode] = await asyncio.to_thread(
        compute_feed_integrity,
        mode=mode,
        bookmakers=enabled_bookmakers,
        matches=all_matches,
        groups=groups,
        progress=dict(status.bookmaker_progress),
        counts=dict(per_bookie),
        errors=list(status.errors),
        previous=_feed_integrity.get(mode) or {},
        now=now,
        ttl_sec=LIVE_ODDS_TTL_SECONDS if is_live else ODDS_TTL_SECONDS,
        stale_price_rows=stale_result.by_book,
        cardinality_flags=cardinality_quarantine_reasons(
            _cardinality.get(mode) or {}
        ),
        not_observed=not_observed,
    )
    return stale_result, quarantined_books(_feed_integrity[mode])


async def _publish_caches_stage(
    mode: str,
    groups: list[MatchGroup],
    scan_finished_at: datetime,
    live_surebets: list[Surebet],
    all_matches: list[Match],
    surebets_cache: list[dict],
    matches_cache: list[dict],
    report_cache: list[dict],
) -> None:
    """Serialise the scan's payloads and persist them (M10-9 stage).

    Serialising and writing tens of megabytes both run in a worker thread; the
    serving caches are rewritten in place (a rebind would leave the endpoint
    reading the old list). The diagnostics are written beside the cache file.
    """
    surebets_payload, matches_payload = await asyncio.to_thread(
        _serialise_scan_caches, live_surebets, all_matches
    )
    surebets_cache[:] = surebets_payload
    matches_cache[:] = matches_payload
    await asyncio.to_thread(
        _persist_scan_state,
        mode,
        len(groups),
        scan_finished_at,
        matches_cache,
        report_cache,
    )


async def _opportunity_stage(
    mode: str,
    scan_metrics: ScanMetrics,
    surebets: list[Surebet],
    price_dropped: list[Any],
    scan_finished_at: datetime,
) -> None:
    """Summarise the pricing pass and record the opportunity aggregates (M10-9).

    P0-6: the summary is built from the boards this scan actually priced, so the
    denominator and the crossing keys match what was served. The zero-result
    streak is tracked after the summary and the coverage state is saved after the
    streak, because the streak is part of that state.
    """
    summary = await asyncio.to_thread(
        _summarize_pricing,
        scan_metrics,
        surebets,
        price_dropped,
        mode,
        scan_finished_at,
    )
    summary["zero_result_streak"] = _track_zero_result(
        mode, str(summary.get("zero_result_reason") or "")
    )
    _opportunity_by_mode[mode] = summary
    _near_misses_by_mode[mode] = near_misses(scan_metrics.boards)
    _opportunity_history.insert(0, summary)
    del _opportunity_history[_OPPORTUNITY_HISTORY_MAX:]
    _save_coverage_budget()


def _publish_stage(
    mode: str,
    duration_seconds: float,
    books_ok: list[str],
    groups: list[MatchGroup],
    live_surebets: list[Any],
    dropped_count: int,
    surebets: list[Any],
    status: ScanStatus,
    matches_cache: list[dict],
    cache_bytes: int,
) -> None:
    """Log the completion line and queue the alerts (M10-9 stage).

    The log fields are the scan's shape, never a secret or an odds payload. The
    alerts are decided here and delivered off the scan path (P1-5/N1-2): an
    alert failure must never fail the scan that found it. The surebet message
    itself was already queued before the persist step (D4,
    `_notify_surebet_alerts`), so only the feed and health alerts remain.
    """
    logger.info(
        "scan complete",
        extra={
            "mode": mode,
            "duration_seconds": duration_seconds,
            "books": len(books_ok),
            "books_total": sum(1 for book in BOOKMAKERS if _is_enabled(book)),
            "groups": len(groups),
            "surebets": len(live_surebets),
            "drops": dropped_count,
            "cache_bytes": cache_bytes,
        },
    )
    _notify_scan_alerts(
        mode,
        [],
        status,
        matches_cache,
        cache_bytes=cache_bytes,
    )


def _scan_metrics_stage(
    mode: str,
    scan_started_monotonic: float,
    stage_seconds: dict[str, float],
    status: ScanStatus,
    is_live: bool,
    all_matches: list[Match],
    live_surebets: list[Any],
    dropped_count: int,
) -> tuple[float, int, list[str]]:
    """Publish the completion metrics; return duration, cache bytes, books seen.

    M10-9 stage.

    M10-8: the stage timings go on the model (so `/api/status` carries them) and
    on one gauge per stage. The rest is the scan's shape: duration, counts, what
    the price guard dropped and the cache size against its
    budget. Pure bookkeeping — nothing here changes what was priced.

    Shared by the Python and the Rust post-scrape paths, so both publish the
    same series; the drop count is all either path needs of the dropped rows.
    """
    duration_seconds = round(time.perf_counter() - scan_started_monotonic, 3)
    stage_seconds["total"] = duration_seconds
    status.stage_seconds = dict(stage_seconds)
    for stage, seconds in status.stage_seconds.items():
        metrics.set_gauge("bh_scan_stage_seconds", seconds, mode=mode, stage=stage)
    cache_file = _LIVE_CACHE_FILE if is_live else _PREMATCH_CACHE_FILE
    cache_bytes = views.cache_size(cache_file)
    books_ok = sorted({match.bookmaker for match in all_matches})
    metrics.set_gauge("bh_scan_duration_seconds", duration_seconds, mode=mode)
    metrics.inc("bh_scan_seconds_total", duration_seconds, mode=mode)
    metrics.inc("bh_scans_completed_total", mode=mode)
    metrics.inc("bh_surebets_found_total", len(live_surebets), mode=mode)
    metrics.set_gauge("bh_surebets_found", len(live_surebets), mode=mode)
    metrics.inc(
        "bh_surebets_dropped_total",
        dropped_count,
        mode=mode,
        reason="price_outlier",
    )
    metrics.set_gauge("bh_cache_size_bytes", cache_bytes, mode=mode)
    metrics.set_gauge("bh_cache_budget_bytes", CACHE_SIZE_BUDGET_BYTES)
    return duration_seconds, cache_bytes, books_ok


async def _collect_scrape_results(
    mode: str,
    results: list[Any],
    lag_task: asyncio.Task[None],
    loop_lag: dict[str, float],
    status: ScanStatus,
    book_matches: dict[str, list[Match]],
) -> tuple[float, list[Match]]:
    """Stop the lag probe, record its number, and flatten what the books returned.

    M10-9 stage (end of the scrape). The probe is cancelled only after one yield,
    so a pending tick records its overshoot first; the loop-lag gauge is
    published here. A gather exception is a scan error, never a failed scan, and
    the listings are built in config order from the books that finished — a
    cancelled gather must never lose what the other books already returned.
    """
    await asyncio.sleep(0)
    lag_task.cancel()
    try:
        await lag_task
    except (asyncio.CancelledError, Exception):  # noqa: BLE001 — a probe never fails a scan
        pass
    loop_lag_max = round(max(0.0, loop_lag["max"]), 3)
    metrics.set_gauge("bh_event_loop_lag_max_seconds", loop_lag_max, mode=mode)
    for res in results:
        if isinstance(res, Exception):
            logger.error(f"Scraper gather exception: {res}")
            status.errors.append(f"Scraper error: {str(res)[:200]}")
    matches = [
        match for bookie_id in BOOKMAKERS for match in book_matches.get(bookie_id, [])
    ]
    return loop_lag_max, matches


async def _candidates_stage(
    mode: str,
    all_matches: list[Match],
    matcher: MatchMatcher,
    groups: list[MatchGroup],
    totals: dict[str, dict[str, int]],
    status: ScanStatus,
) -> None:
    """Rebuild the review queue from this scan's matches (M10-9 stage).

    Ambiguous pairings the gate refused become review items; the queue is
    rebuilt every scan so it only ever mirrors the current feed. A failure is a
    scan error, never a failed scan: the queue is emptied and the numbers reset
    so a stale queue cannot be read as this scan's.
    """
    queue = _candidates_for(mode)
    try:
        queue.clear()
        candidate_stats: dict[str, int] = {}
        queue.update(
            await _collect_candidates(
                all_matches, matcher, groups, stats=candidate_stats
            )
        )
        totals[mode] = candidate_stats
    except Exception as e:  # noqa: BLE001 — a review queue never fails a scan
        queue.clear()
        totals[mode] = {}
        logger.error("❌ Candidate collection failed: %s", e, exc_info=True)
        status.errors.append(f"Candidate review failed: {str(e)[:200]}")


async def _feed_diagnostics_stage(
    mode: str,
    scan_started_at: datetime,
    all_matches: list[Match],
    unmapped_before: dict[str, int],
    unmapped_family_before: dict[str, int],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Evaluate and record the feed diagnostics (M10-9 stage).

    Coverage budget, cardinality floor and mapping coverage in one worker call,
    then their bounded trend point, their metrics and the budget file. N1-2: the
    unmapped counters are cumulative, so the caller snapshots them before the
    scrape and this stage diffs them; SR8-3: only the attributed subset is
    judged. Returns the three reports for the caller's later use.
    """
    coverage_report, cardinality_report, mapping_report = await asyncio.to_thread(
        _evaluate_feed_diagnostics,
        mode,
        all_matches,
        unmapped_before,
        dict(unmapped_markets),
        unmapped_family_before,
        dict(unmapped_in_family),
    )
    _coverage_trend[mode] = (
        _coverage_trend[mode]
        + [
            {
                "scan_time": scan_started_at.isoformat(timespec="seconds"),
                "flag_count": coverage_report["flag_count"],
                "unmapped_rows": mapping_report["unmapped_total"],
                "mapping_coverage": mapping_report["coverage"],
                "denominator": mapping_report["denominator"],
            }
        ]
    )[-_COVERAGE_TREND_MAX:]
    _save_coverage_budget()
    _feed_diagnostics_accounting(mode, coverage_report, cardinality_report, mapping_report)
    return coverage_report, cardinality_report, mapping_report


def _feed_diagnostics_accounting(
    mode: str,
    coverage_report: dict[str, Any],
    cardinality_report: dict[str, Any],
    mapping_report: dict[str, Any],
) -> None:
    """Publish the feed-diagnostic metrics and warnings for one scan.

    Shared by the Python and the Rust post-scrape paths: the reports are the
    same shapes either way (`_coverage_budget[mode]`, `_cardinality[mode]`,
    `_mapping_coverage[mode]`).
    """
    _record_coverage_metrics(
        mode, coverage_report, mapping_report, cardinality_report
    )
    if cardinality_report.get("flag_count"):
        logger.warning(
            "Cardinality floor: %s book/sport feed(s) below baseline in %s",
            cardinality_report["flag_count"],
            mode,
        )
    if coverage_report.get("flag_count"):
        logger.warning(
            "Coverage budget: %s material drop(s) in %s",
            coverage_report["flag_count"],
            mode,
        )
    if mapping_report.get("below_floor"):
        logger.warning(
            "Mapping coverage: %s/%s rows in priced families mapped in %s "
            "(floor %.2f; %s unpriced rows excluded)",
            mapping_report.get("numerator"),
            mapping_report.get("denominator"),
            mode,
            MAPPING_COVERAGE_FLOOR,
            mapping_report.get("unpriced_unmapped"),
        )


async def _grouping_stage(all_matches: list[Match]) -> tuple[MatchMatcher, list[MatchGroup]]:
    """Group the normalized listings (M10-9 stage: grouping).

    The matcher is built here rather than in `run_scan` so a test that patches
    `api.MatchMatcher` still reaches it (a module-level function in this file
    resolves the module global). Grouping is the CPU-heavy step and runs in a
    worker thread.
    """
    matcher = await asyncio.to_thread(MatchMatcher)
    groups = await asyncio.to_thread(matcher.group_matches, all_matches)
    return matcher, groups


async def _skin_and_report_stage(
    mode: str,
    matcher: MatchMatcher,
    groups: list[MatchGroup],
    report_cache: list[dict[str, Any]],
) -> None:
    """Measure price-source twins, then rebuild the group report (M10-9 stage).

    P2-7: the measurement is registered *after* the grouping pass — a measured
    twin changes what is priced, never event identity. The report rows are the
    dashboard's group list, rebuilt in place.
    """
    skin_matrix = await asyncio.to_thread(measure_price_agreement, groups)
    new_twins = await asyncio.to_thread(apply_measured_twins, skin_matrix)
    _skin_detection[mode] = {
        "matrix": skin_matrix,
        "summary": skin_summary(skin_matrix),
        "warnings": declared_twin_warnings(skin_matrix),
        "new_twins": [list(pair) for pair in new_twins],
    }
    if new_twins:
        logger.warning(
            "Measured identical price sources: %s",
            ", ".join(f"{left}+{right}" for left, right in new_twins),
        )
    report_cache.clear()
    report_cache.extend(await asyncio.to_thread(matcher.get_match_report, groups))


async def _pricing_stage(
    engine: ArbitrageEngine,
    mode: str,
    pricing_groups: list[MatchGroup],
    is_live: bool,
    metrics: ScanMetrics,
) -> tuple[list[Surebet], list[Any]]:
    """Price the verified groups and apply the price guard (M10-9 stage).

    Dust-level profit is included on purpose (P1-6): the dashboard filters and
    highlights by tier, and dropping it here would hide a real gap. The price
    guard can only remove a surebet whose leg is a consensus outlier; a dropped
    row is returned so the scan can report why. The `price_guard` mark is closed
    by the caller between the two halves.
    """
    surebets = await asyncio.to_thread(
        engine.find_surebets,
        pricing_groups,
        min_profit=DUST_PROFIT_PERCENT,
        investment=DEFAULT_INVESTMENT,
        allow_past_kickoffs=is_live,
        enabled_markets=_enabled_markets(),
        mode=mode,
        metrics=metrics,
    )
    price_dropped: list[Any] = []
    if PRICE_GUARD_ENABLED:
        surebets, price_dropped = await asyncio.to_thread(
            filter_price_outliers, surebets, pricing_groups
        )
    return surebets, price_dropped


async def _closing_capture_stage(
    mode: str,
    groups: list[MatchGroup],
    scan_finished_at: datetime,
    quarantined: set[str],
    status: ScanStatus,
) -> None:
    """Record closing odds for the bet log (M10-9 stage: closing capture).

    A measurement, never a settlement: a failure is recorded as a scan error and
    the scan carries on with what it already priced. Lives in this module so the
    names it reads (`_bet_store_or_init`, `CLOSING_CAPTURE_CUTOFF_MINUTES`,
    `_closing_capture`) stay resolvable from `server.api` for the tests.
    """
    try:
        _closing_capture[mode] = await asyncio.to_thread(
            _bet_store_or_init().capture_closing,
            groups,
            now=scan_finished_at,
            mode=mode,
            cutoff_minutes=CLOSING_CAPTURE_CUTOFF_MINUTES,
            excluded_books=quarantined,
        )
    except Exception as exc:  # noqa: BLE001 — a measurement never fails a scan
        logger.warning("Closing-line capture failed: %s", exc)
        status.errors.append(f"Closing-line capture failed: {str(exc)[:200]}")


def _finish_scan_cost(
    mode: str,
    scan_started_at: datetime,
    scan_costs: dict[str, dict[str, Any]],
    loop_lag_seconds: float | None = None,
) -> dict[str, Any]:
    """Build, remember and persist the per-book cost record (M2-1 worker)."""
    report = build_scan_report(
        mode, scan_started_at, scan_costs, loop_lag_seconds=loop_lag_seconds
    )
    _scan_cost[mode] = report
    _scan_cost_history.insert(0, report)
    del _scan_cost_history[_SCAN_COST_HISTORY_MAX:]
    _save_scan_cost()
    return report


def _evaluate_feed_diagnostics(
    mode: str,
    all_matches: list[Match],
    unmapped_before: dict[str, int],
    unmapped_now: dict[str, int],
    unmapped_family_before: dict[str, int],
    unmapped_family_now: dict[str, int],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Coverage, cardinality and mapping diagnostics for one scan (M2-1 worker).

    P2-9: compare with the rolling median before the matcher runs; a
    peer-populated zero is a flag, not a quiet day. SR4-5: a feed that keeps a
    few events but loses most of them is a silent drop, quarantined through feed
    integrity below. N1-2/SR8-3: mapped rows / (mapped + newly unmapped rows in
    priced families) is why the cumulative counters' deltas are passed in. Each
    walks every match's markets, so this is the kind of CPU that must not run on
    the event loop while the dashboard polls.
    """
    coverage_counts = coverage_snapshot(all_matches)
    coverage_report = evaluate_coverage_budget(
        coverage_counts, _coverage_history[mode]
    )
    _coverage_budget[mode] = coverage_report
    _coverage_history[mode] = push_coverage_history(
        _coverage_history[mode], coverage_counts
    )
    cardinality_counts = cardinality_snapshot(all_matches)
    cardinality_report = evaluate_cardinality(
        cardinality_counts, _cardinality_history[mode]
    )
    _cardinality[mode] = cardinality_report
    _cardinality_history[mode] = push_cardinality_history(
        _cardinality_history[mode], cardinality_counts
    )
    mapping_report = evaluate_mapping_coverage(
        all_matches,
        unmapped_before,
        unmapped_now,
        attributed_before=unmapped_family_before,
        attributed_after=unmapped_family_now,
        floor=MAPPING_COVERAGE_FLOOR,
        min_rows=MAPPING_COVERAGE_MIN_ROWS,
    )
    _mapping_coverage[mode] = mapping_report
    return coverage_report, cardinality_report, mapping_report


def _summarize_pricing(
    scan_metrics: ScanMetrics,
    surebets: list[Any],
    price_dropped: list[dict[str, Any]],
    mode: str,
    scan_finished_at: datetime,
) -> dict[str, Any]:
    """Aggregate the priced boards and their lifetime crossings (M2-1 worker)."""
    summary = summarize_scan(
        scan_metrics,
        surebets,
        price_dropped,
        mode=mode,
        scan_time=scan_finished_at,
        floor_profit_percent=DUST_PROFIT_PERCENT,
    )
    tracked = _crossing_lifetimes.setdefault(mode, {})
    update_lifetimes(tracked, scan_metrics.boards, scan_finished_at)
    summary["lifetime"] = lifetime_distribution(tracked, scan_finished_at)
    summary["tracked_crossings"] = len(tracked)
    return summary


def _serialise_scan_caches(
    live_surebets: list[Any], all_matches: list[Match]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Dump the served payloads once, off the loop (M2-1 worker).

    A real scan's matches dump to a ~27 MB JSON document; doing that per model on
    the event loop was part of the block.
    """
    return (
        [surebet.model_dump(mode="json") for surebet in live_surebets],
        [match.model_dump(mode="json") for match in all_matches],
    )


@dataclass
class _ScrapeState:
    """What the scrape stage's helpers read (M10-9: one parameter)."""

    mode: str
    is_live: bool
    scheduled: bool
    scan_started_at: datetime
    scan_costs: dict[str, dict[str, Any]]
    status: ScanStatus
    book_matches: dict[str, list[Match]]
    per_bookie: dict[str, int]
    # SR11-6: books whose only failure happened on this machine before a request.
    setup_failed: set[str] = dataclass_field(default_factory=set)


def _skip_book(
    mode: str,
    state: _ScrapeState,
    bookie_id: str,
    *,
    uses_browser: bool,
    note: str,
) -> list[Match]:
    """Record a book that is not scraped this scan (M10-9; no request is made).

    A skipped book still gets a cost record and a progress state, so the
    dashboard can say *why* it is missing instead of showing a silent gap. The
    record is written into the scan's own dicts, never a copy.
    """
    begin_book(bookie_id, mode, uses_browser=uses_browser)
    state.scan_costs[bookie_id] = (
        finish_book(
            ScrapeKind.SKIPPED.value,
            kind=ScrapeKind.SKIPPED.value,
            note=note,
        )
        or {}
    )
    state.status.bookmaker_progress[bookie_id] = "skipped"
    _metric_book(mode, bookie_id, ScrapeKind.SKIPPED)
    return []


def _scrape_timed_out(
    state: "_ScrapeState", bookie_id: str, config: dict, deadline: float
) -> tuple[ScrapeKind, str, str]:
    """Record a book that exceeded its own adapter deadline (M10-9 stage).

    SR2-5: one adapter may not run longer than its policy budget. The timeout
    cancels the scrape, the book is reported as an error and the breaker is
    charged — this one is the book being slow, not our scan-level deadline.
    """
    kind = ScrapeKind.TIMEOUT
    outcome = legacy_outcome(kind)
    note = f"adapter deadline {deadline:g}s exceeded"
    state.status.bookmaker_progress[bookie_id] = "error"
    state.status.errors.append(f"{config['name']}: {note}")
    _record_book_result(state.mode, bookie_id, kind)
    _metric_book(state.mode, bookie_id, kind, legacy="error")
    logger.warning("⏱ Scrape deadline — %s: %s", config["name"], note)
    return kind, outcome, note


def _within_horizon(
    matches: list[Match], scan_started_at: datetime
) -> tuple[list[Match], int]:
    """Drop listings past `PREMATCH_HORIZON_DAYS` (E6); return them counted.

    The operator does not want surebets that far ahead, and they carry the
    lowest limits. A listing with no kickoff stays: the gate refuses it.
    """
    if PREMATCH_HORIZON_DAYS <= 0:
        return matches, 0
    cutoff = _naive_utc(scan_started_at) + timedelta(days=PREMATCH_HORIZON_DAYS)
    kept = [
        match
        for match in matches
        if match.kickoff is None or _naive_utc(match.kickoff) <= cutoff
    ]
    return kept, len(matches) - len(kept)


def _scrape_succeeded(
    state: "_ScrapeState",
    bookie_id: str,
    config: dict,
    scraper: Any,
    matches: list[Match],
) -> tuple[ScrapeKind, str]:
    """Account for a book that returned (M10-9 stage: the success path).

    SR10-7: a book that degraded its own traffic to protect a failing endpoint
    reports it once — a note, not a book failure, and the matches it did return
    are priced. A missing `fetched_at` is stamped from the scan clock (defense in
    depth), then the result is classified and recorded.
    """
    adapter_note = getattr(scraper, "last_scrape_note", None)
    if adapter_note:
        state.status.notes.append(f"{config['name']}: {adapter_note}")
    # M10-16: listings the parser dropped are a note when they pass 5 %.
    skip_note = parse_skip_note(config["name"], current_parse_skipped(), len(matches))
    if skip_note:
        state.status.notes.append(skip_note)
    for match in matches:
        if not match.fetched_at:
            match.fetched_at = state.scan_started_at

    # The book's health is judged on what it returned; the horizon cut after it
    # is the operator's choice, never a book failure.
    kind = classify_scrape(matches)
    outcome = legacy_outcome(kind)
    matches, beyond = _within_horizon(matches, state.scan_started_at)
    if beyond:
        state.status.notes.append(
            f"{config['name']}: {beyond} listing(s) kick off more than "
            f"{PREMATCH_HORIZON_DAYS} days ahead and were left out"
        )
    state.status.bookmaker_progress[bookie_id] = "done"
    state.status.bookmakers_done.append(config["name"])
    state.status.total_matches += len(matches)
    state.per_bookie[bookie_id] = len(matches)
    state.book_matches[bookie_id] = matches
    _record_book_result(state.mode, bookie_id, kind)
    _metric_book(state.mode, bookie_id, kind)
    if kind is ScrapeKind.OK:
        metrics.set_gauge(
            "bh_book_last_success_timestamp_seconds",
            datetime.now(UTC).timestamp(),
            mode=state.mode,
            book=bookie_id,
        )
    logger.info(
        f"✅ {config['name']}: {len(matches)} "
        f"{'live' if state.is_live else 'prematch'} matches scraped"
    )
    return kind, outcome


def _scrape_cancelled(
    state: "_ScrapeState", bookie_id: str, config: dict
) -> tuple[ScrapeKind, str]:
    """Record a book cancelled at the scan deadline (M10-9 stage: cancel arm).

    The book is missing from the scan and the others still price. This is **not**
    charged to the book's breaker — our own deadline is not the book failing —
    and a half-open probe the attempt reserved is released (a neutral kind does
    that), or a cancelled scan would keep the book benched forever.
    """
    kind = ScrapeKind.TIMEOUT
    note = "cancelled at the scan deadline"
    state.status.bookmaker_progress[bookie_id] = "error"
    _record_book_result(state.mode, bookie_id, ScrapeKind.SKIPPED)
    _metric_book(state.mode, bookie_id, kind, legacy="error")
    logger.warning("⏱ Scrape cancelled — %s: %s", config["name"], note)
    return kind, note


def _scrape_failed(
    state: "_ScrapeState", bookie_id: str, config: dict, error: BaseException
) -> tuple[ScrapeKind, str]:
    """Record a book whose scrape raised (M10-9 stage: error arm).

    The failure is classified and charged to the book's breaker — this one
    *is* the book failing.
    """
    kind = classify_exception(error)
    if is_local_setup_failure(error):
        state.setup_failed.add(bookie_id)
    note = f"{type(error).__name__}: {str(error)[:200]}"
    error_msg = f"{config['name']}: {str(error)[:200]}"
    state.status.bookmaker_progress[bookie_id] = "error"
    state.status.errors.append(error_msg)
    _record_book_result(state.mode, bookie_id, kind)
    _metric_book(state.mode, bookie_id, kind, legacy="error")
    logger.error(f"❌ Scrape error — {error_msg}", exc_info=True)
    return kind, note


def _scrape_finish(
    state: "_ScrapeState",
    bookie_id: str,
    kind: ScrapeKind,
    outcome: str,
    note: str,
    matches: list[Match],
    sem: Any,
) -> None:
    """Record the book's cost and release its browser slot (M10-9 stage: finally).

    Runs on every path — success, timeout, cancellation, unexpected error — so a
    book always has a cost record and a browser slot is never leaked.
    """
    state.scan_costs[bookie_id] = (
        finish_book(
            outcome,
            kind=kind.value,
            note=note,
            matches=len(matches),
            markets=sum(len(m.markets) for m in matches),
        )
        or {}
    )
    if sem:
        sem.release()
        _metric_browser_opened(-1)


async def _scrape_phase(state: "_ScrapeState", mark: Any) -> tuple[float, list[Match]]:
    """Run every enabled book and collect what they returned (M10-9 stage).

    One Chromium for the whole scan (SR3-3) with a fresh context per book; the
    tasks are created *inside* the pools so each inherits the pool's context —
    a context var copied at creation is how the shared per-book HTTP client
    reaches the adapter. The M10-8 lag probe is created before the tasks and
    given its first timestamp, or a blocking adapter would delay the probe's own
    start and the overshoot would read zero.
    """
    state.status.current_bookmaker = "Scraping all bookmakers..."
    # SR3-3: one Chromium for the whole scan; every book gets a fresh context.
    async with transport_pool(), browser_pool():
        loop_lag = {"max": 0.0}

        async def _lag_probe() -> None:
            while True:
                tick = time.perf_counter()
                await asyncio.sleep(0.25)
                loop_lag["max"] = max(
                    loop_lag["max"], time.perf_counter() - tick - 0.25
                )

        lag_task = asyncio.create_task(_lag_probe(), name=f"scan:{state.mode}:lag")
        await asyncio.sleep(0)
        tasks = [
            asyncio.create_task(
                _scrape_book(state, bid, cfg), name=f"scan:{state.mode}:{bid}"
            )
            for bid, cfg in BOOKMAKERS.items()
        ]
        results = await _scrape_gather(state, tasks, mark)

    return await _collect_scrape_results(
        state.mode, results, lag_task, loop_lag, state.status, state.book_matches
    )


def _scan_setup(status: ScanStatus, per_bookie: dict[str, int]) -> None:
    """Reset the feed's state for a new scan (M10-9 stage: setup).

    M2-3: the cached health summary describes the *previous* scan, so it is
    dropped here and the new scan's progress becomes visible on the next poll.
    Counts are rebuilt per scan: a book disabled since the last one must not keep
    reporting its old count.
    """
    status.is_scanning = True
    status.bookmakers_done = []
    status.bookmaker_progress = {}
    status.errors = []
    status.notes = []
    status.total_matches = 0
    status.surebets_found = 0
    _reset_health_cache()
    status.current_bookmaker = "Starting..."
    per_bookie.clear()


def _scan_guard_notes(
    state: "_ScrapeState", all_matches: list[Match], per_bookie: dict[str, int]
) -> None:
    """Say what the scan noticed about the feeds themselves (M10-9 stage).

    Two warnings, both of them "the numbers may look fine for a bad reason":
    a book that reported success with nothing (usually blocked or changed, not a
    quiet night), and an odds-age spread above 90 s (P0-1: the legs may be stale
    even though every book answered).
    """
    if not all_matches:
        return
    for bookie_id, config in BOOKMAKERS.items():
        if state.status.bookmaker_progress.get(bookie_id) == "done" and not per_bookie.get(
            bookie_id
        ):
            state.status.errors.append(
                f"{config['name']}: returned no matches (feed empty, blocked or changed?)"
            )
            logger.warning(f"⚠️ {config['name']} returned no {state.mode} matches")

    times = [
        _naive_utc(match.fetched_at)
        if match.fetched_at and match.fetched_at.tzinfo
        else match.fetched_at
        for match in all_matches
        if match.fetched_at
    ]
    if not times:
        return
    spread = (max(times) - min(times)).total_seconds()  # type: ignore[operator]
    if spread > 90:
        logger.warning(
            f"Odds age spread {spread:.0f}s exceeds 90s — results may be stale"
        )
        state.status.notes.append(
            f"Odds age spread {spread:.0f}s — verify before betting"
        )


async def _learning_stage(
    state: "_ScrapeState", all_matches: list[Match], scan_started_at: datetime
) -> None:
    """Learn team aliases and league equivalences from this scan (M10-9 stage).

    Only above `MIN_LEARN_MATCHES` and only with `AUTO_LEARN_MAPPINGS`: a tiny
    scan proves nothing, and a deployment may have turned learning off. A
    failure is a scan error, never a failed scan — the matches are already
    scraped and still price.
    """
    if not (AUTO_LEARN_MAPPINGS and len(all_matches) >= MIN_LEARN_MATCHES):
        return
    global last_learning_report
    try:
        learned = await asyncio.to_thread(
            learn_scan_mappings,
            all_matches,
            scan_started_at.isoformat(timespec="seconds"),
        )
        diff = learned.get("diff", {})
        last_learning_report = {
            "scan": learned.get("scan", ""),
            "matches": learned.get("matches", 0),
            "pairs_considered": learned.get("pairs_considered", 0),
            "counts": learned.get("counts", {}),
            "diff": {
                "counts": diff.get("counts", {}),
                "added": len(diff.get("added", [])),
                "changed": len(diff.get("changed", [])),
            },
        }
        logger.info(
            "Mapping learning: %s accepted, %s quarantined",
            last_learning_report["counts"].get("accepted", 0),
            last_learning_report["counts"].get("quarantined", 0),
        )
    except Exception as exc:  # noqa: BLE001 — learning never fails a scan
        logger.error("Mapping learning failed: %s", exc, exc_info=True)
        state.status.errors.append(f"Mapping learning failed: {str(exc)[:200]}")


async def _scrape_gather(
    state: "_ScrapeState", tasks: list[asyncio.Task[list[Match]]], mark: Any
) -> list[Any]:
    """Run the scrape tasks under the scan deadline (M10-9 stage).

    On the deadline the still-running books are cancelled and their cleanup is
    awaited — a browser book releases its context *before* the pools close the
    shared browser and HTTP clients — so the books that returned still price.
    A cleanup that overruns is reported, never fatal.
    """
    try:
        async with asyncio.timeout(SCRAPER_SCAN_TIMEOUT_SECONDS):
            results = await asyncio.gather(*tasks, return_exceptions=True)
            mark("scrape")
            return list(results)
    except TimeoutError:
        for task in tasks:
            task.cancel()
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                timeout=_DEADLINE_CLEANUP_SECONDS,
            )
        except TimeoutError:
            logger.warning(
                "⏱ scan deadline: %d book(s) did not finish cleanup in %gs",
                sum(1 for task in tasks if not task.done()),
                _DEADLINE_CLEANUP_SECONDS,
            )
        note = (
            f"scan deadline {SCRAPER_SCAN_TIMEOUT_SECONDS:g}s reached; "
            "books still running were cancelled"
        )
        logger.warning("⏱ %s", note)
        state.status.errors.append(note)
        return [task.result() if task.done() and not task.cancelled() else None for task in tasks]


async def _scrape_book(state: "_ScrapeState", bookie_id: str, config: dict) -> list[Match]:
    """Scrape one book for this scan (M10-9 stage; was the nested `scrape_one`).

    The skeleton only: the three skip routes are `_scrape_preflight`, and each
    outcome is its own function (`_scrape_succeeded`, `_scrape_timed_out`,
    `_scrape_cancelled`, `_scrape_failed`, `_scrape_finish`), so the shared
    `finally` bookkeeping cannot be skipped by an arm.
    """
    uses_browser = bookie_id in PLAYWRIGHT_BOOKIES
    if not _scrape_preflight(state, bookie_id, config):
        return []
    begin_book(bookie_id, state.mode, uses_browser=uses_browser)
    matches: list[Match] = []
    kind = ScrapeKind.PARSE_ERROR
    outcome = legacy_outcome(kind)  # noqa: F841 — replaced by each arm's kind
    note = ""
    state.status.bookmaker_progress[bookie_id] = "scraping"
    state.status.current_bookmaker = f"Scraping {config['name']}..."
    # Limit concurrent Playwright browsers
    sem = _browser_sem if bookie_id in PLAYWRIGHT_BOOKIES else None
    if sem:
        await sem.acquire()
        _metric_browser_opened(1)
    try:
        scraper_class = SCRAPERS.adapter(bookie_id)
        if not scraper_class:
            note = "no scraper registered"
            kind = ScrapeKind.PARSE_ERROR
            state.status.bookmaker_progress[bookie_id] = "error"
            _metric_book(state.mode, bookie_id, kind, legacy="error")
            return []

        scraper = scraper_class()
        policy = policy_for(bookie_id, state.mode)
        # SR2-5: one adapter may not run longer than its policy budget.
        # The timeout cancels the scrape; a browser book closes its
        # context in its own finally, so nothing is left running.
        try:
            async with asyncio.timeout(policy.adapter_deadline):
                # One call with the uniform scan clock. Every adapter
                # takes all three keywords (scrapers/protocol.BookAdapter,
                # pinned by tests/test_adapter_protocol.py); the old
                # TypeError-message fallback could scrape a book twice
                # (M9-3: reliability changes never add traffic).
                matches = await scraper.scrape(
                    live=state.is_live,
                    scan_time=state.scan_started_at,
                    sports_wanted=ENABLED_SPORTS,
                )
        except TimeoutError:
            kind, outcome, note = _scrape_timed_out(
                state, bookie_id, config, policy.adapter_deadline
            )
            return []
        # SR10-7: a book that degraded its own traffic to protect a
        # failing endpoint reports it once. It is a note, not a book
        # failure: the matches it did return are priced.
        kind, outcome = _scrape_succeeded(
            state, bookie_id, config, scraper, matches
        )
        return matches

    except asyncio.CancelledError:
        kind, note = _scrape_cancelled(state, bookie_id, config)
        outcome = legacy_outcome(kind)
        raise
    except Exception as e:
        kind, note = _scrape_failed(state, bookie_id, config, e)
        outcome = legacy_outcome(kind)
        return []
    finally:
        _scrape_finish(state, bookie_id, kind, outcome, note, matches, sem)



def _scrape_preflight(state: "_ScrapeState", bookie_id: str, config: dict) -> bool:
    """Decide whether this book is scraped at all (M10-9 stage: the skip checks).

    Three skips, each recorded rather than silent: a runtime-disabled book, a
    feed that does not serve this mode over our transport (SR8-1, accepted
    limitation 2026-11-12 — probing it spent requests on a feed that cannot
    answer and reported the empty result as a failure on every live scan), and
    an open circuit breaker. Returns True when the book should be scraped.
    """
    uses_browser = bookie_id in PLAYWRIGHT_BOOKIES
    if not _is_enabled(bookie_id):
        _skip_book(state.mode, state, bookie_id, uses_browser=uses_browser, note="disabled by runtime toggle")
        return False
    declaration = DECLARATIONS.get(bookie_id)
    if state.is_live and declaration is not None and not declaration.live_coverage:
        reason = "live not covered (accepted limitation)"
        _skip_book(state.mode, state, bookie_id, uses_browser=uses_browser, note=reason)
        state.status.notes.append(f"{config['name']}: {reason}")
        return False
    breaker = _breaker(state.mode, bookie_id)
    if state.scheduled and not breaker.allow():
        _skip_book(state.mode, state, bookie_id, uses_browser=uses_browser, note="circuit breaker open")
        state.status.errors.append(
            f"{config['name']}: circuit breaker open, next probe in "
            f"{breaker.snapshot()['cooldown_remaining_seconds']:.0f}s"
        )
        return False
    return True


def _persist_scan_state(
    mode: str,
    group_count: int,
    scan_finished_at: datetime,
    matches_cache: list[dict[str, Any]],
    report_cache: list[dict[str, Any]],
) -> None:
    """Write the scan's caches and diagnostics (M2-1 worker).

    The cache write is tens of megabytes plus several sibling JSON files. A
    cancelled scan can leave an in-flight worker finishing after the await is
    cancelled; every write here re-reads the shared state at call time and is
    idempotent, so it cannot publish an older result than the state already
    holds.
    """
    _save_cache(mode)
    _save_opportunity_metrics()
    _save_feed_integrity()
    _save_stale_price_state()
    _refresh_pairing_summary(mode, matches_cache, report_cache, scan_finished_at)


# SR12-11: the next scan of a mode waits here until the previous scan's
# candidate tail is done, so two scans never share the queue or the status.
_scan_tail_locks: dict[str, asyncio.Lock] = {}


async def run_scan(
    mode: str = "prematch",
    scheduled: bool = False,
) -> None:
    """Execute a full scan of all enabled bookmakers concurrently.

    `mode` selects the feed: "prematch" (future matches) or "live" (in-play).
    Each mode has its own status object and cache file.
    Every scan is advisory: it publishes what the gate verified and nothing
    else. (M11-7 retired the record-only and paper runs; their SQLite tables are
    left untouched in existing databases.)
    Uniform `scan_started_at` (naive UTC) is passed to all scrapers so date
    windows are identical (P0-5) and odds can be age-checked (P0-1).
    SR12-11: the review-candidate queue and the history row are built after
    the scan has published its surebets and cleared `is_scanning`.
    """
    lock = _scan_tail_locks.setdefault(mode, asyncio.Lock())
    async with lock:
        tail = await _scan_and_publish(mode, scheduled)
        if tail is not None:
            await _candidates_tail(mode, tail)


@dataclass
class _CandidateTail:
    """What the post-publish candidate tail reads from one scan (SR12-11)."""

    status: ScanStatus
    matcher: MatchMatcher | None
    groups: list[Any]
    all_matches: list[Match]
    scan_finished_at: datetime
    scan_id: str
    precomputed_candidates: dict[str, CandidateReview] | None = None


async def _candidates_tail(mode: str, tail: _CandidateTail) -> None:
    """Build the review queue, then write the scan's history row (SR12-11).

    The queue is diagnostics and never changes what was priced, so it runs
    after the dashboard can already read the surebets. The history row and the
    candidate trend carry the queue counts, so they are written after it. A
    failure here is logged and kept in the scan's errors; the scan stands.
    """
    token = set_scan_id(tail.scan_id)
    started = time.perf_counter()
    try:
        if tail.precomputed_candidates is None:
            if tail.matcher is None:  # fail closed: a tail without either source is invalid
                raise RuntimeError("candidate tail has no matcher or precomputed result")
            await _candidates_stage(
                mode,
                tail.all_matches,
                tail.matcher,
                tail.groups,
                candidate_totals,
                tail.status,
            )
        seconds = round(time.perf_counter() - started, 3)
        tail.status.stage_seconds = {**(tail.status.stage_seconds or {}), "candidates": seconds}
        metrics.set_gauge("bh_scan_stage_seconds", seconds, mode=mode, stage="candidates")
        queue = _candidates_for(mode)
        metrics.set_gauge("bh_candidate_queue_size", len(queue), mode=mode)
        metrics.set_gauge(
            "bh_candidates_found",
            int((candidate_totals.get(mode) or {}).get("found") or len(queue)),
            mode=mode,
        )
        await asyncio.to_thread(
            _record_scan_history, mode, len(tail.groups), tail.scan_finished_at
        )
    except Exception as exc:  # noqa: BLE001 — the scan already published
        logger.error("Post-scan candidate tail failed: %s", exc, exc_info=True)
        tail.status.errors.append(f"Scan history failed: {str(exc)[:200]}")
    finally:
        _reset_health_cache()
        reset_scan_id(token)


def _record_scan_history(mode: str, group_count: int, scan_finished_at: datetime) -> None:
    """Append the history row and the candidate trend point (worker)."""
    _append_history(group_count, mode)
    _record_candidate_trend(mode, scan_finished_at)


class _RustCoreFailure(RuntimeError):
    """The Rust core failed before any Rust output was applied."""


# The Rust core reads one snapshot of the shared runtime state (mapping
# ledger, feed integrity, stale prices, diagnostics, open bets) and returns
# the next version of it. Prematch and live scans run concurrently (one tail
# lock per mode), so the snapshot -> run -> apply section is serialised across
# modes: a second scan's snapshot is always taken after the first scan's
# output was applied, and a stale snapshot can never overwrite newer state.
# Only the post-scrape section waits here; scraping still overlaps. One lock
# per event loop, because an asyncio.Lock binds to the loop it first waits on.
_rust_post_scrape_locks: dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}


def _rust_post_scrape_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    for known in [item for item in _rust_post_scrape_locks if item.is_closed()]:
        _rust_post_scrape_locks.pop(known, None)
    return _rust_post_scrape_locks.setdefault(loop, asyncio.Lock())


async def _rust_post_scrape(
    mode: str,
    scrape_state: _ScrapeState,
    all_matches: list[Match],
    scan_started_at: datetime,
    scan_started_monotonic: float,
    scan_id: str,
    unmapped_before: tuple[dict[str, int], dict[str, int]],
    clock: "_StageClock",
) -> _CandidateTail | None:
    """Run the complete post-scrape core in Rust and publish its canonical output."""
    from server import rust_engine

    status = scrape_state.status
    async with _rust_post_scrape_lock():
        clock.mark("rust_wait")
        output: dict[str, Any] | None = None
        try:
            # Payload construction dumps every listing; it belongs off the loop.
            payload, snapshot = await asyncio.to_thread(
                rust_engine.prepare,
                mode,
                all_matches,
                now=scan_started_at,
                status=status,
                per_bookie=scrape_state.per_bookie,
                not_observed=_setup_only_failures(scrape_state),
                unmapped_before=unmapped_before,
            )
            output = await rust_engine.run_pipeline_in_thread(payload)
            # Decoding is inside the fallback boundary: an output that does not
            # validate into the server's types is a core failure, applied nowhere.
            product = await asyncio.to_thread(rust_engine.decode_output, mode, output)
        except asyncio.CancelledError:
            # Cancelled (a shutdown mid-scan): this output is applied nowhere,
            # so its learned-ledger temp file must not stay in config/generated/.
            rust_engine.discard_ledger_file(output)
            raise
        except Exception as exc:  # noqa: BLE001 — no Rust output has been applied yet
            rust_engine.discard_ledger_file(output)
            logger.error("Rust post-scrape core failed: %s", exc, exc_info=True)
            raise _RustCoreFailure(str(exc)) from exc
        clock.mark("rust")
        # D4: the surebet message is queued before `apply_payload` writes the
        # scan caches, so the alert does not wait on the large persist.
        _notify_surebet_alerts(mode, list(output.get("surebets") or []))

        # Applying output is deliberately outside the fallback boundary: a
        # partial state write must fail the scan, never fall through into a
        # second pipeline over half-mutated operator state.
        finished = await asyncio.to_thread(
            rust_engine.apply_payload, mode, output, product=product, snapshot=snapshot
        )
        clock.mark("apply")

    state = _state_for(mode)
    _feed_diagnostics_accounting(
        mode,
        product.coverage_report,
        product.cardinality_report,
        product.mapping_report,
    )
    quarantined = sorted(quarantined_books(_feed_integrity.get(mode) or {}))
    if quarantined:
        logger.warning("Quarantined from pricing: %s", ", ".join(quarantined))
    duration_seconds, cache_bytes, books_ok = _scan_metrics_stage(
        mode,
        scan_started_monotonic,
        clock.seconds,
        status,
        mode == "live",
        all_matches,
        state.surebets,
        product.price_dropped_count,
    )
    _publish_stage(
        mode,
        duration_seconds,
        books_ok,
        output["groups"],
        state.surebets,
        product.price_dropped_count,
        state.surebets,
        status,
        state.matches,
        cache_bytes,
    )
    return _CandidateTail(
        status=status,
        matcher=None,
        groups=output["groups"],
        all_matches=all_matches,
        scan_finished_at=finished,
        scan_id=scan_id,
        precomputed_candidates=product.candidates,
    )


async def _scan_and_publish(mode: str, scheduled: bool) -> _CandidateTail | None:
    """Scrape, group, price and publish one scan; the tail's inputs on success.
    """
    is_live = mode == "live"
    # SR8-2: each scan logs a drift signature once, not once per response.
    begin_structural_drift_scan()
    state = _state_for(mode)
    status = state.status
    report_cache = state.report
    per_bookie = state.per_bookie
    scan_started_at = utcnow()
    scan_started_monotonic = time.perf_counter()
    scan_id = new_request_id()
    scan_token = set_scan_id(scan_id)
    clock = _StageClock()
    _mark = clock.mark
    metrics.inc("bh_scans_started_total", mode=mode)
    unmapped_before, unmapped_family_before = _unmapped_snapshot()

    try:
        # M9-10: the flag that makes the feed "scanning" is set *inside* the
        # try. It used to be set before it, so an exception in the reset block
        # below (or in the initial setup) returned without ever reaching the
        # `finally` that clears it, and the feed stayed "scanning" for ever.
        _scan_setup(status, per_bookie)

        # --- Scrape each enabled bookmaker (P2: browser concurrency cap) ---
        # M10-9: one object holds what the scrape stage writes, so the helpers
        # take one parameter instead of six — and they mutate the same dicts the
        # scan reads afterwards, never a copy.
        scrape_state = _new_scrape_state(
            mode, is_live, scheduled, scan_started_at, status, per_bookie
        )

        # Run all scrapers concurrently. The transport pool owns one HTTP
        # client per book for this scan and closes them when the gather
        # returns, so pagination and retries reuse the same connection.
        loop_lag_max, all_matches = await _scrape_phase(scrape_state, _mark)

        # N1-3: one bounded per-book cost record for this scan.
        await _scan_cost_stage(scrape_state, loop_lag_max)

        _scan_guard_notes(scrape_state, all_matches, per_bookie)

        from server import rust_engine

        if rust_engine.mode() == "rust":
            if not rust_engine.available():
                if not rust_engine.engine_selected():
                    # Rust is the default, but a checkout without a built
                    # binary is expected (a fresh clone without cargo). Use
                    # Python without a scan note or error; only the log says so.
                    if not rust_engine.fallback_enabled():
                        raise RuntimeError(
                            "Rust engine is the default but its binary is "
                            f"unavailable at {rust_engine.binary_path()} and "
                            "BH_ARB_RUST_FALLBACK is off"
                        )
                    logger.info(
                        "Rust post-scrape core is unavailable at %s; using the "
                        "Python pipeline",
                        rust_engine.binary_path(),
                    )
                else:
                    message = "Rust engine selected but its binary is unavailable"
                    if not rust_engine.fallback_enabled():
                        raise RuntimeError(message)
                    status.notes.append(message + "; using Python fallback")
                    logger.warning(message)
            else:
                try:
                    return await _rust_post_scrape(
                        mode,
                        scrape_state,
                        all_matches,
                        scan_started_at,
                        scan_started_monotonic,
                        scan_id,
                        (unmapped_before, unmapped_family_before),
                        clock,
                    )
                except _RustCoreFailure as exc:
                    if not rust_engine.fallback_enabled():
                        raise
                    status.notes.append(f"Rust engine failed; using Python fallback: {str(exc)[:160]}")
                    logger.warning("Rust engine failed; using Python fallback: %s", exc)

        # P2-9: a whole feed can disappear while the remaining books still
        # price a clean-looking scan. These are the CPU diagnostics, so they run
        # in a worker: a real scan spent its analysis half here (M2-1).
        coverage_report, cardinality_report, mapping_report = await _feed_diagnostics_stage(
            mode,
            scan_started_at,
            all_matches,
            unmapped_before,
            unmapped_family_before,
        )

        # --- Match and find surebets ---
        _analysis_preamble(mode, is_live, all_matches, status)

        # Learn from this scan before grouping, so the aliases and league
        # equivalences it proves are available to the matcher in the same pass.
        # Tiny scans are ignored so a test or a smoke run cannot rewrite the
        # shipped ledger.
        await _learning_stage(scrape_state, all_matches, scan_started_at)

        # M2-1: the matcher loads the evidence ledger and groups every match;
        # both are CPU/I/O, so they run in the worker.
        _mark("learn")
        matcher, groups = await _grouping_stage(all_matches)
        # P2-7: measure which books are actually one price source before the
        # engine prices anything. The registration is intentionally after the
        # grouping pass: a measured twin changes pricing, not event identity.
        _mark("group")
        await _skin_and_report_stage(mode, matcher, groups, report_cache)
        _mark("skin")

        # P0-7: score every enabled book before pricing. A quarantined book is
        # removed from the copies used by the engine and price guard; the full
        # group stays available for diagnostics and evidence.
        status.current_bookmaker = "Checking feed integrity..."
        integrity_now = utcnow()
        # N0-2: update the per-book price observations and refuse frozen rows
        # before the integrity scorecard and the pricing pass read the groups.
        _mark("report")
        stale_result, quarantined = await _integrity_stage(
            mode,
            is_live,
            groups,
            all_matches,
            status,
            per_bookie,
            integrity_now,
            not_observed=_setup_only_failures(scrape_state),
        )
        pricing_groups = priceable_groups(groups, quarantined)
        if quarantined:
            logger.warning(
                "Quarantined from pricing: %s",
                ", ".join(sorted(quarantined)),
            )

        status.current_bookmaker = "Detecting surebets..."
        engine = ArbitrageEngine()
        # P0-6: the same pricing pass fills the denominator: every board it
        # evaluates is observed before the display filters run.
        scan_metrics = ScanMetrics()
        # P1-6: include dust (0.2%) — frontend filters/highlights by tier
        _mark("integrity")
        surebets, price_dropped = await _pricing_stage(
            engine, mode, pricing_groups, is_live, scan_metrics
        )
        _mark("pricing")
        _note_price_drops(status, price_dropped)

        product = _ScanProduct(
            groups=groups,
            all_matches=all_matches,
            surebets=surebets,
            price_dropped=price_dropped,
            quarantined=quarantined,
            scan_metrics=scan_metrics,
            scan_finished_at=utcnow(),
        )
        await _finalize_stage(
            mode, state, product, scan_started_monotonic, clock
        )
        return _CandidateTail(
            status=status,
            matcher=matcher,
            groups=groups,
            all_matches=all_matches,
            scan_finished_at=product.scan_finished_at,
            scan_id=scan_id,
        )
    except Exception as e:
        _scan_failed(mode, status, scan_started_monotonic, e)
        return None
    finally:
        _scan_cleanup(status, scan_token)


def _analysis_preamble(
    mode: str, is_live: bool, all_matches: list[Match], status: ScanStatus
) -> None:
    """Start the analysis half and re-apply proven links (M10-9 stage).

    Links already proven by an on-demand check are re-applied here. That is a
    dict lookup, never a browser: the check itself stays out of the scan path,
    but its proof must survive into the gate, or every group would be
    `link_unverified` again on the very next scan.
    """
    status.current_bookmaker = "Analysing matches..."
    logger.info(
        f"Total {'live' if is_live else 'prematch'} matches collected: "
        f"{len(all_matches)}. Running matcher..."
    )
    proven = _apply_deep_link_verifications(all_matches, mode)
    if proven:
        logger.info(f"Applied {proven} stored deep-link verification(s) to {mode} matches")


def _scan_failed(
    mode: str, status: ScanStatus, scan_started_monotonic: float, error: BaseException
) -> None:
    """Record a scan that raised (M10-9 stage: the failure path).

    The counters, the log line and the scan's error list are all the operator
    sees of a failed scan, so they happen here rather than in an `except` buried
    in the orchestrator.
    """
    metrics.inc("bh_scans_failed_total", mode=mode)
    logger.error(
        "scan failed",
        extra={
            "mode": mode,
            "duration_seconds": round(time.perf_counter() - scan_started_monotonic, 3),
        },
        exc_info=True,
    )
    status.errors.append(f"Scan error: {str(error)[:200]}")


def _scan_cleanup(status: ScanStatus, scan_token: Any) -> None:
    """Release the feed after a scan, on every path (M10-9 stage: the `finally`).

    The flag inside the `try` is what lets the `finally` always clear it (M9-10):
    a failure anywhere above can leave the feed "scanning" for ever otherwise.
    M2-3: the results are in memory by now, so the cached health summary is
    dropped and the next poll sees them.
    """
    status.is_scanning = False
    status.current_bookmaker = ""
    _reset_health_cache()
    reset_scan_id(scan_token)


class _StageClock:
    """Stage wall times for one scan (M10-8; M10-9 extracted the closure).

    `mark` closes the previous stage, so the marks read as a chain and the last
    one is the scan's analysis time before persist.
    """

    def __init__(self) -> None:
        self.seconds: dict[str, float] = {}
        self._last = time.perf_counter()

    def mark(self, stage: str) -> None:
        now = time.perf_counter()
        self.seconds[stage] = round(max(0.0, now - self._last), 3)
        self._last = now


def _unmapped_snapshot() -> tuple[dict[str, int], dict[str, int]]:
    """Snapshot the cumulative unmapped counters so a scan judges its own rows.

    N1-2: the counter is cumulative, so the snapshot is what lets the scan
    measure its own unmapped market rows without a process restart. SR8-3: the
    attributed subset is snapshotted the same way; only it is judged.
    """
    return dict(unmapped_markets), dict(unmapped_in_family)


def _new_scrape_state(
    mode: str,
    is_live: bool,
    scheduled: bool,
    scan_started_at: datetime,
    status: ScanStatus,
    per_bookie: dict[str, int],
) -> _ScrapeState:
    """The per-scan dicts the scrape helpers write into (M10-9; never copies)."""
    return _ScrapeState(
        mode=mode,
        is_live=is_live,
        scheduled=scheduled,
        scan_started_at=scan_started_at,
        scan_costs={},
        status=status,
        book_matches={},
        per_bookie=per_bookie,
    )


async def _scan_cost_stage(state: _ScrapeState, loop_lag_max: float) -> None:
    """Record the scan's per-book cost and breaker state off the loop (N1-3).

    M10-9 stage: one bounded per-book cost record, newest-first so the CLI and
    the failure-rate window can read it without scanning the whole file.
    """
    report = await asyncio.to_thread(
        _finish_scan_cost,
        state.mode,
        state.scan_started_at,
        state.scan_costs,
        loop_lag_max,
    )
    _record_scan_cost_metrics(report)
    _record_breaker_metrics(state.mode)


def _note_price_drops(status: ScanStatus, price_dropped: list[dict[str, Any]]) -> None:
    """Report the surebets the price guard dropped (M10-9: log line + scan note)."""
    if not price_dropped:
        return
    detail = ", ".join(
        f"{item['surebet'].home_team}-{item['surebet'].away_team} "
        f"({item['outlier']['bookmaker']} {item['outlier']['label']})"
        for item in price_dropped[:5]
    )
    logger.warning("Dropped %s surebet(s) with a price outlier: %s", len(price_dropped), detail)
    status.notes.append(
        f"{len(price_dropped)} surebet(s) dropped: a leg was a price outlier"
    )


def _stamp_first_seen(mode: str, surebets: list[Surebet], now: datetime) -> None:
    """Set each served surebet's first-seen time from the per-mode store (M12-1).

    The store is keyed by the surebet's stable id (M10-1): a leg moving to
    another book is a different id and reads as new, which is true for the
    operator. A record the store cannot parse leaves the field `None`, so an
    old cache shows no age rather than a wrong age.
    """
    tracked = _first_seen.setdefault(mode, {})
    update_first_seen(tracked, (surebet.id for surebet in surebets), now)
    for surebet in surebets:
        first: datetime | None = None
        record = tracked.get(surebet.id)
        if record is not None:
            try:
                first = datetime.fromisoformat(str(record.get("first") or ""))
            except ValueError:
                first = None
        surebet.first_seen_at = first


@dataclass
class _ScanProduct:
    """What the pricing half produced, as `_finalize_stage` reads it (M10-9)."""

    groups: list[MatchGroup]
    all_matches: list[Match]
    surebets: list[Surebet]
    price_dropped: list[dict[str, Any]]
    quarantined: set[str]
    scan_metrics: ScanMetrics
    scan_finished_at: datetime


async def _finalize_stage(
    mode: str,
    state: FeedState,
    product: _ScanProduct,
    scan_started_monotonic: float,
    clock: _StageClock,
) -> None:
    """Turn one scan's product into the feed: caches, metrics and alerts (M10-9).

    N0-4: the closing-line capture runs first, so the last pre-kickoff price of
    every open logged bet is stored before the scan's own results are published.
    P0-6: the opportunity aggregates come from the boards this scan priced, and
    the bounded lifetime store is keyed by event+market+line+period+settlement.
    M11-7: every run is advisory, so the live list is always what the gate
    priced — nothing can present a recorded opportunity as current.
    """
    status = state.status
    status.last_scan_time = product.scan_finished_at
    clock.mark("price_guard")
    await _closing_capture_stage(
        mode, product.groups, product.scan_finished_at, product.quarantined, status
    )
    status.surebets_found = len(product.surebets)
    await _opportunity_stage(
        mode,
        product.scan_metrics,
        product.surebets,
        product.price_dropped,
        product.scan_finished_at,
    )
    _stamp_first_seen(mode, product.surebets, product.scan_finished_at)
    clock.mark("closing")
    # D4: queue the surebet message before the large cache persist below.
    _notify_surebet_alerts(mode, product.surebets)
    await _publish_caches_stage(
        mode,
        product.groups,
        product.scan_finished_at,
        product.surebets,
        product.all_matches,
        state.surebets,
        state.matches,
        state.report,
    )
    clock.mark("persist")
    duration_seconds, cache_bytes, books_ok = _scan_metrics_stage(
        mode,
        scan_started_monotonic,
        clock.seconds,
        status,
        mode == "live",
        product.all_matches,
        product.surebets,
        len(product.price_dropped),
    )
    _publish_stage(
        mode,
        duration_seconds,
        books_ok,
        product.groups,
        product.surebets,
        len(product.price_dropped),
        product.surebets,
        status,
        state.matches,
        cache_bytes,
    )


def _notify_surebet_alerts(mode: str, surebets: list[Any]) -> None:
    """Queue this scan's new surebets as one message (D4).

    Called before the scan's large persist step, so the operator's phone hears
    about a surebet while the caches are still being written. Like the rest of
    the alert path it swallows its own errors.
    """
    if not alert_manager.enabled or not surebets:
        return
    try:
        payloads = [
            surebet.model_dump(mode="json")
            if hasattr(surebet, "model_dump")
            else surebet
            for surebet in surebets
        ]
        alert_manager.notify_surebets(payloads, mode=mode)
    except Exception:  # noqa: BLE001 - alert evaluation is best effort
        logger.warning("surebet alert evaluation failed", exc_info=True)


def _notify_scan_alerts(
    mode: str,
    surebets: list[Any],
    status: ScanStatus,
    matches_cache: list[dict],
    *,
    cache_bytes: int,
) -> None:
    """Queue operator alerts for one completed scan.

    Every builder is pure and every transport runs on the alert worker, so this
    function only decides. It also swallows its own errors: alert evaluation is
    diagnostics and must not change a scan's outcome.
    """
    if not alert_manager.enabled:
        return
    _notify_surebet_alerts(mode, surebets)
    try:
        freshness = views.freshness_block(mode, status, matches_cache)
        alert_manager.notify_many(feed_alerts(mode, freshness))
        alert_manager.notify_many(
            quarantine_alerts(mode, _feed_integrity.get(mode) or {})
        )

        coverage_report = _coverage_budget.get(mode) or {}
        flag_count = int(coverage_report.get("flag_count") or 0)
        if (
            COVERAGE_FLAG_ALERT_THRESHOLD > 0
            and flag_count >= COVERAGE_FLAG_ALERT_THRESHOLD
        ):
            alert_manager.notify_many(coverage_drop_alerts(mode, coverage_report))
        mapping_alert = mapping_coverage_alert(
            mode, _mapping_coverage.get(mode) or {}
        )
        if mapping_alert is not None:
            alert_manager.notify(mapping_alert)

        summary = _opportunity_by_mode.get(mode) or {}
        zero_alert = zero_result_alert(
            mode,
            str(summary.get("zero_result_reason") or ""),
            int(summary.get("zero_result_streak") or 0),
            COVERAGE_ALERT_CONSECUTIVE_SCANS,
            summary,
        )
        if zero_alert is not None:
            alert_manager.notify(zero_alert)

        for book, snapshot in _breaker_snapshots(mode).items():
            alert = book_failure_alert(
                mode,
                book,
                snapshot["consecutive_failures"],
                BOOK_BACKOFF_AFTER_FAILURES,
            )
            if alert is not None:
                alert_manager.notify(alert)

        alert_manager.notify_many(
            resource_alerts(
                mode,
                cache_bytes=cache_bytes,
                cache_budget_bytes=CACHE_SIZE_BUDGET_BYTES,
                rss_mb=current_rss_mb(),
                rss_budget_mb=RSS_BUDGET_MB,
            )
        )
    except Exception:  # noqa: BLE001 - alert evaluation is best effort
        logger.warning("alert evaluation failed", exc_info=True)


def _refresh_pairing_summary(
    mode: str,
    matches: list[dict],
    groups: list[dict],
    scan_time: datetime | None = None,
) -> None:
    """Recompute the pairing health metric from the rows being served.

    Called after a scan and after a cache restore. The audit reads the same
    rows the dashboard serves, so the number cannot drift from the list it
    describes; a restart recomputes it after stale groups are dropped.

    N2-3 adds the grouped strict misses and appends one bounded trend point per
    scan. The point keeps its own numerator and denominator, so a quieter scan
    is never mistaken for an improvement.
    """
    try:
        pairing = audit_pairing({"matches": matches, "match_groups": groups})
        summary = {
            key: pairing.get(key)
            for key in (
                "matches",
                "groups",
                "ungrouped",
                "duplicate_listings",
                "strict_misses",
                "strict_miss_rate",
                "strict_miss_group_count",
                "strict_miss_groups",
                "duplicate_book_groups",
            )
        }
        _pairing_summary[mode] = summary
        point = {
            "scan_time": _naive_utc(
                scan_time or datetime.now(UTC)
            ).isoformat(timespec="seconds"),
            "matches": int(pairing.get("matches") or 0),
            "strict_misses": int(pairing.get("strict_misses") or 0),
            "strict_miss_rate": float(pairing.get("strict_miss_rate") or 0.0),
            "strict_miss_group_count": int(
                pairing.get("strict_miss_group_count") or 0
            ),
            "top_groups": [
                {
                    "book_pair": row.get("book_pair", ""),
                    "league": row.get("league", ""),
                    "count": row.get("count", 0),
                    "share": row.get("share", 0.0),
                }
                for row in (pairing.get("strict_miss_groups") or [])[:5]
            ],
        }
        _push_trend_point(_pairing_trend.setdefault(mode, []), point, _PAIRING_TREND_MAX)
    except Exception as exc:  # a metric must never stop a scan
        logger.warning("Pairing audit failed: %s", exc)
        _pairing_summary[mode] = {"error": str(exc)[:200]}


def _push_trend_point(trend: list[dict[str, Any]], point: dict[str, Any], cap: int) -> None:
    """Append one scan's point to a bounded trend, newest last.

    A second point for the same `scan_time` (a refresh of the same scan)
    replaces the last one instead of counting the scan twice.
    """
    if trend and trend[-1].get("scan_time") == point["scan_time"]:
        trend[-1] = point
    else:
        trend.append(point)
        del trend[:-cap]


def _record_candidate_trend(mode: str, scan_time: datetime | None = None) -> None:
    """Append the current queue's blocker groups and their denominators.

    Best effort, off the scan's critical path: a trend failure must not turn a
    successful scan into an error.
    """
    try:
        queue = list(_candidates_for(mode).values())
        counts = remediation_counts(queue)
        stats = candidate_totals.get(mode) or {}
        point = {
            "scan_time": _naive_utc(
                scan_time or datetime.now(UTC)
            ).isoformat(timespec="seconds"),
            # M2-4: `total` stays the found denominator; the retained queue and
            # the cap that produced it travel with it.
            "total": int(stats.get("found") or len(queue)),
            "retained": int(stats.get("retained") or len(queue)),
            "dropped": int(stats.get("dropped") or 0),
            "cap": int(stats.get("cap") or CANDIDATE_QUEUE_MAX),
            "closeable": (
                counts["alias"] + counts["league"] + counts["alias+league"]
            ),
            "groups": group_candidates(queue, limit=10),
        }
        _push_trend_point(_candidate_blocker_trend.setdefault(mode, []), point, _CANDIDATE_TREND_MAX)
    except Exception as exc:  # diagnostics must never stop a scan
        logger.warning("Candidate blocker trend failed: %s", exc)










def _load_opportunity_metrics() -> None:
    """Restore the last aggregate summary and bounded crossing-key store."""
    global _opportunity_by_mode, _crossing_lifetimes, _first_seen, _opportunity_history
    data = read_json(_OPPORTUNITY_METRICS_FILE)
    if not isinstance(data, dict):
        return
    last = data.get("last")
    if isinstance(last, dict):
        _opportunity_by_mode = {
            mode: value for mode, value in last.items() if isinstance(value, dict)
        }
    lifetimes = data.get("lifetimes")
    if isinstance(lifetimes, dict):
        restored: dict[str, dict[str, dict]] = {"prematch": {}, "live": {}}
        for mode in ("prematch", "live"):
            records = lifetimes.get(mode)
            if isinstance(records, dict):
                restored[mode] = {
                    key: value
                    for key, value in records.items()
                    if isinstance(key, str) and isinstance(value, dict)
                }
        _crossing_lifetimes = restored
    # M12-1: the same shape checks as the lifetimes block — a dict per mode,
    # string keys, dict values; anything else loads as empty.
    seen = data.get("first_seen")
    if isinstance(seen, dict):
        restored_seen: dict[str, dict[str, dict]] = {"prematch": {}, "live": {}}
        for mode in ("prematch", "live"):
            records = seen.get(mode)
            if isinstance(records, dict):
                restored_seen[mode] = {
                    key: value
                    for key, value in records.items()
                    if isinstance(key, str) and isinstance(value, dict)
                }
        _first_seen = restored_seen
    history = data.get("history")
    if isinstance(history, list):
        _opportunity_history = [
            row for row in history if isinstance(row, dict)
        ][:_OPPORTUNITY_HISTORY_MAX]


def _save_opportunity_metrics() -> None:
    """Persist only aggregates and crossing keys, never the full board."""
    _save_quietly(
        _OPPORTUNITY_METRICS_FILE,
        {
            "last": _opportunity_by_mode,
            "lifetimes": _crossing_lifetimes,
            "first_seen": _first_seen,
            "history": _opportunity_history,
        },
        "opportunity_metrics",
        indent=None,
        what="Opportunity metrics",
    )


def _load_feed_integrity() -> None:
    """Restore the per-book scorecards and their bounded recent history."""
    global _feed_integrity
    data = read_json(_FEED_INTEGRITY_FILE)
    if not isinstance(data, dict):
        return
    restored: dict[str, dict[str, dict]] = {"prematch": {}, "live": {}}
    for mode in ("prematch", "live"):
        books = data.get(mode)
        if isinstance(books, dict):
            restored[mode] = {
                book: entry
                for book, entry in books.items()
                if isinstance(book, str) and isinstance(entry, dict)
            }
    _feed_integrity = restored


def _save_feed_integrity() -> None:
    """Persist the scorecard; history is already bounded per book."""
    _save_quietly(
        _FEED_INTEGRITY_FILE,
        _feed_integrity,
        "feed_integrity",
        indent=None,
        what="Feed integrity",
    )


def _load_stale_price_state() -> None:
    """Restore the bounded observation store and last scan's refusals."""
    global _stale_price_store, _stale_price_evidence, _stale_price_checked_at
    data = read_json(_STALE_PRICE_FILE)
    if not isinstance(data, dict):
        return
    stores = data.get("stores")
    evidence = data.get("evidence")
    checked = data.get("checked_at")
    for mode in ("prematch", "live"):
        rows = stores.get(mode) if isinstance(stores, dict) else None
        if isinstance(rows, dict):
            _stale_price_store[mode] = {
                str(key): row
                for key, row in rows.items()
                if isinstance(row, dict)
            }
        last = evidence.get(mode) if isinstance(evidence, dict) else None
        if isinstance(last, list):
            _stale_price_evidence[mode] = [
                row for row in last if isinstance(row, dict)
            ]
        stamp = checked.get(mode) if isinstance(checked, dict) else None
        if isinstance(stamp, str):
            _stale_price_checked_at[mode] = stamp


def _save_stale_price_state() -> None:
    """Persist only the bounded store and the compact refusal evidence."""
    _save_quietly(
        _STALE_PRICE_FILE,
        {
            "stores": _stale_price_store,
            "evidence": _stale_price_evidence,
            "checked_at": _stale_price_checked_at,
        },
        "stale_price_state",
        indent=None,
        what="Stale-price state",
    )


def _stale_price_payload(mode: str, *, include_rows: bool = True) -> dict[str, Any]:
    """The frozen-price evidence for one feed, bounded by the scan's rows."""
    rows = _stale_price_evidence.get(mode) or []
    by_book: dict[str, int] = {}
    for row in rows:
        book = str(row.get("bookmaker") or "")
        if book:
            by_book[book] = by_book.get(book, 0) + 1
    payload: dict[str, Any] = {
        "mode": mode,
        "count": len(rows),
        "books": dict(sorted(by_book.items())),
        "threshold_scans": STALE_PRICE_UNCHANGED_SCANS,
        "checked_at": _stale_price_checked_at.get(mode) or None,
        "label": STALE_PRICE_LABEL,
        "rule": (
            "refuse a row when the feed's own update time is older than the "
            "mode's TTL, or when its price has not moved for the threshold "
            "scans while an independent peer did move"
        ),
    }
    if include_rows:
        payload["rows"] = rows
    return payload


def _load_coverage_budget() -> None:
    """Restore the rolling coverage, mapping and zero-result state."""
    global _coverage_budget, _coverage_history, _mapping_coverage
    global _coverage_trend, _zero_result_streaks
    global _cardinality, _cardinality_history
    data = read_json(_COVERAGE_BUDGET_FILE)
    if not isinstance(data, dict):
        return
    last = data.get("last")
    if isinstance(last, dict):
        _coverage_budget = {
            mode: last[mode]
            for mode in ("prematch", "live")
            if isinstance(last.get(mode), dict)
        }
    history = data.get("history")
    if isinstance(history, dict):
        _coverage_history = {
            mode: [
                {
                    str(key): int(value)
                    for key, value in sample.items()
                    if isinstance(value, int)
                }
                for sample in history.get(mode, [])
                if isinstance(sample, dict)
            ][-_COVERAGE_HISTORY_MAX:]
            for mode in ("prematch", "live")
        }
    mapping = data.get("mapping")
    if isinstance(mapping, dict):
        _mapping_coverage = {
            mode: mapping[mode]
            for mode in ("prematch", "live")
            if isinstance(mapping.get(mode), dict)
        }
    trend = data.get("trend")
    if isinstance(trend, dict):
        _coverage_trend = {
            mode: [
                point
                for point in trend.get(mode, [])
                if isinstance(point, dict)
            ][-_COVERAGE_TREND_MAX:]
            for mode in ("prematch", "live")
        }
    streaks = data.get("streaks")
    if isinstance(streaks, dict):
        _zero_result_streaks = {
            mode: {
                str(reason): int(count)
                for reason, count in (streaks.get(mode) or {}).items()
                if isinstance(count, int)
            }
            for mode in ("prematch", "live")
        }
    cardinality = data.get("cardinality")
    if isinstance(cardinality, dict):
        _cardinality = {
            mode: cardinality[mode]
            for mode in ("prematch", "live")
            if isinstance(cardinality.get(mode), dict)
        }
    cardinality_history = data.get("cardinality_history")
    if isinstance(cardinality_history, dict):
        _cardinality_history = {
            mode: [
                {
                    str(key): {
                        str(field): int(value)
                        for field, value in entry.items()
                        if isinstance(value, int)
                    }
                    for key, entry in sample.items()
                    if isinstance(entry, dict)
                }
                for sample in cardinality_history.get(mode, [])
                if isinstance(sample, dict)
            ][-_COVERAGE_HISTORY_MAX:]
            for mode in ("prematch", "live")
        }


def _save_coverage_budget() -> None:
    _save_quietly(
        _COVERAGE_BUDGET_FILE,
        {
            "last": _coverage_budget,
            "history": _coverage_history,
            "mapping": _mapping_coverage,
            "trend": _coverage_trend,
            "streaks": _zero_result_streaks,
            "cardinality": _cardinality,
            "cardinality_history": _cardinality_history,
        },
        "coverage_budget",
        indent=None,
        what="Coverage budget",
    )


def _load_scan_cost() -> None:
    """Restore the bounded per-scan per-book cost history."""
    global _scan_cost, _scan_cost_history
    data = read_json(_SCAN_COST_FILE)
    if not isinstance(data, dict):
        return
    last = data.get("last")
    if isinstance(last, dict):
        _scan_cost = {
            mode: last[mode]
            for mode in ("prematch", "live")
            if isinstance(last.get(mode), dict)
        }
    history = data.get("history")
    if isinstance(history, list):
        _scan_cost_history = [
            entry for entry in history if isinstance(entry, dict)
        ][:_SCAN_COST_HISTORY_MAX]


def _save_scan_cost() -> None:
    _save_quietly(
        _SCAN_COST_FILE,
        {"last": _scan_cost, "history": _scan_cost_history},
        "scan_cost",
        indent=None,
        what="Scan cost",
    )


def _feed_integrity_payload(mode: str) -> dict[str, Any]:
    """Compact scorecard for one feed plus the books that are priced out."""
    books = _feed_integrity.get(mode) or {}
    quarantined = sorted(quarantined_books(books))
    return {
        "mode": mode,
        "books": books,
        "quarantined": quarantined,
        "healthy": sorted(
            book for book, entry in books.items() if entry.get("state") == "healthy"
        ),
        "degraded": sorted(
            book for book, entry in books.items() if entry.get("state") == "degraded"
        ),
        "stale_prices": _stale_price_payload(mode, include_rows=False),
        # SR12-10: the dashboard shows a recovering book's streak as n/N.
        "recovery_scans": FEED_INTEGRITY_RECOVERY_SCANS,
        "checked_at": max(
            (
                str(entry.get("scan_time"))
                for entry in books.values()
                if entry.get("scan_time")
            ),
            default=None,
        ),
    }


def _save_cache(mode: str = "prematch") -> None:
    """Persist last scan results to JSON cache files (with TTL metadata P0-6).

    The match report goes out with the rest of it. It is the diagnostic the
    dashboard counts `match_groups` and `verified_groups` from, so persisting the
    surebets and the odds while dropping it left the operator reading 0 verified
    groups for as long as the cache file stayed inside its own 30-minute TTL.
    """
    state = _state_for(mode)
    status = state.status
    surebets_cache = state.surebets
    matches_cache = state.matches
    report_cache = state.report
    cache_file = _LIVE_CACHE_FILE if mode == "live" else _PREMATCH_CACHE_FILE
    try:
        scan_time = status.last_scan_time.isoformat() if status.last_scan_time else None
        # `atomic_write_json` uses `default=str`, so the payload is written
        # directly. Round-tripping it through `json.dumps`/`json.loads` first
        # built two full-size strings for a 180 MB cache and left the RSS
        # high-water mark behind after every scan.
        payload = {
            "surebets": surebets_cache,
            "matches": matches_cache,
            "matches_count": len(matches_cache),
            "match_groups": list(report_cache),
            "mode": mode,
            "per_bookie": dict(
                cached_live_per_bookie if mode == "live" else cached_per_bookie
            ),
            "scan_time": scan_time,
            "fetched_at": scan_time,
        }
        atomic_write_json(
            cache_file, payload, os.path.basename(cache_file), indent=None
        )
        size = views.cache_size(cache_file)
        if size > CACHE_SIZE_BUDGET_BYTES:
            logger.warning(
                "Cache %s is %.1f MB, over the %.1f MB budget — the evidence "
                "payload may have regressed",
                os.path.basename(cache_file),
                size / 1e6,
                CACHE_SIZE_BUDGET_BYTES / 1e6,
            )
    except Exception as e:
        logger.warning(f"Cache save failed: {e}")


def _restorable_match_groups(report: object, mode: str) -> list[dict]:
    """Return the stored report rows a restart is still entitled to show.

    A persisted `verified` row is a snapshot of a decision another process made,
    so it can be older than the store it rests on: a proof may have been cleared
    by a completed check, or aged out, since the scan wrote it. Restoring such a
    row would put back a `verified` claim the store no longer supports — the
    staleness the link TTL exists to prevent, arriving through the cache file
    instead of the store. So a `verified` row survives only while EVERY one of
    its legs is still settled.

    "Settled" is `engine.deeplinks.settle_link` — the gate's own predicate, so the
    two cannot disagree — and this restore supplies one input differently: the
    proof is a FRESH store entry keyed `bookmaker|event_id`, never the cached
    match's flag. `_apply_deep_link_verifications` only ever sets a flag, so a
    restored `deep_link_verified=True` is a scan's snapshot that outlives its
    proof and would make this a copy of the very staleness it is here to catch.

    The predicate's settled cases therefore keep a row:

    * a fresh proof in the store (the gate's case 1, and why `get_match_report`
      emits the id);
    * a dated route-pattern proof plus an event id; and
    * a book that DECLARES no per-event route, where the declaration is itself
      the proof. Six of the nine books are in that case, so demanding a proof of
      their legs would drop every group they belong to, which is the opposite of
      what the restore is for.

    Everything else is `link_unverified` or `no_event_link`, which both block, so
    the row is dropped. That is also why a leg carrying no `event_id`, or a book
    with no declaration at all, drops the row: silence is not proof of absence,
    and a restore must not be the one place that treats it as one.

    A row that fails is DROPPED rather than demoted, and that is the only honest
    option: `group_matches` returns only accepted groups, so a group whose links
    are unproven is not a group the matcher reports at all. Inventing a status for
    it here would put a word in the report's vocabulary that no scan can produce.
    """
    if not isinstance(report, list):
        return []
    with _DEEP_LINK_LOCK:
        entries = dict(_deep_link_verifications.get(mode) or {})
    reference = utcnow()
    kept: list[dict] = []
    for row in report:
        if not isinstance(row, dict):
            continue
        if row.get("status") != "verified":
            kept.append(row)
            continue
        legs = row.get("bookmakers")
        if not isinstance(legs, list) or not legs:
            continue
        proven = True
        for leg in legs:
            if not isinstance(leg, dict):
                proven = False
                break
            bookmaker = str(leg.get("bookmaker") or "")
            if not bookmaker:
                proven = False
                break
            event_id = str(leg.get("event_id") or "")
            record = entries.get(_deep_link_key(bookmaker, event_id)) if event_id else None
            settlement = settle_link(
                bookmaker,
                event_id=event_id,
                # The store, never the cached flag: a restored flag is a
                # snapshot that outlives its proof.
                proof=_deep_link_record_is_fresh(record, reference),
            )
            if not settlement.settled:
                proven = False
                break
        if proven:
            kept.append(row)
        else:
            logger.info(
                f"Dropped a restored {mode} match group: the link store no longer "
                f"settles every leg of '{row.get('canonical_match', '?')}'"
            )
    return kept


def _clear_stale_deep_link_flags(matches: list, mode: str) -> int:
    """Clear a cached `deep_link_verified=True` that no fresh proof backs (M2-2).

    `/api/verify-links` no longer rewrites the scan cache, and a completed failed
    check only REMOVES the proof from the store while clearing the in-memory
    flag. The persisted cache can therefore still carry `deep_link_verified:
    true` from the scan that preceded the check, and trusting it on restart
    would resurrect a link a browser check found dead — the exact staleness the
    link TTL exists to prevent.

    The store is the authority: `_apply_deep_link_verifications` re-applies every
    proof that is still fresh, and this clears every other True. A book the gate
    settles by declaration — a verified route pattern or no per-event route —
    does not need the flag (see `CertaintyGate._link_evidence` cases 2-3), so
    clearing it neither blocks nor unblocks such a group.
    """
    with _DEEP_LINK_LOCK:
        entries = dict(_deep_link_verifications.get(mode) or {})
    reference = utcnow()
    cleared = 0
    for match in matches:
        is_dict = isinstance(match, dict)
        current = bool(
            match.get("deep_link_verified")
            if is_dict
            else getattr(match, "deep_link_verified", False)
        )
        if not current:
            continue
        bookmaker = str(
            (match.get("bookmaker") if is_dict else getattr(match, "bookmaker", ""))
            or ""
        )
        raw_id = match.get("event_id") if is_dict else getattr(match, "event_id", "")
        event_id = "" if raw_id is None else str(raw_id)
        record = (
            entries.get(_deep_link_key(bookmaker, event_id))
            if bookmaker and event_id
            else None
        )
        if _deep_link_record_is_fresh(record, reference):
            continue
        if is_dict:
            match["deep_link_verified"] = False
        else:
            match.deep_link_verified = False
        cleared += 1
    return cleared


def _load_cache() -> None:
    """Restore last scan results from the JSON cache files on startup (TTL 30min P0-6)."""
    _load_opportunity_metrics()
    _load_feed_integrity()
    _load_coverage_budget()
    _load_scan_cost()
    # Only the prematch cache is restored: live matches were removed, so a
    # leftover live cache file is never served again.
    for mode, cache_file, state_fields in (
        ("prematch", _PREMATCH_CACHE_FILE,
         (scan_status, cached_surebets, cached_matches, cached_match_groups_report)),
    ):
        status, surebets_cache, matches_cache, report_cache = state_fields
        try:
            data = read_json(cache_file)
            if not isinstance(data, dict):
                continue
            # M9-10: validate the two row lists before anything is assigned or
            # mutated. They used to be copied into the live caches first, so a
            # corrupt file (a dict, a None, a list of strings) poisoned the feed
            # and every later reader had to defend against it.
            stored_surebets = data.get("surebets")
            stored_matches = data.get("matches")
            if not isinstance(stored_surebets, list) or not isinstance(stored_matches, list):
                logger.warning(
                    "Cache %s ignored: surebets/matches is not a list", mode
                )
                continue
            if not all(isinstance(row, dict) for row in stored_matches) or not all(
                isinstance(row, dict) for row in stored_surebets
            ):
                logger.warning(
                    "Cache %s ignored: a cached surebet or match row is not an object",
                    mode,
                )
                continue
            scan_time = data.get("scan_time")
            # TTL: discard cache older than 30 minutes (stale cache replay guard).
            # A cache whose age cannot be read is refused too: it used to be
            # restored with no age limit at all, however old its prices were.
            try:
                parsed = datetime.fromisoformat(str(scan_time)) if scan_time else None
            except ValueError:
                parsed = None
            if parsed is None:
                logger.info(f"Cache {mode} has no readable scan_time — discarding")
                continue
            # Naive or aware: one clock, one conversion (M10-19 item 8).
            age = (utcnow() - _naive_utc(parsed)).total_seconds()
            if age > 1800:
                logger.info(f"Cache {mode} expired ({age/60:.0f}min old) — discarding")
                continue
            # Football-only purge (2026-12-11): a cache written before the
            # purge can carry basketball/tennis rows and moneyline-family
            # market types that no longer exist. Rows are served as dicts, so
            # validate the two fields the purge removed and drop what fails:
            # a restored cache must never resurrect a deleted sport.
            valid_markets = {member.value for member in MarketType}

            def _purged_match(row: dict, _valid=valid_markets) -> dict | None:
                if str(row.get("sport") or "football") != "football":
                    return None
                markets = row.get("markets")
                if isinstance(markets, list):
                    kept = [
                        market
                        for market in markets
                        if not isinstance(market, dict)
                        or str(market.get("market_type") or "") in _valid
                    ]
                    if len(kept) != len(markets):
                        row = {**row, "markets": kept}
                return row

            stored_matches = [
                kept
                for row in stored_matches
                if (kept := _purged_match(row)) is not None
            ]
            stored_surebets = [
                row
                for row in stored_surebets
                if str(row.get("sport") or "football") == "football"
                and (
                    not row.get("market_type")
                    or str(row.get("market_type")) in valid_markets
                )
            ]
            status.last_scan_time = parsed
            surebets_cache[:] = stored_surebets
            matches_cache[:] = stored_matches
            # A restored cache is re-stamped with any link proof that is still
            # inside its TTL, so a restart does not silently demote every group.
            # M2-2: it is re-derived, not trusted — a cached flag can be older
            # than a completed check that removed the proof, because the check
            # no longer rewrites this file.
            _clear_stale_deep_link_flags(matches_cache, mode)
            _apply_deep_link_verifications(matches_cache, mode)
            # And the report is re-checked against that store rather than trusted:
            # see `_restorable_match_groups` for why a stored `verified` row can
            # be older than the proofs it was decided on.
            report_cache[:] = _restorable_match_groups(data.get("match_groups"), mode)
            cached_scan_time: datetime | None = None
            if scan_time:
                try:
                    cached_scan_time = datetime.fromisoformat(str(scan_time).replace("Z", "+00:00"))
                except ValueError:
                    cached_scan_time = None
            _refresh_pairing_summary(mode, matches_cache, report_cache, cached_scan_time)
            # Restore the per-book counts the scan wrote. Deriving them from the
            # cached rows alone would drop a book that was scraped successfully
            # but returned zero matches.
            per_bookie_cache = (
                cached_live_per_bookie if mode == "live" else cached_per_bookie
            )
            stored_per_bookie = data.get("per_bookie")
            if isinstance(stored_per_bookie, dict):
                per_bookie = {
                    str(book): int(count)
                    for book, count in stored_per_bookie.items()
                    if isinstance(count, int)
                }
            else:
                per_bookie = {}
                for row in matches_cache:
                    if not isinstance(row, dict):
                        continue
                    bookmaker = row.get("bookmaker")
                    if isinstance(bookmaker, str) and bookmaker:
                        per_bookie[bookmaker] = per_bookie.get(bookmaker, 0) + 1
            per_bookie_cache.clear()
            per_bookie_cache.update(per_bookie)
            status.total_matches = len(matches_cache)
            status.surebets_found = len(surebets_cache)
            logger.info(
                f"Loaded cached {'live' if mode == 'live' else 'prematch'} scan: "
                f"{len(surebets_cache)} surebets, {len(matches_cache)} matches, "
                f"{len(report_cache)} match groups from {scan_time}"
            )
        except Exception as e:
            logger.warning(f"Cache load failed ({mode}): {e}")


# ---------------------------------------------------------------------------
# API Endpoints
# ---------------------------------------------------------------------------

# Per-client-IP rate limiting (in-memory, sliding window). The scan window and
# the deep-link window are separate buckets so one cannot exhaust the other, and
# they share ONE window length, which is a setting in its own right rather than
# something derived from an endpoint-specific knob.
# Cap on how many client windows one bucket keeps (M9-10).
_RATE_WINDOW_MAX_CLIENTS = 2048
_scan_request_times: dict[str, list[float]] = {}
# A verify has its own window; spending it must not spend the scan or deep-link
# budget, and a flood of verifies must not hold the mode lock all afternoon.
_verify_request_times: dict[str, list[float]] = {}
# SR9-3: the leg-link check is bounded PER SUREBET, not per client, because the
# same operator often checks several cards in a row while a double-click on one
# card must not queue two browser runs for it.
_surebet_link_check_times: dict[str, float] = {}


def _enforce_sliding_window(
    request: Request,
    bucket: dict[str, list[float]],
    limit: int,
    what: str,
) -> None:
    """Record one request per client IP in a sliding window, or refuse it.

    A lock only SERIALISES expensive runs, so a flood of them queues N full
    browser sessions instead of being turned away; this is what actually
    throttles. Each caller owns its own bucket, so spending the scan budget
    cannot exhaust the deep-link budget or the reverse.
    """
    if limit <= 0:
        return
    # A named key gets its own bucket; open/local mode still keys on the client.
    state = getattr(request, "state", None)
    client = getattr(state, "api_key_id", "") or (
        request.client.host if request.client else "unknown"
    )
    now_ts = time.time()
    window = [t for t in bucket.get(client, []) if now_ts - t < RATE_LIMIT_WINDOW_SECONDS]
    if len(window) >= limit:
        raise HTTPException(
            status_code=429,
            detail=(
                f"Rate limit exceeded: max {limit} {what} per "
                f"{RATE_LIMIT_WINDOW_SECONDS} seconds"
            ),
        )
    window.append(now_ts)
    bucket[client] = window
    # M9-10: the windows are keyed per client and used to grow for the life of
    # the process. Cap them like `server.auth.FailureLimiter`: drop the oldest
    # half once the cap is passed, so a long-running server cannot leak one
    # entry per address it has ever seen. The trade is bounded — a client whose
    # entry is dropped gets a fresh window, never more than its limit.
    if len(bucket) > _RATE_WINDOW_MAX_CLIENTS:
        for stale_client in list(bucket)[: len(bucket) // 2]:
            bucket.pop(stale_client, None)


def _enforce_surebet_link_window(mode: str, surebet_id: str) -> None:
    """Refuse a second leg-link check of the same surebet inside the interval.

    The window is charged before any browser work, and it is keyed by the
    surebet rather than the client: checking card A then card B is normal, while
    a double-click on card A must not queue a second Chromium run for it. A 429
    carries Retry-After so the dashboard can say how long to wait.
    """
    interval = SUREBET_LINK_CHECK_MIN_INTERVAL_SECONDS
    if interval <= 0:
        return
    now_ts = time.time()
    for stale in [key for key, at in _surebet_link_check_times.items() if now_ts - at >= interval]:
        del _surebet_link_check_times[stale]
    key = f"{mode}|{surebet_id}"
    last = _surebet_link_check_times.get(key)
    if last is not None:
        remaining = interval - (now_ts - last)
        retry_after = max(1, int(remaining) + (1 if remaining % 1 else 0))
        raise HTTPException(
            status_code=429,
            detail=(
                "This surebet's links were checked moments ago; wait "
                f"{retry_after}s before checking again"
            ),
            headers={"Retry-After": str(retry_after)},
        )
    _surebet_link_check_times[key] = now_ts


async def start_scan_if_idle(mode: str) -> bool:
    """Mark a feed as scanning if no scan or verify already holds it.

    The caller starts `run_scan` only when this returns True. The status flag is
    set under the per-mode lock, so a manual trigger and a scheduler tick cannot
    both claim the same feed.
    """
    if mode == "live":
        # Live matches were removed; a stale caller (old scheduler config,
        # old dashboard) can never start an in-play scan.
        return False
    status = _state_for(mode).status
    mode_lock = _lock_for(mode)
    if maintenance_running() or mode_lock.locked() or status.is_scanning:
        return False
    async with mode_lock:
        if maintenance_running() or status.is_scanning:
            return False
        status.is_scanning = True
    return True


@router.post("/scan")
async def trigger_scan(
    request: Request,
    background_tasks: BackgroundTasks,
    mode: str = "prematch",
    run_mode: str = "advisory",
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any]:
    """Trigger a prematch scan. Every scan is advisory; live was removed."""
    _refuse_live(mode)
    if mode != "prematch":
        raise HTTPException(status_code=400, detail="mode must be 'prematch'")
    if run_mode != "advisory":
        # M11-7: the two non-advisory runs are gone; an old client still names one.
        raise HTTPException(
            status_code=400,
            detail="paper and record-only modes were removed (M11-7)",
        )

    status = _state_for(mode).status
    mode_lock = _lock_for(mode)

    if maintenance_running():
        return {
            "status": "maintenance",
            "message": "A bounded maintenance run is in progress. Retry shortly.",
        }

    # Fast-path: verify holds the mode lock during its scrape — don't block
    # for the whole verify, return immediately instead.
    if mode_lock.locked() or status.is_scanning:
        return {
            "status": "already_scanning",
            "message": f"A {mode} scan is already in progress. Please wait.",
        }

    if SCAN_RATE_LIMIT > 0:
        _enforce_sliding_window(request, _scan_request_times, SCAN_RATE_LIMIT, "scans")

    if not await start_scan_if_idle(mode):
        return {
            "status": "already_scanning",
            "message": f"A {mode} scan is already in progress. Please wait.",
        }

    background_tasks.add_task(run_scan, mode, False)
    return {
        "status": "started",
        "mode": mode,
        "message": "Scan started. Poll /api/status for progress.",
    }




def _last_scan_age_samples() -> list[tuple[dict[str, object], float]]:
    """Age of each feed's last completed scan, computed at scrape time."""
    now = utcnow()
    samples: list[tuple[dict[str, object], float]] = []
    for mode, status in (("prematch", scan_status), ("live", live_status)):
        if status.last_scan_time:
            age = (now - _naive_utc(status.last_scan_time)).total_seconds()
            samples.append(({"mode": mode}, max(0.0, age)))
    return samples


def _cache_size_samples() -> list[tuple[dict[str, object], float]]:
    return [
        ({"mode": "prematch"}, float(views.cache_size(_PREMATCH_CACHE_FILE))),
        ({"mode": "live"}, float(views.cache_size(_LIVE_CACHE_FILE))),
    ]


metrics.register_gauge_provider(
    "bh_last_scan_age_seconds",
    "Seconds since the last completed scan for each feed.",
    _last_scan_age_samples,
)
metrics.register_gauge_provider(
    "bh_cache_size_bytes",
    "Size of the persisted scan cache for each feed.",
    _cache_size_samples,
)


@router.get("/metrics")
async def get_metrics(_auth: None = Depends(_require_api_key)) -> PlainTextResponse:
    """Prometheus text exposition. Protected like every other /api route."""
    return PlainTextResponse(
        metrics.render(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


# M2-3: /api/health is polled every few seconds, and every call used to re-read
# the parser contracts, the admissibility baseline and the retention store, then
# walk every cached match, group and candidate. Those blocks are cached for
# `HEALTH_CACHE_SECONDS`; the live fields (scanning state, counters, breakers,
# book health, memory, alerts and the deep-link declaration source) are built per
# request, so a scan in progress and a finished scan are never hidden. The build
# is synchronous, so inside the event loop it cannot interleave with itself; a
# deployment with several workers keeps one cache per worker.
_health_cache: tuple[dict[str, Any], float, str] | None = None
_health_clock = time.monotonic


def _reset_health_cache() -> None:
    """Drop the cached summary (a scan starts or finishes; tests)."""
    global _health_cache
    _health_cache = None


def _health_summary() -> tuple[dict[str, Any], dict[str, Any]]:
    """The expensive part of /api/health, cached for ``HEALTH_CACHE_SECONDS``."""
    global _health_cache
    now = _health_clock()
    cached = _health_cache
    if HEALTH_CACHE_SECONDS > 0 and cached is not None:
        body, built_at, generated_at = cached
        if now - built_at < HEALTH_CACHE_SECONDS:
            return body, {
                "ttl_seconds": HEALTH_CACHE_SECONDS,
                "generated_at": generated_at,
                "age_seconds": round(now - built_at, 3),
            }
    body = {
        "pairing": _pairing_summary.get("prematch") or {},
        "live_pairing": _pairing_summary.get("live") or {},
        # P0-6: a zero-surebet scan must be distinguishable from a broken feed.
        "opportunity_metrics": {
            "prematch": _opportunity_by_mode.get("prematch") or {},
            "live": _opportunity_by_mode.get("live") or {},
        },
        "feed_integrity": {
            "prematch": _feed_integrity_payload("prematch"),
            "live": _feed_integrity_payload("live"),
        },
        # N0-2: rows refused because the book's feed shows a frozen price.
        # The full row list stays in /api/results; health keeps the counts.
        "stale_prices": {
            "prematch": _stale_price_payload("prematch", include_rows=False),
            "live": _stale_price_payload("live", include_rows=False),
        },
        # N0-4: last scan's closing-line capture counts per feed.
        "closing_capture": _closing_capture,
        # P2-7: measured price agreement and any config-declared twin that the
        # scan did not reproduce. Low-sample pairs say insufficient_data.
        "skin_detection": _skin_detection,
        "coverage_budget": _coverage_budget,
        # SR4-5: per book+sport event/market cardinality against the rolling
        # median. A flag quarantines through feed integrity; it never prices.
        "cardinality_floor": _cardinality,
        # N1-2: per-scan mapping coverage with its numerator/denominator, the
        # bounded trend the dashboard draws, and the repeated-zero counters.
        "mapping_coverage": _mapping_coverage,
        "coverage_trend": _coverage_trend,
        "zero_result_streaks": _zero_result_streaks,
        "coverage_slo": {
            "flag_alert_threshold": COVERAGE_FLAG_ALERT_THRESHOLD,
            "mapping_coverage_floor": MAPPING_COVERAGE_FLOOR,
            "mapping_min_rows": MAPPING_COVERAGE_MIN_ROWS,
            "consecutive_scans": COVERAGE_ALERT_CONSECUTIVE_SCANS,
        },
        # N1-3: the last scan's per-book cost, with explicit totals. Only
        # durations, counts, sizes and outcomes are served.
        "scan_cost": {
            "prematch": _scan_cost.get("prematch") or {},
            "live": _scan_cost.get("live") or {},
        },
        # N2-6: dated parser contracts. The payload is a freshness/coverage
        # diagnostic; a changed feed still needs a human re-capture and the
        # existing admissibility evidence before any market is priced.
        "parser_contracts": contract_health(
            enabled_books=[
                book for book, config in BOOKMAKERS.items() if config.get("enabled")
            ]
        ),
        # N3-2: the dated sport/market admissibility audit. It reports the
        # shipped baseline's status; it never enables a sport or market.
        "admissibility_audit": admissibility_health(),
        "unmapped_markets": dict(unmapped_markets),
        "unmapped_markets_by_book": unmapped_by_book(),
        "verified_groups": sum(
            1
            for report in cached_match_groups_report
            if report.get("status") == "verified"
        ),
        "pending_candidates": len(pending_candidates),
        "live_pending_candidates": len(pending_live_candidates),
        # M2-4: the review queue is capped, so the found denominator and the
        # dropped tail sit next to the retained count; nothing is trimmed
        # silently.
        "candidate_queue": {
            "prematch": candidate_totals.get("prematch") or {},
            "live": candidate_totals.get("live") or {},
        },
        "candidate_blockers": {
            "prematch": blocker_counts(pending_candidates.values()),
            "live": blocker_counts(pending_live_candidates.values()),
        },
        # N2-3: ranked, proposal-only remediation. The queue total is the
        # denominator; groups are review-work ranking, never coverage progress.
        "candidate_remediation": {
            "prematch": remediation_summary(list(pending_candidates.values()), limit=10),
            "live": remediation_summary(list(pending_live_candidates.values()), limit=10),
        },
        "candidate_blocker_trend": _candidate_blocker_trend,
        # N2-3: strict-miss groups and their per-scan trend, each point with its
        # own matches/strict-misses denominator.
        "pairing_trend": _pairing_trend,
        "suppressed_candidates": len(_suppressed_candidates),
        # Matches whose per-event link is unproven AND can still block. See
        # `views.unverified_link_count` for why the predicate is the gate's and why
        # the live feed is counted separately rather than answered from this one.
        "unverified_links": views.unverified_link_count(cached_matches),
        "live_unverified_links": views.unverified_link_count(cached_live_matches),
        # The same freshness policy the results payload serves. Health is where
        # an operator checks whether a quiet scan is fresh data or a stale feed.
        "freshness": {
            "prematch": views.freshness_block("prematch", scan_status, cached_matches),
            "live": views.freshness_block("live", live_status, cached_live_matches),
        },
        # P0-1 guard. A scan cache that outgrows the budget means the persisted
        # evidence payload regressed to carrying data it does not need; the size
        # is reported rather than hidden so the regression is visible without a
        # filesystem check.
        "cache": {
            "prematch_bytes": views.cache_size(_PREMATCH_CACHE_FILE),
            "live_bytes": views.cache_size(_LIVE_CACHE_FILE),
            "budget_bytes": CACHE_SIZE_BUDGET_BYTES,
            "over_budget": max(
                views.cache_size(_PREMATCH_CACHE_FILE), views.cache_size(_LIVE_CACHE_FILE)
            ) > CACHE_SIZE_BUDGET_BYTES,
        },
        # N1-1: every runtime store's size, its budget and the last bounded
        # maintenance run. A crossed budget is a warning, never a scan stop.
        "retention": retention_health()
    }
    generated_at = utcnow().isoformat(timespec="seconds")
    if HEALTH_CACHE_SECONDS > 0:
        _health_cache = (body, now, generated_at)
    return body, {
        "ttl_seconds": HEALTH_CACHE_SECONDS,
        "generated_at": generated_at,
        "age_seconds": 0.0,
    }


@router.get("/health")
async def health() -> dict[str, Any]:
    """Health + per-bookie diagnostics (P1-6)."""
    def age_sec(dt) -> float | None:
        if not dt:
            return None
        try:
            # Naive or aware: one clock, one conversion (M10-19 item 8).
            return (utcnow() - _naive_utc(dt)).total_seconds()
        except Exception:
            return None

    rss_mb = current_rss_mb()
    book_health = {
        mode: build_book_health(
            mode,
            bookmakers=BOOKMAKERS,
            enabled=_bookmaker_enabled,
            breakers=_breaker_snapshots(mode),
            scan_cost=_scan_cost.get(mode),
            failure_rates=book_failure_rates(_scan_cost_history, mode),
        )
        for mode in ("prematch", "live")
    }
    summary, cache_meta = _health_summary()
    return {
        **summary,
        "health_cache": cache_meta,
        "status": "ok",
        "scanning": scan_status.is_scanning or live_status.is_scanning,
        "surebets_cached": len(cached_surebets),
        "matches_cached": len(cached_matches),
        "live_surebets_cached": len(cached_live_surebets),
        "live_matches_cached": len(cached_live_matches),
        # SR5-2: one state per book and feed, reduced from the SR2-1 kind, the
        # SR2-6 breaker and the runtime toggle. It is a diagnostic: pricing
        # still reads feed integrity and the certainty gate, never this field.
        "book_health": book_health,
        # The declaration map the gate is actually reading, not the one in the
        # file on disk. The map reloads when the file's mtime/size changes, and
        # `deep_link_declaration_source` carries loaded_at/source_mtime/stale so
        # a failed reload or a file edit is visible. `configured: false` marks a
        # book the gate is silently failing safe on, which is the other thing
        # this map has to be able to say.
        "deep_link_declarations": effective_deeplink_declarations(BOOKMAKERS),
        "deep_link_declaration_source": deeplink_declaration_source(),
        "deep_link_declaration_audit": declaration_audit(
            BOOKMAKERS, DEEPLINK_DECLARATION_MAX_AGE_DAYS
        ),
        "scheduler": {
            "prematch_minutes": prematch_schedule_minutes(),
            "prematch_source": "dashboard" if _schedule_override is not None else "env",
            # Live matches were removed: no live loop runs whatever .env says.
            "live_minutes": 0,
            # SR2-6: one circuit breaker per (mode, book). `state` is closed,
            # open or half_open; an open breaker skips the book on scheduled
            # scans until `cooldown_remaining_seconds` reaches zero, then one
            # probe decides whether it closes. Manual scans always try.
            "breakers": {
                f"{mode}/{book}": _breaker(mode, book).snapshot()
                for mode in ("prematch", "live")
                for book in BOOKMAKERS
            },
        },
        "mapping_learning": last_learning_report,
        "prematch": {
            "last_scan_age_sec": age_sec(scan_status.last_scan_time),
            "per_bookie": dict(cached_per_bookie),
            "errors": list(scan_status.errors),
            "notes": list(scan_status.notes),
        },
        "live": {
            "last_scan_age_sec": age_sec(live_status.last_scan_time),
            "per_bookie": dict(cached_live_per_bookie),
            "errors": list(live_status.errors),
            "notes": list(live_status.notes),
        },
        "odds_ttl_sec": ODDS_TTL_SECONDS,
        # P1-5/P1-6: delivery counters and the soft resource budget. The
        # snapshot names transports, never their URLs or tokens.
        "alerts": alert_manager.snapshot(),
        "memory": {
            "rss_mb": rss_mb,
            "budget_mb": RSS_BUDGET_MB,
            "over_budget": rss_mb is not None and rss_mb > RSS_BUDGET_MB,
        },
    }


_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


@router.post("/shutdown")
async def shutdown_server(request: Request, _auth: None = Depends(_require_scope("admin"))) -> dict[str, Any]:
    """Stop the server process (the dashboard's "Stop server" button).

    Only a client on this machine may call it: HOST defaults to loopback
    (127.0.0.1), but a deployment that exposes the dashboard on the LAN
    (HOST=0.0.0.0) must not let any of those clients kill the scanner.
    The SIGINT is raised after a short delay so this response reaches the
    browser first; uvicorn's own handler then runs a clean lifespan shutdown.
    """
    client = request.client.host if request.client else ""
    api_key_store.audit("shutdown", getattr(request.state, "api_key_id", ""), client)
    if client not in _LOOPBACK_HOSTS:
        raise HTTPException(status_code=403, detail="Shutdown is only allowed from this computer")
    logger.info("Shutdown requested from the dashboard")
    asyncio.get_running_loop().call_later(0.5, signal.raise_signal, signal.SIGINT)
    return {"status": "stopping"}


@router.get("/status")
async def get_status(mode: ScanMode = "prematch") -> dict[str, Any]:
    """Get the current scan status (mode=prematch|live)."""
    return _state_for(mode).status.model_dump(mode="json")


@router.post("/alerts/test")
async def send_test_alert(
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any]:
    """Queue one test message on the configured alert transports (M12-3).

    Only the operator presses the button, the message goes through the normal
    worker and dedupe, and no secret is returned: just whether it was queued
    and the transport names. The signature changes once a minute, so a
    second press inside that minute is suppressed (`queued: false`).
    """
    snapshot = alert_manager.snapshot()
    if not snapshot["enabled"]:
        raise HTTPException(status_code=409, detail="No alert transport is configured")
    minute = utcnow().strftime("%Y-%m-%dT%H:%M")
    queued = alert_manager.notify(
        Alert(
            kind="test",
            signature=f"test:{minute}",
            title="BH_Arb test alert",
            body="Sent from Settings → Alerts. If you can read this, alerts reach you.",
        )
    )
    return {"queued": queued, "transports": snapshot["transports"]}






def _group_page(
    mode: str,
    *,
    status: str,
    sport: str,
    search: str,
    limit: int,
    offset: int,
) -> dict:
    """Filter and page the cached report, never returning the whole list by default."""
    return views.group_page(
        _state_for(mode).report,
        mode,
        status=status,
        sport=sport,
        search=search,
        limit=limit,
        offset=offset,
    )




@router.get("/results")
async def get_results(mode: ScanMode = "prematch") -> dict[str, Any]:
    """Get the cached results from the last scan (mode=prematch|live)."""
    state = _state_for(mode)
    status = state.status
    surebets_cache = state.surebets
    matches_cache = state.matches
    report_cache = state.report
    group_statuses: dict[str, int] = {}
    for report in report_cache:
        group_status = str(report.get("status", "unknown"))
        group_statuses[group_status] = group_statuses.get(group_status, 0) + 1
    return {
        "surebets": surebets_cache,
        "near_misses": _near_misses_by_mode.get(mode) or [],
        "total_matches": len(matches_cache),
        "surebets_count": len(surebets_cache),
        "mode": mode,
        "match_groups": len(report_cache),
        "group_statuses": group_statuses,
        "sport_stats": views.sport_summary(matches_cache, report_cache, surebets_cache),
        "unmapped_markets": dict(unmapped_markets),
        "pairing": _pairing_summary.get(mode) or {},
        "last_scan_time": (
            status.last_scan_time.isoformat()
            if status.last_scan_time
            else None
        ),
        # P0-4: cached rows stay here for diagnosis, but the feed's age is now
        # a first-class state. A stale result is labelled, not silently shown as
        # a current opportunity.
        "freshness": views.freshness_block(mode, status, matches_cache),
        # P0-6: the denominator behind the surebet count, plus the bounded
        # lifetime distribution. Empty before the first scan of a mode.
        "opportunity_metrics": _opportunity_by_mode.get(mode) or {},
        # P0-7: which books were priced this scan, and why a refused book was
        # refused. The certainty gate's identity verdicts are separate.
        "feed_integrity": _feed_integrity_payload(mode),
        # N0-2: the exact rows refused as frozen, with the feed timestamp and
        # peer-movement evidence that refused them.
        "stale_prices": _stale_price_payload(mode),
    }


@router.get("/mapping/coverage")
async def get_mapping_coverage(mode: ScanMode = "prematch") -> dict[str, Any]:
    """Read-only mapping coverage and quarantined claims for Diagnostics."""
    state = _state_for(mode)
    matches_cache = state.matches
    report_cache = state.report
    # The ledger parse (~1.7 s on the operator's file after a change) and the
    # coverage walk used to run on the event loop and freeze every request.
    ledger = await asyncio.to_thread(load_ledger)
    return await asyncio.to_thread(
        build_coverage,
        ledger,
        matches_cache,
        report_cache,
        mode=mode,
        unmapped_markets=dict(unmapped_markets),
    )


@router.get("/config")
async def get_config() -> dict[str, Any]:
    """Get current configuration for the frontend (reflects runtime toggles)."""
    return {
        "bookmakers": {
            k: {
                "name": v["name"],
                "enabled": _is_enabled(k),
                "color": v["color"],
                "max_stake": BOOK_STAKE_LIMITS.get(k, 500),
                "risk_profile": book_risk_profile(k)["profile"],
                "typical_max_stake_note": book_risk_profile(k)["typical_max_stake_note"],
                "limit_risk": book_risk_profile(k)["limit_risk"],
            }
            for k, v in BOOKMAKERS.items()
        },
        "experimental_markets": {m: _market_enabled.get(m, False) for m in EXPERIMENTAL_MARKETS},
        "sports": [
            {"id": sport, "label": sport.replace("_", " ").title()}
            for sport in ENABLED_SPORTS
        ],
        "min_profit_percent": MIN_PROFIT_PERCENT,
        "dust_profit_percent": DUST_PROFIT_PERCENT,
        "default_investment": DEFAULT_INVESTMENT,
        "version": APP_VERSION,
    }


@router.post("/config/toggle_market/{market}")
async def toggle_market(
    market: str,
    request: Request,
    _auth: None = Depends(_require_scope("admin")),
) -> dict[str, Any]:
    """Enable or disable an experimental market for future scans."""
    if market not in _market_enabled:
        raise HTTPException(status_code=404, detail=f"Unknown experimental market: {market}")

    _market_enabled[market] = not _market_enabled[market]
    new_state = _market_enabled[market]
    _save_market_state()

    logger.info(f"Experimental market '{market}' toggled {'ON' if new_state else 'OFF'}")
    api_key_store.audit("toggle_market", getattr(request.state, "api_key_id", ""), market)
    return {
        "status": "ok",
        "market": market,
        "enabled": new_state,
    }


@router.post("/config/toggle/{bookmaker_id}")
async def toggle_bookmaker(
    bookmaker_id: str,
    request: Request,
    _auth: None = Depends(_require_scope("admin")),
) -> dict[str, Any]:
    """Enable or disable a bookmaker for future scans."""
    if bookmaker_id not in BOOKMAKERS:
        raise HTTPException(status_code=404, detail=f"Unknown bookmaker: {bookmaker_id}")

    current = _is_enabled(bookmaker_id)
    _bookmaker_enabled[bookmaker_id] = not current
    new_state = _bookmaker_enabled[bookmaker_id]
    _save_bookmaker_state()

    logger.info(f"Bookmaker '{bookmaker_id}' toggled {'ON' if new_state else 'OFF'}")
    api_key_store.audit("toggle_bookmaker", getattr(request.state, "api_key_id", ""), bookmaker_id)
    return {
        "status": "ok",
        "bookmaker_id": bookmaker_id,
        "enabled": new_state,
    }


@router.post("/feed-integrity/{mode}/{bookmaker_id}/lift")
async def lift_feed_recovery(
    mode: str,
    bookmaker_id: str,
    request: Request,
    _auth: None = Depends(_require_scope("admin")),
) -> dict[str, Any]:
    """End one book's SR11-6 recovery streak by hand (SR12-10).

    Only a recovering book (no current fault) can be lifted. It is priced from
    the next scan; the cached surebets were priced without it.
    """
    if mode not in ("prematch", "live"):
        raise HTTPException(status_code=404, detail=f"Unknown mode: {mode}")
    _refuse_live(mode)
    entry = (_feed_integrity.get(mode) or {}).get(bookmaker_id)
    if bookmaker_id not in BOOKMAKERS or entry is None:
        raise HTTPException(status_code=404, detail=f"Unknown bookmaker: {bookmaker_id}")
    # A running scan replaces the whole scorecard when it finishes (the Rust
    # apply and the Python integrity stage both write it from their own
    # snapshot), so a lift accepted now would be silently undone.
    if _lock_for(mode).locked() or _state_for(mode).status.is_scanning:
        raise HTTPException(
            status_code=409,
            detail="A scan is running; lift the recovery after it finishes",
        )
    lifted = lift_recovery(entry, utcnow())
    if lifted is None:
        raise HTTPException(
            status_code=409,
            detail=f"{bookmaker_id} is not recovering ({entry.get('reason') or entry.get('state')})",
        )
    _feed_integrity[mode][bookmaker_id] = lifted
    _save_feed_integrity()
    logger.warning("Feed integrity: %s %s recovery lifted by the operator", mode, bookmaker_id)
    api_key_store.audit(
        "lift_recovery", getattr(request.state, "api_key_id", ""), f"{mode}:{bookmaker_id}"
    )
    return {"status": "ok", "mode": mode, "bookmaker_id": bookmaker_id, "entry": lifted}


@router.post("/config/schedule")
async def set_scan_schedule(
    req: ScheduleUpdateRequest,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any]:
    """Set the server's own prematch scan schedule from the dashboard (M12-6).

    The loop reads the effective value each turn, so the change applies
    without a restart: 0 switches it off, one of 10/15/30/60 switches it on.
    The live schedule stays `.env`-only; no route may set it.
    """
    global _schedule_override
    _schedule_override = int(req.prematch_minutes)
    _save_schedule_state()
    return {
        "prematch_minutes": prematch_schedule_minutes(),
        "prematch_source": "dashboard" if _schedule_override is not None else "env",
    }


@router.get("/groups")
async def get_groups(
    mode: ScanMode = "prematch",
    status: str = "",
    sport: str = "",
    search: str = "",
    limit: int = views.GROUP_PAGE_SIZE,
    offset: int = 0,
) -> dict:
    """List bounded group summaries; use `/api/groups/{group_id}` for evidence."""
    return _group_page(
        mode,
        status=status,
        sport=sport,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.get("/groups/{group_id}")
async def get_group(group_id: int, mode: ScanMode = "prematch") -> dict[str, Any]:
    """Return exactly one group's full evidence trail, or 404."""
    report_cache = _state_for(mode).report
    for row in report_cache:
        try:
            if int(row.get("group_id", -1)) == group_id:
                return {"mode": mode, "group": row}
        except (TypeError, ValueError):
            continue
    raise HTTPException(status_code=404, detail=f"Unknown group_id {group_id}")


@router.get("/groups/{group_id}/odds")
async def get_group_odds(group_id: int, mode: ScanMode = "prematch") -> dict[str, Any]:
    """Every member book's last-scan prices for one verified group (M12-4).

    Display only: no margin, stake or link is computed or returned, so the
    table can never be read as a surebet the pricing guards checked. The
    orientation of each listing is proven from the raw team names; a member
    it cannot prove is skipped and named. Validating the listings is real
    work, so it runs off the event loop.
    """
    state = _state_for(mode)
    row = None
    for candidate in state.report:
        try:
            if int(candidate.get("group_id", -1)) == group_id:
                row = candidate
                break
        except (TypeError, ValueError):
            continue
    if row is None:
        raise HTTPException(status_code=404, detail=f"Unknown group_id {group_id}")
    if row.get("status") != "verified":
        raise HTTPException(status_code=409, detail="Only a verified group has an odds table")
    table = await asyncio.to_thread(
        views.group_odds_table,
        row,
        state.matches,
        _feed_integrity_payload(mode)["quarantined"],
    )
    return {"mode": mode, **table}


@router.get("/debug/report")
async def get_match_report(
    mode: ScanMode = "prematch",
    limit: int = views.GROUP_PAGE_SIZE,
    offset: int = 0,
) -> dict[str, Any]:
    """Deprecated compatibility alias for the bounded group list.

    It no longer returns every group by default. New callers should use
    `/api/groups` and `/api/groups/{group_id}` for the full evidence.
    """
    page = _group_page(
        mode, status="", sport="", search="", limit=limit, offset=offset
    )
    return {
        **page,
        "total_groups": page["total"],
        "deprecated": (
            "use /api/groups for summaries and /api/groups/{group_id} for evidence"
        ),
    }
























@router.get("/candidates")
async def get_candidates(
    limit: int = CANDIDATE_PAGE_SIZE,
    offset: int = 0,
    mode: ScanMode = "prematch",
    actionable_only: bool = False,
    closeable_only: bool = False,
    _auth: None = Depends(_require_api_key),
) -> dict[str, Any]:
    """List match candidates awaiting human review, one bounded page at a time.

    The queue is ordered by actionability, so the first page is the part a
    reviewer can actually work through. `total` is the full queue size so a UI
    can say "showing N of M" instead of pretending the page is the queue.

    ``actionable_only`` draws the page from the pairs an approval can actually
    close (``alias_actionable``), which is what the Review tab used to ask for.
    ``closeable_only`` is the N2-3 form: it also includes pairs a league
    equivalence would close, because a league mapping is a second kind of human
    action. ``actionable_total`` and ``closeable_total`` are always reported, so
    the tab can state what it is not showing.
    """
    page = max(1, min(limit, CANDIDATE_PAGE_MAX))
    start = max(0, offset)
    queue = list(_candidates_for(mode).values())
    total = len(queue)
    actionable_total = sum(1 for candidate in queue if candidate.alias_actionable)
    blockers = blocker_counts(queue)
    counts = remediation_counts(queue)
    closeable_total = counts["alias"] + counts["league"] + counts["alias+league"]
    # M2-4: `total` is the retained queue the page is drawn from; `found` is the
    # denominator (every unverified pair the scan's walk produced). A capped
    # queue that reported only `total` would read as "that is all there was".
    stats = candidate_totals.get(mode) or {}
    found = int(stats.get("found") or total)
    dropped = int(stats.get("dropped") or 0)
    cap = int(stats.get("cap") or CANDIDATE_QUEUE_MAX)
    if closeable_only:
        queue = [candidate for candidate in queue if review.candidate_closeable(candidate)]
    elif actionable_only:
        queue = [candidate for candidate in queue if candidate.alias_actionable]
    window = queue[start:start + page]
    return {
        "mode": mode,
        "total": total,
        "found": found,
        "retained": total,
        "dropped": dropped,
        "cap": cap,
        "actionable_total": actionable_total,
        "closeable_total": closeable_total,
        # The same two answers over the FOUND set, so a cap that ever drops an
        # actionable pair does not hide it behind a retained-set count.
        "actionable_found": int(stats.get("actionable_found") or actionable_total),
        "closeable_found": int(stats.get("closeable_found") or closeable_total),
        "blocker_counts": blockers,
        "remediation_counts": counts,
        "actionable_only": actionable_only,
        "closeable_only": closeable_only,
        "count": len(window),
        "limit": page,
        "offset": start,
        "candidates": [
            {**candidate.model_dump(mode="json"), "name_score": review.name_score(candidate)}
            for candidate in window
        ],
    }






@router.get("/history")
async def get_history(
    days: int = Query(30, ge=0, le=3650),
    mode: str = "",
    limit: int = _HISTORY_MAX,
    _auth: None = Depends(_require_api_key),
) -> dict[str, Any]:
    """Scan history queried from SQLite (newest first).

    ``days=0`` returns the in-memory recent list; a positive window answers the
    P3-1 question without reading a large JSON file.
    """
    if days > 0 and _storage is not None:
        entries = _storage.list_scans(days=days, mode=mode, limit=limit)
    else:
        entries = [
            row for row in scan_history if not mode or row.get("mode") == mode
        ][: max(1, min(limit, _HISTORY_MAX))]
    return {"count": len(entries), "entries": entries, "days": days}


async def _refresh_book(
    scraper: BookAdapter,
    *,
    is_live: bool,
    scan_time: datetime,
    event_id: str,
) -> list[Match]:
    """Fetch one book's fresh prices for a verify (SR11-1).

    A book whose adapter implements `EventRefresher`, on a leg that carries its
    own event id, re-reads that one event. Every other book — and any leg from an
    older cache without an id — keeps the full `scrape()`, exactly as before. The
    decision is made per leg, so one book's coverage never changes another's.
    """
    if event_id and isinstance(scraper, EventRefresher):
        return await scraper.refresh_events([event_id], live=is_live, scan_time=scan_time)
    return await scraper.scrape(
        live=is_live, scan_time=scan_time, sports_wanted=ENABLED_SPORTS
    )


@router.post("/verify")
async def verify_surebet(
    req: VerifyRequest,
    request: Request,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any]:
    """
    Live odds verification: re-scrape ONLY the bookmakers involved in a surebet,
    re-group the match, and re-price the exact outcome set the surebet was built
    on. Returns whether that bet is still an arbitrage.

    The fresh matches go through the same pipeline a scan uses — stored
    deep-link proofs are applied before grouping, so a group the scan verified
    on a proven link is verified here too, and only `verified` groups are ever
    priced.
    """
    _refuse_live(req.mode)
    if req.mode != "prematch":
        raise HTTPException(status_code=400, detail="mode must be 'prematch'")
    is_live = False
    surebets_cache = _state_for(req.mode).surebets
    target = next((s for s in surebets_cache if s.get("id") == req.surebet_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Surebet not found")

    # Charged before the lock and the scrape: a repeated caller must be refused
    # instead of queueing more full browser runs behind the mode lock.
    _enforce_sliding_window(
        request, _verify_request_times, VERIFY_RATE_LIMIT, "verifications"
    )

    mode_lock = _lock_for(req.mode)
    status_for_mode = _state_for(req.mode).status
    async with mode_lock:
        if status_for_mode.is_scanning:
            raise HTTPException(
                status_code=409,
                detail="A scan is in progress — retry after it finishes",
            )

        bookie_ids = sorted({s["bookmaker"] for s in target["stakes"] if _is_enabled(s["bookmaker"])})
        if not bookie_ids:
            raise HTTPException(status_code=400, detail="All involved bookmakers are disabled")
        # SR11-1: one leg per bookmaker (invariant 8), so this maps a book to the
        # event id its own price came from.
        leg_event_ids = {
            str(stake["bookmaker"]): str(stake.get("event_id") or "")
            for stake in target["stakes"]
        }

        fetched_at = utcnow()

        async def refresh_one(bookie_id: str) -> tuple[list[Match], str | None]:
            """One book's fresh listings, or the error that kept it out."""
            scraper_class = SCRAPERS.adapter(bookie_id)
            if not scraper_class:
                return [], None
            # Same browser budget as a scan: a verify must not open a third
            # Chromium alongside a running deep-link check.
            sem = _browser_sem if bookie_id in PLAYWRIGHT_BOOKIES else None
            if sem:
                await sem.acquire()
                _metric_browser_opened(1)
            # M9-3: the same per-adapter deadline as a scan. This runs under
            # the mode lock, so a hung book must not wedge the feed (every scan
            # and verify would answer "already scanning").
            deadline = policy_for(bookie_id, req.mode).adapter_deadline
            try:
                scraper = scraper_class()
                async with asyncio.timeout(deadline):
                    return await _refresh_book(
                        scraper,
                        is_live=is_live,
                        scan_time=fetched_at,
                        event_id=leg_event_ids.get(bookie_id, ""),
                    ), None
            except TimeoutError:
                return [], f"{bookie_id}: adapter deadline {deadline:g}s exceeded"
            except Exception as e:
                return [], f"{bookie_id}: {str(e)[:150]}"
            finally:
                if sem:
                    sem.release()
                    _metric_browser_opened(-1)

        # The books are independent, so they refresh at the same time: the
        # re-check now takes as long as its slowest book instead of the sum.
        # Each book sends exactly the requests it sent when this loop was
        # serial, under its own rate limiter; results are collected in book
        # order so the regrouping is unchanged.
        outcomes = await asyncio.gather(*(refresh_one(book) for book in bookie_ids))
        fresh_matches: list[Match] = []
        errors: list[str] = []
        for book_matches, error in outcomes:
            fresh_matches.extend(book_matches)
            if error:
                errors.append(error)

    for match in fresh_matches:
        if not match.fetched_at:
            match.fetched_at = fetched_at
    missing = sorted(set(bookie_ids) - {m.bookmaker for m in fresh_matches})
    for bookie_id in missing:
        if not any(e.startswith(f"{bookie_id}:") for e in errors):
            errors.append(f"{bookie_id}: returned no matches")

    # Proofs first, exactly as run_scan does, or every group holding a book
    # with a declared per-event route would be refused as `link_unverified`.
    _apply_deep_link_verifications(fresh_matches, req.mode)
    # M9-3: CPU and ledger I/O, off the event loop exactly as run_scan does.
    # Construction loads the alias files and the shared evidence ledger (a
    # ~1.7 s parse after the ledger file changed), so it goes to the worker too.
    matcher = await asyncio.to_thread(MatchMatcher)
    groups = await asyncio.to_thread(matcher.group_matches, fresh_matches)
    group = views.find_surebet_group(groups, target)
    # SR11-4: the fuzzy grouping can refuse a leg pair when the scan's group had
    # another book bridging the spellings. The legs' own event ids plus their
    # cached listings keep the identity the scan already proved, without
    # fetching a bridging book.
    if group is None or any(
        stake["bookmaker"] not in {match.bookmaker for match in group.matches}
        for stake in target["stakes"]
    ):
        repaired = views.repair_group_from_leg_events(
            matcher, fresh_matches, target, _state_for(req.mode).matches
        )
        if repaired is not None:
            group = repaired

    if group is None:
        return {
            "surebet_id": target["id"],
            "message": "Match not found in fresh data (removed, renamed or no longer verified)",
            "cached_margin": target["total_margin"],
            "cached_profit_percent": target["profit_percent"],
            "still_profitable": None,
            "errors": errors,
        }

    # The fixture can verify without one of the bet's books (its fresh listing
    # failed the gate, e.g. an unproven link, or the book is now disabled).
    # Re-pricing would then silently swap that leg for another book's price —
    # a verdict on a different bet. The leg this surebet was built on is
    # unknown, so the answer is too.
    unverified_books = sorted(
        {s["bookmaker"] for s in target["stakes"]} - {m.bookmaker for m in group.matches}
    )
    if unverified_books:
        return {
            "surebet_id": target["id"],
            "message": (
                "Not every leg's bookmaker is in the verified fresh group "
                f"({', '.join(unverified_books)})"
            ),
            "cached_margin": target["total_margin"],
            "cached_profit_percent": target["profit_percent"],
            "still_profitable": None,
            "errors": errors,
        }

    engine = ArbitrageEngine()
    try:
        market_type = MarketType(target["market_type"])
    except ValueError:
        market_type = None

    # N0-2: a verify is a pricing pass too. Apply the frozen-price rule against
    # the last scan's observations, but do not persist a partial observation
    # store: this scrape covered only the books in this bet.
    stale_result = await asyncio.to_thread(
        evaluate_stale_prices,
        [group],
        dict(_stale_price_store.get(req.mode) or {}),
        mode=req.mode,
        now=utcnow(),
        ttl_sec=LIVE_ODDS_TTL_SECONDS if is_live else ODDS_TTL_SECONDS,
    )
    stale_rows = stale_result.evidence

    labels = [s["outcome_label"] for s in target["stakes"]]
    # M10-6: pin what the cached leg settles on, so a leg is never verified
    # against a differently-settled market. An older cache carries "" for
    # both, and an empty value keeps the previous behaviour.
    first_leg = target["stakes"][0] if target["stakes"] else {}
    settlement = str(first_leg.get("settlement") or "") or None
    period = str(first_leg.get("period") or "") or None
    current = (
        engine.evaluate_market(
            group, market_type, labels=labels, settlement=settlement, period=period
        )
        if market_type
        else None
    )
    if current is None:
        return {
            "surebet_id": target["id"],
            "message": (
                "A leg's price is frozen and was refused"
                if stale_rows
                else "The outcomes this surebet needs are no longer all offered"
            ),
            "cached_margin": target["total_margin"],
            "cached_profit_percent": target["profit_percent"],
            "still_profitable": False,
            "stale_prices": stale_rows,
            "errors": errors,
        }

    old_by_label = {s["outcome_label"]: s for s in target["stakes"]}
    drift = {}
    for label, old in old_by_label.items():
        new = current["odds"].get(label)
        drift[label] = {
            "old_odds": old["odds"],
            "old_bookmaker": old["bookmaker"],
            "new_odds": new["odds"] if new else None,
            "new_bookmaker": new["bookmaker"] if new else None,
            "changed": (
                new is None
                or abs(new["odds"] - old["odds"]) > 0.001
                or new["bookmaker"] != old["bookmaker"]
            ),
        }

    return {
        "surebet_id": target["id"],
        "match": f"{target['home_team']} vs {target['away_team']}",
        "market_type": target["market_type"],
        "cached": {
            "margin": target["total_margin"],
            "profit_percent": target["profit_percent"],
        },
        "current": {
            "margin": current["margin"],
            "profit_percent": current["profit_percent"],
        },
        "drift": drift,
        # Any positive margin is still a guaranteed profit. The scan lists
        # surebets down to DUST_PROFIT_PERCENT, so judging them against the
        # higher MIN_PROFIT_PERCENT would report an unchanged dust bet as gone.
        "still_profitable": current["margin"] < 1.0,
        "meets_min_profit": current["profit_percent"] >= MIN_PROFIT_PERCENT,
        "stale_prices": stale_rows,
        "errors": errors,
    }


@router.post("/surebets/{surebet_id}/check-links")
async def check_surebet_links(
    surebet_id: str,
    mode: str = "prematch",
    _auth: None = Depends(_require_scope("scan")),
) -> dict:
    """Open one served surebet's leg links and report what each one showed.

    ON-DEMAND BY DESIGN. Each check opens up to one page per leg in a real
    browser for several seconds, so it never runs inside a scan and is refused
    while the mode is scanning. It is bounded per SUREBET rather than per client
    (a double-click on one card must not queue two browser runs, while checking
    several cards in a row is normal) and shares the deep-link checker's
    one-browser lock, so the two on-demand browsers never run together.

    It is ADVISORY: the result says whether the page showed both team names
    (book spelling) and, for a ticket rung, whether the slip repeated the pick
    after the page's own slip wording. It never sets `deep_link_verified`,
    never changes a group's status and never submits anything. A surebet whose
    legs are all search/competition fallbacks is reported as skipped without
    touching a browser, because there is no per-fixture page to open.

    The response carries `checked_at` and the cost, so the dashboard can show
    how old the result is instead of presenting it as live.
    """
    from server.leg_link_check import build_targets, report_for, skip_reason

    _refuse_live(mode)
    if mode != "prematch":
        raise HTTPException(status_code=400, detail="mode must be 'prematch'")
    target = next(
        (s for s in _state_for(mode).surebets if str(s.get("id") or "") == surebet_id),
        None,
    )
    if target is None:
        raise HTTPException(status_code=404, detail="Surebet not found")
    status = _state_for(mode).status
    if _lock_for(mode).locked() or status.is_scanning:
        raise HTTPException(
            status_code=409,
            detail=f"A {mode} scan is in progress — retry after it finishes",
        )
    if not build_targets(target):
        # No per-fixture rung to open: report it, and do not charge the window
        # or a browser for a check that could not learn anything.
        return report_for(target, mode, utcnow(), [], "skipped", skip_reason(target))

    _enforce_surebet_link_window(mode, surebet_id)
    async with _deep_link_check_lock:
        async with _browser_sem:
            _metric_browser_opened(1)
            try:
                return await _run_leg_link_check(target, mode)
            finally:
                _metric_browser_opened(-1)


async def _run_leg_link_check(surebet: dict, mode: str) -> dict:
    """Run the SR9-3 browser check. The endpoint's only browser seam."""
    from server.leg_link_check import check_surebet

    return await check_surebet(surebet, mode=mode)


@router.post("/recalculate")
async def recalculate_stakes(
    req: RecalculateRequest,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any]:
    """Recalculate optimal stakes for a given investment amount."""
    if req.investment <= 0:
        raise HTTPException(status_code=400, detail="Investment must be positive")
    if req.investment > 1_000_000:
        raise HTTPException(status_code=400, detail="Investment too large")

    # Find the surebet in the mode-specific cache
    surebets_cache = _state_for(req.mode).surebets
    target = next(
        (s for s in surebets_cache if s.get("id") == req.surebet_id),
        None,
    )
    if not target:
        raise HTTPException(status_code=404, detail="Surebet not found")

    # Recalculate from the served odds, not from the cached rounded margin.
    # That is the same source a reviewer recomputes by hand.
    odds = [float(stake["odds"]) for stake in target["stakes"]]
    raw_margin = implied_sum(odds)
    if raw_margin >= 1.0 or raw_margin <= 0:
        raise HTTPException(status_code=400, detail="Not a valid surebet")

    # M9-4: the rounded split with the best guaranteed return, not each leg
    # rounded on its own (which can turn a thin arbitrage into a sure loss).
    split = rounded_stakes(odds, req.investment, req.rounding)
    new_stakes = []
    for stake, rounded_stake in zip(target["stakes"], split, strict=True):
        leg_odds = float(stake["odds"])
        new_stakes.append({
            "bookmaker": stake["bookmaker"],
            "outcome_label": stake["outcome_label"],
            "odds": leg_odds,
            "stake": rounded_stake,
            "potential_return": round(rounded_stake * leg_odds, 2),
            # M9-7: keep the market identity so the realized block can include
            # a whole-line push or a quarter-line half result.
            "market_type": str(stake.get("market_type") or target.get("market_type") or ""),
            "line": str(stake.get("line") or ""),
        })

    summary = rounding_summary(
        new_stakes,
        investment=req.investment,
        rounding=req.rounding,
    )
    exact = {
        "return": summary["exact_return"],
        "profit": summary["exact_profit"],
        "profit_percent": summary["exact_profit_percent"],
    }
    return {
        "stakes": new_stakes,
        "investment": req.investment,
        "raw_margin": raw_margin,
        "implied_sum": raw_margin,
        "exact": exact,
        "realized": summary,
        # Kept for older clients; these are the exact, not realized, values.
        "guaranteed_return": summary["exact_return"],
        "guaranteed_profit": summary["exact_profit"],
    }


@router.post("/verify-links")
async def verify_links(
    request: Request,
    bookmaker: str = "",
    mode: str = "prematch",
    limit: int = DEEP_LINK_VERIFY_DEFAULT_LIMIT,
    offset: int = 0,
    recheck: bool = False,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any]:
    """Prove — or fail to prove — one bookmaker's per-event deep links.

    ON-DEMAND BY DESIGN. This navigates a real browser to real bookmaker pages,
    seconds per event, so it is never triggered from `run_scan` and never runs
    while a scan holds the mode. The response states what it cost and what it
    did NOT cover, because a check that silently skipped events would read as a
    clean bill of health.

    A bookmaker that declares no per-event route (`supports_event_id: false`)
    has nothing to check and is reported as skipped, never as a failure.

    THE SWEEP SELF-ADVANCES, and that is the point. The events this book has
    already been CHECKED on — every completed check, whether it proved the link
    or not, from :func:`_decided_event_ids` — are skipped before the window is
    cut, so a run always spends its budget on events nobody has looked at, and
    repeated calls walk the book instead of replaying its first `limit` events.
    The caller keeps no state and holds no cursor; the store does. When every
    event has been decided the call reports `remaining: 0` and checks nothing,
    so a sweep loop can stop. A stored PROOF does not by itself settle an event
    (see :func:`_decided_event_ids` for why), so a proven link can still be
    checked again and fail.

    `offset` is the OTHER mechanism, for a caller with no store of the server's
    verdicts: it resumes at the Nth undecided event. It is a position in the
    POST-skip ordering and the skip set grows as the sweep proceeds, so a cursor
    carried over from an earlier call skips further ahead than the number says.
    Leave it at 0 here. The response echoes `offset` and `settled_count` so the
    composition is visible rather than something a caller has to know.

    `recheck=1` ignores the recorded decisions for one call, which is the only
    way back to an event this server has already decided — needed because a
    proven link stops unblocking a `verified` group only by being checked again
    and failing. A sweep should not pay for that, so it is opt-in.

    Cost control, because `API_KEY` is empty by default on most deployments:
    a per-client sliding window refuses a flood with 429, `_browser_sem` keeps
    total browser concurrency inside `BROWSER_CONCURRENCY`, and the scan state
    is re-checked AFTER the multi-minute await so a scan that started meanwhile
    is never overwritten. The window is charged before the browser work, so the
    rate limit is what paces a sweep — raising it means a browser per call, and
    the cursor is what made those calls worth making.
    """
    from server.deeplink_verifier import (
        CRITERION,
        apply_report,
        build_targets,
        supports_event_id,
    )

    if not bookmaker or not bookmaker.strip():
        raise HTTPException(
            status_code=400,
            detail="bookmaker is required, e.g. /api/verify-links?bookmaker=mozzartbet",
        )
    bookmaker = bookmaker.strip()
    if bookmaker not in BOOKMAKERS:
        raise HTTPException(status_code=404, detail=f"Unknown bookmaker: {bookmaker}")
    _refuse_live(mode)
    if mode != "prematch":
        raise HTTPException(status_code=400, detail="mode must be 'prematch'")
    if limit < 1:
        raise HTTPException(status_code=400, detail="limit must be at least 1")
    if offset < 0:
        raise HTTPException(status_code=400, detail="offset must be at least 0")
    limit = min(limit, DEEP_LINK_VERIFY_MAX_LIMIT)

    state = _state_for(mode)
    status = state.status
    matches_cache = state.matches
    if _lock_for(mode).locked() or status.is_scanning:
        raise HTTPException(
            status_code=409,
            detail=f"A {mode} scan is in progress — retry after it finishes",
        )

    base_url = str(BOOKMAKERS[bookmaker]["base_url"])
    if not supports_event_id(bookmaker):
        return {
            "bookmaker": bookmaker,
            "mode": mode,
            "status": "skipped",
            "skip_reason": f"{bookmaker} declares no declared event route — nothing to verify",
            "criterion": CRITERION,
            "available": 0,
            "checked": 0,
            "verified": 0,
            "failed": 0,
            "errored": 0,
            "unchecked": 0,
            "remaining": 0,
            "offset": offset,
            "settled_count": 0,
            "next_offset": 0,
            "duration_seconds": 0.0,
            # None, not False: nothing was written because nothing needed to be,
            # which is not the same as a write being suppressed.
            "applied": None,
            "applied_note": "",
            "details": [],
        }

    live = mode == "live"
    published = len(build_targets(matches_cache, bookmaker, base_url, live=live))
    if published == 0:
        return {
            "bookmaker": bookmaker,
            "mode": mode,
            "status": "checked",
            "skip_reason": (
                f"no {bookmaker} match in the {mode} cache carries an event id — "
                "run a scan first"
            ),
            "criterion": CRITERION,
            "available": 0,
            "checked": 0,
            "verified": 0,
            "failed": 0,
            "errored": 0,
            "unchecked": 0,
            "remaining": 0,
            "offset": offset,
            "settled_count": 0,
            "next_offset": 0,
            "duration_seconds": 0.0,
            "applied": None,
            "applied_note": "",
            "details": [],
        }

    settled: set[str] = set() if recheck else _decided_event_ids(mode, bookmaker)
    available = len(
        build_targets(
            matches_cache, bookmaker, base_url, live=live, offset=offset, settled=settled
        )
    )
    if available == 0:
        # Converged. Saying so — and checking nothing — is what lets a sweep
        # loop stop instead of re-checking the book until the throttle cuts it.
        return {
            "bookmaker": bookmaker,
            "mode": mode,
            "status": "checked",
            "skip_reason": (
                f"every {bookmaker} event in the {mode} cache has already been decided "
                f"({len(settled)} settled, {published} published) — nothing left to check"
            ),
            "criterion": CRITERION,
            "available": 0,
            "checked": 0,
            "verified": 0,
            "failed": 0,
            "errored": 0,
            "unchecked": 0,
            "remaining": 0,
            "offset": offset,
            "settled_count": len(settled),
            "next_offset": 0,
            "duration_seconds": 0.0,
            "applied": None,
            "applied_note": "",
            "details": [],
        }

    # Charged here, not above: a book that declares no route, a cache with no
    # event ids, and a book that is already fully decided all return without
    # touching a browser, and a UI that probes any of them would otherwise spend
    # the budget doing nothing.
    _enforce_sliding_window(
        request, _verify_link_request_times, DEEP_LINK_VERIFY_RATE_LIMIT, "verify-links checks"
    )

    # One browser at a time, and never more than BROWSER_CONCURRENCY across the
    # whole server: a scan that starts after the 409 check above still finds its
    # browser budget respected here.
    async with _deep_link_check_lock:
        async with _browser_sem:
            _metric_browser_opened(1)
            try:
                report = await _run_link_verification(
                    bookmaker,
                    matches_cache,
                    mode=mode,
                    live=live,
                    limit=limit,
                    offset=offset,
                    settled=settled,
                )
            finally:
                _metric_browser_opened(-1)

    if report.checked:
        for outcome_name, count in (
            ("verified", report.verified),
            ("failed", report.failed),
            ("errored", report.errored),
        ):
            metrics.inc(
                "bh_link_checks_total",
                count,
                mode=mode,
                book=bookmaker,
                outcome=outcome_name,
            )

    # A completed check is worth keeping even if a scan overtook us: the store is
    # per-event, TTL'd and written atomically, and the next scan applies it.
    _record_deep_link_outcomes(mode, bookmaker, report.outcomes)
    # And so is the fact that the events were DECIDED, which is what keeps the
    # next call off them. Outside the `applied` branch for the same reason.
    _record_deep_link_decisions(mode, bookmaker, report.outcomes)

    # Re-check AFTER the multi-minute await. The 409 above is a snapshot taken
    # minutes before the writes below, and overwriting a running scan's cache
    # would publish a half-written snapshot of a different feed.
    status_after = _state_for(mode).status
    scan_underway = _lock_for(mode).locked() or status_after.is_scanning
    applied = not scan_underway
    applied_note = ""
    if applied:
        # M2-2: update the in-memory cache, never `_save_cache`. A check
        # changes a handful of `deep_link_verified` flags, and serialising the
        # whole 27 MB scan cache per call to persist that is the cost this row
        # removes. The verdict is durable already: `_record_deep_link_outcomes`
        # writes or removes the proof and `_record_deep_link_decisions` records
        # the event, both small atomic files. `_load_cache` re-derives the flag
        # from that store, so the next start cannot resurrect a cleared proof.
        apply_report(matches_cache, report)
        _apply_deep_link_verifications(matches_cache, mode)
    else:
        applied_note = (
            f"a {mode} scan started while this check was running, so the cached "
            "matches were left untouched; the proof is stored and the next scan "
            "will apply it. Note the asymmetry: the store write is two-sided — a "
            "completed-FAIL pops the record — but _apply_deep_link_verifications "
            "only ever SETS a flag, so a stale deep_link_verified=True survives in "
            "the cache until a scan rebuilds that list from the scrapers"
        )

    logger.info(
        f"Deep-link check {bookmaker}/{mode}: {report.verified} verified, "
        f"{report.failed} failed, {report.errored} errored of {report.checked} checked "
        f"({report.unchecked} of {available} not checked) in {report.duration_seconds}s"
        f"{'' if applied else ' — cache left to the scan'}"
    )
    return {
        "bookmaker": bookmaker,
        "mode": mode,
        "status": report.status,
        "skip_reason": report.skip_reason,
        "criterion": CRITERION,
        "available": available,
        "checked": report.checked,
        "verified": report.verified,
        "failed": report.failed,
        "errored": report.errored,
        "unchecked": report.unchecked,
        # Undecided events this run did not reach, and where to resume. `remaining`
        # counts from `offset` onwards, so it is the same number as `unchecked` here;
        # an event this run reached and could not complete is in `errored` and is
        # still undecided, which is why `remaining` can read 0 with work left.
        "remaining": report.remaining,
        "offset": offset,
        "settled_count": len(settled),
        "next_offset": report.next_offset,
        "duration_seconds": report.duration_seconds,
        "applied": applied,
        "applied_note": applied_note,
        "details": [
            {
                "event_id": outcome.event_id,
                "url": outcome.url,
                "verified": outcome.verified,
                "evidence": outcome.evidence,
                "error": outcome.error,
            }
            for outcome in report.outcomes
        ],
    }


def _load_link_sweeps() -> dict[str, Any]:
    loaded = read_json(_LINK_SWEEP_FILE)
    if not isinstance(loaded, dict) or not isinstance(loaded.get("sweeps"), list):
        return {"sweeps": []}
    return loaded


@router.post("/link-sweeps")
async def save_link_sweep(
    report: LinkSweepReport,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any]:
    """Persist one completed link sweep for the Diagnostics view."""
    payload = _load_link_sweeps()
    payload["sweeps"].append(report.model_dump(mode="json"))
    payload["sweeps"] = payload["sweeps"][-_LINK_SWEEP_MAX:]
    atomic_write_json(_LINK_SWEEP_FILE, payload, "link_sweeps")
    return {"saved": True, "count": len(payload["sweeps"])}


@router.get("/link-sweeps")
async def get_link_sweeps(
    bookmaker: str = "",
    mode: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    """Read the last sweeps, newest last, optionally filtered by book/mode."""
    rows = [
        row
        for row in _load_link_sweeps()["sweeps"]
        if isinstance(row, dict)
        and (not bookmaker or row.get("bookmaker") == bookmaker)
        and (not mode or row.get("mode") == mode)
    ]
    limit = max(1, min(limit, _LINK_SWEEP_MAX))
    return {"sweeps": rows[-limit:], "count": len(rows[-limit:])}


def _require_bet_store() -> BetStore:
    if _bet_store is None:
        raise HTTPException(status_code=503, detail="Bet store is not initialized")
    return _bet_store


def _enrich_bet_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Fill event and market identity from the cached surebet when omitted.

    The dashboard sends these fields; this keeps older clients and manual API
    callers capturable instead of silently producing a bet with no kickoff or no
    source market. It never overwrites a value the caller supplied (N0-4).
    """
    surebet_id = str(payload.get("surebet_id") or "")
    if not surebet_id:
        return payload
    mode = str(payload.get("mode") or "prematch")
    cache = cached_live_surebets if mode == "live" else cached_surebets
    target = next((item for item in cache if item.get("id") == surebet_id), None)
    if target is None:
        return payload
    for key in ("event_key", "kickoff", "league", "sport"):
        if not payload.get(key):
            payload[key] = target.get(key) or ""
    stakes = {
        (str(stake.get("bookmaker") or ""), str(stake.get("outcome_label") or "")): stake
        for stake in target.get("stakes") or []
    }
    for leg in payload.get("legs") or []:
        stake = stakes.get(
            (str(leg.get("bookmaker") or ""), str(leg.get("outcome_label") or ""))
        )
        if stake is None:
            continue
        for key in ("market_type", "line", "settlement", "period"):
            if not leg.get(key):
                leg[key] = stake.get(key) or ""
    return payload


@router.post("/bets")
async def create_bet(
    req: BetCreateRequest,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any]:
    """Log a manually placed bet. The scanner never places it."""
    if req.investment <= 0:
        raise HTTPException(status_code=400, detail="Investment must be positive")
    if not req.legs:
        raise HTTPException(status_code=400, detail="A bet needs at least one leg")
    payload = _enrich_bet_payload(req.model_dump(mode="json"))
    payload["legs"] = [
        {**leg, "result": leg.get("result") or ""} for leg in payload["legs"]
    ]
    # Every bet-store call is SQLite with a 30 s busy timeout (a maintenance
    # VACUUM holds the file): worker-thread work, never the event loop's.
    return await asyncio.to_thread(_require_bet_store().create, payload)


@router.get("/bets")
async def get_bets(days: int = Query(30, ge=0, le=3650), limit: int = 200) -> dict[str, Any]:
    """Read the bet log window; settled and open bets are both returned."""
    store = _require_bet_store()
    return {"bets": await asyncio.to_thread(store.list_bets, days=max(1, days), limit=limit)}


@router.get("/bets/summary")
async def get_bet_summary(days: int = Query(30, ge=0, le=3650)) -> dict[str, Any]:
    """Bankroll, ROI, CLV and closing-capture denominators."""
    summary = await asyncio.to_thread(_require_bet_store().summary, days=max(1, days))
    summary["last_capture"] = {
        "prematch": _closing_capture.get("prematch") or {},
        "live": _closing_capture.get("live") or {},
    }
    return summary


@router.get("/bets/export.csv")
async def export_bets_csv(days: int = Query(30, ge=0, le=3650)) -> PlainTextResponse:
    """CSV round-trip export of the bet log."""
    csv_text = await asyncio.to_thread(_require_bet_store().export_csv, days=max(1, days))
    return PlainTextResponse(
        csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="bh-arb-bets.csv"'},
    )


@router.post("/bets/{bet_id}/settle")
async def settle_bet(
    bet_id: str,
    req: BetSettlementRequest,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any] | None:
    """Settle every leg; the realized P/L is computed from accepted amounts."""
    result = await asyncio.to_thread(
        _require_bet_store().settle, bet_id, [leg.model_dump() for leg in req.legs]
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Bet not found")
    if result is False:
        raise HTTPException(
            status_code=409, detail="Only an open bet can be settled; reopen it first"
        )
    return result


@router.post("/bets/{bet_id}/cancel")
async def cancel_bet(
    bet_id: str,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any] | Literal[False] | None:
    """Cancel a bet logged by mistake; it stays in the log, in no total."""
    result = await asyncio.to_thread(_require_bet_store().cancel, bet_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Bet not found")
    if result is False:
        raise HTTPException(status_code=409, detail="Only an open bet can be cancelled")
    return result


@router.post("/bets/{bet_id}/reopen")
async def reopen_bet(
    bet_id: str,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any] | Literal[False] | None:
    """Reopen a settled or cancelled bet to correct a result; nothing is lost."""
    result = await asyncio.to_thread(_require_bet_store().reopen, bet_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Bet not found")
    if result is False:
        raise HTTPException(
            status_code=409, detail="Only a settled or cancelled bet can be reopened"
        )
    return result


@router.post("/bets/{bet_id}/closing")
async def set_bet_closing(
    bet_id: str,
    req: BetClosingRequest,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any] | None:
    """Record closing prices for CLV without changing the bet's state."""
    result = await asyncio.to_thread(
        _require_bet_store().set_closing, bet_id, [leg.model_dump() for leg in req.legs]
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Bet not found")
    return result


@router.get("/balances")
async def get_balances() -> dict[str, Any]:
    """Read every typed-in book balance (M12-5).

    The scanner never reads a bookmaker account, so a balance exists only
    where the operator typed one; a book with no entry is simply untracked.
    """
    return {"balances": {bid: dict(entry) for bid, entry in _book_balances.items()}}


@router.put("/balances/{bookmaker_id}")
async def set_book_balance(
    bookmaker_id: str,
    req: BalanceUpdateRequest,
    _auth: None = Depends(_require_scope("scan")),
) -> dict[str, Any]:
    """Type in, correct or stop tracking one book's balance (M12-5).

    ``null`` removes the entry ("I do not track this book"). Nothing else in
    the program writes this file: Log bet and settle change the bet log, never
    a balance.
    """
    if bookmaker_id not in BOOKMAKERS:
        raise HTTPException(status_code=404, detail="Unknown bookmaker")
    if req.amount is None:
        _book_balances.pop(bookmaker_id, None)
    else:
        _book_balances[bookmaker_id] = {
            "amount": round(req.amount, 2),
            "updated_at": iso_now(),
        }
    _save_book_balances()
    return {"balances": {bid: dict(entry) for bid, entry in _book_balances.items()}}


@router.post("/keys")
async def create_api_key(
    req: ApiKeyCreateRequest,
    request: Request,
    _auth: None = Depends(_require_scope("admin")),
) -> dict[str, Any]:
    """Create a named key. The plaintext token is returned exactly once."""
    try:
        token, record = api_key_store.create(req.label, req.scopes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail="The key store cannot be read; no key was written and no record was lost.",
        ) from exc
    api_key_store.audit(
        "key_created_via_api",
        getattr(request.state, "api_key_id", ""),
        record["id"],
    )
    return {"token": token, "key": record}


@router.get("/keys")
async def list_api_keys(_auth: None = Depends(_require_scope("admin"))) -> dict[str, Any]:
    """List key metadata; hashes and salts are never returned."""
    return {"keys": api_key_store.list_keys()}


@router.delete("/keys/{key_id}")
async def revoke_api_key(
    key_id: str,
    request: Request,
    _auth: None = Depends(_require_scope("admin")),
) -> dict[str, Any]:
    """Revoke a key immediately; the next request using it answers 401."""
    try:
        revoked = api_key_store.revoke(key_id)
    except KeyStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail="The key store cannot be read; nothing was written and no record was lost.",
        ) from exc
    if not revoked:
        raise HTTPException(status_code=404, detail="Key not found")
    api_key_store.audit(
        "key_revoked_via_api",
        getattr(request.state, "api_key_id", ""),
        key_id,
    )
    return {"revoked": True, "id": key_id}


@router.get("/audit")
async def get_audit_log(limit: int = 100, _auth: None = Depends(_require_scope("admin"))) -> dict[str, Any]:
    """Privileged-action audit trail, newest first."""
    return {"entries": api_key_store.audit_log(limit)}
