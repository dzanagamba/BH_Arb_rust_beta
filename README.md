<p align="center">
  <img src="frontend/icons/icon-192.png" alt="BH_Arb" width="96" height="96">
</p>

<h1 align="center">BH_Arb</h1>

<p align="center">
  <strong>A surebet scanner for the Bosnian bookmaker market that only shows
  what it can prove.</strong><br>
  Eleven bookmakers, one dashboard, every stake worked out for you, and no
  bet ever placed on your behalf.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB?logo=python&logoColor=white" alt="Python 3.11 | 3.12">
  <img src="https://img.shields.io/badge/rust--core-default-orange" alt="Rust post-scrape core, Python fallback">
  <img src="https://img.shields.io/badge/bookmakers-11-2E7D32" alt="11 bookmakers">
  <img src="https://img.shields.io/badge/runs-on%20your%20computer-6A1B9A" alt="Runs on your computer">
  <img src="https://img.shields.io/badge/mode-advisory%20only-555555" alt="Advisory only">
</p>

<p align="center">
  <a href="#the-big-picture">The Big Picture</a> ·
  <a href="#top-level-structure">Structure</a> ·
  <a href="#how-it-fits-together--the-scan-flow">Scan flow</a> ·
  <a href="#conventions-worth-knowing">Conventions</a> ·
  <a href="#where-to-start">Where to start</a> ·
  <a href="#quick-reference--key-files-by-concern">Key files</a>
</p>

---

> **Running it:** `./start.sh`. This file tours the code. The full operator
> guide — install, a betting session, settings, security, deployment, the API
> and the certainty reference — is in [`README_FULL.md`](README_FULL.md).

## The Big Picture

**BH_Arb** is an **advisory arbitrage scanner** for the Bosnian bookmaker market. It scrapes odds from 11 bookmakers, groups listings that represent the same real-world match, runs a **certainty gate** that *proves* identity before pricing, and shows verified surebets on a PWA dashboard. It **never logs in, places bets, or moves money** — it's strictly advisory.

The project is **Python-first** with a **Rust post-scrape core** that's now the default engine (Python remains the correctness oracle/fallback).

---

## Top-Level Structure

```
BH_Arb/
├── main.py                     # Entry point (uvicorn + config)
├── config/                     # All configuration & declarations
│   ├── bookmakers.py           # Single per-book declaration (adapter, transport, timeouts, etc.)
│   ├── settings.py             # Runtime settings (env + derived)
│   ├── bookmaker_markets.json  # Curated market IDs per book
│   ├── bookmaker_destinations.json  # Link routes + ticket-filler proofs
│   ├── bookmaker_deeplinks.json     # Per-event URL declarations
│   └── generated/              # Runtime-learned state (gitignored)
├── scrapers/                   # 11 bookmaker adapters + shared infra
│   ├── *.py                    # One adapter per book (mozzartbet, betole, etc.)
│   ├── protocol.py             # BookAdapter contract (no-arg init + async scrape())
│   ├── registry.py             # Lazy adapter registry (loads on first use)
│   ├── transport.py            # Per-book HTTP client pool (one client/book/scan)
│   ├── retry.py, breaker.py, ratelimit.py  # Reliability (fail closed)
│   ├── common.py               # Shared parsing, market registry access
│   └── wire_schemas.py         # Strict JSON schemas every payload must pass
├── engine/                     # Pure domain logic (no I/O, no web)
│   ├── matcher.py              # Groups matches → candidate MatchGroups
│   ├── certainty.py            # The gate: verified/suggested/rejected (hard rules)
│   ├── normalizer.py           # 6-stage team/league canonicalization
│   ├── market_registry.py      # Per-book market ID resolver + coverage
│   ├── arbitrage.py            # Surebet math, stake rounding, price guards
│   ├── deeplinks.py            # Deep-link declarations + verification
│   ├── destinations.py         # Leg link ladder (ticket_filled > match_page > search)
│   ├── mapping_evidence.py     # Learned aliases/equivalences (ledger)
│   ├── mapping_learner.py      # Auto-learning from verified groups
│   ├── price_guard.py, stale_price.py, feed_integrity.py  # Safety guards
│   └── market_consensus.py     # Devig, outlier math
├── src/                        # Rust post-scrape core (bh-arb-rust)
│   ├── *.rs                    # Mirrors engine/ pipeline, driven by config/engine_capabilities.json
│   ├── pipeline.rs             # End-to-end Rust pipeline (CLI stdin/stdout JSON)
│   └── main.rs                 # Binary entry: read JSON → run → write JSON
├── server/                     # FastAPI app + API routes
│   ├── app.py                  # App factory, lifespan, middleware (auth, CSP, CORS)
│   ├── api.py                  # All /api routes + scan orchestration (run_scan)
│   ├── rust_engine.py          # Python↔Rust boundary (prepare/run/decode/apply)
│   ├── scheduler.py            # Background scan loops (prematch + optional live)
│   ├── sqlite_store.py, json_store.py  # Persistence
│   └── observability.py        # Logging, request IDs, Prometheus metrics
├── models/schemas.py           # Shared Pydantic types (Match, Market, Surebet, etc.)
├── frontend/                   # Vanilla-JS PWA (served at /)
│   ├── index.html, js/app.js, js/i18n.js, css/*
│   └── js/bharb-fill.js        # Ticket-filler bookmarklet source
├── scripts/                    # Operator & CI tools
│   ├── record_scan.py, capture_har.py, capture_market_fixtures.py
│   ├── verify_deeplinks.py, differential_post_scrape.py
│   ├── lock_requirements.py, build_bookmarklet.py, ...
├── tests/                      # Offline suite (fixtures in tests/fixtures/)
├── cache/                      # Runtime state (gitignored): last scans, SQLite, link proofs
└── docs/                       # Extensive operator & contributor docs
```

