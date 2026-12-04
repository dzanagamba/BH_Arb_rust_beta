# Session brief

**Updated:** 2026-12-04. **Branch:** `rust_beta`, an explicit merge
commit of `origin/main` (`3b142a9`) into the Rust branch (`e253d90`).
**Uncommitted:** reachability dead-code sweep
(`docs/REACHABILITY_REPORT.md`); Python, browser-path, forensics, Rust
test-only helpers and the round-3 wire-schema fixture validators removed,
suite green.

**Goal:** an advisory surebet scanner for the Bosnian market that refuses
rather than guesses (`AGENTS.md`, trust invariants).

## Status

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

## Last measured (2026-12-04, merge)

- Full suite 3,134 passed, 10 skipped (`pytest -n auto`, 55.1 s, Node on PATH
  so the frontend tests ran).
- Rust: 303 unit tests + 8 invariant tests; `cargo fmt --check`, `cargo clippy
  --all-targets -- -D warnings`, debug and release `--locked` builds clean.
- Differential 19/19 in debug and release. The merged Python oracle on the
  operator capture replays with 0 differences; three release runs are
  byte-identical after stripping `timings` (`e6ec94f3...`).
- `replay_mappings.py` and `replay_rust_mappings.py` on
  `tests/fixtures/replay/2026-11-03 --cold --check`: `false_merges: 0`.
- ruff, mypy, market-mapping, admissibility and fixture `--check` green.
- `scripts/lock_requirements.py --check` is red only because a fresh
  resolution today picks newer patch/minor releases than the committed locks
  (PyYAML 6.0.4, certifi 2026.11.20, ...). `requirements*.lock` are identical
  to `origin/main`'s, so CI installs the merged locks; not regenerated, since
  that would be an unrequested dependency upgrade.
- CI is manual-only and was not run (`gh workflow run ci.yml`).

## Open rows

| Band | ID | What |
|---|---|---|
| B | M12-7 … M12-10 | "What I missed" · value list · middles · odds history (each starts with a reading step 0) |
| C | SR12-2 … SR12-5 | Two Betradar ids · football group clock · learner league ambiguity · rule-proven slot (approval lines in each row) |
| C | REL1-7 | `Approved REL1-7: licence = …; notice = …, <date>` |
| C | N2-4 / P1-6 | Deferred / waived; explicit un-defer / un-waive only |

## Standing decisions

- CI is manual-only. Full suite: `python -m pytest -n auto`.
- New-URL/parameter probes and guard/trust changes stay ask-first; HAR and
  fixture captures need no approval.
- The no-captcha rule was removed (operator, 2026-11-26); nothing solves a
  captcha, and a challenged book is reported `blocked`.
- The 46 MB SR12-6 corpus stays untracked unless the operator says otherwise.
- Use `/usr/bin/git` if the `git` on `PATH` is the broken snap wrapper.

## Next action

The operator accepted the Rust core as the default engine. This branch is the
merge of main into it and is ready to push after review. Use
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
