# BH_Arb — agent instructions

BH_Arb is an advisory arbitrage scanner for the Bosnian bookmaker market. It
scrapes odds from eleven books, decides which listings are the same match,
prices only the groups a certainty gate can defend, and shows them on a PWA
dashboard. It never logs in or places a bet. A false surebet costs the
operator real money, so the scanner refuses rather than guesses.

**Scope:** football only (basketball and tennis removed 2026-12-11) and
prematch only (live removed 2026-12-06). Some live-mode code paths remain
(`ScanMode` "live", the `cached_live_*` state in `server/api.py`, live parsers
in several adapters, `live_coverage` in `config/bookmakers.py`, the live TTL
handed to the Rust core); `run_scan("live")` is still used by the parity
replays. Removing them is a large removal across both engines: ask first.

## Product focus

The product exists to help the operator find real football surebets and act
on them before the price moves. When choosing how to do a task, or what to
suggest next, prefer work that:

1. **Proves more real matches** with better data, never a looser gate:
   aliases and league equivalences from evidence, Betradar or other shared
   event ids, deep-link proofs, kickoff parsing. The Diagnostics queue
   (`/api/candidates`, `scripts/candidate_remediation.py`) ranks what would
   close the most groups.
2. **Reads more of the offer** from payloads the adapters already fetch
   (more lines and markets per book, from captured evidence).
3. **Shortens the time from scan to placed bet:** faster scrapes and
   re-checks without extra requests, a clearer slip, alerts that reach the
   operator, links and ticket fills that land on the right pick.
4. **Keeps the operator informed:** why a surebet is missing, how old each
   price is, which book failed and why.

Never trade correctness for count (invariant 10). A smaller list the operator
can trust beats a longer one they have to double-check.

This file holds two kinds of rules:

- **Firm rules:** "Trust invariants", "Scraper rules", "Operator state and
  records" and "Authentication". They prevent false arbitrage results, unsafe
  bookmaker traffic and lost operator state. Don't weaken them.
- **Working guidance:** everything else. Use judgment, scaled to the size
  and risk of the change.

## Precedence

1. The operator's explicit instructions override the working guidance in this
   file and in `ROADMAP.md`.
2. They don't silently override a firm rule. Never weaken one as a side effect
   of other work; change one only when the operator explicitly asks for that
   specific change, after you have said what it risks. Invariant 9 is not up
   for change.
3. Where `ROADMAP.md`'s general working rules or another doc disagree with
   this file, this file wins (for example: several rows in one session are
   fine, and a checked deletion needs no row of its own). A roadmap row's own
   `Files`, `Steps` and `Do not` lists still bind that row.
4. The code is the source of truth for how things work. If a doc disagrees
   with the code, trust the code and mention the drift.

## Trust invariants — never weaken

1. Only `verified` groups reach pricing.
2. `verified` means zero outstanding reasons, including the link half.
3. Only a browser check can set `deep_link_verified`; no human or AI action can.
4. A missing declaration fails safe.
5. A false merge is worse than a split; no fuzzy score alone confirms identity.
6. `sport` is a hard identity gate; no cross-sport pricing.
7. Settlement is part of market identity; regulation vs overtime never pair.
8. One leg per bookmaker and one leg per price source (books that share one
   feed, "skins", are one source: `config.settings.price_source()`).
9. The scanner never logs in, places a bet, moves money, or evades account limits.
10. Never lower the certainty gate to increase the number of surebets.

Other files cite these by number; keep the numbering.

## Scraper rules

- **Fail closed.** A book that cannot be read is missing from the scan, never
  filled with stale or guessed prices. A page fetcher raises a classified
  `ScrapeError` instead of returning `None` (which silently truncates); an
  unreadable timestamp leaves `kickoff=None`, which the gate refuses as
  `kickoff_missing`.
