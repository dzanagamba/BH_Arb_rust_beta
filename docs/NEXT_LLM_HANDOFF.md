# Handoff for the next contributor (updated 2026-11-28)

> **Start here (2026-12-04).** The current state, the last measured numbers
> and the open rows are in `docs/SESSION_BRIEF.md`; the rows themselves are
> in `ROADMAP.md` → "Task table". Since 2026-11-28 the **Rust post-scrape
> core is the default engine** (`src/`, binary `bh-arb-rust`;
> `docs/RUST_PORT.md`); the Python pipeline stays the correctness oracle and
> the fallback. On 2026-12-04 band A was empty, band B held M12-7 … M12-10,
> and band C (REL1-7, SR12-2 … SR12-5) waits for the operator's OK (an OK in
> chat is enough). How to work is in `AGENTS.md` → "How to work"; read
> `ROADMAP.md` → "Working rules for a smaller model"
> before a row (it also holds the close-out block). Sections 5 and 7 below
> describe rows that are already `Done` (archived in git at `3be565c`; each
> section names its file); they stay as worked examples only.

This guide is for someone (a person or a model) who has not seen this code
before. It explains what the project is, how to set it up and how the pieces
fit, with worked examples of finished rows. Read it top to bottom once. When
this file and the code disagree, the code wins; when this file and
`AGENTS.md` disagree, `AGENTS.md` wins.

---

## 1. What this project is, in plain words

BH_Arb looks for **surebets** (arbitrage) between Bosnian bookmakers.

- A *bookmaker* ("book") offers odds on a match, e.g. Sarajevo – Željezničar,
  home win 2.40, draw 3.10, away win 3.20.
- Different books offer different odds for the same match. If you take the best
  price for every outcome from *different* books and `sum(1 / odds) < 1`, then
  betting the right amounts on each outcome wins money whatever happens. That
  is a surebet. Each bet in it is a *leg*.
- There is **no API** that sells odds for these Bosnian books, so the program
  **scrapes** each book's own website/API itself (`scrapers/`). Eleven books are
  configured, and all eleven are enabled: Mozzartbet, MDShop, Admiralbet,
  Betole, MBet, SportPlus, Premier Kladionica, WWIN, MaxBet, Formula and
  EVLBet (`config/bookmakers.py` → `DECLARATIONS`). EVLBet was dropped on
  2026-11-13, when its old feed served no football payload, and re-added on
  2026-11-28 on its newer offer API (SportsOfferApi v3); Formula.ba was added
  the same day. Both read football prematch only. Live scans cover 8 of the
  11 books: Mozzartbet, Formula and EVLBet declare `live_coverage=False`
  (`docs/ACCEPTED_LIMITATIONS.md`).
- Football is the only sport (`models.schemas.Sport`); basketball and tennis
  were removed 2026-12-11.
- The **post-scrape pipeline runs in Rust by default**: mapping learning,
  matching and the certainty gate, the guards, pricing and the review queue
  all live in `src/` (binary `bh-arb-rust`). The same pipeline exists in
  Python (`engine/`) as the correctness oracle and the fallback: a scan runs
  the Rust core when its release binary is built and the Python pipeline
  otherwise, and `BH_ARB_ENGINE=python` pins Python
  (`server/rust_engine.py` is the boundary; `docs/RUST_PORT.md` documents
  the contract, the capability registry and the parity commands).
- The hard part is deciding that two listings ("Sarajevo – Zeljeznicar" on one
  site, "FK Sarajevo - FK Željezničar" on another) are really the same match.
  A wrong merge produces a fake surebet that loses money. So a **certainty
  gate** (`engine/certainty.py`) must prove every pair; only groups it marks
  `verified` are priced.
- The result is shown on a web dashboard (`frontend/`, a PWA) served by a
  FastAPI server (`server/`). The operator places bets **by hand**. The program
  never logs in, never places a bet, never moves money.

## 2. Rules you must never break

These are in `AGENTS.md` ("Trust invariants", "Scraper rules"). In plain words:

1. Only `verified` groups are priced. Never price anything else.
2. Never make the gate weaker to get more surebets. Never let a fuzzy name score
   alone decide that two listings are the same match.
