# Reachability audit and dead-code removal

**Date:** 2026-12-04 · **Branch:** `rust_beta` · **Scope:** the whole tracked
tree, production code only.

This report accounts for every removal candidate found by a transitive
reachability pass over BH_Arb. It is deliberately conservative: a definition is
removed only when a qualified-name index and `git grep` across every tracked
file both show that nothing outside its own test can reach it, and no firm rule
or documented seam protects it.

## Roots

- `main.py`; `server.app` and every `/api` route in `server/api.py`
  (including `@router.*` handlers, middleware, lifespan, validators);
- the eleven adapters named in `config/bookmakers.py` `DECLARATIONS`
  (`admiralbet`, `betole`, `evlbet`, `formula`, `maxbet`, `mbet`, `mdshop`,
  `mozzartbet`, `premier_kladionica`, `sportplus`, `wwin`);
- every `scripts/*.py` (operator/CI tools);
- `frontend/index.html`, `frontend/sw.js`, `frontend/js/app.js` (plus the
  assets they name);
- the test suite (`tests/`, `tests/conftest.py`).

Out of scope by rule: `cache/`, `config/generated/`, `docs/evidence/`, closed
roadmap rows and execution-log rows, `docs/` history.

## Method

1. **Module graph.** AST import scan of all 351 tracked `.py` files, following
   relative imports and the string-named `DECLARATIONS` modules. 349 of 351 are
   reachable; the two flagged are `models/__init__.py` (a package re-export,
   protected) and `docs/evidence/2026-11-28-formula-evlbet-comparison/compare.py`
   (dated evidence, out of scope). **No production module is unreachable.**
2. **Qualified-name index.** 2,108 definitions (functions, classes, methods,
   module constants) indexed by `module.Class.name`, with every reference
   grouped into prod / scripts / tests / docs / frontend / rust pools.
   References are AST `Name`/`Attribute` nodes and import-visible text, so a
   same-named helper in another module cannot mask a dead one.
3. **Cross-check.** `scripts/find_unused.py` and `vulture` were used only as
   candidate generators, never as proof. Every candidate below was re-checked
   with `git grep -n <name>` across all tracked files.
4. **Protection list applied.** Decorated routes/validators/properties,
   pydantic/Protocol overrides, pytest fixtures and conftest hooks, package
   `__init__` re-exports, string-named imports (`DECLARATIONS`,
   `SCRAPERS.adapter`), JSON keys read by name, i18n keys, service-worker asset
   lists, inline `on*` handlers, `data-*` attributes, CSS classes referenced as
   strings from JS/HTML, and `#[cfg(test)]` code were never treated as dead.

## Result

| Area | Checked | Removed |
|---|---|---|
| Python modules | 351 (87 prod, 36 scripts, 226 tests, `main.py`, 1 evidence) | 0 modules |
| Python definitions | 2,108 at audit start | 5 test-only helpers + 1 table in batch 1; 9 page-fetch items, 2 forensics hooks, `compare` + `ConsensusResult` in batch 2; 11 fixture validators + 11 support items in round 3 |
| Frontend JS definitions | 361 | 0 |
| CSS classes / ids | 268 classes, 60 ids | 1 shared selector + 1 rule (`candidate-ai`, `candidate-ai-negative`) in round 3 |
| i18n keys | 642 | 0 (protected) |
| Config/data files | `bookmaker_markets`, `bookmaker_deeplinks`, `bookmaker_destinations`, `bookmaker_risk`, `engine_capabilities`, team/league mappings | 0 |
| Dependencies | 8 runtime + 17 dev | 0 |
| Test fixtures | 65 files | 0 |
| Test files | 226 | 6 deleted (all existed solely for a removed helper) |
| Test functions | — | 69 fixture-validator tests and 2 schema-filter tests removed; 1 metric test retargeted to a runtime validator in round 3 |
| Rust core (`src/`) | 25 files | 18 test-only `pub` items + their orphaned private helpers |

