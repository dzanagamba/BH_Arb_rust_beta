import json
import os
from typing import TypedDict

from dotenv import load_dotenv

from config.bookmakers import BOOKMAKER_CONFIG as bookmaker_config

load_dotenv()

# --- Application version ---
# Bump together with CHANGELOG.md (docs/RELEASE.md). Plain constant on purpose:
# the version describes the build, so it is never read from the environment.
APP_VERSION = "1.1.0"

# --- Bookmaker Configuration ---
# Declared once in config/bookmakers.py; this is the historical dict shape that
# routes, scripts and the dashboard already read. SR6-1 keeps one declaration
# for the adapter list, the browser set, the timeouts and this projection.
BOOKMAKERS = bookmaker_config

# --- Advisory book risk profiles (P3-6) ---
# Operator guidance only. These fields are read by /api/config and the dashboard;
# the certainty gate, matcher, price-source rule and stake math never import them.
RISK_PROFILE_VALUES = ("sharp", "soft", "exchange", "unknown")
_RISK_PROFILE_FILE = os.path.join(os.path.dirname(__file__), "bookmaker_risk.json")


class BookRiskProfile(TypedDict):
    profile: str
    advisory_max_stake: int
    typical_max_stake_note: str
    limit_risk: str


def _unknown_risk_profile() -> BookRiskProfile:
    return {
        "profile": "unknown",
        "advisory_max_stake": 500,
        "typical_max_stake_note": "No typical stake recorded; check the book's own limits.",
        "limit_risk": "Unknown risk profile: the operator must check the book's limit policy.",
    }


def load_book_risk_profiles(path: str = _RISK_PROFILE_FILE) -> dict[str, BookRiskProfile]:
    """Load advisory profiles, failing safe to `unknown` for a missing/bad file."""
    profiles = {book: _unknown_risk_profile() for book in BOOKMAKERS}
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        books = payload.get("books", payload) if isinstance(payload, dict) else {}
        if not isinstance(books, dict):
            return profiles
        for book in BOOKMAKERS:
            entry = books.get(book)
            if not isinstance(entry, dict):
                continue
            raw_profile = entry.get("profile", "unknown")
            profile = raw_profile if raw_profile in RISK_PROFILE_VALUES else "unknown"
            try:
                max_stake = int(entry.get("advisory_max_stake", 500))
            except (TypeError, ValueError):
                max_stake = 500
            profiles[book] = {
                "profile": profile,
                "advisory_max_stake": max(1, max_stake),
                "typical_max_stake_note": str(
                    entry.get("typical_max_stake_note")
                    or "No typical stake recorded; check the book's own limits."
                ),
                "limit_risk": str(
                    entry.get("limit_risk")
                    or "Unknown risk profile: the operator must check the book's limit policy."
                ),
            }
    except (OSError, ValueError, TypeError):
        pass
    return profiles


BOOK_RISK_PROFILES: dict[str, BookRiskProfile] = load_book_risk_profiles()


def book_risk_profile(bookmaker: str) -> BookRiskProfile:
    """Return the advisory profile, or an explicit unknown for an unlisted book."""
    return BOOK_RISK_PROFILES.get(bookmaker, _unknown_risk_profile())


# --- Advisory stake limits (P3-3, sourced from the P3-6 profiles) ---
# A soft, per-book ceiling shown in the slip. It never blocks a scan or a bet;
# the operator can still record whatever was accepted.
BOOK_STAKE_LIMITS: dict[str, int] = {
    book: int(
        os.getenv(
            f"BOOK_MAX_STAKE_{book.upper()}",
            str(book_risk_profile(book)["advisory_max_stake"]),
        )
    )
    for book in BOOKMAKERS
}

