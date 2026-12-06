"""`config/engine_capabilities.json` must not drift from the Python gate.

The Rust core reads its certainty thresholds, pricing bounds and price sources
from that file; Python reads them from code. This pins every duplicated value
to the Python constant it copies, so the Rust gate can never silently lag (or
lead) the Python gate. A change to one side fails here until both agree.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path

from config import settings
from config.bookmakers import DECLARATIONS
from engine import mapping_learner, price_guard
from server import api

CAPABILITIES = Path(__file__).resolve().parents[1] / "config" / "engine_capabilities.json"


def _capabilities() -> dict:
    return json.loads(CAPABILITIES.read_text(encoding="utf-8"))


def test_thresholds_match_the_python_constants():
    thresholds = _capabilities()["thresholds"]
    expected = {
        "kickoff_window_minutes": settings.KICKOFF_WINDOW_MINUTES,
        "verified_kickoff_minutes": settings.VERIFIED_KICKOFF_WINDOW_MINUTES,
        "team_match_min_percent": settings.TEAM_MATCH_MIN_PERCENT,
        "group_min_confidence_percent": settings.FUZZY_MATCH_THRESHOLD,
        "alias_window_minutes": mapping_learner.ALIAS_WINDOW_MINUTES,
        "similarity_floor": mapping_learner.SIMILARITY_FLOOR,
        "min_profit_percent": settings.MIN_PROFIT_PERCENT,
        "dust_profit_percent": settings.DUST_PROFIT_PERCENT,
        "max_surebet_profit_percent": settings.MAX_SUREBET_PROFIT_PERCENT,
        "max_two_source_profit_percent": settings.MAX_TWO_SOURCE_PROFIT_PERCENT,
        "expiry_buffer_minutes": settings.EXPIRY_BUFFER_MINUTES,
        "prematch_expiry_buffer_minutes": settings.PREMATCH_EXPIRY_BUFFER_MINUTES,
        "odds_ttl_seconds": settings.ODDS_TTL_SECONDS,
        "live_odds_ttl_seconds": settings.LIVE_ODDS_TTL_SECONDS,
        # Env-overridable; the server also sends the live value per scan.
        "stale_unchanged_scans": settings.STALE_PRICE_UNCHANGED_SCANS,
        "auto_learn_mappings": settings.AUTO_LEARN_MAPPINGS,
        "min_learn_matches": settings.MIN_LEARN_MATCHES,
        "default_investment": settings.DEFAULT_INVESTMENT,
        # The server calls filter_price_outliers without a threshold.
        "price_guard_threshold": inspect.signature(price_guard.filter_price_outliers)
        .parameters["threshold"]
        .default,
        "deep_link_verification_ttl_seconds": api.DEEP_LINK_VERIFICATION_TTL_SECONDS,
        "candidate_kickoff_window_minutes": api.CANDIDATE_KICKOFF_WINDOW_MIN,
        "candidate_queue_max": api.CANDIDATE_QUEUE_MAX,
    }
    assert set(thresholds) == set(expected), "a threshold is unpinned or missing"
    for name, value in expected.items():
        assert thresholds[name] == value, f"{name}: Rust {thresholds[name]!r} != Python {value!r}"


def test_repeated_label_markets_match_the_python_pricing_set():
    """Rust used to derive this from family/labels/sport and also skipped the
    duplicate-outcome check for asian_handicap and the half totals, so it
    priced a listing that quoted one outcome in two markets of one type."""
    from engine.arbitrage import REPEATED_LABEL_MARKETS

    markets = _capabilities()["markets"]
    flagged = {name for name, spec in markets.items() if spec.get("repeated_labels") is True}
    assert flagged == {market.value for market in REPEATED_LABEL_MARKETS}


def test_books_and_price_sources_match_the_python_declarations(monkeypatch):
    monkeypatch.setattr(settings, "MEASURED_PRICE_SOURCES", {})
    books = _capabilities()["books"]
    assert list(books) == list(DECLARATIONS), "Rust book set/order != config.bookmakers"
    for rank, (book, entry) in enumerate(books.items()):
        assert entry["rank"] == rank, book
        assert entry["price_source"] == settings.price_source(book), book