## Removed (proof per item)

All removals are production definitions whose only callers were tests (or,
after the first batch, nothing at all), and the test code that existed solely
to exercise them was deleted in the same change. Items 1–5 were the
small-definition batch; 6–8 the approved large batch; 9–10 the Rust twins;
11 the forensics capture subsystem, dropped in a third approved batch.

1. **`engine.mapping_learner._delta_minutes`**
   - Index: prod reference was one comment (`mapping_learner.py:224`); tests
     `tests/test_mapping_learner.py:219,224`.
   - `git grep -n _delta_minutes` → definition, that comment, the test oracle
     only. The production path already computes the same subtraction inline
     from precomputed naive kickoffs (SR12-6).
   - Removed the function; the test oracle now does the subtraction inline.
   - Stale comment updated.

2. **`engine.pricing_invariant.exact_profit_percent`**
   - Index: called only from `tests/test_properties_pricing.py:31,86`; the only
     other `exact_profit_percent` hits are a dict key string, the
     `models.schemas` field and the server read of that key (different objects).
   - Removed the function, its dedicated property test and the now-unused
     `_ODDS` strategy; `docs/PROPERTY_TESTS.md` wording updated.

3. **`engine.mapping_evidence.market_mapping_key`**
   - Index: prod 0, scripts 0, tests 5; the Rust twin in `src/evidence.rs`
     is removed in item 6.
   - `git grep -n market_mapping_key` → definition plus
     `tests/test_generated_registry.py` and `tests/test_mapping_evidence.py`.
   - Removed the function, its order-insensitivity assertion, and replaced the
     generated-registry test's call with the literal key it produced.

4. **`scrapers.errors.is_failure_kind` and its `_NON_FAILURE_KINDS` table**
   - Index: prod 0, tests 2; `_NON_FAILURE_KINDS` was used by nothing else.
   - `git grep` → definition/table and one test
     (`test_only_ok_empty_and_skipped_are_not_failures`), which existed solely
     to exercise it. Removed both plus the `__all__` entry and the test.

5. **`engine.structural_drift.optional_paths`**
   - Index: prod 0, tests 2 (`tests/test_structural_drift.py:47,319`).
   - Removed the helper, its `__all__` entry, the import and the single
     assertion that called it. `structural_paths` (the production predicate)
     is unchanged and still covered.

6. **Dormant browser page-fetch cluster** (`scrapers/base.py`)
   - Removed `browser_session`, `PAGE_FETCH_TIMEOUT_SECONDS`,
     `_PAGE_FETCH_SCRIPT`, `PageResponse`, `_fetch_url`, `_fetch_body`,
     `_page_fetch`, `measured_api_get`, `measured_api_post`.
   - `git grep` before removal: zero production callers; only
     `tests/test_page_fetch.py`, `tests/test_page_fetch_browser.py` and
     `tests/test_forensics_browser.py` imported them. `BrowserPool` (entered
     by every scan) and `launch_browser` (deep-link verifier, leg-link check,
     capture scripts) do not use them.
   - Deleted those three test files; updated `AGENTS.md`, `docs/CI.md`,
     `docs/SCAN_COST.md`, `.github/workflows/browser.yml` and the
     `browser_pool` docstring so no doc points at the removed helpers.

7. **`scrapers/forensics.py` `begin` and `discard`**
   - `browser_session` was their only caller; `git grep` after item 6 found no
     caller and no test. Removed both and their `__all__` entries.

8. **`engine.market_consensus.compare` and `ConsensusResult`**
   - `git grep` before removal: production/script callers 0; only
     `tests/test_market_consensus.py` (5 tests, all `compare`) imported it.
     Production uses `find_outliers` and `devigged`.
   - Removed both (58 + 13 lines), the now-unused `dataclasses`/`Literal`
     imports, and the whole test file; `docs/BOOK_ADAPTER.md` now names
     `find_outliers()`.
   - Roadmap row M12-8 still names `compare` in its design; that row is a
     plan and can reintroduce it when implemented, so the row was left as
     written (open rows are not dated records, but rewriting a plan was out of
     scope).