# --- Market Configuration ---
ENABLED_MARKETS = [
    "1x2",
    "over_under_1_5",
    "over_under_2_5",
    "over_under_3_5",
    "btts",
    "double_chance",
    # First-half 1X2 and Asian handicap were proven on the 2026-11-03 real
    # scan (1,875 and 1,368 rows, 0 outliers across 4,374 comparisons).
    # First-half O/U is enabled but had no offer in that scan; the price guard
    # still applies if a book starts publishing it.
    "first_half_1x2",
    "first_half_ou",
    # Second-half O/U, added 2026-11-28 from captured payloads of seven price
    # sources (docs/evidence/2026-11-28-half-totals/).
    "second_half_ou",
    "asian_handicap",
    # Admitted 2026-11-04 from measured label/structure classification and
    # cross-book price consensus (docs/MULTISPORT_EVIDENCE.md). The 0.5/4.5/5.5
    # lines are complete two-way partitions and price with the same math.
    "over_under_0_5",
    "over_under_4_5",
    "over_under_5_5",
]

# The only sport the scan parses and prices. Basketball and tennis were
# removed 2026-12-11 (operator decision): the scanner is football-only.
ENABLED_SPORTS: list[str] = ["football"]

# Experimental markets — OFF by default, toggleable from the dashboard checkbox.
# They are parsed and detected only while enabled (persisted per-scan via the
# server's market_state.json toggle). Add new markets here instead of
# ENABLED_MARKETS until they have proven live against real payloads.
EXPERIMENTAL_MARKETS: list[str] = []

# --- Arbitrage Settings ---
MIN_PROFIT_PERCENT = 0.5       # Minimum profit % to show as surebet
DUST_PROFIT_PERCENT = 0.2      # Lower bound for "dust" (low-value) surebets shown in separate tab
DEFAULT_INVESTMENT = 100.0     # Default total investment (BAM/KM)
EXPIRY_BUFFER_MINUTES = 15     # Grace period (min) before treating a match as expired
PREMATCH_EXPIRY_BUFFER_MINUTES = 2  # Clock tolerance after the latest member kickoff
# Books that run on one odds feed quote identical prices, so a bet at one and a
# bet at the other is not two independent prices: the engine takes at most one
# leg per price source. MDShop and Admiralbet are both NSoft (see MARKET_MAPPING.md).
PRICE_SOURCES = {"mdshop": "nsoft", "admiralbet": "nsoft"}
# Measured twins are added at runtime by engine.skin_detection after a scan.
# Seeded config stays authoritative; a measured pair only joins books that the
# data proves quote the same prices.
MEASURED_PRICE_SOURCES: dict[str, str] = {}


def register_price_source_twin(left: str, right: str) -> str:
    """Make two books one price source and return the source id.

    A measurement may only ever merge sources, never split one (invariant 8):
    every book already sharing either side's current source joins the merged
    source. Overwriting just the measured pair used to move a declared skin
    off its feed (a measured ``admiralbet|wwin`` left MDShop on ``nsoft`` and
    Admiralbet on a new id, so the two NSoft skins priced against each other),
    and a later twin could split an earlier one the same way.

    The merged id is the smallest declared id among the members (``nsoft``),
    else ``twin:`` and the members' sorted names, which for a plain pair is
    the historical ``twin:left|right``. ``src/guards.rs`` ``register_twin``
    mirrors this exactly.
    """
    left_source, right_source = price_source(left), price_source(right)
    if left_source == right_source:
        return left_source
    books = set(BOOKMAKERS) | set(PRICE_SOURCES) | set(MEASURED_PRICE_SOURCES) | {left, right}
    members = sorted(
        book for book in books if price_source(book) in (left_source, right_source)
    )
    declared = sorted(
        {
            PRICE_SOURCES[book]
            for book in members
            if book in PRICE_SOURCES and PRICE_SOURCES[book] != book
        }
    )
    source = declared[0] if declared else "twin:" + "|".join(members)
    for book in members:
        MEASURED_PRICE_SOURCES[book] = source
    return source