- **Reliability work never adds traffic.** Retries, limiters and breakers only
  reduce or space out requests. An optional follow-up request may stop after
  a few consecutive failures (Mozzartbet's odds batches, `ODDS_FAILURE_LIMIT`):
  the events it would have priced stay unpriced, and the adapter says so in
  `last_scrape_note`, which `run_scan` turns into a scan note.
- **Evidence before mapping.** A new book, market or timestamp format is added
  from a captured payload (`docs/BOOK_ADAPTER.md`), never from a guess.
- **No evasion.** No stealth, fingerprint masking, TLS impersonation
  (`curl_cffi`), proxy rotation or account-limit evasion.
  One operator-scoped exception (SR0-1, 2026-11-08): `launch_browser()` in
  `scrapers/base.py` keeps `--disable-blink-features=AutomationControlled` and
  the init script that hides `navigator.webdriver` and supplies
  `navigator.plugins`, `navigator.languages` and `window.chrome`. Nothing
  beyond those markers, and nowhere else; only the operator can revisit it.
  No scraper uses a browser today (the deep-link verifier, the leg-link check
  and fixture capture still call `launch_browser()`). A book that is
  challenged is reported `blocked` and drops out.

## Operator state and records

- `cache/` and `config/generated/` hold the operator's runtime state (the
  mapping evidence ledger `config/generated/mapping_evidence.json`, API keys,
  feed-integrity and scan state). Most of it is gitignored, so git cannot
  restore it. Never delete, reset or hand-edit it to make a test or check
  pass; redirect the test instead. Don't treat `cache/` contents as fixtures.
- Tests run against redirected copies (`tests/conftest.py`). A new
  `server.api` file constant joins `_API_RUNTIME_FILES` there before its first
  test.
- Dated records are never rewritten: `docs/evidence/`, closed roadmap rows,
  execution-log rows.
- `MARKET_MAPPING.md` is generated: run
  `python scripts/generate_market_mapping_doc.py`, never hand-edit it.

## Authentication

`api_key_guard` in `server/app.py` resolves the env key or a named key for
every `/api` route except `/api/health`, so a new route is covered without a
per-route dependency. Don't weaken that back to per-route checks. With no
bootstrap key and no stored key record the API is open by documented design
(local-only, loopback bind). See `docs/AUTH.md`.

## How to work

- **Do what the operator asks.** A direct request needs no roadmap row. Keep
  to its scope, choose the implementation yourself, and follow the existing
  patterns ("Shared building blocks").
- **Small fixes on the way are fine:** an obvious bug, or a stale comment or
  doc line near your change. Mention them. Ask before anything large the
  operator didn't ask for.
- **Roadmap work** (when asked to continue the roadmap): resume the
  `In progress` row, or take the first `Not started` row whose dependencies
  are `Done` and whose gate is clear (`ROADMAP.md` → "How to use this file").
  To close a row, tick only the acceptance boxes you actually verified, set
  `Done`, add one execution-log line, update `docs/SESSION_BRIEF.md`, and add
  a `CHANGELOG.md` `[Unreleased]` line if the operator will notice the change.
- **Deleting** unused code or tracked files is fine once
  `scripts/find_unused.py` and `git grep` show nothing uses it; say what went.
- **Docs:** fix a doc your change makes wrong. `docs/SESSION_BRIEF.md` is the
  short "where are we" note (goal, status, last measured numbers, next action,
  last commit; aim for ~60 lines): update it when a row closes or something
  notable changes. History goes in the `ROADMAP.md` execution log or git.
- **Editing `ROADMAP.md`:** edit between headings (`### ID` to the next
  `### `), never by slicing on `---`, and compare `grep '^### ' ROADMAP.md`
  before and after a scripted edit so no row is lost.
- **Blocked**, or unsure in a way that changes the outcome? Say why and stop
  rather than guess.

### Ask the operator first

- A roadmap row with `Gate: operator` (band C; an OK in chat is enough).
  `Deferred` and `Waived` rows stay that way until the operator says otherwise.
- Probing a bookmaker URL, parameter or endpoint the adapters don't already
  call.