3. A listing of another sport never pairs with football. Full-time markets
   never pair with a different settlement or half markets, and a first half
   never pairs with a second half.
4. A surebet uses each bookmaker at most once, and books that share one odds
   feed ("skins", e.g. MDShop and Admiralbet on NSoft) count as one source.
5. If a book cannot be read, it is **missing** from the scan. Never fill it with
   old, guessed or partial data ("fail closed").
6. Changes to scraping may only **reduce** traffic (fewer or slower requests),
   never increase it.
7. No stealth tricks, proxies or TLS impersonation. (One
   narrow, approved exception lives in `scrapers/base.launch_browser()`; do not
   extend it.)
8. A real scan (it contacts the bookmakers) no longer needs the operator's OK
   (lifted 2026-11-17): run one when a row's measurement needs current data,
   and no more than the work needs. HAR and fixture captures need no OK either
   (2026-11-20); probing a URL the adapters do not already call still needs
   the operator. See `AGENTS.md` → "Running a real scan".
9. Do not commit or push unless the operator asks. Leave changes in the working
   tree.
10. Do not delete files in `config/generated/` or `cache/` to make a test pass.

## 3. Setup (do this first, every new machine)

```bash
cd /home/nedim/Documents/BH_Arb          # or wherever the repo is
# A fresh clone has no virtualenv. The lock files need Python 3.11.
uv venv -p 3.11 .venv
uv pip install -p .venv/bin/python -r requirements-dev.lock
# Without uv:  python3.11 -m venv .venv && .venv/bin/pip install -r requirements-dev.lock
node --version      # must print v22.x; frontend tests skip without node
# Optional, for the Rust core (the default engine when built; Rust 1.85+):
cargo build --release --locked --bin bh-arb-rust
```

Always run Python as `.venv/bin/python` (the system `python3` may be 3.14 and
the locks do not install there). Scans need no browser. Only the link checks
(deep-link verifier, leg-link check) and fixture capture start Chromium; for
those, run `.venv/bin/python -m playwright install chromium` once.

On a new machine, check once that everything is green **before** you change
anything:

```bash
.venv/bin/python -m pytest -q -p no:cacheprovider -n auto   # expect: 0 failed (2026-12-04: 3,134 passed, 10 skipped, 55.1 s; serial runs take about 3.5 min)
.venv/bin/python -m ruff check .                          # expect: All checks passed!
.venv/bin/python -m mypy .                                # expect: Success: no issues found (2026-11-28: 340 source files)
.venv/bin/python scripts/generate_market_mapping_doc.py --check   # expect: ... is in sync ...
.venv/bin/python scripts/refresh_fixtures.py --check; echo $?     # expect: 0
.venv/bin/python scripts/audit_admissibility.py --check; echo $?  # expect: 0
# With cargo installed (the suite pins BH_ARB_ENGINE=python itself):
cargo fmt --check                                         # expect: no diff
cargo clippy --all-targets -- -D warnings                 # expect: no warnings
cargo test --locked --all-targets                         # expect: 303 unit + 8 invariant tests pass
```

If any of these fail before you touched anything, stop and write that down in
`ROADMAP.md` (a new row) instead of "fixing" it silently.

## 4. How the code fits together

### 4.1 One scan, step by step

1. The operator presses **Scan now** (or the scheduler fires):
   `POST /api/scan` → `server/api.py::run_scan(mode)` (`mode` is `prematch` or
   `live`). `server/api.py` is about 6,000 lines (2026-12-04): **use grep**,
   do not read it top to bottom. `grep -n "^async def run_scan" server/api.py`.