9. **`src/evidence.rs` `market_mapping_key`** (Rust twin of item 3)
   - `git grep -n market_mapping_key src/` → the definition and one
     `#[cfg(test)]` assertion only; no production call.
   - Removed the function and that assertion.

10. **`src/arbitrage.rs` `exact_profit_percent`** (Rust twin of item 2)
   - `git grep -n exact_profit_percent src/` → the definition, one
     `#[cfg(test)]` proptest assertion, and the unrelated `exact_profit_percent`
     struct-field initialiser at `src/arbitrage.rs:1187`.
   - Removed the function and the proptest assertion; the field and the served
     value are unchanged.

11. **`scrapers/forensics.py` (whole module) and its `/api` use**
   - After items 6–7, nothing in production called `capture_failure` or
     `prune`, nothing set `_ARTEFACTS`, and `take_artefacts()` always returned
     `{}`; only `tests/test_forensics.py` imported the module.
   - Deleted `scrapers/forensics.py` and `tests/test_forensics.py`, the
     `from scrapers.forensics import ...` in `server/api.py` and the
     `artefact_summary(take_artefacts())` fragment in `_scrape_failed`, the
     `FORENSICS_ENABLED`/`FORENSICS_DIR`/`FORENSICS_MAX_*` settings, the
     `conftest.py` fixture that disabled and redirected capture, and the
     `forensics` entry in the `AGENTS.md` scrapers map.
   - `cache/forensics/` is operator runtime state and was not touched on
     disk; nothing reads it now.

12. **Four small Rust `pub` helpers used only by `#[cfg(test)]`** (round 2)
    - `arbitrage::leg_payout` (9 lines), `candidates::name_score` (14),
      `matcher::candidate_ledger` (3) and `matcher::_calculate_confidence` (3).
    - `git grep` across all of `src/` and the repo found only their
      definitions and the test assertions/call sites; `name_score`'s only other
      hit is the unrelated JSON key of the same name. Removed each helper and
      its single test use; the `partial_ratio`/`UnicodeCaseFold` imports became
      unused and were removed too.

13. **Rust `pub` items used only by `#[cfg(test)]`** (round 2, approved batch)
    - Removed `guards::{explain_outliers, lift_recovery,
      evaluate_stale_prices}`, `diagnostics::build_mapping_coverage`,
      `deeplinks::{declares_no_event_id, declares_route_pattern_verified,
      declaration_audit, effective_deeplink_declarations,
      deeplink_declaration_source}`, `arbitrage::{rounded_stakes, round_stake}`
      and `sports::display_name`.
    - `git grep` with `#[cfg(test)] mod tests` as the boundary found no
      production/binary caller. The pipeline keeps
      `evaluate_stale_prices_with_policy*`, `find_outliers` and the owned
      variants; the Python service has its own copies.
    - Removed the tests that existed solely to exercise them (8 deeplink
      declaration tests, 2 outlier-explanation tests, 1 coverage test). The
      stale-price tests now call `evaluate_stale_prices_with_policy` through a
      test-only wrapper; the rounding, lift and sport tests keep their live
      assertions.
    - Removed the private helpers they orphaned: `search_rounding`,
      `round_stake` (its last caller was `rounded_stakes`),
      `declaration_source_locked`, `parse_iso_date`, `python_datetime_text`,
      `upper_median`, `line_of`, `ExplanationEntry`, `ConsensusMarketKey`, the
      `python_title` title-case chain (`is_titlecase_char`, `is_cased`,
      `title_mapping`, `is_case_ignorable`, `following_cased`), and the unused
      `IndexMap`/`NaiveDate`/`is_combining_mark`/evidence imports.