def reset_measured_price_sources() -> None:
    """Test seam; production registration is append-only for the process."""
    MEASURED_PRICE_SOURCES.clear()


def price_source(bookmaker: str) -> str:
    if bookmaker in MEASURED_PRICE_SOURCES:
        return MEASURED_PRICE_SOURCES[bookmaker]
    return PRICE_SOURCES.get(bookmaker, bookmaker)


MAX_SUREBET_PROFIT_PERCENT = 20.0  # Sanity cap — reject higher profits (likely scraper/data errors)
# A two-source edge above this is treated as a stale price, not a gift. Real
# reachable arbitrage is usually 1–5%; research on stale lines puts the
# suspicious band above 5% and the book-error band far higher. Three or more
# independent sources can still show a large edge because the median test has
# something to compare against.
MAX_TWO_SOURCE_PROFIT_PERCENT = 10.0
# Freshness policy, shared by the pricing engine and the API/dashboard. A scan
# is current only while every leg it serves is inside its feed's budget. Live
# prices move far faster than prematch, so the live budget is deliberately tight.
ODDS_TTL_SECONDS = 600         # Prematch: max age of odds before considered stale (10 min)
LIVE_ODDS_TTL_SECONDS = 60     # Live: in-play odds expire after one minute

# --- Frozen-price quarantine (N0-2) ---
# A book's row is refused when its own feed timestamp says the price is older
# than the mode's TTL, or when the price has not moved for this many scans while
# at least one independent peer did move. The second rule is deliberately not a
# "price did not move" rule: a stable market with stable peers is normal.
STALE_PRICE_UNCHANGED_SCANS = int(os.getenv("STALE_PRICE_UNCHANGED_SCANS", "3"))
# Bounded per-book observation store: keep the newest rows and drop observations
# not seen for a week. This is runtime state, not a trust record.
STALE_PRICE_MAX_ROWS = int(os.getenv("STALE_PRICE_MAX_ROWS", "50000"))
STALE_PRICE_RETENTION_SECONDS = int(
    os.getenv("STALE_PRICE_RETENTION_SECONDS", str(7 * 24 * 3600))
)

# --- Automatic closing-line capture (N0-4) ---
# A logged bet's closing line is the last matching price before kickoff. The
# cutoff is minutes before kickoff; 0 means "up to kickoff". Capture never
# invents a price after this point and never touches a settled bet.
CLOSING_CAPTURE_CUTOFF_MINUTES = int(os.getenv("CLOSING_CAPTURE_CUTOFF_MINUTES", "0"))

# --- Retention and maintenance (N1-1) ---
# Runtime stores grow forever unless a bounded job trims them. These windows are
# deliberately generous: they keep a season of scans, a full paper history and
# the complete bet log while bounding the files a long-running deployment must
# back up. Bets are never deleted by default; only settled rows past the archive
# window are copied to a dated archive file.
RETENTION_SCANS_DAYS = int(os.getenv("RETENTION_SCANS_DAYS", "90"))
RETENTION_BETS_ARCHIVE_DAYS = int(os.getenv("RETENTION_BETS_ARCHIVE_DAYS", "365"))
RETENTION_LOG_DAYS = int(os.getenv("RETENTION_LOG_DAYS", "30"))
# Generated logs are optional (the default deployment logs to stdout). When a
# log directory exists, maintenance only removes old *.log files from it.
LOG_DIR = os.getenv(
    "LOG_DIR",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "logs"),
)
# The daily job runs off the scan path. A scan starter refuses to begin while a
# maintenance run holds the process-wide guard, so a prune or VACUUM cannot
# overlap a scan write.
MAINTENANCE_ENABLED = os.getenv("MAINTENANCE_ENABLED", "true").strip().lower() in (
    "1",
    "true",
    "yes",
)
MAINTENANCE_INTERVAL_HOURS = float(os.getenv("MAINTENANCE_INTERVAL_HOURS", "24"))
MAINTENANCE_STARTUP_DELAY_SECONDS = float(
    os.getenv("MAINTENANCE_STARTUP_DELAY_SECONDS", "60")
)
# Soft budgets reported by /api/health. Crossing one is a warning, not a scan
# stop; retention is what brings the store back under the line.
SQLITE_SIZE_BUDGET_BYTES = int(
    os.getenv("SQLITE_SIZE_BUDGET_BYTES", str(256 * 1024 * 1024))
)

