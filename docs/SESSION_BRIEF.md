# Session brief

**Updated:** 2026-12-11. **Branch:** `cleanup` (from `rust_beta` at
`9502124`; cleanup + B4/D5/E3/F8 batches committed and pushed, latest
`2ef5421`). **Uncommitted:** the B5/D6/D7/E7 batch below.

**Goal:** an advisory surebet scanner for the Bosnian market that refuses
rather than guesses (`AGENTS.md`, trust invariants).

## Status

- **Cleanup pass (2026-12-11, operator request):** F1 done in full — live
  (in-play) code removed from the dashboard, the adapters (the `live=` kwarg is
  gone from `BookAdapter`/`EventRefresher`), the server (`ScanMode` is
  `"prematch"`), config, both engines and the parity corpus (22/22). F4
  (`scrapers/nsoft.py` for MDShop + Admiralbet), part of F3 (`slipPlan`,
  one age formatter), `MarketSpec.requires_sbv` removed in both engines,
  malformed-market crashes fixed in five parsers (found by Hypothesis).
  Deleted: `config/team_alias_reviewed.json`, the nine `*_live.json`
  captures, `research/`, and the superseded dated docs (HANDOFF, ACCEPTANCE,
  FEED_STATUS, MULTISPORT_EVIDENCE, PRODUCTION_READINESS,
  RESEARCH_ARBITRAGE_2026-11-04, REACHABILITY_REPORT, PWA_ACCESSIBILITY,
  DEPENDENCY_UPGRADES, PUSH_FEEDS); all readable with
  `git show 9502124:<path>`. The three live-coverage accepted limitations are
  retired. Still open: the hand-written live notes in `MARKET_MAPPING.md`
  (edit-denied file; the generator keeps that part verbatim).
- **Football only (2026-12-11, operator decision):** basketball and tennis
  are purged from both engines — scrapers (sport maps, non-football market
  parsers), `engine/sports.py` (football aliases only), the certainty
  gate's tennis rules, the moneyline/moneyline_3way/handicap/total market
  families (`MarketType`, settings, capabilities, pricing lists), the Rust
  mirror (`src/sports.rs`, capability registry), the dashboard's Other
  sports tab and sport filters, `scripts/measure_sports.py`, and the
  multisport parity scenario (corpus 21/21). The admissibility audit now
  reports the football row only against the new dated baseline
  `docs/evidence/2026-12-11-admissibility-baseline-football-only.json`
  (the old baseline stays untouched). Sport identity remains a hard gate
  for any non-football listing a feed might still construct.
- **Books:** eleven enabled, all direct HTTP, no browser book. Formula.ba
  (`74c0b9e`, `96d1146`) and EVLBet (`81f09b5`, `4e24445`) were added
  2026-11-28, football prematch only; their live feeds are accepted
  limitations. EVLBet is its own price source (not a Betole skin); its
  destination is the home page. Formula's link is `route_pattern_verified`
  via exact `payload_hosts`. Evidence:
  `docs/evidence/2026-11-28-formula-evlbet-*`.