14. **Dead candidate-review CSS selectors** (round 3)
    - `frontend/css/style.css`: `.candidate-ai` (dropped from the rule that
      still styles `.candidate-approval-note`) and `.candidate-ai-negative`.
      `git grep` over `frontend/`, `tests/` and `scripts/` finds no class name,
      template literal, `classList` call or server-rendered HTML that produces
      either selector; `candidate-approval-note` is the only class in that
      rule that the candidate card renders.
15. **Fixture-time wire-schema validators and their support** (round 3,
    approved batch)
    - Removed from `scrapers/wire_schemas.py`: `validate_mozzart_odds`,
      `validate_mozzart_offer`, `validate_mozzart_page`,
      `validate_betole_offer_map`, `validate_mbet_odds`,
      `validate_sportplus_markets`, `validate_premier_odds`,
      `validate_premier_lookup`, `validate_wwin_bets`, `validate_maxbet_odds`
      and `validate_bets`, with their eleven `__all__` entries.
    - Orphaned support removed with them: `_count_mozzart_odds`,
      `_mozzart_page_carries_a_price`, `_BETS_ADAPTER`, `_MBET_ODDS_ADAPTER`,
      the six `_MOZZART_*_FIELDS` allow-lists and `_MOZZART_ODDS_ADAPTER`.
      `git grep` over every non-test file showed no caller, no internal call
      and no dynamic lookup; the runtime validators (`validate_response`,
      `validate_betole_offers`, `validate_mbet_response`,
      `validate_sportplus_*`, `validate_premier_sync`, `validate_wwin_events`,
      `validate_maxbet_events`, `validate_mozzart_ba_*`) and the models they
      use are untouched.
    - Removed the 69 test functions that existed to call them (nine test
      files) and deleted `tests/test_wire_schemas_mozzartbet.py`, which held
      only those tests. `tests/test_reliability_metrics.py` kept its
      `bh_schema_drift_total` assertion by calling the runtime
      `validate_betole_offers`; `tests/test_properties_parsers.py` now filters
      only Premier's truncated/re-typed rows through the live `PremierOddRow`
      model, which is the one parser whose contract assumes schema-valid rows,
      and its two tests that only checked the removed filter are gone.
    - `docs/WIRE_SCHEMAS.md` now describes only runtime validators. The public
      `MozzartGame` / `MozzartSubgame` / `MozzartOdd` / `MozzartMatch` /
      `MozzartOffer` / `MozzartMatchesPage` models stay as declarative frozen
      schemas (like `WwinEventsPage`), so they remain in `__all__`.

## Kept: runtime/framework-invoked (never dead by rule)

- **53 zero-bare-reference definitions** are all invoked by a framework or by a
  string name: `@router.*` handlers, `app.middleware`, FastAPI/pydantic
  validators, `__repr__`/`__enter__`/`__iter__`/`__len__`/`__contains__`
  dunders, package `__getattr__` lazy exports, and the eleven adapter
  `__init__`/`scrape`/`refresh_events` methods that `SCRAPERS.adapter(book)`
  resolves from `DECLARATIONS` strings.
- **`scripts/a11y_audit._QuietHandler.log_message`** — `SimpleHTTPRequestHandler`
  override called by the stdlib.
- **`scrapers.wire_schemas.WwinEventsPage` and the public `Mozzart*` models**
  (`MozzartGame`, `MozzartSubgame`, `MozzartOdd`, `MozzartMatch`,
  `MozzartOffer`, `MozzartMatchesPage`) — declarative frozen wire schemas,
  named by `docs/WIRE_SCHEMAS.md` and exported in the module `__all__`, so a
  captured payload can still be checked against them by hand. They validate
  nothing at runtime; `_WWIN_EVENTS_PAGE_FIELDS` is its own literal set, and
  the Mozzart models' last fixture caller was the validator batch removed in
  round 3. Item 15 above records that.
- **`server.observability.JsonLogFormatter.format`** — `logging.Formatter`
  override.