BETS_ROWS_BUDGET = int(os.getenv("BETS_ROWS_BUDGET", "50000"))
MAPPING_LEDGER_BUDGET_BYTES = int(
    os.getenv("MAPPING_LEDGER_BUDGET_BYTES", str(64 * 1024 * 1024))
)
LOG_SIZE_BUDGET_BYTES = int(
    os.getenv("LOG_SIZE_BUDGET_BYTES", str(50 * 1024 * 1024))
)

# --- Coverage and mapping SLOs (N1-2) ---
# A coverage alert is a warning, never a trust rule: no group is dropped or
# merged because one fired. The peer/baseline evidence in the report is what
# keeps a legitimate all-zero seasonal feed quiet.
COVERAGE_FLAG_ALERT_THRESHOLD = int(
    os.getenv("COVERAGE_FLAG_ALERT_THRESHOLD", "1")
)
# Mapping coverage is mapped market rows / (mapped + newly unmapped rows) for
# one scan. A small scan is not judged: the denominator must clear this floor
# before a low ratio can alert.
MAPPING_COVERAGE_FLOOR = float(os.getenv("MAPPING_COVERAGE_FLOOR", "0.95"))
MAPPING_COVERAGE_MIN_ROWS = int(os.getenv("MAPPING_COVERAGE_MIN_ROWS", "20"))
# A repeated zero result must persist for this many consecutive scans before it
# alerts. A one-off quiet scan is not a feed loss.
COVERAGE_ALERT_CONSECUTIVE_SCANS = int(
    os.getenv("COVERAGE_ALERT_CONSECUTIVE_SCANS", "2")
)

# --- Scraper Settings ---
NAVIGATION_TIMEOUT_MS = 60000  # Max navigation time (ms)
# Headless browsers by default; set HEADLESS=false in .env to watch them. No
# scan uses a browser since SR12-6; the link checks do.
HEADLESS = os.getenv("HEADLESS", "true").strip().lower() not in ("0", "false", "no")
# Verify TLS certificates on direct httpx API calls (set VERIFY_SSL=true in .env to enforce)
VERIFY_SSL = os.getenv("VERIFY_SSL", "false").lower() in ("1", "true", "yes")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
# Outgoing politeness ceiling per bookmaker, in requests per second (0 disables
# it). Every scan attempt waits its slot, retries included. No book publishes a
# quota, so this is a ceiling derived from a recorded scan, not a measured
# limit: on 2026-11-06 the whole prematch scan made 187 requests and the
# busiest book (mozzartbet) made 101 in 57 s (1.8/s), so 5/s leaves every book
# at least as fast as it was measured. Tune it down on 429s; raising it is an
# operator decision.
SCRAPER_REQUESTS_PER_SECOND = float(os.getenv("SCRAPER_REQUESTS_PER_SECOND", "5"))


def _parse_book_rates(raw: str) -> dict[str, float]:
    """Parse ``"book=rate,book=rate"`` into a per-book ceiling map."""
    rates: dict[str, float] = {}
    for pair in raw.split(","):
        name, separator, value = pair.partition("=")
        if not separator or not name.strip():
            continue
        try:
            rates[name.strip()] = float(value)
        except ValueError:
            continue
    return rates