---

## How It Fits Together — The Scan Flow

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                        SCAN ORCHESTRATION (server/api.py)                   │
│  run_scan(mode) ──► _scan_and_publish()                                     │
└─────────────────────────────────────────────────────────────────────────────┘
                                      │
              ┌───────────────────────┼───────────────────────┐
              ▼                       ▼                       ▼
    ┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐
    │   SCRAPE PHASE  │    │  ANALYSIS PHASE │    │  PUBLISH PHASE  │
    │                 │    │                 │    │                 │
    │ • transport_pool│    │ • Learn aliases │    │ • Price guards  │
    │ • 11 adapters   │    │ • Matcher groups│    │ • Surebet math  │
    │   in parallel   │    │ • Certainty gate│    │ • Round stakes  │
    │ • Fail closed   │    │   (verified?)   │    │ • Apply Rust    │
    │                 │    │ • Skin/stale/   │    │   output or     │
    │ • _scrape_book()│    │   feed guards   │    │   Python fallback│
    └────────┬────────┘    └────────┬────────┘    └────────┬────────┘
             │                      │                      │
             │              ┌───────┴───────┐              │
             │              ▼               ▼              │
             │     ┌─────────────┐  ┌──────────────┐       │
             │     │    RUST     │  │    PYTHON    │       │
             │     │  CORE       │  │   PIPELINE   │       │
             │     │ (default)   │  │  (oracle)    │       │
             │     │             │  │              │       │
             │     │ • matcher   │  │ • matcher    │       │
             │     │ • certainty │  │ • certainty  │       │
             │     │ • guards    │  │ • guards     │       │
             │     │ • arbitrage │  │ • arbitrage  │       │
             │     └──────┬──────┘  └──────┬───────┘       │
             │            │                │                │
             └────────────┴────────────────┴────────────────┘
                                      │
                                      ▼
                           ┌─────────────────────┐
                           │   APPLY TO STATE    │
                           │  (FeedState cache,  │
                           │   surebets, matches,│
                           │   diagnostics)      │
                           └─────────────────────┘
                                      │
                                      ▼
                           ┌─────────────────────┐
                           │  CANDIDATE TAIL     │
                           │  (post-publish)     │
                           │  • Review queue     │
                           │  • History row      │
                           └─────────────────────┘
```

**Key integration point**: `server/rust_engine.py` — snapshots Python state, runs the Rust binary via stdin/stdout JSON, decodes canonical output, applies it to `FeedState`. `BH_ARB_ENGINE=python` pins the Python oracle.

---

## Conventions Worth Knowing

### 1. **Single Source of Truth**
- **Bookmakers**: `config/bookmakers.py` `DECLARATIONS` — everything (adapter, transport, timeouts, live_coverage) derives from here.
- **Market IDs**: `config/bookmaker_markets.json` + `engine/market_registry.py` (register via `spec_resolver(book)`).
- **Deep links**: `config/bookmaker_deeplinks.json` — only a browser check sets `deep_link_verified`.
- **Destinations**: `config/bookmaker_destinations.json` — link ladder + ticket-filler proofs with dated `confirmed` entries.

### 2. **Trust Invariants (Never Weaken)**
- Only `verified` groups reach pricing (`engine/certainty.py`)
- `verified` = zero outstanding reasons, including the link half
- Sport is a hard identity gate (no cross-sport pricing)
- Settlement is part of market identity (regulation ≠ overtime)
- One leg per bookmaker **and** one leg per price source (skins = one source via `price_source()`)
- A false merge is worse than a split; no fuzzy score alone confirms identity

### 3. **Scraper Rules (Fail Closed)**
- Unreadable book → missing from scan (never stale/guessed prices)
- Classified `ScrapeError` instead of `None` (prevents silent truncation)
- Retries/limiters/breakers only **reduce** traffic, never add
- New book/market/timestamp added from **captured payload** (`docs/BOOK_ADAPTER.md`), never from a guess
- No evasion (no stealth, fingerprint masking, proxy rotation, account-limit evasion)

### 4. **Operator State = Immutable**
- `cache/`, `config/generated/` hold runtime state (gitignored)
- **Never delete/reset/hand-edit** to make tests pass — redirect the test instead
- Dated records never rewritten: `docs/evidence/`, closed roadmap rows, execution log

### 5. **Imports Flow One Way**
```
scrapers → engine
server → (scrapers + engine)
scripts → (everything)
```
- `engine` and `scrapers` only import `server.observability` (metrics, scan_id) which imports no project module.

### 6. **Testing Strategy**
| Change Type | Run |
|-------------|-----|
| Any code | `python -m pytest tests/test_<touched>.py` + `ruff check .` |
| Broad/risky | Full suite `pytest -n auto` (once at end) |
| Matcher/normalizer/gate | `replay_mappings.py --cold --check` (must show `false_merges: 0`) |
| Rust core (`src/`) | `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, `cargo test --locked --all-targets`, then `differential_post_scrape.py` (19/19, zero unexplained) |
| Engine boundary | `test_rust_engine.py` + `test_engine_capabilities.py` |