2. `run_scan` starts one task per enabled book, all in parallel, each with a
   deadline. Each task calls the book's adapter: `scraper.scrape(live=...,
   scan_time=..., sports_wanted=...)`. Adapters are listed once in
   `config/bookmakers.py` (`DECLARATIONS`).
3. An adapter (`scrapers/<book>.py`) downloads the odds, validates the JSON
   against a strict schema (`scrapers/wire_schemas.py`) and returns a list of
   `Match` objects (`models/schemas.py`). Every book is read over plain HTTP
   with `httpx` through `scrapers/transport.py` + `scrapers/retry.py`; no book
   needs a browser since SR12-6 (2026-11-21). Chromium is used only by the
   link checks and fixture capture.
4. The post-scrape pipeline runs next, behind the engine boundary
   (`server/rust_engine.py`): with the release binary built, the **Rust core**
   (`src/`) runs every phase below on one JSON envelope and the server
   applies its canonical output; without the binary (or with
   `BH_ARB_ENGINE=python`) the **Python pipeline** (`engine/`) runs the same
   phases inline. The two are kept output-identical by
   `scripts/differential_post_scrape.py`; Python is the oracle, and the test
   suite pins it (`tests/conftest.py` sets `BH_ARB_ENGINE=python`). The
   phases, in both engines:
5. The mapping learner (`engine/mapping_learner.py`, called through
   `learn_scan_mappings` in `server/api.py`) records the aliases this scan
   proves in the ledger, so the matcher can use them in the same pass.
   `engine/matcher.py::MatchMatcher.group_matches` then puts listings of the
   same match into a `MatchGroup`. For every pair it asks
   `engine/certainty.py::CertaintyGate` for proof. If one book lists home and
   away the other way round, `swap_match_teams_and_odds` flips it.
6. Guards run: skins (`engine/skin_detection.py`), frozen prices
   (`engine/stale_price.py`), feed integrity (`engine/feed_integrity.py`).
7. `engine/arbitrage.py::ArbitrageEngine.find_surebets` prices only `verified`
   groups, one leg per book and per price source, and computes stakes.
8. A price guard (`engine/price_guard.py`) drops a surebet whose leg is far from
   the other books' consensus (usually a stale or mis-mapped price).
9. Results are stored in memory (`FeedState`), cached to `cache/`, and served by
   `GET /api/results`. The dashboard (`frontend/js/app.js`) renders them. The
   review-candidate queue is built only after the surebets are published
   (SR12-11, `_candidates_tail`).

### 4.2 Where things live

| Folder / file | What it is | Read it when |
|---|---|---|
| `AGENTS.md` | The rules. Short. | Always, first. |
| `ROADMAP.md` | Every open task ("row"), its steps and acceptance boxes, and the execution log. | Always. |
| `docs/SESSION_BRIEF.md` | One-page current state. | Always. |
| `docs/RUST_PORT.md` | The Rust core: capability schema, build/test commands, the differential oracle, server integration, measured evidence. | Any change to `src/` or the engine boundary. |
| `config/settings.py` | Every setting with its env var and default. | Changing a threshold. |
| `config/bookmakers.py` | Which adapters exist, enabled, timeouts. | Touching a book. |
| `config/bookmaker_markets.json` | Which raw market ids map to which market. `MARKET_MAPPING.md` is generated from it — never hand-edit the `.md`. | Market work. |
| `config/engine_capabilities.json` | The Rust core's data registry: books, price sources, market families, thresholds. `tests/test_engine_capabilities.py` pins every copied value to its Python constant. | Changing anything the core reads. |
| `src/`, `Cargo.toml` | The Rust post-scrape core, the default engine when `target/release/bh-arb-rust` is built. The same semantics as `engine/`, never branching on book or market names. | Post-scrape logic. |
| `server/rust_engine.py` | The engine boundary: builds the input envelope, runs the binary, decodes and applies the output; `BH_ARB_ENGINE` / fallback. | Engine selection, apply, parity. |
| `scripts/differential_post_scrape.py` | Runs both engines over the committed parity scenarios and diffs the domain output (22/22, Python the oracle). | After any `engine/` or `src/` semantics change. |
| `models/schemas.py` | `Match`, `Market`, `OddsValue`, `MatchGroup`, `Surebet`. | Always useful. |
| `scrapers/errors.py` | `ScrapeKind` (ok, transport, timeout, blocked, …) and `ScrapeError`. | Any scraper change. |
| `scrapers/retry.py` | The one retry loop. | Any HTTP change. |
| `scrapers/transport.py` | One HTTP client per book per scan, with its timeouts, limits and rate. | Any HTTP change. |
| `scrapers/base.py` | Browser launch (used only by the link checks and fixture capture since SR12-6), `fetch_pages` pagination helper. | Pagination/browser work. |
| `engine/pricing_invariant.py` | Implied sum, stake rounding (`rounded_stakes`). | Profit/stake work. |
| `frontend/js/bharb-fill.js` | The ticket-filler bookmarklet: fills a leg's pick and stake on the book's slip and never submits it. `bharb-fill.min.js` is built from it by `scripts/build_bookmarklet.py`; never hand-edit the `.min.js`. | Slip or filler work. |
| `tests/` | About 3,100 offline tests (2026-12-04: 3,134 passed, 10 skipped). A test never contacts a bookmaker. | Always. |
| `docs/evidence/` | Dated measurements from real scans. | When a row cites one. |
| `git show 3be565c:docs/archive/<file>` | Old roadmap/brief (folder deleted in REL1-11). | Looking up an old ID. |

### 4.3 Words you will see

- **group / verified**: a set of listings the gate proved are one match.
- **price source**: a book, except that skins of one feed count as one.
- **engine / oracle**: the post-scrape pipeline runs in the Rust core when
  its binary is built; the Python pipeline is the correctness oracle every
  parity check compares against, and the fallback.
- **settlement**: how a market is graded (full time, with overtime, first
  half, second half).
- **ledger** (`config/generated/mapping_evidence.json`): learned team/league
  aliases with their evidence. Runtime state; never delete it.
- **destination / rung**: the link a leg opens: `ticket_filled` (slip already
  filled) > `match_page` > `search` > `competition`.
- **fail closed**: when in doubt, drop the data rather than guess.

## 5. Earlier changes to keep (do not undo)

These rows closed 2026-11-11 … 11-13. All of it is tested. The full rows,
with their evidence, are in
`git show 3be565c:docs/archive/ROADMAP_2026-11-15.md` (search for the ID).
Later changes are in the `ROADMAP.md` execution log and `git log`.

| Row | File(s) | Change |
|---|---|---|
| M9-1 | `engine/matcher.py` | When a listing is swapped, Asian-handicap ticket ids flip with their labels, and odds keep `source_updated_at`/stale flags. |
| M9-2 | `engine/arbitrage.py` | `inf`/`NaN` prices are dropped. The ≥10 % "too good for two sources" guard counts sources with a full set of prices, for football too. |
| M9-3 | `server/api.py`, `server/maintenance.py`, `server/bets.py` | `/api/verify` has a per-book deadline and runs the matcher in a thread; no "retry scrape() on TypeError" fallback (fakes must accept `sports_wanted`); read routes reject an unknown `mode` with 422. |
| M9-4 | `engine/pricing_invariant.py`, `frontend/js/app.js` | Rounded stakes choose the best floor/ceil combination. Python `rounded_stakes` and JS `roundedSplit` must stay identical (a test checks). |
| M9-5 | `frontend/js/app.js` | The open dashboard notices scans it did not start and reloads. |
| M9-7 | `engine/pricing_invariant.py`, `frontend/js/app.js` | The worst case counts whole-line pushes and quarter-line half results (`outcome_returns`). |
| M9-10 … M9-13 | `server/api.py` and helpers | `is_scanning` set inside the `try`; cache rows validated; capped client windows; accessibility fixes; dead code deleted; `server/api.py` split into `api_models`, `candidate_review`, `feed_views`; grouping 23.3 s → 5.3 s. |
| SR10-1 … SR10-4 | `scrapers/` | One Chromium per scan (dormant since SR12-6: no book uses a browser); no retry of a permanent 4xx; `fetch_pages` asks page 1 alone; a failed page fails the book instead of truncating it. |
| SR10-5 … SR10-7 | `scrapers/mbet.py`, `scrapers/common.py`, `scrapers/mozzartbet.py` | MBet's three-way handicap is not read as two-way; an unreadable kickoff is `None` (gate drops it); Mozzartbet stops per-event offers after 10 consecutive failures (since SR12-6 it reads odds in batches and stops after `ODDS_FAILURE_LIMIT`, 3, consecutive failed batches). |
| SR8-1, SR10-8 | `config/bookmakers.py`, `docs/ACCEPTED_LIMITATIONS.md` | Accepted limitations: live Mozzartbet skipped by declaration; MBet's three-way handicap unpriced. |
| SR8-3 | `engine/market_registry.py`, `server/mapping_coverage.py` | The mapping-coverage alert counts only families the registry prices (100 % / 98.0 % measured). |
| SR4-3g, D1-1 | `scrapers/`, `MARKET_MAPPING.md` notes | EVLBet removed (re-added 2026-11-28 on SportsOfferApi v3); per-book mapping notes re-checked against the parsers. |

## 6. How to work on a task (the loop)

A direct request from the operator needs no row: keep to its scope. For
roadmap work:

1. Open `ROADMAP.md`. Resume the `In progress` row, or take the first
   `Not started` row whose `Depends` are `Done` and whose gate is clear.
2. Change its `Status:` line to `In progress (<date>)` **before** coding, and
   change the same row in the task table near the top.
3. Stay inside the row's `Files`, `Steps` and `Do not`. Re-check every line
   number with `grep -n` first; lines move. Several rows in one session are
   fine (`AGENTS.md` → "Precedence").
4. Write the test first when you can (it should fail), then the fix (it should
   pass).
5. Run only the touched test files while working, e.g.
   `.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_transport_adapters.py`.
6. When the row's code is finished, run the checks that apply
   (`ROADMAP.md` → "Close-out block", `AGENTS.md` → "Testing — keep it
   fast"): the full suite once, and only for a big change.
7. Tick only the acceptance boxes you verified (`- [x]`), set
   `Status: Done (<date>)`, update the table row, and add one line to the
   execution log at the bottom of `ROADMAP.md` with the commands you ran and
   their **real** output (paste numbers; never invent one). Add a
   `CHANGELOG.md` `[Unreleased]` line if the operator will notice the change.
8. Update `docs/SESSION_BRIEF.md` (keep it under ~60 lines).
9. Do not commit or push unless the operator asks.

When editing `ROADMAP.md` with a script, run `grep '^### ' ROADMAP.md` before
and after and compare, so no section is lost.

## 7. The next tasks, in order

**Everything listed in this section is `Done`** (2026-11-17); the rows are in
`git show 3be565c:docs/archive/ROADMAP_2026-11-17.md`. The open rows — Why,
Design, Steps, Tests, Acceptance, Do not — are in `ROADMAP.md` under "Band B
— open rows" and "Band C — rows that wait for the operator" (UX2 is `Done`,
archived in `git show 3be565c:docs/archive/ROADMAP_2026-11-20.md`). Read
`ROADMAP.md` → "Working rules for a smaller model" first. This section keeps
the first commands each finished row started with, as examples of how a row
begins.

### First — the M11 codebase reduction (start here)

The operator asked (2026-11-16) for rows that remove what the program does not
need, without asking them each time. Those deletions are pre-approved **only**
within `ROADMAP.md` → "M11 rules": the keep list, the six-point proof, a
recorded restore point (`git log -1 --format=%h -- <path>`), batches of at most
~400 deleted lines, and **revert a batch that breaks anything** — never fix
forward. A candidate that fails twice is written down as `kept: <reason>`; the
row continues.

**M11 is closed (2026-11-16).** All twelve rows are `Done`;
`docs/evidence/2026-11-16-m11-result.md` holds the before/after table, every
`kept:` with its reason and the restore points. The inventory tool is in the
repo now:

```bash
python scripts/find_unused.py | head -40           # the three sections, 25 s, writes nothing
# the line-count command every M11 log entry used:
for d in engine server scrapers models config scripts tests frontend docs research; do
  printf "%-9s %s\n" $d "$(git ls-files --cached --others --exclude-standard $d | grep -vE '\.(gz|png|jpg|ico|webp|sqlite3)$' | xargs cat 2>/dev/null | wc -l)"