- Changing a firm rule, including the certainty gate, a guard (skin,
  stale-price, feed-integrity, price guard) and sport, settlement or
  price-source identity.
- Legal or licence wording.
- Deleting untracked files (git can't restore them), or a large removal.
- Committing or pushing (use a conventional commit message), or starting CI.

## Testing — keep it fast

Size the checks to the change; don't run the full suite by reflex. It takes
about 1 minute in parallel and 3.5 minutes serially. CI on GitHub is
manual-only and runs everything (both ledger modes, Python 3.11 and 3.12,
coverage, mypy, security scans). Don't start it yourself; after a big
change, suggest the operator runs `gh workflow run ci.yml` (or Actions → CI →
"Run workflow"). The Chromium tests (`BH_ARB_TEST_BROWSER=1`) are not in it:
they are the separate manual workflow `browser.yml`.

- **Any code change:** the test files for what you touched
  (`git grep -l <module> tests/`) and `python -m ruff check .`. Re-run
  failures with `--lf`. Leave out `-n` for a few files; starting workers costs
  more than it saves.
- **Broad or risky change** (the gate, matcher, normalizer, arbitrage or
  market registry; shared scraper code such as `base`, `common`, `transport`,
  `retry`; `models/`; several modules at once; dependency upgrades; deleting
  code): also run the full suite once at the end, `python -m pytest -n auto`.
  After a failure, fix it and re-run the failures (`--lf`) plus the files your
  fix touched, not the whole suite. Don't re-run it just to push.
- **Matcher, normalizer or gate change:** also run the false-merge replay,
  `python scripts/replay_mappings.py tests/fixtures/replay/2026-11-03 --cold --check`
  (exit 0, `false_merges: 0`). A change that also touches the Rust core runs
  the Rust replay too,
  `python scripts/replay_rust_mappings.py tests/fixtures/replay/2026-11-03 --cold --check`.
- **Rust core (`src/`) change:** `cargo fmt --check`,
  `cargo clippy --all-targets -- -D warnings` and
  `cargo test --locked --all-targets`, then prove the two engines equal with
  `.venv/bin/python scripts/differential_post_scrape.py` (21/21 scenarios
  since the football-only purge, zero unexplained differences; Python is the
  oracle). `cargo test` builds
  `target/debug/bh-arb-rust`, which `tests/test_rust_engine.py` needs.
- **Engine boundary (`server/rust_engine.py`):** `tests/test_rust_engine.py`
  and `tests/test_engine_capabilities.py`. The suite pins
  `BH_ARB_ENGINE=python` for itself (`tests/conftest.py`); the parity
  harnesses pin it for their own process.
- **Docs-only change:** no tests, except one that reads that doc
  (`git grep -l <name>.md tests/`; e.g. `tests/test_readme_claims.py` for
  `README_FULL.md`, `tests/test_ci_hardening.py` for `docs/CI.md`).
- **Frontend change:** `tests/test_frontend_*.py` skip without `node` (v22)
  on `PATH`; a skip is not a pass.

Area checks, when you changed that area:

| Changed | Run |
|---|---|
| Types or signatures | `python -m mypy .` |
| Market registry or `config/bookmaker_markets.json` | `python scripts/generate_market_mapping_doc.py --check` |
| Adapter parsing | `python scripts/refresh_fixtures.py --check` |
| Sports or market admissibility | `python scripts/audit_admissibility.py --check` |
| Ticket filler `frontend/js/bharb-fill.js` | `python scripts/build_bookmarklet.py` (rebuilds `bharb-fill.min.js`), then `--check` |
| Rust core `src/` | `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, `cargo test --locked --all-targets`, then `.venv/bin/python scripts/differential_post_scrape.py` |
| Capability registry `config/engine_capabilities.json` | `python -m pytest tests/test_engine_capabilities.py` (pins every threshold and price source to the Python constant it copies) |
| Engine selection/apply (`server/rust_engine.py`) | `python -m pytest tests/test_rust_engine.py` (needs `target/debug/bh-arb-rust`) |

Run serially (no `-n`): `--snapshot-update`, the opt-in load budgets
(`BH_ARB_TEST_SLOW=1`, which measure time), and any run where you need
syrupy's unused-snapshot report. Leave the populated-ledger mode
(`BH_ARB_TEST_RUNTIME_LEDGER=populated`), `pytest --cov` and
`scripts/check_test_isolation.py` to CI unless the change touches the mapping
ledger, `config/generated/` or the isolation guard.

Report only numbers you measured. A check you didn't run is reported as not
run, never as passed.

Setup: use `.venv/bin/python` if `python` is not on `PATH`. A fresh clone
needs `uv venv -p 3.11 .venv && uv pip install -p .venv/bin/python -r requirements-dev.lock`
(or `python3.11 -m venv .venv && .venv/bin/pip install -r requirements-dev.lock`).

Windows (the operator's machine runs it): the venv interpreter is
`.venv\Scripts\python.exe`, the locks install there (platform-only pins such
as `uvloop` carry their environment marker, `scripts/lock_requirements.py`
`PLATFORM_MARKERS`; resolve new locks on Linux), and cargo writes
`bh-arb-rust.exe` (`server.rust_engine.default_binary()` knows). Any
`subprocess` in text mode that talks to node, the Rust core or another
UTF-8 program passes `encoding="utf-8"`: the default is the locale codec
(cp1252), which garbles team names. A script piped through `node -e` hits
the 32,767-character command line limit; feed it on stdin.

## Running a real scan

Real scans and HAR/fixture captures (`scripts/capture_har.py`,
`scripts/capture_market_fixtures.py`) need no per-run approval. Every scan
sends real requests to all enabled books, so run one when the work needs
current data, not in a loop "to see what happens". (Probing a new endpoint
is on the ask-first list.)

- Scan through the app (dashboard or `POST /api/scan`) or with
  `python scripts/record_scan.py prematch --out <dir>`, which restores
  the persisted state first and writes `prematch-scan.json`. Live (in-play)
  matches were removed (2026-12-06, `8de6753`): every API entry point and the
  scripts that call `run_scan` directly refuse `live`; `run_scan` itself still
  takes it only for the parity replays.
- A scan runs the Rust core when its release binary is built and the Python
  pipeline otherwise (one info log line, no scan note). Pin
  `BH_ARB_ENGINE=python` for a scan that must run the Python pipeline —
  debugging, or comparing against the oracle by hand.
- Check UI changes on seeded data, not a scan: fill `api.cached_surebets` /
  `api.cached_matches` and call `api.SCRAPERS.clear()`, so a Scan press
  reaches no book. `AUTO_SCAN_PREMATCH_MINUTES` defaults to `0` (no scheduled
  scan runs), so nothing scans on its own unless a prematch schedule was
  set from the dashboard (M12-6: saved in `cache/schedule_state.json`, it
  overrides the env value).
- If a book's counts look short, check `cache/feed_integrity.json` first:
  after an unhealthy scan, the feed-integrity recovery keeps a book out of
  pricing for up to `FEED_INTEGRITY_RECOVERY_SCANS` (default 3) healthy scans,
  even though its listings still appear. The operator can end a recovery by
  hand (Lift recovery, `POST /api/feed-integrity/{mode}/{book}/lift`, SR12-10).
- Checking links by hand: the OpenChamber panel is the operator's real
  browser session (ticket links leave picks on their real slips) and shows
  WWIN and Betole as an empty shell even when they work. Use headless Chromium
  plus an operator click.

## Where things are written down

Read what the task needs; there is no fixed reading list.

- `docs/SESSION_BRIEF.md`: current state and next action. Start here when
  resuming work.
- `ROADMAP.md`: planned rows, the rules every row keeps, the recent execution
  log. Rows are written for a small-context executor and spell out their
  steps.
- `docs/ACCEPTED_LIMITATIONS.md`: gaps the operator decided not to close.
  Don't reopen one or present it as a bug unless the operator asks.
- `docs/NEXT_LLM_HANDOFF.md`: setup and architecture background for someone
  new to the code (parts are dated; the code wins).
- `docs/RUST_PORT.md`: the Rust core — capability schema, build/test commands,
  the differential oracle, server integration and measured evidence. Read it
  before changing `src/` or the engine boundary.
- History: `git log`; closed rows with `git show 3be565c:docs/archive/<file>`
  (the table at the top of `ROADMAP.md` says which file holds which rows).
- Area docs are in `docs/`, dated evidence in `docs/evidence/`, research
  briefs in `research/00_README.md`.

## Map

| Where | What |
|---|---|
| `main.py` | Starts uvicorn on `server.app:app` (`HOST`/`PORT` from `config/settings.py`). |
| `server/app.py` | FastAPI app: lifespan (`_restore_state()`, starts the `server/scheduler.py` loops), middleware, the `/api` key guard, static PWA. |
| `server/api.py` | `run_scan(mode)` and every `/api` route. Large: grep for what you need rather than reading it top to bottom. The other `server/` modules are helpers named for what they hold. |
| `server/rust_engine.py` | The engine boundary: snapshots the post-scrape input, runs the Rust core, decodes its canonical output and applies it to the API state. `BH_ARB_ENGINE` / `BH_ARB_RUST_BINARY` / `BH_ARB_RUST_FALLBACK` select and fall back; with the binary absent a scan quietly uses Python. |
| `scrapers/` | One adapter per book plus shared code (`base`, `common`, `transport`, `retry`, `ratelimit`, `breaker`, `browser_pool`, `registry`, `protocol`, `errors`, `cost`, `wire_schemas`, `har_fixtures`). |
| `engine/` | Pure domain logic: names/teams/leagues, `matcher`, `certainty` (the gate), `deeplinks`, `destinations`, `market_registry`, `market_consensus`, `arbitrage`, stale/skin/feed-integrity guards, mapping learner and evidence ledger. Also the Python correctness oracle and fallback for the Rust core (`BH_ARB_ENGINE=python`). |
| `src/`, `Cargo.toml` | The Rust post-scrape core (`bh-arb-rust`), the default engine when its release binary is built: the same pipeline as `engine/`, driven by the data registry `config/engine_capabilities.json`. Capability schema, parity commands and measured evidence: `docs/RUST_PORT.md`. |
| `parsers/` | A second, optional Rust crate: the Python extension `bh_arb_parse` (built with maturin), which `scrapers/native.py` uses to decode MBet and Mozzartbet bodies. It never decides a failure: anything it cannot accept with certainty returns `None` and the Python path runs. `BH_ARB_PARSER=python` pins it off; `tests/test_native_parse.py` skips without it. `docs/RUST_PORT.md`. |
| `models/schemas.py` | Shared Pydantic types (`Match`, `Market`, `MatchGroup`, `Surebet`, …). |
| `config/` | `settings.py` (env), `bookmakers.py` (the adapter declarations), curated JSON; `config/generated/` is runtime-learned operator state. |
| `frontend/` | Vanilla-JS PWA (`index.html`, `sw.js`, `js/app.js` (also large), `js/i18n.js`, `css/style.css`, `css/skins.css`); talks only to `/api`. `js/bharb-fill.js` is the ticket-filler bookmarklet, which runs on a bookmaker's page, not the dashboard; `scripts/build_bookmarklet.py` builds `js/bharb-fill.min.js` from it. |
| `scripts/` | Operator and CI tools (audits, fixture/HAR capture, `record_scan.py`, generated docs). |
| `tests/` | Offline suite; fixtures in `tests/fixtures/`. |
| `docs/`, `research/` | Operator docs, dated evidence (`docs/evidence/`), research briefs (`research/00_README.md`). |

Scan flow: `scan_loop` / `POST /api/scan` → `run_scan` → each enabled adapter's
`scrape()` → engine selection (`server/rust_engine.py`): the Rust post-scrape
core (`src/`, `target/release/bh-arb-rust`, `.exe` on Windows) when its binary is built, else the
Python pipeline — mapping learn → `MatchMatcher.group_matches` (gate per pair) →
skin / stale / feed-integrity guards → `ArbitrageEngine.find_surebets` on
`verified` groups → price guard (`engine.price_guard`) → canonical output the
server applies to `FeedState` → dashboard. The review-candidate queue is built
after publishing (SR12-11). The two engines are kept output-identical by the
differential harness (`scripts/differential_post_scrape.py`); Python is the
oracle and the fallback (`BH_ARB_ENGINE=python` pins it).

Imports run one way: `scrapers` → `engine`, `server` uses both, and none of
them imports `scripts` (pinned by `tests/test_layering.py`). One exception:
`engine` and `scrapers` import `server.observability` (metrics, scan id),
which imports no project module.

## Shared building blocks

Reuse these rather than writing a second version. Several are pinned by tests,
or by test seams a copy would bypass.

**Identity, pricing and links (`engine`)**

- `engine.name_keys.raw_team_key()` is the only raw team-name key; the gate,
  evidence ledger and review diagnostics delegate to it. Don't write a second
  NFKD/punctuation fold.
- `engine.matcher.swap_match_teams_and_odds()` flips a price label and its
  book outcome id by the same rule and keeps the row's provenance. A new
  team-relative market adds its flip there.
- `engine.market_consensus` owns complete-market, devig and outlier math;
  operator scripts import it rather than keep local market tables.
- `engine.pricing_invariant.rounded_stakes()` is the one rounded stake split.
  `roundedSplit()` in `frontend/js/app.js` mirrors it and
  `tests/test_stake_rounding.py` pins them equal: change both or neither.
- `engine.ah_labels` owns the Asian-handicap labels; `scrapers.common`
  re-exports them (`engine` never imports `scrapers`).
- `engine.deeplinks` owns the deep-link declarations the gate reads
  (`config/bookmaker_deeplinks.json`, its cache and provenance, the
  `supports_event_id: false` predicate, `build_event_url`). Its
  `settle_link()` is the one link-settled predicate: the gate, the cache
  restore and the dashboard counter all call it.
- `engine.destinations.build_destination()` picks each surebet leg's link from
  `config/bookmaker_destinations.json` (ticket_filled > match_page > search >
  competition) and uses only a rung whose dated `proof` is `confirmed`.
  Change a route only with a browser proof recorded there and in
  `docs/DESTINATIONS.md`. Destinations never touch the gate. It also attaches
  `build_fill()`'s ticket-filler hand-off (`LegDestination.fill`), only for a
  market whose `fill` proof in the same file is `confirmed`.

**Market registry**

- `engine.market_registry.registered_spec()` is the per-book market resolver.
  An adapter binds it once with `scrapers.common.spec_resolver(<book>)`
  (Mozzartbet calls it directly, MaxBet reads `specs_for()`, and MDShop and
  Admiralbet resolve through `scrapers.common.parse_nsoft_bets`) and raises
  `scrapers.common.not_json_error(book, what, exc)` on a non-JSON body. Other
  reads use `registry()`, `has_source_id()`, `specs_for()`, `lookup_type()`
  and `ids_for()`. Never import `MARKET_REGISTRY` into another module: tests
  replace the module global (and fakes use the `has_source_id` seam), and a
  direct import would miss both.

**Rust core (`src/`)**

- The core never branches on bookmaker or market names: books, price sources,
  sports, market families, lines and settlement rules are data in
  `config/engine_capabilities.json`, and
  `tests/test_engine_capabilities.py` pins every copied value to its Python
  constant. Change the Python constant first, then carry it into that file;
  change the registry only together with the Rust semantics it feeds.
- Python is the correctness oracle. Change shared semantics in `engine/`
  first, mirror it in `src/`, and prove the pair equal
  (`scripts/differential_post_scrape.py`, plus the Rust false-merge replay
  for matcher or gate changes). Never "fix" only one engine: a difference is
  a defect on whichever side moved away from the oracle.
- The core writes nothing: `server/rust_engine.py` builds the input envelope,
  runs the binary and applies the canonical output; every file and SQLite
  write stays in the server (`docs/RUST_PORT.md` → "Server integration").
- The differential scenarios carry settings in the form a scenario writes them
  (`measured_twins` book pairs); a new server→core setting also needs a
  scenario in the server's own form, or a format mismatch between the two is
  invisible to the harness (it hid the `measured_price_sources` mix-up).

**Scrapers**

- `config/bookmakers.py` `DECLARATIONS` is the one per-book declaration
  (module, class, transport, enabled, timeouts).
- `scrapers.protocol.BookAdapter` is the one adapter contract: no-arg
  construction and an async `scrape(live=, scan_time=, sports_wanted=)`.
  `run_scan` and `/api/verify` always pass all three, so adapters and test
  fakes accept them even when unused. Read a class through
  `SCRAPERS.adapter(book)` so mypy checks it; `SCRAPERS.get()` is `Any`.
- `scrapers.retry.retry_call` is the one retry loop; it never retries a 4xx
  other than 408/425/429. `scrapers.base.fetch_pages` requests the first page
  alone and cancels sibling pages when one raises.
- `scrapers.base.gather_or_cancel()` is the one way to run a book's requests
  concurrently: the first failure cancels the siblings, so a refused book gets
  no further requests. Plain `asyncio.gather` leaves them running.
- `scrapers.common.parse_dt` is the one book timestamp parser
  (`parse_local_dt` wraps it for SportPlus's Sarajevo wall-clock times) and
  never truncates: a value it cannot read whole (an unknown zone such as
  `CEST`) returns `None`. Add a format only with a captured payload.
- The browser scraping path is dormant: since SR12-6 every book reads its API
  over plain HTTP through `scrapers.transport`. If a browser book returns:
  `scrapers.browser_pool.BrowserPool` serialises launch and recycle behind one
  lock, never recycles under an open context, and is the only place a scan
  launches Chromium. A browser book must issue its JSON calls as an in-page
  `fetch` so `context.route` and the HAR replay cover them, never through
  `page.request`, which bypasses both.
  `scrapers/har_fixtures.py` owns the HAR rules and `scripts/capture_har.py`
  regenerates them (never hand-edit a `.har.gz`); a replay runs with
  `route_from_har(not_found="abort")` (`docs/HAR_REPLAY.md`).

**Server and storage**

- `server/json_store.atomic_write_json()` / `read_json()` are the JSON store
  for `cache/` and `config/generated/` files. Every rename over a runtime file
  goes through `engine.fileutil.replace_file()`, which retries Windows'
  transient sharing holds (a reader, an antivirus) instead of failing.
- `server/sqlite_store.connect()` / `connect_readonly()` are the only
  connections to `cache/bh_arb.sqlite3` (WAL, `synchronous=NORMAL`). Use them
  in a `with` block: the outermost one closes the handle (a nested
  `with connection:` is a transaction and does not), so Windows never keeps
  the file locked.
- `server/csv_export.csv_cell()` neutralises formula-leading cells in every
  CSV export; call it, don't copy it.
- `engine.timeutil` is the one clock: `utcnow()` and `naive_utc()` (the one
  aware→naive-UTC conversion). `server.timeutil` re-exports both and adds
  `iso_now()` and `iso_seconds()`. Don't hand-write another naive-UTC `now`
  or `astimezone(UTC).replace(tzinfo=None)`.

**Packaging**

- `engine/__init__.py` and `scrapers/__init__.py` stay lazy (pinned by
  `tests/test_layering.py`); import submodules directly
  (`from engine.matcher import MatchMatcher`).
- Dependencies are pinned in `requirements*.txt` and resolved into
  `requirements*.lock` by `scripts/lock_requirements.py`; CI installs the
  locks, so a new dependency goes in both.