# Per-book overrides of that ceiling. The operator asked (2026-11-08) for
# Mozzartbet at 60 requests/second when its per-event full offer cost 678
# requests per scan; every other book keeps the 5/s default. Since SR12-6 the
# book is read from the Mozzart portal in pages and odds batches (34 requests
# in the 2026-11-21 prematch scan). If the book starts answering 429/403 its
# breaker opens and this is too fast.
# Format: SCRAPER_BOOK_RATES="mozzartbet=60,betole=20".
SCRAPER_BOOK_RATES = _parse_book_rates(
    os.getenv("SCRAPER_BOOK_RATES", "mozzartbet=60")
)
# One adapter must finish within this budget; a book that does not is reported
# `timeout` and missing from the scan, while the others still price. The slowest
# book in the recorded 2026-11-06 scans took 72.6 s prematch and 100.7 s live,
# so 240 s leaves a 2.4x margin without letting a hung book block the scan
# forever.
SCRAPER_BOOK_TIMEOUT_SECONDS = float(
    os.getenv("SCRAPER_BOOK_TIMEOUT_SECONDS", "240")
)
# The whole scraping phase must finish within this budget. Books still running
# then are cancelled and the scan continues with the books that did return and
# price. For a browser book (none since SR12-6) it would also bound the wait for
# a browser slot, which the per-book deadline does not cover. A scan is scheduled every few
# minutes at most, so ten minutes is a backstop, not a normal duration.
SCRAPER_SCAN_TIMEOUT_SECONDS = float(
    os.getenv("SCRAPER_SCAN_TIMEOUT_SECONDS", "600")
)


# --- Matching Settings ---
KICKOFF_WINDOW_MINUTES = 120   # Max kickoff time diff (minutes) to consider same match — HARD gate
VERIFIED_KICKOFF_WINDOW_MINUTES = 15  # Max kickoff delta for a `verified` group
FUZZY_MATCH_THRESHOLD = 80     # Min similarity score (0-100) for a team pairing to group (overall confidence)
TEAM_MATCH_MIN_PERCENT = 70    # Min similarity (0-100) required for EACH team in a pairing
BROWSER_CONCURRENCY = 3        # Max concurrent Playwright browsers (one per browser bookmaker)
# SR3-3: one Chromium per scan, a fresh context per book. Recycle the browser
# after this many contexts or this many seconds; the next book gets a new one.
# A hung browser that still reports connected is replaced at the next recycle.
BROWSER_MAX_PAGES = int(os.getenv("BROWSER_MAX_PAGES", "200"))
BROWSER_MAX_AGE_SECONDS = float(os.getenv("BROWSER_MAX_AGE_SECONDS", "600"))