done
```

The order that was followed: M11-1 → M11-2 (dead code) → M11-3 (scripts) →
M11-4 … M11-6 (market discovery, AI ranking, the reviewed-alias input) → M11-7
(paper mode) → M11-8 … M11-11 → M11-12 (re-measure). Each row ended with the
full Verify list **and one coverage run**; rows touching `engine/` also ran the
populated-ledger suite and the cold replay check. A future reduction row should
copy that shape; the measured result is that 5,568 code lines went and the
remaining candidates all still have a live caller or a live condition.

### Task 1 — M10-1: stable surebet ids (after M11)

The bug: `engine/arbitrage.py` makes every surebet id with `uuid.uuid4()`, so a
rescan gives the same bet a new id and the dashboard closes the open slip,
forgetting the legs the operator already placed.

```bash
grep -n "uuid.uuid4" engine/arbitrage.py          # three constructors
grep -n "def event_identity" engine/opportunity_metrics.py
grep -n "slipState\|verifyState\|selectedSurebetId = null" frontend/js/app.js | head -20
.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_arbitrage.py tests/test_frontend_scan_sync.py tests/test_e2e_certified.py
```

Write `tests/test_surebet_identity.py` first, then `surebet_identity()` in
`engine/opportunity_metrics.py`, then the frontend reset of `verifyState`.

### Task 2 — M10-2: explain every pairing miss

A new `--explain` flag on `scripts/pairing_audit.py` that re-groups a cached
scan and says, for every strict miss, which check refused it.

```bash
grep -n "def audit\|strict_miss_examples" server/pairing_audit.py
.venv/bin/python -m pytest -q -p no:cacheprovider tests/test_pairing_audit.py
.venv/bin/python scripts/pairing_audit.py --cache cache/last_scan.json | head -40
git status --short config/ cache/                  # must stay empty after your run
```

The classification order and the 2026-11-15 numbers are in the row. Put the
classifier in a small pure function so it can be tested with stub objects.

### Task 3 — M10-3: `Wom` / `Wom.` women's marker

One regex in `engine/normalizer.py::_SUFFIX_MARKERS`. Prove the bug first:

```bash
.venv/bin/python -c "from engine.normalizer import canonicalize_fixture as c; print(c('Napoli Wom. (W)','AC Milan Wom. (W)','Serie A Women')); print(c('Napoli (W)','AC Milan (W)','Serie A Women'))"
```

The two lines must print the same names after your change. Run the full suite
in **both** ledger modes for this row (`BH_ARB_TEST_RUNTIME_LEDGER=populated`).

### Task 4 — M10-4: second grouping pass

The riskiest of the first four. Do the **refactor-only** step first and prove
the groups are identical before you add the pass. The stub-gate test design is
in the row.

### Tasks 5 onwards

M10-1 … M10-10 and M11 are closed. The rest of the 2026-11-16 plan ran in
this order; all of it is `Done` except REL1-7, which still waits in band C,
and N2-4 / P1-6, which stay deferred and waived:

1. **SR11-1 → "Premier session"** — `refresh_events` for Premier (full sync +
   one delta request). First commands:

   ```bash
   grep -n "async def fetch_and_parse\|async def scrape\|ODDS_CHUNK" scrapers/premier_kladionica.py
   grep -n "def _premier_sections\|def _mock_premier" tests/test_transport_adapters.py
   .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_event_refresh.py tests/test_wire_schemas_premier.py
   ```

2. **UX1-1 … UX1-10** — the dashboard workflow: a Bets tab (list, settle,
   summary, open stake per book), a slip that survives a reload, kickoff
   warnings, a book health table, real scan timing, honest first-run text.
   All of it is `frontend/` only. Every UX1 row follows the same recipe:
   put the new logic in a small pure JavaScript function, test it under node
   the way `tests/test_frontend_scan_sync.py::_run` does, add the Bosnian
   string for every new `tr()` key, never use an inline style.
3. **REL1-1 … REL1-5** — `start.sh`, one version constant, `CHANGELOG.md`,
   README fixes, an operator guide and upgrade steps.
4. **CQ1-1 … CQ1-3** — refactors with no behaviour change.
5. **Band B** (decided by the planning model under the operator's 2026-11-16
   delegation; treat like band A): M10-13, M10-12, M10-14, REL1-6, M10-11.
6. **Band C** (skip until approved): SR11-3, SR11-2, REL1-7; N2-4 and P1-6
   stay deferred and waived.

When bands A and B are done and nothing in band C is approved, stop and say so
in `docs/SESSION_BRIEF.md`. Do not invent a row.

### A worked example of a finished adapter row

SR10-4 (2026-11-12) is the pattern for any "test first, then a small adapter
fix" row: the failing `respx` test in `tests/test_transport_adapters.py`
(`test_mbet_a_failed_second_page_fails_the_book`) and the one-line fix in
`scrapers/mbet.py` (`raise ScrapeError(classify_exception(e), …) from e`).
Read both before you write an adapter test; the full row is in
`git show 3be565c:docs/archive/ROADMAP_2026-11-15.md`.

## 8. Things that look wrong but are intentional

- The Rust core (`src/`) and the Python pipeline (`engine/`) are two
  implementations of the same post-scrape semantics. Python is the oracle:
  never change one engine without mirroring the other and proving the pair
  equal (`scripts/differential_post_scrape.py`; the Rust false-merge replay
  for matcher or gate changes). A difference is a defect on whichever side
  moved away from the oracle. The core reads its thresholds and book/market
  facts from `config/engine_capabilities.json`, which
  `tests/test_engine_capabilities.py` pins to the Python constants.
- The browser "stealth" flags in `launch_browser()` are an approved exception
  (SR0-1). Leave them; add nothing similar anywhere.
- Formula and EVLBet read football prematch only, and a live scan skips them
  and Mozzartbet by declaration (`live_coverage=False`, accepted
  limitations). Do not widen either without a captured payload and an
  operator decision. EVLBet is its own price source, not a skin, and its
  leg link opens the book's home page, the only route proved in a browser
  (`docs/DESTINATIONS.md`).
- `frontend/js/bharb-fill.min.js` is generated: edit `bharb-fill.js` and run
  `python scripts/build_bookmarklet.py` (`--check` fails when it is stale).
  The filler clicks only through its `safeClick` guard and never submits a
  slip (`tests/test_ticket_filler.py`).
- Every surebet stays listed even if its links cannot open the match (operator
  decision SR9-4). Do not add a filter.
- The non-football quote guards (`_consistent_book_quotes` /
  `_plausible_book_quotes`) were deleted with basketball and tennis
  (2026-12-11); football pricing never used them. Do not re-add a quote
  filter without captured evidence and a row.
- `MARKET_MAPPING.md` is generated; edit `config/bookmaker_markets.json` and run
  `scripts/generate_market_mapping_doc.py`.
- `tests/test_readme_claims.py` checks sentences in `README_FULL.md`. If you edit the
  README's "What verified means" box, the deep-link section or the Review tab
  text, run that test.
- Asset URLs carry `?v=__ASSET_V__`, which the server fills with a hash of
  the shell files (UX1-12, `server/app.py::ASSET_VERSION`); never write a
  number there. The hash changes on its own when a file changes.

## 9. Common problems

| Symptom | Cause | Fix |
|---|---|---|
| `No such file: .venv/bin/python` | Fresh clone | Section 3 setup. |
| Install fails on Python 3.13/3.14 | Locks are for 3.11 | `uv venv -p 3.11 .venv`. |
| Frontend tests "skipped" | `node` not on `PATH` | Install Node 22. |
| A test fake's `scrape()` gets an unexpected keyword | The scan passes `live`, `scan_time`, `sports_wanted` | Give the fake all three. |
| A test touches `config/generated/` | Isolation guard | Use the fixtures in `tests/conftest.py`; never delete the real file. |
| `ruff`/`mypy` complain about a test helper | Missing types | Add simple annotations; `str(NODE)` for `shutil.which` results. |
| `git` fails with a snap error; `tests/test_find_unused.py` fails | The `git` on `PATH` is a broken snap wrapper | Use `/usr/bin/git` (or put `/usr/bin` first on `PATH`). |
| A link check says Chromium could not start | Playwright's browser is not installed | `.venv/bin/python -m playwright install chromium`; scans do not need it. |

## 10. Ideas for later (operator chooses)

`ROADMAP.md` → "Ideas — the operator picks" lists features that are not
queued (a phone pass, an accessibility pass); the operator starts one with a
single written line. Six earlier ideas were approved on 2026-11-17 and are rows
M12-5 … M12-10 (M12-5 and M12-6 are `Done`). It replaced the "Ideas from comparable projects"
table, some of whose entries were seen in other open-source arbitrage tools.
Three earlier ideas were built on 2026-11-16 (M10-11 kickoff-aware scheduling,
M10-12 + M10-14 the near-miss list, M10-13 "Fit to book limits"). Do not build
an idea without an operator decision. Anything that
logs in, places a bet, reads an account or works around a limit is in the
Rejected table and stays there.