- **`MetricsRegistry()` / `Storage()` / `ApiKeyStore()` / `FailureLimiter()`**
  constructors are instantiated in production
  (`server/observability.py:385`, `server/api.py:1030`,
  `server/maintenance.py:336,393`, `server/auth.py:349`); the index's
  test-only verdict for some of them is an import-alias artefact, not death.

## Kept: other unreachable/test-only candidates (one-line reasons)

- `engine.market_consensus.complete_market_spec` — named by open roadmap row
  M12-8 as its per-board seam; no production caller yet.
- `config.settings.reset_measured_price_sources`, `engine.destinations.clear_cache`,
  `server.observability.MetricsRegistry.reset_values`,
  `server.alerts.AlertManager.wait_idle`, `scrapers.breaker.reset_breakers`,
  `scrapers.ratelimit.reset_limiters` — test isolation/synchronisation seams
  used by many independent tests; no test exists solely to exercise them, and
  removing them would rewrite unrelated tests to poke privates.
- `server.auth.FailureLimiter.reset` — called from `tests/conftest.py` (conftest
  hook, protected).
- `scrapers.browser_pool.current_browser_pool` — a ContextVar accessor used by
  `tests/test_browser_pool.py` to assert the active pool; production
  `browser_pool()` still sets `_ACTIVE` itself.
- `scripts/check_test_isolation.runtime_state_snapshot` — imported by
  `tests/conftest.py` for the runtime-isolation guard (conftest hook,
  protected).

## Round 3 re-audit (2026-12-04)

Re-ran every scan after the round-2 cuts: the qualified-name index
(2,071 definitions before the final batch), the module graph, the test-tree
scan, the frontend JS/CSS/i18n scan, `scripts/find_unused.py`, the Rust `pub`
scan, and the fixture/config/dependency spot checks.

- **Python definitions:** 0 genuinely dead. The index's only zero-reference
  names are the protected cases below (lazy package `__getattr__`, dunders,
  `__init__`, adapter classes reached through `DECLARATIONS`, the
  `complete_market_spec` seam, `WwinEventsPage`).
- **Modules:** 342 of 344 import-reachable after the cuts; the two are
  `models/__init__.py` (package re-export, protected) and the dated evidence
  script (out of scope).
- **Frontend:** 361 JS definitions referenced; 37 of 37 `data-action` values
  have a handler and every handler is produced; keyframes and CSS variables all
  used. Removed the two dead selectors `.candidate-ai` (from a shared rule that
  keeps `.candidate-approval-note`) and `.candidate-ai-negative`.
- **i18n:** `opportunity` and `opportunities` have no caller anywhere, but are
  kept by the i18n-key protection rule.
- **Test tree:** 0 dead helpers; the apparent candidates are HTMLParser and
  Playwright override methods. All 43 fixtures are requested; the populated
  ledger fixture is exercised by `test_runtime_isolation.py`.
- **Fixtures:** all 65 files are named by a test/script or loaded by
  `sorted(...scenarios.glob("*.json"))`.
- **Rust:** 537 `pub` items, 0 test-only candidates; `cargo check --all-targets`
  reports 0 warnings.

After the re-audit, the operator approved removing the one remaining batch:
the eleven fixture validators and their test-only support. Item 15 below
records the cut; `docs/WIRE_SCHEMAS.md` now describes only runtime validators.
The public `Mozzart*` models stay as declarative frozen schemas (the same
treatment as `WwinEventsPage`), so they keep their `__all__` entries and are
not reintroduced as callers.

## Pending operator approval

Nothing. Every candidate found by any round is removed or listed above with a
reason; the remaining unreachable names are protected framework/string-name
cases, the open-row `complete_market_spec` seam, the documented `WwinEventsPage`
and `Mozzart*` schema declarations, and the two protected i18n keys.


## Areas checked with no removals

- **Modules:** all production modules are import-reachable; no whole-module
  removal was warranted.