# --- Server Settings ---
HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8000"))
# Comma-separated allowed origins. Empty means same-origin only (the dashboard
# is served by this process); set it only when a separate frontend needs access.
CORS_ORIGINS = os.getenv("CORS_ORIGINS", "")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper()
# "text" keeps the readable log line; "json" emits one JSON object per line for
# a log collector. Both carry the request/scan correlation id.
LOG_FORMAT = os.getenv("LOG_FORMAT", "text").strip().lower()
# Optional bootstrap API key — when set, every /api route except /api/health
# requires it (or a named key) in the `X-API-Key` header (M1-1). Surrounding
# whitespace, such as an env file's trailing newline, is not part of it (M10-18).
API_KEY = os.getenv("API_KEY", "").strip()
# Max scan triggers per minute per client IP (0 disables the limit)
SCAN_RATE_LIMIT = int(os.getenv("SCAN_RATE_LIMIT", "3"))
# Scheduled scans (0 = off). The dashboard's prematch schedule (M12-6,
# cache/schedule_state.json) overrides AUTO_SCAN_PREMATCH_MINUTES; the live
# schedule is set only here and needs a restart.
AUTO_SCAN_PREMATCH_MINUTES = int(os.getenv("AUTO_SCAN_PREMATCH_MINUTES", "0"))
AUTO_SCAN_LIVE_MINUTES = int(os.getenv("AUTO_SCAN_LIVE_MINUTES", "0"))
# E6 (operator, 2026-12-11): listings that kick off more than this many days
# after the scan are dropped before matching and pricing, and WWIN stops asking
# for day windows past it. 0 = no cap. A listing without a kickoff is kept (the
# certainty gate refuses it as `kickoff_missing`).
PREMATCH_HORIZON_DAYS = max(0, int(os.getenv("PREMATCH_HORIZON_DAYS", "9")))
# M10-11: opt-in. With no near kickoff, wait this whole multiple of the interval
# (1 = today's behaviour, and the maximum is 6). Live is never stretched.
AUTO_SCAN_FAR_MULTIPLIER = max(1, min(6, int(os.getenv("AUTO_SCAN_FAR_MULTIPLIER", "1"))))
AUTO_SCAN_NEAR_WINDOW_HOURS = max(0.5, float(os.getenv("AUTO_SCAN_NEAR_WINDOW_HOURS", "3")))
# Learn team/league/market claims from each real scan before matching. Tiny
# scans (tests, a two-book smoke run) are ignored so they cannot rewrite the
# shipped ledger.
AUTO_LEARN_MAPPINGS = os.getenv("AUTO_LEARN_MAPPINGS", "true").strip().lower() in (
    "1",
    "true",
    "yes",
)
MIN_LEARN_MATCHES = int(os.getenv("MIN_LEARN_MATCHES", "50"))
# Drop a surebet whose leg is a price outlier against the other books.
PRICE_GUARD_ENABLED = os.getenv("PRICE_GUARD_ENABLED", "true").strip().lower() in (
    "1",
    "true",
    "yes",
)
# Scheduled scans skip a book after this many consecutive empty/error runs, with
# exponential backoff capped at BOOK_BACKOFF_MAX_MINUTES. Manual scans ignore it.
BOOK_BACKOFF_AFTER_FAILURES = int(os.getenv("BOOK_BACKOFF_AFTER_FAILURES", "3"))
BOOK_BACKOFF_MAX_MINUTES = int(os.getenv("BOOK_BACKOFF_MAX_MINUTES", "60"))
# Max on-demand deep-link checks per minute per client IP (0 disables the limit).
# A check drives a real browser against a bookmaker's site for seconds per event,
# and API_KEY is empty by default, so the endpoint throttles itself: a lock only
# serialises runs, it does not refuse them.
DEEP_LINK_VERIFY_RATE_LIMIT = int(os.getenv("DEEP_LINK_VERIFY_RATE_LIMIT", "2"))
# Max on-demand surebet re-verifications per minute per client (0 disables the
# limit). A verify scrapes every book in the bet while holding the mode lock, so
# repeated calls can block the scheduler and hit the bookmakers.
VERIFY_RATE_LIMIT = int(os.getenv("VERIFY_RATE_LIMIT", "10"))
# Minimum seconds between two on-demand leg-link checks of the SAME surebet
# (SR9-3). Each check opens one browser page per leg for several seconds, so a
# double-clicked button must be refused, not queued; other surebets are not
# affected. 0 disables the limit.
SUREBET_LINK_CHECK_MIN_INTERVAL_SECONDS = float(
    os.getenv("SUREBET_LINK_CHECK_MIN_INTERVAL_SECONDS", "30")
)
# Sliding window shared by every per-client-IP rate limit, so tuning one endpoint
# cannot silently move another's. It is NOT a per-endpoint knob.
RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"))
# Wrong API keys are throttled per client address in the shared window. Each
# attempt costs a 200k-iteration PBKDF2 hash, so an unthrottled flood is a CPU
# denial of service. 0 disables the limit.
AUTH_FAILURE_RATE_LIMIT = int(os.getenv("AUTH_FAILURE_RATE_LIMIT", "10"))
# A successful key verification is cached in memory for this long, so a polling
# dashboard does not repeat the PBKDF2 hash on every request (measured ~85 ms on
# this host). A revocation through the API drops the cache immediately; this TTL
# only bounds an out-of-band edit. 0 disables the cache.
AUTH_CACHE_SECONDS = float(os.getenv("AUTH_CACHE_SECONDS", "60"))