---

## Where to Start

### If you want to understand the scan pipeline:
1. `server/api.py` — `_scan_and_publish()` orchestrates everything
2. `engine/matcher.py` + `engine/certainty.py` — grouping & gate
3. `engine/arbitrage.py` — surebet math & stake rounding
4. `server/rust_engine.py` — Rust boundary

### If you want to add a bookmaker:
1. `docs/BOOK_ADAPTER.md` — the contract
2. Add declaration to `config/bookmakers.py`
3. Create `scrapers/<book>.py` implementing `BookAdapter`
4. Capture fixtures: `scripts/capture_market_fixtures.py`
5. Add market IDs to `config/bookmaker_markets.json`
6. Deep-link + destination proofs in `config/bookmaker_deeplinks.json` / `config/bookmaker_destinations.json`

### If you want to modify the certainty gate:
1. `engine/certainty.py` — `CertaintyGate` class
2. **Must** run `replay_mappings.py --cold --check` (0 false merges)
3. Mirror in Rust (`src/certainty.rs`) + `differential_post_scrape.py`

### If you want to touch the frontend:
1. `frontend/js/app.js` — dashboard logic (large, grep for feature)
2. `frontend/js/bharb-fill.js` — ticket filler bookmarklet
3. Rebuild: `scripts/build_bookmarklet.py` → `bharb-fill.min.js`

### For debugging a real scan:
```bash
# Dashboard
./start.sh              # or .venv/bin/python main.py

# Record scan to JSON (restores persisted state first)
python scripts/record_scan.py prematch live --out ./my_scans

# Verify deep links (needs a scan first)
python scripts/verify_deeplinks.py mozzartbet --limit 3
```

---

## Quick Reference — Key Files by Concern

| Concern | File(s) |
|---------|---------|
| **Scan entry** | `main.py`, `server/app.py:lifespan`, `server/api.py:run_scan()` |
| **Bookmaker config** | `config/bookmakers.py`, `scrapers/registry.py` |
| **Scraper contract** | `scrapers/protocol.py` (`BookAdapter`) |
| **HTTP transport** | `scrapers/transport.py` (`TransportPool`, `TransportPolicy`) |
| **Team normalization** | `engine/normalizer.py` (6-stage pipeline) |
| **Market registry** | `engine/market_registry.py` (`registered_spec()`, `spec_resolver()`) |
| **Matching** | `engine/matcher.py` (`MatchMatcher.group_matches`) |
| **Certainty gate** | `engine/certainty.py` (`CertaintyGate`) |
| **Arbitrage math** | `engine/arbitrage.py` (`ArbitrageEngine.find_surebets`) |
| **Price guards** | `engine/price_guard.py`, `engine/stale_price.py`, `engine/feed_integrity.py` |
| **Deep links** | `engine/deeplinks.py` (`settle_link()`, `build_event_url`) |
| **Destinations** | `engine/destinations.py` (`build_destination()`, `build_fill()`) |
| **Mapping ledger** | `engine/mapping_evidence.py`, `engine/mapping_learner.py` |
| **Rust core** | `src/pipeline.rs`, `server/rust_engine.py` |
| **API routes** | `server/api.py` (grep `_require_api_key`, `_require_scope`) |
| **Dashboard** | `frontend/js/app.js`, `frontend/index.html` |
| **Schemas** | `models/schemas.py` |

---

The codebase is intentionally strict — it **refuses rather than guesses** because a false surebet costs real money. When in doubt, the code is the source of truth; docs can drift.