- **Frontend:** 361 JS definitions all referenced; the CSS classes not
  literally in HTML/JS are built dynamically (`row-check-${state}`,
  `scan-bookie-${state}`, `status-${status}`) except `.candidate-ai` and
  `.candidate-ai-negative`, which round 3 removed; the apparent "unused ids"
  were colour literals (`#a11616`); the four i18n keys not found literally are
  HTML-escaped copy plus two genuinely unreferenced keys (`opportunity`,
  `opportunities`), kept because i18n keys are protected.
- **Config/data:** every book-keyed file carries exactly the eleven declared
  books; all nine market names in `bookmaker_markets.json` are valid
  `MarketType` values; `engine_capabilities.json` books/sports/markets match the
  Python schema; JSON keys read by name are protected.
- **Dependencies:** each of the 8 runtime and 17 dev packages is imported or
  used by a CI/tool step; none removed.
- **Fixtures:** all 65 files under `tests/fixtures/` are named by a test or
  script, or live in a directory that is scanned; none removed.
- **Rust:** the two `pub` helpers that only their `#[cfg(test)]` assertions
  called were removed (items 6 and 7); every other `pub` item is reached from
  `main.rs`/`lib.rs` or is a `#[cfg(test)]` fixture.

## Verification

Run in `.venv` (created for this audit per `AGENTS.md`) on 2026-12-04:

- full suite `python -m pytest -n auto` — **3112 passed, 8 skipped,
  0 failed** (53.01 s; the five deleted test files account for the lower total
  than the pre-removal run);
- `python -m ruff check .` — passed;
- `python -m mypy .` — `Success: no issues found in 345 source files`;
- `python scripts/replay_mappings.py tests/fixtures/replay/2026-11-03 --cold --check`
  — exit 0, `false_merges: 0`;
- `python scripts/replay_rust_mappings.py tests/fixtures/replay/2026-11-03 --cold --check`
  — exit 0;
- `python scripts/generate_market_mapping_doc.py --check` — in sync;
- `python scripts/audit_admissibility.py --check` — `status: ok`, 13 markets,
  4 sports, 0 failures;
- `python scripts/refresh_fixtures.py --check` — not run (no adapter parsing
  changed; `scrapers/errors.py` is error taxonomy only);
- `python scripts/build_bookmarklet.py --check` — not run (bookmarklet
  untouched);
- `cargo fmt --check` — passed;
- `cargo clippy --all-targets -- -D warnings` — passed;
- `cargo test --locked --all-targets` — 292 unit + 8 invariant tests passed,
  0 failed (the cut removed 11 tests that existed only for the deleted
  helpers);
- `python scripts/differential_post_scrape.py` — 19/19 scenarios PASS, exit 0,
  no FAIL/differ/mismatch line;
- `pytest tests/test_rust_engine.py tests/test_engine_capabilities.py` — passed
  against the rebuilt debug binary.

Round-3 re-audit verification (same day, after the two CSS selectors):

- `pytest tests/test_frontend_*.py` — 308 tests passed;
- `cargo check --locked --all-targets` — 0 errors, 0 warnings;
- every Python, module, fixture, config and Rust scan listed in "Round 3
  re-audit" re-ran against the current tree with no new removals.

After the approved validator batch (item 15):

- full suite `python -m pytest -n auto` — **3033 passed, 8 skipped, 0 failed**;
- `python -m ruff check .` — passed;
- `python -m mypy .` — `Success: no issues found in 344 source files` (one
  fewer than before: `tests/test_wire_schemas_mozzartbet.py` is gone);
- `python scripts/refresh_fixtures.py --check` — exit 0, `"ok": true`,
  `"stale": []`;
- `pytest tests/test_properties_parsers.py tests/test_reliability_metrics.py`
  — passed.

Docs updated alongside the code: `AGENTS.md` (browser-path wording and the
scrapers map), `docs/CI.md` and `.github/workflows/browser.yml` (removed the
deleted test), `docs/SCAN_COST.md`, `docs/BOOK_ADAPTER.md`,
`docs/PROPERTY_TESTS.md`, `CHANGELOG.md`, `docs/SESSION_BRIEF.md`.