# --- Feed integrity (P0-7) ---
# A book is quarantined from pricing when its feed cannot be trusted for this
# scan. Recovery is deliberately slower than failure: a book must produce this
# many consecutive clean scans before it is priced again.
FEED_INTEGRITY_RECOVERY_SCANS = int(os.getenv("FEED_INTEGRITY_RECOVERY_SCANS", "3"))
FEED_INTEGRITY_HISTORY = int(os.getenv("FEED_INTEGRITY_HISTORY", "20"))
FEED_INTEGRITY_MISSING_DEGRADED_RATE = 0.35
FEED_INTEGRITY_OUTLIER_DEGRADED_RATE = 0.10
FEED_INTEGRITY_OUTLIER_QUARANTINE_RATE = 0.25

# --- Deep-link declarations (P1-5/P2-2) ---
# A no-event declaration is a human check with a date. Warn when it is older
# than this; the gate still uses the declaration, the audit only makes it
# visible.
DEEPLINK_DECLARATION_MAX_AGE_DAYS = int(
    os.getenv("DEEPLINK_DECLARATION_MAX_AGE_DAYS", "180")
)

# --- Push feeds (P2-10) ---
# No book qualified in the 2026-11-04 transport capture, so the scan keeps
# polling and the unused state machine was deleted (M9-12). A future adapter
# reintroduces its own flag together with the book that needs it.

# --- Alerts (P1-5) ---
# Empty URLs mean no transport: the manager stays a null transport, so a fresh
# checkout never tries to send anything. Secrets are read here from the
# environment and are never logged or exposed by /api/health.
ALERT_WEBHOOK_URL = os.getenv("ALERT_WEBHOOK_URL", "").strip()
ALERT_TELEGRAM_BOT_TOKEN = os.getenv("ALERT_TELEGRAM_BOT_TOKEN", "").strip()
ALERT_TELEGRAM_CHAT_ID = os.getenv("ALERT_TELEGRAM_CHAT_ID", "").strip()
ALERT_MIN_PROFIT_PERCENT = float(os.getenv("ALERT_MIN_PROFIT_PERCENT", "3.0"))
ALERT_DEDUPE_MINUTES = int(os.getenv("ALERT_DEDUPE_MINUTES", "60"))
# Delivery is retried off the scan path. Tests set these to zero.
ALERT_RETRY_ATTEMPTS = int(os.getenv("ALERT_RETRY_ATTEMPTS", "3"))
ALERT_RETRY_BASE_SECONDS = float(os.getenv("ALERT_RETRY_BASE_SECONDS", "1.0"))

# --- Resource budgets (P1-6) ---
# The measured soak plateau is ~767 MB; 1 GB leaves headroom while still
# catching a leak. Cache size is guarded by CACHE_SIZE_BUDGET_BYTES below.
RSS_BUDGET_MB = int(os.getenv("RSS_BUDGET_MB", "1024"))

# --- Cache ---
CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "cache")
# P0-1 guard: a nine-book scan cache was 218 MB because every allowlisted team
# evidence record carried the whole alias allowlist. With only the proving
# entries the same scan is tens of MB. Exceeding this budget means the payload
# regressed, not that the feed grew, so `/api/health` and the cache writer both
# report it.
CACHE_SIZE_BUDGET_BYTES = int(os.getenv("CACHE_SIZE_BUDGET_BYTES", str(40 * 1024 * 1024)))
# M2-3: /api/health recomputes its diagnostics on every poll; the summary is
# cached for this many seconds (0 disables the cache). The live fields are
# always computed per request.
HEALTH_CACHE_SECONDS = float(os.getenv("HEALTH_CACHE_SECONDS", "2.0"))