- **Half totals (`c17471b`):** `first_half_ou` (now really fed; Premier's
  codes were wrong before) and new `second_half_ou`, lines 0.5/1.5/2.5, one
  market per line, never paired across halves or with full time. NSoft
  143/144, MBet fhg/shg, Premier 1p/2p codes, SportPlus 298/20 (1H only),
  MaxBet ot 62/82, Mozzartbet 1ug/2ug (optional families), WWIN 446 (1H,
  shares id 2's request) and 710 (2H, 45 -> 60 requests); WWIN 53 is 1H
  cards. The price guard and feed integrity key half markets by line
  (`engine.market_consensus.market_line`). Not read: Formula (Over side
  only), EVLBet (operator: no extra passes), Betole (unnamed ids). Evidence:
  `docs/evidence/2026-11-28-half-totals/`; admissibility baseline
  `docs/evidence/2026-11-28-admissibility-baseline-half-totals.json`.
- **Ticket filler (2026-11-28, `feat(slip)` commit):** one bookmarklet
  (`frontend/js/bharb-fill.js` -> `bharb-fill.min.js` via
  `scripts/build_bookmarklet.py`, dev dep `rjsmin`) fills pick + stake on the
  book's slip; never submits (`safeClick` guard, `tests/test_ticket_filler.py`).
  Per-market proofs in the `fill` blocks of
  `config/bookmaker_destinations.json` (44/44 legs, 11 books, prematch;
  Formula pick only); `build_fill` -> `LegDestination.fill`; dashboard
  **Fill ticket** + Settings install link. Docs: `docs/DESTINATIONS.md`
  "Ticket filler".
- **Rust core:** the complete post-scrape pipeline is the default engine. With
  `BH_ARB_ENGINE` unset a scan runs the release binary when it exists and
  falls back to Python with one info log line when it does not. Python remains
  the correctness oracle/fallback and is pinned by `BH_ARB_ENGINE=python`; the
  oracle and shadow capture set that for their own process and
  `tests/conftest.py` pins it for the suite. The merge made the capability
  registry carry all eleven books and `second_half_ou`; Rust mirrors Python's
  per-line half-total completeness and outlier keying and attaches the
  ticket-filler `fill` hand-off. Commands and measurements:
  `docs/RUST_PORT.md`.
- **Docs refreshed to the Rust default (2026-12-04, operator request):**
  `AGENTS.md` (map, scan flow, testing), `docs/NEXT_LLM_HANDOFF.md`,
  `docs/DEPLOYMENT.md` (build/upgrade of the core), `docs/RELEASE.md` (Rust
  release checks), `docs/OPERATOR_GUIDE.md` timing. Code was already current:
  `scripts/find_unused.py` reports nothing real, `src/` has no orphan module.

- **Code review (2026-12-06, operator request):** five review passes
  (today's commits, server, scrapers, frontend, engine). Fixed: measured-twin
  merge (invariant 8; operator-approved), the server→Rust
  `measured_price_sources` form, Rust's duplicate-outcome parity
  (`repeated_labels`), Windows (`.exe` core, SQLite handles, file replace,
  lock markers, UTF-8 subprocesses), WWIN/Premier sibling cancel, Betole
  desk-odds fallback, Admiralbet sport guess, SportPlus filler context,
  bet settle/closing races, lift-during-scan, cache without scan time,
  scheduler robustness, live-removal leftovers in scripts and docs, the
  four scan-timing tests `b313c81` deleted, and nine dashboard defects.

## Last measured (2026-12-11, WSL, after the B5/D6/D7/E7 batch)

- Full suite `pytest -n auto`: 3,142 passed, 9 skipped (3,151 tests, 0
  failures, junitxml), ruff and mypy (365 files) clean; fixture,
  market-mapping, admissibility and bookmarklet `--check` green.
- Rust: cargo fmt/clippy clean, `cargo test` 284 + 8.
- Differential 24/24 (new `draw-no-bet-ah0-b5`); both false-merge replays
  exit 0, `false_merges: 0`.
- B5: DNB read as AH 0 at six books (evidence `docs/evidence/2026-12-11-dnb/`,
  new admissibility baseline there); WWIN +0 requests. AH fill proofs still
  missing per book. D7: Premier has no per-event URL (probed in headless
  Chromium; competition rung pinned). E7: `refresh_events` for 7 books
  (MaxBet scoped 1 request; others bounded walks — far-future worst case can
  exceed a 1-request scrape; operator decision flagged).
- Still open: hand narrative in `MARKET_MAPPING.md` still calls DNB excluded
  (edit-denied file; exact replacements in the B5 evidence README).
- Not run: CI, Chromium tests, a real scan. Uncommitted.

## Earlier (2026-12-11, football-only purge)

- Football-only purge: full suite green (`pytest -n auto`, exit 0, run
  twice), ruff and mypy clean, market-mapping / admissibility / fixture
  `--check` green.
- Rust: 281 unit tests + 8 invariant tests; `cargo fmt --check`, `cargo clippy
  --all-targets -- -D warnings`, debug and release `--locked` builds clean.
- Differential 21/21 in debug and release (multisport scenario removed).
- `replay_mappings.py` and `replay_rust_mappings.py` on
  `tests/fixtures/replay/2026-11-03 --cold --check`: exit 0, `false_merges: 0`.

## Last measured (2026-12-06, Windows 11, Python 3.11.18, Node 22)

- Full suite 3,159 passed, 10 skipped (`pytest -n auto`, 83.6 s). Before the
  review the same machine had 19 Windows-only failures.
- Rust: 295 unit tests + 8 invariant tests; `cargo fmt --check`, `cargo clippy
  --all-targets -- -D warnings`, debug and release `--locked` builds clean.
- Differential 22/22 in debug and release (3 new scenarios).
- `replay_mappings.py` and `replay_rust_mappings.py` on
  `tests/fixtures/replay/2026-11-03 --cold --check`: exit 0, `false_merges: 0`.
- ruff, mypy `--platform linux`, market-mapping, admissibility and fixture
  `--check` green. mypy on the Windows platform reports 7 pre-existing
  POSIX-only calls (`server/observability.py`, `scripts/bench_rust_pipeline.py`).
- Not run: CI, Chromium tests, a real scan, `lock_requirements.py --check`.
- `scripts/lock_requirements.py --check` was red on 2026-12-04 only because a
  fresh resolution picks newer patch/minor releases than the committed locks.
  The locks were not regenerated (an unrequested dependency upgrade); the
  only change since is the generator's `uvloop` environment marker, applied
  to both locks by the same rule.

## Open rows

| Band | ID | What |
|---|---|---|
| B | M12-7 … M12-10 | "What I missed" · value list · middles · odds history (each starts with a reading step 0) |
| C | SR12-2 … SR12-5 | Two Betradar ids · football group clock · learner league ambiguity · rule-proven slot (approval lines in each row) |
| C | REL1-7 | `Approved REL1-7: licence = …; notice = …, <date>` |
| C | N2-4 / P1-6 | Deferred / waived; explicit un-defer / un-waive only |

## Standing decisions

- CI is manual-only. Full suite: `python -m pytest -n auto`.
- Guard/trust changes stay ask-first; HAR and fixture captures need no
  approval.
- The "no evasion", "reliability work never adds traffic" and "ask before
  probing a new URL" rules were removed (operator, 2026-12-11).
- The no-captcha rule was removed (operator, 2026-11-26); nothing solves a
  captcha, and a challenged book is reported `blocked`.
- The 46 MB SR12-6 corpus stays untracked unless the operator says otherwise.
- Use `/usr/bin/git` if the `git` on `PATH` is the broken snap wrapper.

## Next action

The operator approved every idea in `docs/IMPROVEMENT_IDEAS_2026-12-11.md`,
approval items included (C1, C2, F6, full F1 live removal, B5 draw no bet,
D7/E7 URL probes). Its "Progress" table is the live status. Done 2026-12-11:
D1, C3, C4, D2, A1–A4, D3, D4, D8, D9, C1, C2, E2, F6, E4/E6 (committed),
then E1, A5 and B1 (uncommitted). Done since: B4, D5, E3, F8/E5 (committed
`87290d2`), then B5, D6, E7 done and D7 closed-no-route (uncommitted;
differential 24/24, full suite green). Next batch: B2/B3 evidence reads, B6
partition table, AH fill proofs (browser), D10–D12, F-series remainder.
Run CI (`gh workflow run ci.yml`) after committing.

Measured 2026-12-11 after the third batch (WSL): full suite `pytest -n auto`
exit 0 (79 s), ruff and mypy clean, cargo fmt/clippy/test (285 + 8) clean,
release build, differential 23/23 (new `price-changed-at-b1`), fixture
`--check` exit 0. One real Mozzartbet read 8.7 s → 5.7 s (23 requests both).

Measured 2026-12-11 after the second batch (WSL): full suite `pytest -n auto`
exit 0 (91 s), ruff and mypy clean, cargo fmt/clippy/test (285 + 8) clean,
differential 22/22 (release; new `guard-precision-c1-f6`), both false-merge
replays exit 0, fixture and market-mapping `--check` exit 0. On Windows the release core now really runs:
rebuild it after pulling (`cargo build --release --locked --bin bh-arb-rust`).
Awaiting the operator (firm-rule areas, each only stricter): the price guard
checking the 1X2 leg of a double-chance surebet, a Host allowlist against
DNS rebinding in open mode, and the ticket filler refusing a submit button
inside a form. (The tennis name rule item is moot: tennis was removed
2026-12-11.)

The operator accepted the Rust core as the default engine. Use
`BH_ARB_ENGINE=python` when a scan must run the Python pipeline (debugging, or
comparing against it by hand). M12-7 remains the next Python feature row and
starts with its reading step 0.

Operator's call from main still stands: draw no bet (NSoft 154, MBet `dnb`,
Premier `kp1`/`kp2` to confirm, WWIN's market table likely names one).

Settled in the 2026-11-28 docs pass (operator): the roadmap's Rejected row now
allows the filler's pick + stake and says the operator's own login is not
forbidden (the tool still never logs in or presses place); M12-8 counts
sources with `price_source()`; the canary's `--books all` skips
dashboard-disabled books; `a11y_audit.py` walks the Bets tab; stale comments
and the destinations `scope` fixed.

Still open: MaxBet `?outcome=` ticket route is `confirmed` (2026-11-11) in
`config/bookmaker_destinations.json`, but two headless loads on 2026-11-28
lost the pick; needs a check in the operator's browser.
