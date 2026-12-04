# BH_Arb roadmap

The single task list: open work, the rows closed from 2026-11-20 on (their
Status says `Done`), the rules every row keeps and the recent execution log.
Older closed rows were archived verbatim in `docs/archive/`, deleted by
REL1-11; read one from git (`git show 3be565c:docs/archive/<file>`) to look an
old ID up, never reopen a row from it:

| Archive (in git at `3be565c`) | Holds |
|---|---|
| `ROADMAP_2026-11-11.md` | `SR0`…`SR7`, `M1`…`M7-1`, the `P*`/`N*` glossary, the log before 2026-11-11 |
| `ROADMAP_2026-11-15.md` | rows closed 2026-11-11 … 11-13 (SR8, SR9, SR10, M6-2, M7-2, M8, M9, SR4-3g, D1-1) |
| `ROADMAP_2026-11-17.md` | rows closed 2026-11-15 … 11-17 (M10-1 … 16, M11, SR11-1/2/4/5/7, UX1, REL1-1 … 6, CQ1) |
| `ROADMAP_2026-11-20.md` | rows closed 2026-11-17 … 11-18 (UX2-1 … 10, M10-17, SR11-3/6/8/9/10/11, SR12-1) |

## How to use this file

How to work is in `AGENTS.md` → "How to work" and "Testing — keep it fast".
In short: resume the `In progress` row or take the first `Not started` row
whose `Depends` are `Done` and whose gate is clear; when it's finished, tick
its boxes from what you ran, set `Done`, add an execution-log line and update
the brief. Work the operator asks for directly needs no row. Commit only when
the operator asks; if blocked, say so and stop.

**Bands.** *A* — no operator input. *B* — decided by the planner (below) or
by an operator request quoted in the row; treat it like A. *C* — `Gate:
operator`: needs the operator's OK first (an OK in chat is enough). A normal real scan or a HAR/fixture
capture is not band C (operator, 2026-11-17 and 2026-11-20); a probe of a URL
or parameter the adapters do not call, a trust or guard change, and legal
wording are. When A and B are done and nothing in C is approved, say so in
the brief and stop; do not invent work.

**Delegated planner decisions (operator, 2026-11-16):** "fable should decide
also on medium risk operations, if it thinks its smart it should also rework
Gate: operator gates". A row carrying
`Decision (planner Fable, <date>, delegated by operator 2026-11-16): …` (with
risk and rollback) has its written decision. The delegation does **not**
cover band C (probes, legal wording, trust and guard changes, N2-4, P1-6).

**Row format.** `Status` · `Band` · `Gate` (`—` = none) · `Depends` · `Size`
(S ≈ one session, M ≈ two, L ≈ three or more) · `Files` (what it may touch),
then **Why** (measured evidence), **Design**, **Steps**, **Tests**,
**Acceptance** and **Do not**.

**New IDs** continue the groups: `SR*` scraper/feed, `M*` maintenance and
product, `UX*` dashboard, `REL*` install/release/docs, `CQ*` refactor-only.
Next free: `M10-20`, `M11-13`, `M12-11`, `SR11-12`, `SR12-12`, `UX1-13`,
`UX2-11`, `REL1-13`, `CQ1-4`.

**Done** means: acceptance ticked from what was run; named tests added; the
close-out checks below that apply pass; operator docs updated (`docs/ACCEPTANCE.md` for
a readiness number; `MARKET_MAPPING.md` regenerated, never hand-edited); an
execution-log row; the brief updated; no trust rule weakened.

## Working rules for a smaller model

The rows are written for a model with a small context window. Follow them
literally; each rule exists because it went wrong before. Where a rule here
disagrees with `AGENTS.md`, `AGENTS.md` wins (its "Precedence" names two:
several rows in one session are fine, and a checked deletion needs no row of
its own).

### Any row

- **One row = one session.** Do its steps in order, then stop. No renames,
  reformatting, extra features or dependency changes it does not name.
- **Stay inside the row's `Files:`.** Touching another file needs one line
  under the row saying which and why.
- **Find code by name, not by line.** `grep -n "def <name>"` /
  `grep -n "function <name>("` first. Never read `server/api.py` (5,804
  lines) or `frontend/js/app.js` (4,903; both `wc -l`, 2026-11-28) top to
  bottom; read 60–120 lines around the hit. Re-check every `path:line`.
- **Run the row's tests before changing anything.** A test that fails on the
  clean tree → write it under the row and stop.
- **Test first**: see the new test fail, then change the code. A step called
  "refactor" changes no behaviour: same tests before and after.
- **Never invent a number.** Every logged number comes from a command run in
  this session, pasted. Run only the real scans the row needs; a failed scan
  leaves its box unticked with the error pasted.
- **Two failed attempts at one step → stop**, write what you tried, end the
  session.
- **Tests never touch the real `cache/` or ledger** (fixtures in
  `tests/conftest.py`; never delete `config/generated/*` or `cache/*`). A new
  `server.api` file constant goes into the conftest redirect list before its
  first test.
- **Adapter fakes accept `live`, `scan_time`, `sports_wanted`** (M9-3).
- **Monkeypatch seams.** Tests patch about ninety `server.api` names (90
  distinct on 2026-11-28;
  `grep -rhoE "monkeypatch\.setattr\((api|server\.api)\s*,\s*\"[A-Za-z_]+\"" tests | sort | uniq -c | sort -rn`).
  Code moved out of `api.py` that reads one of them directly stops seeing the
  patch: keep it in `api.py` or pass it in.
- **Deleting code** is pre-approved only inside "M11 rules" below; anywhere
  else it needs its own row.
- **Operator-visible rows add one `CHANGELOG.md` `[Unreleased]` line**: one
  plain sentence about what the operator now sees, ending with the row ID in
  brackets (REL1-3).

### Frontend rows

- **i18n.** Every new `tr('…')` key and `data-i18n` attribute needs a Bosnian
  entry in `frontend/js/i18n.js` (`tests/test_i18n_coverage.py`). The catalog
  is parsed as JSON: `"English key": "Bosnian text"`, double quotes, commas
  between entries, **no** trailing comma — add above the last entry. The key
  equals the `tr()` string character for character, `{placeholders}`
  included. `grep` for a key before adding it. Use the row's Bosnian text
  verbatim; otherwise the catalog's words: surebet = *sigurni dobitak*,
  bookmaker = *knjiga*, bet = *opklada*, stake = *ulog*, slip = *listić*,
  odds = *kvote*, kickoff = *početak*, Diagnostics = *Dijagnostika*, Book
  health = *Stanje knjiga*, Bets = *Opklade*, Settings = *Postavke*, open =
  *otvorena*, settled = *obračunata*.
- **Node 22.** The `tests/test_frontend_*.py` files skip without it: check
  `node --version` prints `v22` and `-rs` shows no node skip.
- **No inline styles or handlers** (`tests/test_csp_styles.py`,
  `tests/test_csp_nonce.py`). A button gets `data-action="…"` and one `case`
  in `handleDataAction`; colours come from classes in `frontend/css/style.css`
  using the existing tokens (`--accent`, `--warn`, `--bad`, `--muted`,
  `--panel`, `--line`), never a new hex value.
- **Escape.** Every string from the server or a book goes through
  `escapeHtml()` before `innerHTML` (`tests/test_frontend_xss.py`).
- **Tests read the shipped source** (some pin exact text in `app.js`). Before
  changing a function, `grep -rn "<name>" tests/ | head` and run those files
  before and after. Put new logic in a small **pure** function and test it
  the way `tests/test_frontend_scan_sync.py::_run` does: lift it with
  `tests.js_helpers.js_function(JS, "<name>")`, stub its callees, run it with
  `node -e`, print JSON, assert in Python.
- **One preferences object.** Per-viewer settings live in the one
  `localStorage` key `prefs` (UX2-1, `serializePrefs` / `parsePrefs`). Add a
  preference as one more *validated* key in `parsePrefs`; never a second
  key, never a second `JSON.stringify` for preferences.
- **The `JSON.stringify` pin.** `tests/test_frontend_xss.py` asserts
  `JS.count("JSON.stringify") == 10` (2026-11-28). Count with
  `grep -c "JSON.stringify" frontend/js/app.js` before and after; raise the
  pin by exactly the change and say which call under the row.
  `` `${JSON.stringify(` `` stays forbidden.
- **A view filter never hides silently** (SR9-4): it defaults to "show
  everything", changes only on a click, never runs on the server, and is
  counted in `#filter-hidden-note`.
- **Display rows touch no price**: never `roundedSplit`, `planStakes`,
  `outcomeReturns`, `engine/arbitrage.py`, `engine/certainty.py`,
  `engine/matcher.py`. If a step seems to need one, stop and say so.
- **Check the UI on seeded data, not a scan** (`AGENTS.md` → "Running a real
  scan": seed `api.cached_surebets` after `api.SCRAPERS.clear()`).

### UX2 baseline block (frontend rows run it before any change)

```bash
.venv/bin/python -m pytest -q -p no:cacheprovider -rs tests/test_frontend_xss.py tests/test_csp_styles.py tests/test_csp_nonce.py tests/test_i18n_coverage.py tests/test_accessibility_axe.py tests/test_frontend_scan_sync.py tests/test_frontend_slip_persist.py tests/test_frontend_polish.py
# expect: 0 failed, and no skip that says "node is not on this machine"
```

### Close-out block (once, when a row's code is done)

Run the checks that apply (`AGENTS.md` → "Testing — keep it fast"): the
touched test files always; the full `pytest` once only for a big change (the
gate, matcher, normalizer, arbitrage, market registry, shared scraper code,
`models/`, several modules, dependencies, deletions); the `--check` scripts
when their area changed. Note what you ran in the execution log.

```bash
.venv/bin/python -m pytest -q -p no:cacheprovider -rs -n auto   # big changes only; expect: 0 failed
.venv/bin/python -m ruff check .                         # expect: All checks passed!
.venv/bin/python -m mypy .                               # expect: Success: no issues found
.venv/bin/python scripts/generate_market_mapping_doc.py --check; echo $?   # expect: 0
.venv/bin/python scripts/refresh_fixtures.py --check; echo $?              # expect: 0
.venv/bin/python scripts/audit_admissibility.py --check; echo $?           # expect: 0
.venv/bin/python scripts/build_bookmarklet.py --check; echo $?             # ticket filler changed; expect: 0
git status --short config/generated cache               # expect: no output
```

A matcher, normalizer or gate change also runs
`.venv/bin/python scripts/replay_mappings.py tests/fixtures/replay/2026-11-03 --cold --check`
(exit 0, `false_merges: 0`). The populated-ledger suite
(`BH_ARB_TEST_RUNTIME_LEDGER=populated`) runs locally only when the change
touches the mapping ledger, `config/generated/` or the isolation guard;
otherwise CI's run covers it, including rows whose steps still list
"populated-ledger suite". A command you did not run leaves its box unticked,
with the reason.

## Rules every task keeps

The ten trust invariants, the scraper rules and the scoped browser exception
in `AGENTS.md` are never weakened. In addition:

- No new book or market without a capture or a dated absence proof.
- No faster live polling without a push / sub-10 s feed.
- New dependencies are pinned in the manifests **and** the regenerated locks
  (`scripts/lock_requirements.py`).
- No AI component exists, and none may approve a pairing.

## Current state (2026-11-28)

- **Books:** eleven enabled, all read over plain HTTP since SR12-6
  (2026-11-21; before that mozzartbet, admiralbet and wwin used one pooled
  Chromium). Formula and EVLBet joined on 2026-11-28, football prematch only
  (`74c0b9e`, `96d1146`, `81f09b5`, `4e24445`). Live covers eight of the
  eleven. Accepted limitations: live Mozzartbet (SR8-1), live Formula and
  live EVLBet (2026-11-28), MBet three-way handicap (SR10-8).
- **New since 1.1.0 without a row:** first- and second-half over/under at
  0.5/1.5/2.5 (`c17471b`) and the ticket-filler bookmarklet, prematch on all
  eleven books (`cfde38b`; `docs/DESTINATIONS.md` → "Ticket filler").
- **Last real scan** (`docs/SESSION_BRIEF.md`): prematch 2026-11-28 12:22 UTC
  (before WWIN's half totals) — 12,230 listings, 1,877 groups, 18 surebets,
  0 errors, 98.1 s. Speed: SR12-6 (2026-11-21, nine books) took prematch
  225.1 → 75.6 s and live 20.7 → 10.5 s.
- **Verification baseline** (2026-11-28, `cfde38b`, from the brief):
  `pytest -n auto` 3,114 passed, 10 skipped; ruff and mypy clean. Cold replay
  `false_merges: 0` and the three `--check` scripts exit 0 at `c17471b`.
  Both ledger modes last measured 2026-11-21 (2,962 passed, the
  pytest-xdist row). Coverage last measured 89.13 % on 2026-11-21 (floor
  87.05). CI is manual-only and was not run on `c17471b` or `cfde38b`.
- **Version:** `APP_VERSION = "1.1.0"`; `[1.1.0] — 2026-11-20` cut in
  `CHANGELOG.md` (REL1-8); `[Unreleased]` holds the work of 2026-11-21 …
  11-28. Not tagged (`git tag` lists nothing): the tag, its push and a CI
  run on the tagged commit stay with the operator (`docs/RELEASE.md` steps
  2–5).
- **Finished and archived:** the codebase reduction (M11), the 2026-11-15
  review, the 2026-11-16 session-workflow plan (Bets tab, persistent slip,
  book health, `start.sh`, versioning, six interface styles), the 2026-11-17
  review, the dashboard usability rows UX2-1 … UX2-10 (saved settings,
  kickoff and book filters, readable leagues, browser alerts, plain scan
  errors, logged / hidden marks, schedule line, hints), learner speed
  (M10-17), the SR11 feed rows and cross-book spellings (SR12-1).
- **Finished, rows still below:** the correctness pass and audit (M10-18,
  M10-19), first seen (M12-1), bet-log cancel / reopen (M12-2), alert
  channel state + test button (M12-3), per-book odds comparison (M12-4),
  version 1.1.0 cut (REL1-8), book balances (M12-5), the dashboard scan
  schedule (M12-6), the Docker path removed (REL1-9), the scan speed-up and
  its follow-ups (SR12-6 … SR12-11), cleanup (REL1-10 … REL1-12).
- **Open:** band B — M12-7 … M12-10; band C — REL1-7, SR12-2 … SR12-5;
  deferred / waived — N2-4, P1-6; follow-up — SR11-10's Nations League
  recount.

## Production-readiness checklist

The bar is "What would make it production-ready" in
`docs/PRODUCTION_READINESS.md` (refreshed 2026-11-11, M8-1). Each open line
names what closes it.

| # | Criterion | Status (date measured) | Closed by |
|---|-----------|------------------------|-----------|
| 1 | A real prematch scan returns matches for every configured football book | **Met for nine books** — prematch 9/9 (2026-11-18 04:19 UTC). Not re-measured book by book since Formula and EVLBet joined (2026-11-28; the 12:22 UTC scan reported 0 errors). Live 8/11 by declaration | SR8-1 and the 2026-11-28 Formula / EVLBet live limitations (accepted) |
| 2 | `pairing_audit.py --check` under 2 % strict miss rate across several days, zero duplicate-book groups | **0.36 %** by `--explain` on the 2026-11-13 cache (32 / 8,816); `--check` reports the cached grouping's 0.67 % by design. 0 duplicate-book groups. Not re-measured after M10-15 / SR12-1; "several days" not measured | N2-4 (deferred) |
| 3 | Every published market row mapped or with a dated absence proof | **Not met as a raw number**: 11.59 % prematch / 1.51 % live unmapped (2026-11-13); the long tail is unpriced by decision. Scoped alert 100 % / 98.0 % | SR8-3 (done, scoped alert) |
| 4 | No outlier leg on a served surebet; ≤ 0.10 % of comparisons flagged, ≥ 1,000 per mode | **Not met**: 20 / 6,544 = 0.306 % prematch, live 2 comparisons (2026-11-12) | definition applied by REL1-6; needs a scan measured under it |
| 5 | Cold-start replay reaches a fixed point, 0 false merges, 0 unresolved | **Met** | — |
| 6 | The certified end-to-end test removes a surebet when a claim is spoiled | **Met** (`tests/test_e2e_certified.py`) | — |
| 7 | No endpoint, config file or UI action can change trust | **Met** (M5-3); no open row adds one | — |
| 8 | A 24 h soak shows no memory/browser growth and no stale-book blindness | **Not met**: 10-cycle plateau only | P1-6 (waived) — conflicts with this criterion |
| 9 | Security hardening applied; not exposed without a key | **Met** in code (M1-1, M1-3); deployment must set `API_KEY` | `docs/DEPLOYMENT.md` |
| — | Every surebet leg opens the match or a filled ticket | **Not met**: 6 ticket / 7 match page / 6 competition / 3 none over the 22 book × mode cells (2026-11-28, the best confirmed rung per cell in `config/bookmaker_destinations.json`; 6 / 6 / 5 / 1 of 18 on 2026-11-15). Separately, the ticket filler put the pick on the slip for 44/44 real prematch legs on all eleven books (2026-11-28); live has no fill proof | a dated browser proof per cell |
| — | The committed suite is green | **Met**: 3,114 passed, 10 skipped (2026-11-28, `pytest -n auto`) | — |
| — | A whole betting session runs from the dashboard: find → re-check → place by hand → log → settle → P/L | **Met in code** (UX1-1 … UX1-6, M12-2); not observed end to end on real data | — |
| — | A non-developer can install, start, upgrade and back up from the docs | **Met in the docs** (REL1-1 … REL1-5); not tried by a non-developer. The shown version moved with the changelog at REL1-8 (1.1.0, 2026-11-20); `[Unreleased]` has grown since without a new version | a try by a non-developer; a version cut (no row) |
| — | `/api/verify` asks a book only for the bet's event | **Partly met**: Betole 1 request, Premier 2, Mozzartbet 2 (SR11-3, 2026-11-18); the other eight run the full adapter (`refresh_events` exists only in those three adapters, 2026-11-28) | no row |
| — | The dashboard remembers the operator's settings and shows only what they asked to see | **Met in code** (UX2-1 … UX2-4, UX2-8, 2026-11-18) | — |
| — | The operator is told about a new surebet without watching the page, and can see the alert channel works | **Met in code** (UX2-5, UX2-9, M12-3); not observed end to end on real data | — |

Criteria 2 and 8 cannot be met while N2-4 is deferred and P1-6 waived; ask the
operator before calling the product production-ready. Criterion 1's live
half, criterion 3's raw number and the generic leg-link cells are accepted or
need a dated browser proof; no row reopens them.

## Task table

Every row in this file, top to bottom: the open rows and those closed from
2026-11-20 on. Band A is empty.

| Band | ID | Title | Status | Depends | Gate | Size |
|------|----|-------|--------|---------|------|------|
| B | M10-18 | Correctness pass over the codebase | Done | — | operator request 2026-11-20 | M |
| B | M10-19 | Audit findings (12 items; operator picks) | Done | — | operator request 2026-11-20 | M |
| B | M12-1 | First seen: how long each surebet has existed | Done | — | planner decision | M |
| B | M12-2 | Cancel a mis-logged bet, reopen a wrongly settled one | Done | — | planner decision | S/M |
| B | M12-3 | Alerts in Settings: what is configured, counters, "Send test alert" | Done | — | planner decision | S |
| B | M12-4 | Odds comparison for one verified match | Done | — | planner decision | M |
| B | REL1-8 | Cut version 1.1.0 from `[Unreleased]` | Done | M12-1 … M12-4 | planner decision | S |
| B | M12-5 | Book balances you type in | Done | REL1-8 | operator request 2026-11-17 | M |
| B | M12-6 | Set the server's scan schedule from the dashboard | Done | — | operator request 2026-11-17 | S/M |
| B | M12-7 | "What I missed": the crossings of the last days | Not started | M12-1 | operator request 2026-11-17 | S/M |
| B | M12-8 | Value list: one book's price against the others | Not started | M12-4 | operator request 2026-11-17 | M |
| B | M12-9 | Middles tab | Not started | M12-8 | operator request 2026-11-17 | M |
| B | M12-10 | Odds history for the boards that matter | Not started | M12-4, M12-7 | operator request 2026-11-17 | L |
| B | REL1-9 | Remove the Docker path | Done | — | operator request 2026-11-21 | S |
| B | SR12-6 | Prematch scan at least 50 % faster end-to-end | Done | — | operator request 2026-11-21 | L |
| B | SR12-7 | SR12-6 audit fixes (republish collapse, batch notes, drift cache) | Done | SR12-6 | operator request 2026-11-21 | S |
| B | SR12-8 | Parse the mapping ledger once per scan, not three times | Done | — | operator request 2026-11-21 | S |
| B | SR12-9 | Cardinality quarantine for football only | Done | — | operator request 2026-11-21 | S |
| B | SR12-10 | Lift a book's recovery by hand; quarantined books stand out | Done | — | operator request 2026-11-21 | S/M |
| B | SR12-11 | Build the review-candidate queue after the surebets are published | Done | — | operator request 2026-11-21 | S |
| B | REL1-10 | Remove files with no further use | Done | — | operator request 2026-11-21 | S |
| B | REL1-11 | Delete the roadmap archive and the records nothing reads | Done | REL1-10 | operator request 2026-11-21 | S |
| B | REL1-12 | Drop the duplicate Release workflow | Done | — | operator request 2026-11-21 | S |
| C | REL1-7 | Licence file and responsible-gambling notice | Not started | — | operator (legal wording) | S |
| C | SR12-2 | Two Betradar ids for one fixture | Not started | — | operator (trust rule) | S |
| C | SR12-3 | A football group's clock is not one book's clock | Not started | — | operator (trust rule) | S |
| C | SR12-4 | The learner's league-ambiguity rule follows its own comment | Not started | — | operator (evidence semantics) | S |
| C | SR12-5 | The learner may use a rule-proven slot as its "exact" slot | Not started | — | operator (evidence semantics) | S |
| C | N2-4 | Seven-day local opportunity baseline and drift gates | Deferred | — | operator | — |
| C | P1-6 | 24-hour soak and resource budget | Waived | — | operator | — |

Dependencies already `Done` (UX2-1, UX2-9, SR12-1) are left out of the
`Depends` column; the row headers below still name them.

## Band B — open rows

### M10-18 Correctness pass over the codebase

Status: Done · Band B · Gate: — (operator request 2026-11-20: "go over
the whole codebase, look for things that are incorrect and fix them") ·
Depends: — · Size: M
Files: only what a finding touches. The certainty gate, pricing rules, the
guards, evidence semantics and anything else in band C are read but not
changed; a finding there is written under this row for the operator.

**Why.** The operator asked for a pass that finds and fixes incorrect code,
docs and comments across the repository.

**Steps.** 1. Run Verify for a baseline. 2. Read the code for defects (extra
`ruff` rule families and `mypy --check-untyped-defs` as a first sieve, then
the pricing, matching, scraper, server and frontend code by hand). 3. Fix each
confirmed defect with a test that fails before the fix. 4. List what was found
and left alone, with the reason.

**Fixed (each test failed before its fix):**
1. `scrapers/registry.py`: `del SCRAPERS[book]` raised `KeyError` for a
   declared book and `clear()` stopped at the first key, so both were silent
   no-ops (9 books before and after `clear()`). The documented seeded-dashboard
   recipe ("call `api.SCRAPERS.clear()`") depends on it. `del`/`clear()` now
   take a declared book out of the scan's view, setting the key puts it back,
   and `declared` is unchanged. Tests: `tests/test_adapter_declarations.py`.
2. `server/auth.py` `resolve_api_key`: an `X-API-Key` header byte above 0x7f
   made `hmac.compare_digest` raise `TypeError` (non-ASCII `str`), so the
   request answered 500 and never reached the failed-attempt budget. It now
   compares bytes: 401, then 429. Test: `tests/test_auth_limits.py`.
3. `scrapers/common.py` `parse_local_dt`: an offset without a colon
   (`+0200`) was not seen as an offset, so the kickoff was converted to UTC and
   shifted again as Sarajevo time (16:45 instead of 18:45). The ISO parser now
   decides. Latent: no captured SportPlus payload has that shape. Test:
   `tests/test_scraper_common.py`.
4. Seven hand-written aware→naive conversions (`server/feed_views.py` ×3,
   `scrapers/common.py` ×4) now call `naive_utc()`, as `AGENTS.md` requires.
   Same results; covered by the existing parser and feed-view tests.
5. Wrong docstrings: `engine.ah_labels.parse_ah_label` returns the backed
   side's own line, not the home line; `scrapers/registry.py` said "ten
   scraper modules" (nine).

**Operator decision (2026-11-20):** "i apprve you to do the changes that you
left for me to decide" — the six items below are approved; see "Follow-up
fixes" after them for what was done.

**Found and first left alone (band C or no defect worth a change):**
- `ArbitrageEngine.evaluate_market` without pinned labels and
  `_check_cross_market_dc` do not filter by settlement the way `_check_market`
  does. Today every 1X2/DC market is regulation-only, so nothing mixes; a
  pricing rule, so for the operator.
- `_find_surebets` counts a leg with no `fetched_at` as age 0 (fresh). Every
  adapter sets it today; a guard change, so for the operator.
- `TeamNormalizer.normalize_team(league_scope=…)` ignores `league_scope`
  (matching; the gate decides identity anyway).
- `frontend/js/app.js` `outcomeReturns` reads an empty or missing line as 0
  where the Python mirror falls back to the canonical line. Every line-market
  label carries its line, and "display rows touch no price".
- `config/settings.py` does not strip `API_KEY`, so a trailing newline from
  an env file makes the key unusable; what counts as the key is an auth
  decision.
- `engine.parser_contracts.stale_contracts` uses the local `date.today()`;
  at most one day off near midnight for an age-in-days check.

**Follow-up fixes (approved 2026-11-20; tests failed before each fix):**
6. Settlement: `_check_cross_market_dc` and the unpinned DC and fixed-label
   branches of `evaluate_market` keep the settlement most books agree on
   (`_group_settlement`), as `_check_market` does. Tests:
   `tests/test_arbitrage.py` (an overtime DC leg paired with a regulation
   "1"; an unpinned verify picked the overtime book's 3.20).
7. Missing `fetched_at`: **not changed.** Making it stale in the engine failed
   39 tests whose fixtures build listings without a fetch time, and it cannot
   happen in production: all nine adapters set `fetched_at`, and `run_scan`
   and `/api/verify` stamp a missing one from the scan clock. A comment at the
   check now says so.
8. `normalize_team(league_scope=…)`: the parameter is removed (and the
   matcher's two arguments). `config/team_mappings.json` has no league to
   scope by; behaviour is unchanged.
9. `outcomeReturns` in `frontend/js/app.js` reads an empty, missing or
   non-finite line as no line and takes a bare "1"/"2" at the canonical line,
   as `engine.pricing_invariant.outcome_returns` does. Test:
   `tests/test_settlement_returns.py` (five cases; the slip returned 3 values
   where Python returned 7).
10. `API_KEY` is stripped of surrounding whitespace; its comment now says
    every `/api` route but health needs it. Test: `tests/test_api_auth.py`.
11. `stale_contracts` counts age from the UTC date (`utcnow().date()`); the
    test clock freezer patches `utcnow`. Test: `tests/test_parser_contracts.py`.

**Acceptance.**
- [x] Each behaviour fix (1–3) has a test that failed before it (500 ≠ 401,
  16:45 ≠ 18:45, `KeyError: 'mbet'`); 4 and 5 change no behaviour.
- [x] Verify passes; the suite passes in both ledger modes (2,826 passed,
  12 skipped; after the follow-ups 2,831 passed, 12 skipped in each mode).
- [x] Findings not fixed are listed here with the reason.

### M10-19 Audit findings (2026-11-20 whole-repo audit)

Status: Done · Band B · Gate: — (operator pick 2026-11-20: "start
working on the roadmap starting from M10-20 and for every complete task
create a commit and continue to the next", confirmed through the
OpenChamber choice "The audit findings first" — **all items**, in the
audit's severity order: 1, 2, then 3, 4, 5, 10, 11, 12, then 7, 8, 9;
one commit per item; then the M12 rows) · Depends: — · Size: M
Files: only what an item names, plus its test. No item changes the certainty
gate, pricing, a guard or evidence semantics.

**Why.** A read-only audit of the whole repository (load assumed: one
operator, one server process on loopback, scans every few minutes, a few bets
a day) found twelve defects. Each has a concrete case; the measured ones were
run in a scratch directory, not on the operator's stores. Nothing was changed.

**Items (numbers are the audit's; fix only what the operator names):**

*Must fix — wrong money numbers on screen*
1. **Bankroll depends on the window** (`server/bets.py:251-298`).
   `bankroll = bankroll_start + profit` uses only the selected window's
   profit. Measured: one +100 bet from September → bankroll `1000.0` in the
   30-day view, `1100.0` in the 365-day view. Fix: bankroll from all settled
   bets (`SELECT COALESCE(SUM(profit),0) FROM bets WHERE status='settled'`);
   staked/ROI/CLV keep the window. Test: two windows, one bankroll.
2. **Summary and CSV stop at 1,000 bets** (`server/bets.py:96, 252, 341`).
   `summary()` and `export_csv()` read through `list_bets(limit=1000)`.
   Measured: 1,001 bets at +1 KM → `profit` `1000.0`. Fix: an uncapped
   internal read for both; the 1,000 cap stays on `GET /api/bets`. Test:
   1,001 bets → profit 1001.0 and 1,001 CSV bet ids.

*Should fix*
3. **A malformed key file opens the API and loses key records**
   (`server/auth.py:81-106`). `_load` returns "no keys" on a parse error, so
   with `API_KEY` empty every request gets every scope (measured with a
   one-character typo: `has_any_keys()` → `False`). The next `create` then
   writes only the new key, dropping every record and the audit log. `_save`
   has no `fsync`. Fix: an existing-but-unreadable file counts as "has keys"
   (deny) and `create`/`revoke`/`audit` refuse to write; `_save` uses
   `atomic_write_json`. `tests/test_auth_keys.py::test_a_corrupt_key_store_with_the_env_key_still_fails_closed`
   pins today's open fallback and `docs/AUTH.md` describes it: update both.
4. **A failed alert is suppressed for the dedupe window**
   (`server/alerts.py:555, 569-597`). The signature is recorded before
   delivery; when all `ALERT_RETRY_ATTEMPTS` fail, the same surebet on the
   next scans is "suppressed" for `ALERT_DEDUPE_MINUTES` (60). Fix: on the
   final failure `self._dedupe.pop(alert.signature, None)` under the lock.
   Test: failing transport, then a working one → the second notify is queued.
5. **The bet archive writes a full copy every day**
   (`server/maintenance.py:280`). Each daily run writes
   `cache/archives/bets-<date>.json` holding every settled bet older than 365
   days; old files are never removed and no budget counts the folder. Fix:
   one fixed name (`bets-archive.json`), already a full superset per run;
   update `docs/STORAGE.md`. Test: two runs on two days → one file.
6. **`AGENTS.md` states a wrong import rule** (`AGENTS.md:27`). "Imports run
   one way" is false: `engine/structural_drift.py`, `scrapers/retry.py`,
   `scrapers/browser_pool.py`, `scrapers/wire_schemas.py` and
   `scrapers/forensics.py` import `server.observability` (which has no
   project imports). Fix: say so in that sentence. **Done 2026-11-20**
   (operator: "fix that sentence and commit and push").
10. **Betole keeps requesting after a batch fails**
    (`scrapers/betole.py:272-280`). `asyncio.gather(..., return_exceptions=True)`
    waits for every batch (40 events each, 8 at a time; 1,194 football
    listings in the last cache = 30 batches) before raising, so a blocked
    first batch still sends ~29 more, each with retries. AGENTS.md: reliability
    changes never increase traffic; `fetch_pages` already cancels siblings.
    Fix: the `fetch_pages` pattern (tasks, `gather` without
    `return_exceptions`, cancel the rest and re-raise). Test: a fake client
    whose first batch raises → no later batch is sent.
11. **The link checker can leave Chromium running**
    (`server/deeplink_verifier.py:563-569`). `context.close()`,
    `browser.close()` and `playwright.stop()` share one `try`; if the first
    raises ("Target closed" after a page crash), the browser and the driver
    are never stopped and the error is swallowed. Fix: guard each close on
    its own, as `scrapers.base.launch_browser` does. Test: a fake context
    whose `close` raises → `browser.close` and `playwright.stop` still run.
12. **`scripts/sweep_links.py` writes the server's file directly**
    (`scripts/sweep_links.py:155-181`). It read-modify-writes
    `cache/link_sweeps.json`, which `POST /api/link-sweeps` also rewrites, so
    concurrent writes lose a report; it also carries its own temp-file writer
    without `fsync`. Fix: post the report to `/api/link-sweeps` (the script
    already has the URL and key) and delete `append_report` (~25 lines).

*Nice to have*
7. **One time expression copied five times**
   (`scrapers/admiralbet.py:219`, `wwin.py:284`, `premier_kladionica.py:256`,
   `mbet.py:587`, `mdshop.py:106`). Fix: one `aware_utc(scan_time)` next to
   `naive_utc` in `engine/timeutil.py`.
8. **Hand-written `datetime.now(UTC)` age branches**
   (`server/api.py:3667-3672`, `server/api.py:4097-4100`,
   `engine/arbitrage.py:548-551`). Fix: `utcnow() - naive_utc(dt)`; ~6 lines
   fewer and the clock can be frozen in a test.
9. **Stale docstring** (`server/api.py:4186`): says `HOST` defaults to
   `0.0.0.0`; it is `127.0.0.1` (`config/settings.py:344`).

**Checked and not findings.** Gate group rules, matcher, normalizer (fuzzy
team fallback never confirms identity alone; ~0.05 ms per unknown name over
118 mappings), browser pool, wire schemas, adapter error handling, frontend
escaping/`safeUrl`/key storage. MDShop/Admiralbet showed exactly 600 football
listings, but recorded MDShop totals of 919 and 845 rule out a cap.
Mozzartbet's 100-page cap (~1,500 listings) ends silently but the highest
measured count is 876. Not read: per-book deep-link logic, every adapter's
market parsers, report-only scripts. No scan or probe was run.

**Acceptance.**
- [x] Every item the operator picks has a test that fails before its fix
  (items 6, 7, 8, 9 change no behaviour). Measured fails first: item 1
  `1000.0 == 1006.0`, item 2 `1000 == 1001`, item 3 `ImportError: KeyStoreError`
  (then `has_any_keys()` False), item 4 the second `notify` returned False,
  item 5 two dated files, item 10 30 requested batches, item 11
  `browser.closed is False`, item 12 `ImportError: save_report`.
- [x] Verify passes; the suite passes in both ledger modes (2,842 passed,
  12 skipped clean; 2,842 passed, 12 skipped populated).
- [x] Items not picked stay listed here. (None left: the operator picked all.)

**Done (2026-11-20, one commit per item).** Items 1–5, 10–12 each landed
with its failing test first; 7–9 are behaviour-identical refactors covered by
the existing tests plus `tests/test_clock.py::aware_utc`. Files touched
beyond each item's own names: `server/api.py` (item 3 — the two `/keys`
routes map the new `KeyStoreError` to 503, the `bet`-store precedent;
item 8 — the two age branches the item names) and `server/leg_link_check.py`
(item 11 — the identical shared-`try` close, same defect class, found while
fixing). Commits: 7158a5c, ac09868, ea882bd, d0f3c2d, 8a10665, 7e0fd75,
f11f0f6, c7ea71d, 2379a95, 847530a, 76a7779.

### M12 — Things the program could not do before (2026-11-17 plan, band B)

Four rows that add a capability rather than polish one, and one release row.
Each is decided by the planner under the 2026-11-16 delegation and carries
its decision line; none changes the certainty gate, pricing, a guard or what
is scraped. Three of them touch `server/`; read `AGENTS.md` → "Shared
building blocks" first (`json_store`, `sqlite_store`, `timeutil`).

### M12-1 First seen: how long each surebet has existed

Status: Done · Band B · Gate: — (planner decision) · Depends: UX2-1 ·
Size: M
Files: `models/schemas.py`, `engine/opportunity_metrics.py`, `server/api.py`,
`frontend/index.html`, `frontend/js/app.js`, `frontend/js/i18n.js`,
`frontend/css/style.css`, `tests/test_first_seen.py` (new),
`tests/test_opportunity_metrics.py`, `tests/test_frontend_first_seen.py`
(new), `tests/test_frontend_prefs.py`, `CHANGELOG.md`.
Also touched: `tests/test_frontend_reach.py` — its node driver lifts
`buildSurebetRow` with stubbed callees, so the new `firstSeenInfo` /
`freshnessAgeText` stubs were needed to keep it running (two lines, no
assertion changed).

**Why.** A served surebet carries `found_at` — the time of *this* scan — and
nothing about earlier scans. The operator cannot tell a crossing that
appeared two minutes ago (act now, it will move) from one that has sat for a
day (no hurry; and worth a second look at why nobody has corrected it). The
server half-knows: `cache/opportunity_metrics.json` holds, per board, when it
first crossed, and on 2026-11-17 03:46 UTC the prematch distribution was
**p50 94,517 s (26.3 h) over 77 samples**. But that store is keyed by board
(`event|market|line|period|settlement`), and a planning-session attempt to
rebuild the key from the 14 served surebets matched only **9 of 14**: a
double-chance board keys its line as the excluded outcome (`…|double_chance|1|…`)
and an over/under board keys an empty line while the stake says `3.5`. So
this row does **not** join on the board key; it keeps its own small record
keyed by the surebet's stable id (M10-1: a hash of event, market and the
sorted legs' book and outcome; prices never enter it).

**Decision (planner Fable, 2026-11-17, delegated by operator 2026-11-16):**
build it, keyed by surebet id. *Risk:* low — one optional display field on
the served surebet; no pricing, gate or guard reads it. A surebet whose legs
move to another book gets a new id and reads as new, which is true for the
operator (it is a different bet). *Rollback:* remove the field and the stamp
call; an old cache without the field loads as before.

**Design.**
- `models/schemas.py`, `Surebet`: `first_seen_at: datetime | None = None`
  after `found_at`.
- `engine/opportunity_metrics.py`, after `update_lifetimes`, one pure
  function:

  ```python
  def update_first_seen(
      tracked: dict[str, dict[str, Any]],
      ids: Iterable[str],
      now: datetime,
      *,
      max_missed: int = 1,
  ) -> dict[str, dict[str, Any]]:
      """Remember when each served surebet id was first seen (M12-1).

      An id that is present keeps its first time. An id that is absent is
      kept for `max_missed` scans — one failed book must not make every
      surebet that used it look new — and then forgotten, so the store is
      never larger than a few scans' worth of surebets.
      """
      now_iso = now.isoformat()
      present = set(ids)
      for surebet_id in present:
          record = tracked.get(surebet_id)
          if record is None:
              tracked[surebet_id] = {"first": now_iso, "missed": 0}
          else:
              record["missed"] = 0
      for surebet_id in [key for key in tracked if key not in present]:
          tracked[surebet_id]["missed"] = int(tracked[surebet_id].get("missed", 0)) + 1
          if tracked[surebet_id]["missed"] > max_missed:
              del tracked[surebet_id]
      return tracked
  ```
- `server/api.py`:
  - `_first_seen: dict[str, dict[str, dict]] = {"prematch": {}, "live": {}}`
    on the line after `_crossing_lifetimes`.
  - `_stamp_first_seen(mode, surebets, now)`: calls `update_first_seen` on
    `_first_seen.setdefault(mode, {})` with the surebets' ids, then sets
    `surebet.first_seen_at = datetime.fromisoformat(record["first"])` for
    each; a record it cannot parse leaves the field `None`.
  - Call it in `_finalize_stage` on the line after the
    `await _opportunity_stage(…)` call and before `_publish_caches_stage`
    (which serialises and persists), with `product.surebets` and
    `product.scan_finished_at`.
  - Persist it in the file the lifetimes already use: add
    `"first_seen": _first_seen` to the payload in `_save_opportunity_metrics`
    and restore it in `_load_opportunity_metrics` with the same shape checks
    the `lifetimes` block uses (a dict per mode, string keys, dict values;
    anything else → empty). Add `_first_seen` to that function's `global`
    line.
- Frontend:
  - Pure, next to `kickoffPhase`:

    ```js
    // M12-1: how long the scanner has seen this surebet. "new" = first seen
    // by the scan that produced it. No time on record → say nothing.
    function firstSeenInfo(firstSeenIso, foundAtIso) {
        const first = firstSeenIso ? parseKickoff(firstSeenIso) : null;
        const found = foundAtIso ? parseKickoff(foundAtIso) : null;
        if (!first || isNaN(first) || !found || isNaN(found)) return null;
        const seconds = Math.max(0, (found.getTime() - first.getTime()) / 1000);
        return { isNew: seconds < 1, seconds };
    }
    ```
  - `buildSurebetRow`: `const seen = firstSeenInfo(sb.first_seen_at, sb.found_at);`
    then inside `.row-meta`, after the kickoff span,
    `seen ? <span class="row-seen${seen.isNew ? ' row-seen-new' : ''}">…</span> : ''`
    with the text `tr('new')` or
    `tr('seen for {age}', { age: freshnessAgeText(seen.seconds) })`.
  - `renderSlip`: under the kickoff line of `.slip-title`, when `seen` is
    not null and not new:
    `<p>${escapeHtml(tr('First seen {when}', { when: parseKickoff(sb.first_seen_at).toLocaleString() }))}</p>`.
  - Sort: `<option value="newest" data-i18n="Newest first">Newest first</option>`
    in `#filter-sort`; in `applyFilters`' sort, `newest` orders by
    `first_seen_at` descending (missing last), ties by profit; add
    `'newest'` to `PREF_SORTS`.
  - CSS: `.row-seen` like `.row-reach` with `var(--muted)`;
    `.row-seen-new` with `var(--accent)`.

**i18n.** `"new": "novo"`, `"seen for {age}": "viđeno {age}"`,
`"First seen {when}": "Prvi put viđeno {when}"`,
`"Newest first": "Najnovije prvo"`.

**Steps.**
1. Before any change: `tests/test_opportunity_metrics.py`
   `tests/test_scan_identity.py` `tests/test_scan_timing.py`
   `tests/test_near_misses.py` `tests/test_surebet_identity.py` and the UX2
   baseline block all pass.
2. `tests/test_opportunity_metrics.py`: the pure-function tests below; see
   them fail; add `update_first_seen`.
3. `tests/test_first_seen.py`: the server tests; see them fail; add the
   field, the state, `_stamp_first_seen`, the call, save and load.
4. `tests/test_frontend_first_seen.py`; see it fail; add the frontend half.
5. `CHANGELOG.md`: "Each surebet says how long the scanner has seen it
   ('new' or 'seen for 26h 15m'), and the list can sort newest first
   (M12-1)."
6. Close-out block. This row touches `engine/`: also run the populated-ledger
   suite and the cold replay (expect exit 0, `false_merges: 0`).
7. One real prematch scan, then a second one (`AGENTS.md` → "Running a real
   scan"); paste from `/api/results`: how many surebets of the second scan
   have `first_seen_at` earlier than `found_at`, and how many are new.

**Tests.**
- `tests/test_opportunity_metrics.py`:
  `test_first_seen_keeps_the_first_time` (same id over two calls → the first
  `now`); `test_a_new_id_starts_now`;
  `test_one_missed_scan_is_forgiven` (present, absent, present → still the
  first time); `test_two_missed_scans_forget_the_id` (present, absent,
  absent → gone; present again → a new first time);
  `test_the_store_holds_only_recent_ids` (100 ids, then two scans without
  them → empty).
- `tests/test_first_seen.py` (use the conftest fixtures; never the real
  `cache/`): `test_stamp_sets_the_field_on_every_surebet`;
  `test_a_second_scan_keeps_the_first_time`;
  `test_modes_do_not_share_a_record` (same id in prematch and live);
  `test_the_record_survives_save_and_load` (`_save_opportunity_metrics` →
  reset the module state → `_load_opportunity_metrics`);
  `test_a_corrupt_record_loads_as_empty` (`"first_seen": [1, 2]` in the
  file); `test_an_old_cached_surebet_without_the_field_still_validates`.
- `tests/test_frontend_first_seen.py`: `firstSeenInfo` — equal times → new;
  26 h apart → not new, 93,600 s; missing or unparseable → `null`; the row
  source uses `escapeHtml(tr('new'))`; `newest` is in `PREF_SORTS`.
  Deviation, noted: the shipped row wraps both labels in one
  `escapeHtml(seen.isNew ? tr('new') : tr('seen for {age}', …))` call instead
  of two; the test pins that exact expression, so the "new" text is still
  escaped and the pin is stronger, not weaker.
- `tests/test_scan_identity.py` passes **unchanged** (both hashes).

**Acceptance.**
- [x] All tests above pass; `tests/test_scan_identity.py` untouched and green.
- [x] `grep -n "first_seen" engine/arbitrage.py engine/certainty.py engine/matcher.py`
      → no output (pasted): nothing that prices or pairs reads the field.
      Measured: `grep-exit=1 (1 = no output)`.
- [x] Two real scans measured and pasted (step 7), or the scan error pasted
      and the box left unticked. Measured 2026-11-20: scan 1 (19:57:48 UTC)
      10,928 matches, 1,835 groups, 4 surebets, 0 errors; scan 2
      (20:00:50 UTC) 6 surebets — **4 with `first_seen_at` earlier than
      `found_at`** (all four stamped by scan 1 at 19:57:42, age 3.1 min in a
      fresh process, so the persisted store survived the restart) and
      **2 new**.
- [x] Close-out block, populated-ledger suite and cold replay pasted, 0
      failed, `false_merges: 0`. Clean ledger **2,860 passed, 12 skipped in
      156.06s**; populated **2,860 passed, 12 skipped in 160.79s**; ruff
      clean; mypy 326 files; three `--check` exit 0; cold replay exit 0,
      `false_merges: 0`, `pairs_unresolved: 0`; frontend not skipped
      (Node v22.23.4); `JSON.stringify` count 7 before and after.

**Do not.** Join on `board_key` or change `update_lifetimes`; let the alert
dedupe, the price guard or any filter read `first_seen_at`; write a new file
in `cache/`; call a long-lived surebet "safe" or "suspicious" anywhere — the
dashboard states the age and nothing else; change `surebet_identity`.

### M12-2 Cancel a mis-logged bet, reopen a wrongly settled one

Status: Done (2026-11-20) · Band B · Gate: — (planner decision) · Depends: — ·
Size: S/M
Files: `server/bets.py`, `server/api.py`, `frontend/js/app.js`,
`frontend/js/i18n.js`, `tests/test_bet_log.py`, `tests/test_frontend_bets.py`,
`docs/BET_LOG.md`, `docs/OPERATOR_GUIDE.md`, `CHANGELOG.md`.

**Why.** The bet log's routes are create, list, summary, export, settle and
closing (`grep -nE '@router\.(get|post)\("/bets' server/api.py`). A bet
logged by mistake — the wrong slip, a double click, a leg that the book then
refused — stays `open` for ever: it sits in "Open stake per bookmaker"
(UX1-4), is offered to every closing-line capture, and after UX2-7 marks its
surebet as logged. A leg settled with the wrong result (won instead of void)
cannot be corrected either, so one slip of the finger falsifies the profit,
the ROI and the bankroll of every window that contains it. The operator's
only fix today is to edit SQLite by hand.

**Decision (planner Fable, 2026-11-17, delegated by operator 2026-11-16):**
add *cancel* and *reopen*; never delete. *Risk:* medium-low — the operator
can change their own manual record, which is the point; nothing is removed
from the database, each change stamps its time in the payload, and no
scanner path reads a cancelled bet. *Rollback:* remove the two routes and
buttons; a row already `cancelled` stays excluded because `summary()` counts
`settled` rows only and the open list selects `status = 'open'`.

**Design.**
- `server/bets.py`, two methods after `settle`, each inside one
  `with self._connect() as connection:` like `settle`:
  - `cancel(bet_id) -> dict | None | Literal[False]`: `None` when the id is
    unknown; `False` when the row's status is not `open`; otherwise set
    `status = "cancelled"`, `cancelled_at = iso_now()`, keep everything else,
    and `UPDATE bets SET status='cancelled', payload=? WHERE id=? AND status='open'`.
  - `reopen(bet_id)`: same return convention; allowed from `settled` and
    `cancelled`. It sets `status = "open"`, `settled_at = None`,
    `profit = None`, removes the payload keys `staked`, `payout` and
    `cancelled_at`, removes `result` from every leg, appends
    `iso_now()` to a payload list `reopened_at`, keeps every closing price,
    and `UPDATE bets SET status='open', settled_at=NULL, profit=NULL, payload=? WHERE id=?`.
  - `summary()`: the loop that collects legs for CLV and closing capture
    (`for bet in bets:`) skips a bet whose status is `cancelled`; add
    `"cancelled_bets"` to the returned dict. `bets` (the count) stays the
    number of rows that are not cancelled.
  - `export_csv` needs no change (it writes the status as it is); assert it.
- `server/api.py`, after `settle_bet`, two routes with the same dependency
  (`Depends(_require_scope("scan"))`):
  `POST /bets/{bet_id}/cancel` and `POST /bets/{bet_id}/reopen` — `404`
  "Bet not found" for `None`, `409` "Only an open bet can be cancelled" /
  "Only a settled or cancelled bet can be reopened" for `False`, else the
  payload.
- Frontend:
  - `betRowHtml`: the status cell uses `tr(bet.status)` for the three known
    states (`open`, `settled`, `cancelled`) and the raw escaped value
    otherwise.
  - `betLegsHtml`: an open bet's action cell gains, after **Settle bet**,
    `<button type="button" class="link-btn" data-action="cancel-bet" data-bet-id="…">` + `tr('Cancel bet')`;
    a settled or cancelled bet gains
    `<button type="button" class="link-btn" data-action="reopen-bet" data-bet-id="…">` + `tr('Reopen')`.
    A cancelled bet shows its legs like a settled one, without results.
  - `changeBetState(betId, verb)`: `window.confirm(tr(…))` first (the
    pattern of `shutdownServer`), then
    `apiFetch(`/api/bets/${encodeURIComponent(betId)}/${verb}`, { method: 'POST' })`,
    a toast for the outcome, then `loadBets()`. Two action cases.
  - `openExposure` already counts `open` bets only — pin it with a test.
- Docs: two rows in the endpoint table of `docs/BET_LOG.md` and a short
  "Correcting the log" paragraph; one bullet under "Log and settle" in
  `docs/OPERATOR_GUIDE.md`.

**i18n.** `"cancelled": "otkazana"`, `"Cancel bet": "Otkaži opkladu"`,
`"Reopen": "Ponovo otvori"`,
`"Cancel this logged bet? It stays in the log as cancelled and is left out of every total.": "Otkazati ovu zabilježenu opkladu? Ostaje u dnevniku kao otkazana i ne ulazi ni u jedan zbir."`,
`"Reopen this bet? Its results and profit are cleared so you can settle it again.": "Ponovo otvoriti ovu opkladu? Ishodi i profit se brišu da je možete ponovo obračunati."`,
`"Bet cancelled.": "Opklada otkazana."`, `"Bet reopened.": "Opklada ponovo otvorena."`,
`"Could not change the bet: {error}": "Opklada se nije mogla promijeniti: {error}"`.

**Steps.**
1. `tests/test_bet_log.py` `tests/test_frontend_bets.py`
   `tests/test_api_auth.py` `tests/test_frontend_review.py` pass before any
   change.
2. Store tests first (fail), then `cancel`, `reopen`, `summary`.
3. Route tests (fail), then the two routes.
4. Frontend tests (fail), then the buttons, `changeBetState`, i18n.
5. Docs and `CHANGELOG.md`: "The Bets tab can cancel a bet logged by mistake
   and reopen a settled one to correct a result; nothing is deleted
   (M12-2)."
6. Close-out block.

**Tests.**
- `tests/test_bet_log.py`: `test_cancel_marks_an_open_bet`;
  `test_cancel_refuses_a_settled_bet` (`False`, row unchanged);
  `test_cancel_unknown_is_none`;
  `test_a_cancelled_bet_is_in_no_total` (one settled +45.00, one cancelled
  with a closing price → `profit 45.0`, `staked` of the settled one only,
  `clv_legs` without the cancelled leg, `cancelled_bets 1`);
  `test_a_cancelled_bet_is_not_offered_for_closing_capture`
  (`list_open_bets` omits it);
  `test_reopen_clears_results_and_profit` (settle 100 @ 1.90 won, reopen →
  `status open`, `profit None`, no leg `result`, closing odds kept,
  `reopened_at` has one entry; settle again as void → profit 0.0);
  `test_reopen_refuses_an_open_bet`; `test_the_csv_shows_cancelled`;
  route tests for 200 / 404 / 409 on both routes and
  `test_the_new_routes_need_the_key` (copy the nearest auth test for
  `/bets/{id}/settle`).
- `tests/test_frontend_bets.py`: an open bet's HTML has `cancel-bet` and no
  `reopen-bet`; a settled one the reverse; a cancelled one shows
  `tr('cancelled')` and `reopen-bet`;
  `test_exposure_ignores_a_cancelled_bet`; the source of `changeBetState`
  calls `window.confirm` before `apiFetch`.

**Acceptance.**
- [x] All tests above pass; the existing bet-log tests pass unchanged.
      `pytest -q tests/test_bet_log.py tests/test_frontend_bets.py` →
      51 + 32 passed; full suite `pytest -o addopts="" -rs` →
      **2,878 passed, 12 skipped in 153.01s** (baseline 2,860 + 18 new).
- [x] `grep -n "DELETE FROM bets" server/bets.py` shows no new line (paste
      the before and after count).
      `git show HEAD:server/bets.py | grep -c` → **0** before; after the row
      → **0**.
- [x] `docs/BET_LOG.md` lists both routes (endpoint table) and gained
      "Correcting the log".
- [x] Close-out block pasted, 0 failed: pytest **2,878 passed, 12 skipped**;
      ruff "All checks passed!"; mypy "Success: no issues found in 326
      source files"; the three `--check` exit 0; UX2 baseline block 0 failed
      (no node skips), and the live Chromium axe audit ran too
      (`BH_ARB_TEST_BROWSER=1`, 11 passed). The row touches no `engine/`
      module, so no populated-ledger or cold-replay run was required.

**Notes.** Two deviations, both within the design's contract:
`changeBetState` also calls `refreshLoggedBets()` after `loadBets()` — the
row's Why names the logged mark, and a cancelled bet must stop marking its
surebet as logged (settleBet's own pattern); and the store tests gained
`test_reopen_allows_a_cancelled_bet` to pin the design's cancelled → reopen
half, which the named tests only exercised through the frontend button.

**Do not.** Delete a row; edit a bet's stakes, odds or legs in place (cancel
and log again); let a route change a bet without the key guard; settle or
cancel anything automatically; touch `leg_payout`.

### M12-3 Alerts in Settings: what is configured, counters, "Send test alert"

Status: Done (2026-11-20) · Band B · Gate: — (planner decision) ·
Depends: — · Size: S
Files: `server/api.py`, `frontend/index.html`, `frontend/js/app.js`,
`frontend/js/i18n.js`, `tests/test_alerts.py`,
`tests/test_frontend_alert_settings.py` (new), `docs/ALERTING.md`,
`CHANGELOG.md`.

**Why.** The server can send a Telegram message or a webhook when a surebet
clears `ALERT_MIN_PROFIT_PERCENT`, a feed goes stale or a book is
quarantined (`docs/ALERTING.md`). It is configured in `.env` and nowhere
else, and the only way to find out whether it works is to wait for a real
3 % surebet — or to `curl /api/health | grep alerts`. `/api/health` already
returns `alerts` (`enabled`, `transports`, `min_profit_percent`, `sent`,
`failed`, `suppressed`, `pending`); the dashboard reads none of it. A
mistyped chat id fails silently for days.

**Decision (planner Fable, 2026-11-17, delegated by operator 2026-11-16):**
show the state and add a test button. *Risk:* low — the test sends one
message to the channel the operator configured themselves, only when they
press the button, through the existing worker (no new transport, no secret
in any response). *Rollback:* remove the route and the section.

**Design.**
- `server/api.py`, one route near the other operator routes:

  ```python
  @router.post("/alerts/test")
  async def send_test_alert(
      _auth: None = Depends(_require_scope("scan")),
  ) -> dict[str, Any]:
      """Queue one test message on the configured alert transports (M12-3)."""
      snapshot = alert_manager.snapshot()
      if not snapshot["enabled"]:
          raise HTTPException(status_code=409, detail="No alert transport is configured")
      minute = iso_seconds()[:16]
      queued = alert_manager.notify(
          Alert(
              kind="test",
              signature=f"test:{minute}",
              title="BH_Arb test alert",
              body="Sent from Settings → Alerts. If you can read this, alerts reach you.",
          )
      )
      return {"queued": queued, "transports": snapshot["transports"]}
  ```
  The signature changes once a minute, so the manager's own dedupe allows
  one test per minute and suppresses the rest (`queued: false`). Import
  `Alert` from `server.alerts` if `grep -n "^from server.alerts\|^from .alerts" server/api.py`
  shows it is not imported; `iso_seconds` comes from `server.timeutil`
  (check `grep -n "def iso_seconds" -A 6 server/timeutil.py` — if it takes an
  argument or returns no minute at index 16, build the minute with
  `utcnow().strftime("%Y-%m-%dT%H:%M")` instead).
- `index.html`: a new drawer section after "Scanning":

  ```html
  <section class="drawer-section">
      <h3 data-i18n="Alerts">Alerts</h3>
      <p class="hint" id="alerts-status"></p>
      <button class="btn btn-secondary btn-small" id="alerts-test-btn" data-action="send-test-alert" data-i18n="Send test alert" hidden>Send test alert</button>
  </section>
  ```
- `app.js`, pure, next to `serverScheduleText` (or `stageLine`):

  ```js
  // M12-3: what the server's alert channel is doing, in one sentence.
  function alertsStatusText(alerts) {
      if (!alerts || !alerts.enabled) {
          return tr('No alert channel is set up, so alerts reach you only in this open page. For Telegram, set ALERT_TELEGRAM_BOT_TOKEN and ALERT_TELEGRAM_CHAT_ID in .env and restart (docs/ALERTING.md).');
      }
      return tr('Alerts go to {transports} for surebets from {min}%. Sent {sent}, failed {failed}.', {
          transports: (alerts.transports || []).join(', '),
          min: Number(alerts.min_profit_percent).toFixed(1),
          sent: Number(alerts.sent) || 0,
          failed: Number(alerts.failed) || 0,
      });
  }
  ```
  `loadHealth` writes it with `textContent` and shows the button only when
  `alerts.enabled`. `sendTestAlert()`: `apiFetch('/api/alerts/test', { method: 'POST' })`;
  on 200 with `queued` true →
  `showToast(tr('Test alert queued — check {transports}.', …))`; `queued`
  false → `tr('A test was sent less than a minute ago.')`; 409 → the
  not-set-up sentence; else `tr('Could not send the test alert: {error}', …)`.
- `docs/ALERTING.md`: add the button and the route to "Check it".

**i18n.** `"Alerts": "Obavještenja"`, `"Send test alert": "Pošalji probno obavještenje"`,
`"No alert channel is set up, so alerts reach you only in this open page. For Telegram, set ALERT_TELEGRAM_BOT_TOKEN and ALERT_TELEGRAM_CHAT_ID in .env and restart (docs/ALERTING.md).": "Nijedan kanal za obavještenja nije podešen, pa obavještenja stižu samo dok je ova stranica otvorena. Za Telegram postavite ALERT_TELEGRAM_BOT_TOKEN i ALERT_TELEGRAM_CHAT_ID u .env i pokrenite ponovo (docs/ALERTING.md)."`,
`"Alerts go to {transports} for surebets from {min}%. Sent {sent}, failed {failed}.": "Obavještenja idu na {transports} za sigurne dobitke od {min}%. Poslano {sent}, neuspjelo {failed}."`,
`"Test alert queued — check {transports}.": "Probno obavještenje je u redu — provjerite {transports}."`,
`"A test was sent less than a minute ago.": "Proba je poslana prije manje od minute."`,
`"Could not send the test alert: {error}": "Probno obavještenje nije poslano: {error}"`.

**Steps.**
1. `tests/test_alerts.py` `tests/test_api_auth.py`
   `tests/test_manage_endpoints.py` and the UX2 baseline block pass.
2. Route tests (fail) → the route.
3. Frontend tests (fail) → section, pure function, `loadHealth` lines,
   `sendTestAlert`, the action case, i18n.
4. `docs/ALERTING.md`, `CHANGELOG.md`: "Settings → Alerts shows where
   alerts go and how many were sent or failed, and can send a test message
   (M12-3)."
5. Close-out block.

**Tests.**
- `tests/test_alerts.py` (patch `api.alert_manager` with an `AlertManager`
  built on the file's fake transport, the way the existing tests build one):
  `test_the_test_route_queues_one_alert` (200, `queued` true, the fake
  transport received kind `test` after `wait_idle()`);
  `test_a_second_test_in_the_same_minute_is_suppressed`;
  `test_no_transport_answers_409`;
  `test_the_test_route_needs_the_key`;
  `test_the_response_has_no_secret` (the JSON has exactly the keys `queued`
  and `transports`).
- `tests/test_frontend_alert_settings.py`: `alertsStatusText(null)` and
  `({enabled: false})` → the not-set-up sentence; an enabled snapshot →
  contains the transport names, `3.0`, the sent and failed counts; the
  source writes `alerts-status` with `.textContent`; the button has
  `data-action="send-test-alert"` and `hidden` in `index.html`.

**Acceptance.**
- [x] All tests above pass. Route tests first failed on the missing route
      (404), frontend tests on the missing function/section; after the
      change `pytest tests/test_alerts.py tests/test_frontend_alert_settings.py
      tests/test_i18n_coverage.py tests/test_api_auth.py
      tests/test_manage_endpoints.py` → 60 passed; full suite
      `pytest -o addopts="" -rs` → **2,890 passed, 12 skipped in 151.76s**
      (baseline 2,878 + 12 new).
- [x] `grep -n "ALERT_TELEGRAM_BOT_TOKEN\|ALERT_WEBHOOK_URL" server/api.py`
      shows no new use (pasted): the command exits 1 — **no match**; the
      route reads only `alert_manager.snapshot()` / `.notify()`.
- [x] Close-out block pasted, 0 failed: pytest **2,890 passed, 12 skipped**;
      ruff "All checks passed!"; mypy "Success: no issues found in 327
      source files" (the new test file); the three `--check` exit 0;
      `git status --short config/generated cache` empty. UX2 baseline block
      0 failed, no node skips; the live Chromium axe audit also ran with
      the new drawer section (`BH_ARB_TEST_BROWSER=1`, 11 passed). No
      `engine/` module touched: no populated-ledger / cold-replay run
      required.

**Notes.** `iso_seconds` takes an argument, so per the design's own fallback
the route builds the minute with `utcnow().strftime("%Y-%m-%dT%H:%M")`. The
not-set-up sentence is one shared `NO_ALERTS_HELP` constant used by both
`alertsStatusText` and the 409 branch of `sendTestAlert` (the design wrote
it twice); the node driver extracts the const the way
`test_frontend_bets.py` extracts `SETTLE_RESULTS`.

**Do not.** Send a real Telegram or webhook message from a test or from the
executor's session (the fake transport only — the operator presses the
button); expose a URL, token or chat id; make alert settings editable from
the dashboard; bypass the dedupe; change `ALERT_*` defaults.

### M12-4 Odds comparison for one verified match

Status: Done (2026-11-20) · Band B · Gate: — (planner decision) ·
Depends: — · Size: M
Files: `server/feed_views.py`, `server/api.py`, `frontend/js/app.js`,
`frontend/js/i18n.js`, `frontend/css/style.css`,
`tests/test_group_odds.py` (new), `tests/test_frontend_evidence.py`,
`docs/OPERATOR_GUIDE.md`, `CHANGELOG.md`.

**Why.** One prematch scan reads every book's prices for about 1,200 matches
it can prove are the same event — 1,198 verified groups on 2026-11-17, 285
of them listed by all nine books — and the dashboard shows prices for the 14
that cross. For the other 1,184 the operator, who has just paid 940 requests
for the data, opens nine websites to see who pays best on a match they want
to bet anyway. The Evidence tab already lists every group with its books
and can search by team; its detail view shows `num_markets` per book and no
odds.

**Decision (planner Fable, 2026-11-17, delegated by operator 2026-11-16):**
add a read-only odds table to the Evidence detail, for `verified` groups
only. *Risk:* medium — a price shown on the wrong side would mislead, so the
row reuses the one flip function and drops any listing whose orientation it
cannot prove; the table carries no margin, no stake and no link, so it
cannot be read as a surebet the pricing guards did not check. *Rollback:*
remove the route and the table; nothing else reads them.

**Measured before planning (2026-11-17, stdlib script over
`cache/last_scan.json`).** Each of the 6,950 group members was looked up in
the cached listings by `(bookmaker, event_id)`: **6,950 found exactly once**;
comparing the listing's raw team names with the group row's
`home_team_raw` / `away_team_raw`: **6,941 same order, 9 reversed, 0
neither**. Cached listings are in the *book's* order (`is_swapped` is false
on all 7,847); the group row is in the *group's* order. So orientation can
be decided from the names alone, and a member that is neither is dropped.

**Design.**
- `server/feed_views.py`, one pure function:

  ```python
  def group_odds_table(
      row: dict, matches: list[dict], quarantined: Iterable[str]
  ) -> dict[str, Any]:
      """Every member book's prices for one verified group (M12-4). Display only."""
  ```
  For each entry of `row["bookmakers"]`:
  1. find the cached listings with the same `bookmaker` and `event_id`
     (compare as strings). None → skip with reason `listing_not_found`; more
     than one → `ambiguous_listing`.
  2. orientation: listing `home_team`/`away_team` equal the entry's
     `home_team_raw`/`away_team_raw` → as is; equal crosswise → reversed;
     anything else → skip with reason `orientation_unknown`.
  3. `match = Match.model_validate(listing)`; if reversed,
     `match = swap_match_teams_and_odds(match)` (import from
     `engine.matcher`; it is the one flip, M9-1).
  4. for each market of the match, one board per
     `(market_type, period, settlement)`; within it one row per book with
     `{label: {"value": float, "stale": bool}}` from the market's odds
     (`stale` is the odds row's `stale_price`).
  Per board: `labels` in first-seen order; `best[label]` = the highest
  `value` among rows that are not stale and whose book is not in
  `quarantined`, with the list of books that offer it; a row whose book is
  quarantined carries `"priced": False`. Keep only boards with at least two
  books. Return `{"group_id", "canonical_match", "kickoff", "boards",
  "skipped_books": [{"bookmaker", "reason"}]}`.
  The result has **no** key named `margin`, `profit`, `stake`, `url` or
  `surebet`.
- `server/api.py`: `GET /groups/{group_id}/odds` next to `get_group`: find
  the row as `get_group` does (404 if unknown); `409` "Only a verified group
  has an odds table" unless `row["status"] == "verified"`; then
  `views.group_odds_table(row, _state_for(mode).matches, _feed_integrity_payload(mode)["quarantined"])`
  through `asyncio.to_thread` (validating nine listings is not free).
- Frontend: `renderEvidenceDetail` appends `<div id="evidence-odds"></div>`;
  `loadEvidenceDetail` then calls `loadGroupOdds(groupId)` — only when
  `group.status === 'verified'` — which fetches the route and sets the
  container from the pure `oddsTableHtml(payload)`: a caption
  (`tr('Prices as read by the last scan. Not re-checked, and not a list of surebets.')`),
  then per board a heading (`marketLabel(board.market_type)` plus the
  settlement badge text when it is not full time) and a `<table class="scan-cost-table">`
  with one column per label and one row per book; the best cell gets class
  `odds-best`, a stale cell `odds-stale` and the title `tr('frozen price')`,
  a not-priced row the class `odds-unpriced` and the note
  `tr('not priced this scan')`; under it one line per skipped book
  (`tr('{book}: not shown ({reason})', …)`). Every string through
  `escapeHtml`; numbers through `toFixed(2)`.
- CSS: `.odds-best` `font-weight: 700` and `var(--accent)`; `.odds-stale`
  and `.odds-unpriced` `var(--muted)`; nothing else.
- `docs/OPERATOR_GUIDE.md`: one bullet under "Read a surebet": the Evidence
  tab shows every book's last-scan price for any matched event; it is not
  re-checked.

**i18n.** `"Prices as read by the last scan. Not re-checked, and not a list of surebets.": "Kvote kako ih je pročitalo zadnje skeniranje. Nisu ponovo provjerene i ovo nije lista sigurnih dobitaka."`,
`"frozen price": "zamrznuta kvota"`, `"not priced this scan": "nije obračunato u ovom skeniranju"`,
`"{book}: not shown ({reason})": "{book}: nije prikazano ({reason})"`,
`"Odds": "Kvote"` (check first; it probably exists).

**Steps.**
0. Re-measure on the current cache with a stdlib script (no project import):
   the three counts above. If any member is "neither" or is found zero or
   several times, paste the examples under this row and continue — the
   function already skips them; if **more than 1 %** are skipped, stop and
   write that under the row.
1. `tests/test_frontend_evidence.py` `tests/test_scan_endpoint.py`
   `tests/test_api_auth.py` pass before any change. Read
   `swap_match_teams_and_odds` in `engine/matcher.py` (about 60 lines) so
   the test expectations name the right labels.
2. `tests/test_group_odds.py` (fail) → `group_odds_table`.
3. Route tests (fail) → the route.
4. Frontend tests (fail) → `oddsTableHtml`, `loadGroupOdds`, the container,
   CSS, i18n.
5. Docs and `CHANGELOG.md`: "The Evidence tab shows every book's price for
   any matched event, with the best price per outcome marked (M12-4)."
6. Close-out block.
7. One real prematch scan; open three groups in the dashboard (or call the
   route) and paste, for one of them, the 1X2 row of two books next to the
   same two prices in `cache/last_scan.json`.

**Tests** (`tests/test_group_odds.py`; build listings with the `Match`
model and dump them, as the cache does).
- `test_two_books_one_board`: 1X2 at two books → one board, two rows, the
  higher price per label is best.
- `test_a_reversed_listing_is_flipped`: book B lists the teams the other way
  round with `1` = 3.40, `2` = 2.10; the group row is in book A's order →
  B's row shows `1` = 2.10 and `2` = 3.40. **This is the test the row exists
  for.**
- `test_an_unprovable_orientation_is_skipped`: a listing whose names match
  neither order → not in any board, listed in `skipped_books` with
  `orientation_unknown`.
- `test_missing_and_ambiguous_listings_are_skipped`.
- `test_a_stale_price_is_never_best` and
  `test_a_quarantined_book_is_never_best` (its row has `priced` false).
- `test_settlement_and_period_keep_boards_apart`: a moneyline settled
  including overtime and one in regulation → two boards.
- `test_a_board_needs_two_books`.
- `test_the_table_carries_no_pricing_claim`: the JSON dump contains none of
  `margin`, `profit`, `stake`, `url`, `surebet`.
- Route: 200 for a verified group, 404 unknown, 409 for a group whose status
  is not `verified`.
- Frontend: `oddsTableHtml` marks the best cell, escapes a book name with
  `<`, prints the caption; `loadGroupOdds` is not called for a non-verified
  group (source pin).

**Acceptance.**
- [x] All tests above pass. `tests/test_group_odds.py` failed first on the
      missing import (`cannot import name 'group_odds_table'`), then the
      route test on 404; after the change the file is 10 passed and
      `tests/test_frontend_evidence.py` 10 passed (5 new); full suite
      `pytest -o addopts="" -rs` → **2,905 passed, 12 skipped in 154.37s**
      (baseline 2,890 + 15 new).
- [x] Step 0's three counts pasted; step 7's comparison pasted. Step 0
      (2026-11-20 cache, stdlib): **9,805 members — found exactly once
      9,805, same order 9,801, reversed 4, neither 0; zero-hits 0,
      ambiguous 0; skipped 0 (0.000 %)**. Step 7 (real prematch scan,
      20:51:51 UTC: 10,072 listings, 1,806 groups, 3 surebets, `errors: []`,
      all nine books in the feed): group 1 "ostersund vs varberg"
      (Allsvenskan), three groups opened; the route's 1X2 rows are the
      cache's own prices — mbet `e:fb:ost-var:0010` route 1/X/2 =
      1.98 / 3.2 / 3.5 = cache `{'1': 1.98, 'X': 3.2, '2': 3.5}`; wwin
      `4743997` route 2.02 / 3.35 / 3.5 = cache `{'1': 2.02, 'X': 3.35,
      '2': 3.5}` (both listings `is_swapped=False`, no flip needed).
      Live bonus: Mozzartbet fell to a `cardinality_drop` quarantine in
      that scan (30 matches), and group 10 "fk_velez vs belgrano" shows it
      exactly as designed — row `{"prices": {"1": 2.35, …}, "priced":
      false}`, and best "1" is mdshop/admiralbet 2.36, not the quarantined
      2.35.
- [x] `git diff --stat engine/` is empty: nothing in `engine/` changed
      (`0` lines).
- [x] Close-out block pasted, 0 failed: pytest **2,905 passed, 12 skipped**;
      ruff "All checks passed!" (after moving `Iterable` to
      `collections.abc`); mypy "Success: no issues found in 328 source
      files" (after the test markets switched to the `MarketType` enum);
      the three `--check` exit 0; `git status --short config/generated
      cache` empty. UX2 baseline block 0 failed, no node skips; live
      Chromium axe audit 11 passed. No `engine/` module touched: no
      populated-ledger / cold-replay run required.

**Do not.** Compute or show a margin, a sum of inverse odds, a profit or a
stake; add a link, a slip or a "bet this" control; show a group that is not
`verified`; write a second label flip (use `swap_match_teams_and_odds`);
guess an orientation from normalised or fuzzy names; cache the table between
scans; rename the Evidence tab.

### REL1-8 Cut version 1.1.0 from `[Unreleased]`

Status: Done (2026-11-20) · Band B · Gate: — (planner decision) · Depends: M12-1 …
M12-4 `Done` (band A is done) · Size: S
Files: `CHANGELOG.md`, `config/settings.py`, `tests/test_version.py` (only
if a pin needs the new number), `docs/SESSION_BRIEF.md`.

**Why.** `APP_VERSION` is `"1.0.0"` (`config/settings.py`, REL1-2) and
`CHANGELOG.md` has one version heading, `[1.0.0] — baseline of 2026-11-16`.
Everything shipped since — the Bets tab, six interface styles, hashed asset
URLs and the rows of this plan — sits under `[Unreleased]`. The dashboard's
Settings → Server line therefore reads "Version 1.0.0" before and after an
upgrade, and the upgrade steps in `docs/DEPLOYMENT.md` tell the operator to
read a changelog section that has no number.

**Decision (planner Fable, 2026-11-17, delegated by operator 2026-11-16):**
cut `1.1.0` (new features, nothing removed that an operator could have been
using since the 1.0.0 baseline). *Risk:* low — a constant and a heading.
*Rollback:* set the constant back and move the entries under `[Unreleased]`.
The git tag and the push stay with the operator (`docs/RELEASE.md` steps
2–6).

**Steps.**
1. `tests/test_version.py` `tests/test_deployment_assets.py`
   `tests/test_readme_claims.py` pass before any change.
2. `CHANGELOG.md`: insert `## [1.1.0] — <today's date, YYYY-MM-DD>` under
   the `[Unreleased]` heading and move every `[Unreleased]` entry below it,
   in the same order; `[Unreleased]` stays, empty, and stays first.
3. `config/settings.py`: `APP_VERSION = "1.1.0"`.
4. Run the three test files again; fix only a pin that names `1.0.0` as the
   current version.
5. Close-out block; `docs/SESSION_BRIEF.md` says "version 1.1.0 cut, not
   tagged".

**Acceptance.**
- [x] `grep -n "APP_VERSION =" config/settings.py` → `1.1.0` (pasted):
      `14:APP_VERSION = "1.1.0"`.
- [x] `grep -n "^## \[" CHANGELOG.md` → `[Unreleased]`, `[1.1.0] — …`,
      `[1.0.0] — …` in that order (pasted): line 8 `## [Unreleased]`
      (empty, first), line 10 `## [1.1.0] — 2026-11-20`, line 122
      `## [1.0.0] — baseline of 2026-11-16`; every former `[Unreleased]`
      entry moved under `[1.1.0]` in the same order, none rewritten.
- [x] Close-out block pasted, 0 failed: `pytest -o addopts="" -rs` →
      **2,905 passed, 12 skipped in 170.91s**; ruff "All checks passed!";
      mypy "Success: no issues found in 328 source files"; the three
      `--check` exit 0; `git status --short config/generated cache` empty.
      Step 1 baseline (before any change):
      `tests/test_version.py tests/test_deployment_assets.py
      tests/test_readme_claims.py` 67 passed, and the same three files pass
      unchanged after — the only `1.0.0` in them is a negative pin
      (`assert 'version="1.0.0"' not in APP`), still true. Not tagged,
      not pushed; `docs/RELEASE.md` steps 2–6 stay with the operator.

**Do not.** Tag, push or run the Release workflow; rewrite or merge
changelog entries; bump to 2.0.0; start this row while a band-A or M12 row
is open.

### M12 (second part) — the six ideas the operator approved on 2026-11-17

Operator (2026-11-17): add the ideas "book balances you type in, setting the
scan schedule from the dashboard, a 'what I missed' list, middles, a value
list, odds history" to the roadmap. **That sentence is the written operator
decision for M12-5 … M12-10.** They are worked after REL1-8, in this order
(smallest and safest first). Three things hold for all six:

- **Step 0 is reading, and it can stop the row.** These rows were written
  from less code reading than the rows above. Each starts with a step 0 that
  names what to read and what to write under the row before any code. If what
  you find contradicts the design, write the contradiction under the row, set
  the row `Blocked`, and stop — do not improvise a different design.
- **A middle and a value bet are not surebets.** They can lose. M12-8 and
  M12-9 live in their own tabs, carry a fixed warning line, never enter the
  surebet list, the surebet count, the KPI tiles, the alerts, the chime or
  the browser notifications, and offer no slip and no "Log bet".
- **No trust change.** Only `verified` groups are read; sport, settlement and
  period keep boards apart; one leg per bookmaker and per price source; a
  stale price or a quarantined book is never used; nothing lowers the gate.

### M12-5 Book balances you type in

Status: Done · Band B · Gate: — (operator request 2026-11-17) ·
Depends: REL1-8 · Size: M
Files: `server/api.py`, `server/api_models.py`, `tests/conftest.py` (the
cache-file redirect list only), `frontend/index.html`, `frontend/js/app.js`,
`frontend/js/i18n.js`, `tests/test_book_balances.py` (new),
`tests/test_frontend_balances.py` (new), `tests/test_frontend_fit_limits.py`,
`docs/BET_LOG.md`, `docs/OPERATOR_GUIDE.md`, `CHANGELOG.md`.

**Why.** Which surebets can be placed is decided by where the operator's
money sits. The slip knows an *advisory limit* per book
(`bookmakersConfig[book].max_stake`) and the Bets tab knows the *open stake*
per book (UX1-4), but neither knows that the operator has 120 KM at MaxBet,
so a slip happily plans 310 KM there. The program can never read an account
(Rejected table), so the number is one the operator types and keeps true.

**Design.**
- Store: `cache/book_balances.json`, `{book_id: {"amount": float, "updated_at": iso}}`,
  read and written with `read_json` / `_save_quietly` exactly as
  `_BOOKMAKER_STATE_FILE` is (`grep -n "_BOOKMAKER_STATE_FILE" -B3 -A12 server/api.py`).
  Module state `_book_balances`, constant `_BOOK_BALANCES_FILE`, loaded in
  `_restore_state()` next to the bookmaker state.
- Routes: `GET /balances` → `{"balances": {...}}`;
  `PUT /balances/{bookmaker_id}` with body `{"amount": <number> | null}`
  (`Depends(_require_scope("scan"))`): `404` for a book not in `BOOKMAKERS`;
  a finite amount `0 … 1_000_000` is stored rounded to 2 decimals with
  `iso_now()`; `null` removes the entry ("I do not track this book");
  anything else `422` (a pydantic model in `server/api_models.py`).
- Bets tab, the "Open stake per bookmaker" table: it is shown when there is
  an open stake **or** a balance; new columns `Balance` (a number input per
  row, saved on change through the route) and `Free` (= balance − open
  stake, `—` when no balance). Every configured book gets a row once any
  balance exists. Pure: `freeBalance(balance, openStake)` → number or `null`.
- Slip: pure `overBalanceLegs(legs, balances, openByBook)` returns the
  unplaced legs whose `plannedStake` is above the free balance of a book
  that *has* a balance. `renderSlip` shows one `slip-alert`:
  `tr('More than your free balance: {details} KM. Top up, lower the total, or update the balance in the Bets tab.', …)`
  with `Book stake/free` pairs, plus the existing **Fit to book limits**
  button. `fitSlipToLimits` passes, per book, the smaller of the advisory
  limit and the free balance (when one is known) into the unchanged
  `fitInvestmentToLimits`.
- A balance is **never** changed by the program: not by Log bet, not by
  settle. The hint under the table says so.

**i18n.** `"Balance": "Stanje"`, `"Free": "Slobodno"`,
`"More than your free balance: {details} KM. Top up, lower the total, or update the balance in the Bets tab.": "Više od vašeg slobodnog stanja: {details} KM. Dopunite račun, smanjite ukupan ulog ili ažurirajte stanje u kartici Opklade."`,
`"Balances are numbers you type. The scanner never reads a bookmaker account and never changes them.": "Stanja su brojevi koje sami unosite. Skener nikada ne čita račun kod knjige i nikada ih ne mijenja."`,
`"Balance saved.": "Stanje sačuvano."`,
`"Could not save the balance: {error}": "Stanje nije sačuvano: {error}"`.

**Steps.**
0. Read `_save_quietly`, `_restore_state` and the block of `tests/conftest.py`
   that maps `server.api` file constants to temp files
   (`grep -n "_OPPORTUNITY_METRICS_FILE" tests/conftest.py`); add
   `_BOOK_BALANCES_FILE` to that map **before** writing a route test, and
   write under the row how you confirmed a test cannot write the real
   `cache/`. Read `fitSlipToLimits` and `openExposure`.
1. `tests/test_bet_log.py` `tests/test_frontend_bets.py`
   `tests/test_frontend_fit_limits.py` `tests/test_api_auth.py` pass.
2. Server tests (fail) → store, load, routes.
3. Frontend tests (fail) → table columns, the two pure functions, the slip
   alert, the fit change, i18n.
4. Docs, `CHANGELOG.md`: "Type each book's balance in the Bets tab; the slip
   warns when a leg needs more than is free there (M12-5)."
5. Close-out block.

**Tests.**
- `tests/test_book_balances.py`: set, read back, overwrite, clear with
  `null`; unknown book 404; `-1`, `NaN`, `"x"`, `2e6` → 422 and nothing
  stored; the route needs the key; the value survives a save / module reset /
  load; a corrupt file loads as empty.
- `tests/test_frontend_balances.py`: `freeBalance(400, 150)` → 250;
  `(null, 150)` → `null`; `overBalanceLegs` flags a 310 KM leg against 250
  free, ignores a placed leg and a book without a balance; the slip alert is
  escaped; the source of `logBet` and `settleBet` does not contain
  `/api/balances`.
- `tests/test_frontend_fit_limits.py`: the `roundedSplit` hash pin is
  unchanged; one new case — limit 500, free balance 200 → the fit uses 200.

**Acceptance.**
- [x] All tests pass; `roundedSplit` and `fitInvestmentToLimits` bodies are
      unchanged (`git diff` shows no line inside them; the one diff line
      naming `fitInvestmentToLimits` is a comment inside the new
      `effectiveLegLimit`, and the `roundedSplit` sha256 pin still matches).
- [x] `git status --short cache` is empty after the suite, and the repo's
      `cache/book_balances.json` was never created (`ls` → No such file).
- [x] Close-out block pasted, 0 failed.

**Do not.** Move a balance automatically; read or scrape an account; block
**Mark placed** or **Log bet** on a balance; show a balance warning for a
book with no balance typed; store balances in `localStorage`.

**Notes (2026-11-20).**
- Step 0 confirmation: `tests/conftest.py`'s autouse fixture monkeypatches
  every `_API_RUNTIME_FILES` attribute onto a per-run temp cache, and
  `_BOOK_BALANCES_FILE` was added to that map **before** any route test;
  `tests/test_book_balances.py::test_the_store_is_redirected_away_from_the_real_cache`
  asserts the store path is outside the repo, and after the full suite the
  real `cache/` holds no `book_balances.json` (`git status --short cache`
  empty).
- Files touched beyond the list: `server/app.py` — the design's own
  "loaded in `_restore_state()` next to the bookmaker state" lives there
  (import + one call); `tests/test_frontend_xss.py` — the `JSON.stringify`
  pin raised 7 → 8, the new call is the balance PUT body in `saveBookBalance`
  (`grep -c` 8 before and after the suite); `tests/test_candidates_api.py`
  and `tests/test_frontend_logged_mark.py` — see the next two notes.
- Pre-existing isolation gap, found by this row's close-out (the first full
  suite run with `BH_ARB_TEST_BROWSER=1`): `test_candidates_api.py`'s
  autouse fixture cleared its four sibling stores at setup but never
  `unmapped_markets`, and the opt-in Mozzartbet HAR replay
  (`test_browser_har_replay.py`, sorted before it) records real unmapped ids
  into the shared registry dict — so `test_health_includes_new_diagnostics`
  answered with `{'mozzartbet:180': 7, 'mozzartbet:404': 12}` left over.
  Reproduced on a clean tree with just the two files; fixed by clearing
  `unmapped_markets` at setup (the teardown restore was already there).
- `refreshLoggedBets` gained a callee (`openStakeMap`), so
  `tests/test_frontend_logged_mark.py`'s node driver lifted
  `openExposure` + `openStakeMap` (the real functions, not stubs); the file
  should have been run before the change — the miss is why the first
  close-out run failed it.
- Validation detail: pydantic coerces `true` → 1.0 for a float field, so
  `BalanceUpdateRequest` rejects booleans in a `mode="before"` validator
  ("anything else 422" — the row's own words). NaN/Infinity are sent as raw
  JSON content in the test because httpx refuses to serialize them.
- The fit cannot express a zero or negative free balance to
  `fitInvestmentToLimits` (a non-positive limit means "no limit" there), so
  `effectiveLegLimit` caps only with a positive free balance; a drained book
  keeps its advisory limit and the slip alert stays the truth ("stake/0").

### M12-6 Set the server's scan schedule from the dashboard

Status: Done · Band B · Gate: — (operator request 2026-11-17) ·
Depends: UX2-9 · Size: S/M
Files: `server/scheduler.py`, `server/app.py`, `server/api.py`,
`server/api_models.py`, `tests/conftest.py` (redirect list only),
`frontend/index.html`, `frontend/js/app.js`, `frontend/js/i18n.js`,
`tests/test_scheduler.py`, `tests/test_frontend_schedule.py`,
`docs/DEPLOYMENT.md`, `CHANGELOG.md`.

**Why.** Scheduled scans are what make an alert or a closing-line capture
happen with the page closed (UX2-9), and switching them on is an `.env` edit
and a restart: `lifespan` in `server/app.py` starts `scan_loop(mode, minutes)`
only when `AUTO_SCAN_*_MINUTES > 0`, and the loop keeps the number it was
started with.

**Design.**
- Allowed prematch values: **0 (off), 10, 15, 30, 60** minutes — nothing
  shorter. One prematch scan was ~940 requests / ~510 MB on 2026-11-17, so
  the floor is deliberate. **Live stays `.env`-only** ("no faster live
  polling without a push feed").
- `server/scheduler.py`: `scan_loop(mode, minutes)` becomes
  `scan_loop(mode, minutes_source)` where `minutes_source` is a
  zero-argument callable. Each turn reads it: `<= 0` → `await asyncio.sleep(60)`
  and continue (off, but able to be switched on); otherwise today's
  `next_delay_seconds(...)` sleep, then **read it again** and skip the scan
  if it is now `<= 0`. `next_delay_seconds` itself is not changed.
- `server/app.py` `lifespan`: the prematch loop is always started with
  `api.prematch_schedule_minutes`; the live loop is started as today, only
  when `AUTO_SCAN_LIVE_MINUTES > 0`, with `lambda: AUTO_SCAN_LIVE_MINUTES`.
- `server/api.py`: `_SCHEDULE_FILE = cache/schedule_state.json`
  (`{"prematch_minutes": n}`), module state `_schedule_override: int | None`,
  `prematch_schedule_minutes()` → the override when set, else
  `AUTO_SCAN_PREMATCH_MINUTES`. `POST /config/schedule` with body
  `{"prematch_minutes": 0|10|15|30|60}` (`Depends(_require_scope("scan"))`;
  any other value `422`) saves it. The `scheduler` block of `/api/health`
  reports `prematch_minutes` as the effective value and adds
  `"prematch_source": "dashboard" | "env"`.
- Settings → Scanning: a select `#server-schedule-select` (Off / 10 / 15 /
  30 / 60 min) above the `#server-schedule` line of UX2-9, labelled
  "Server scans upcoming matches"; changing it posts the route, then
  re-reads health. A fixed hint under it gives the cost.

**i18n.** `"Server scans upcoming matches": "Server skenira nadolazeće utakmice"`,
`"Every 15 min": "Svakih 15 min"`, `"Every 30 min": "Svakih 30 min"`,
`"Every 60 min": "Svakih 60 min"`
(`"Off"` and `"Every 10 min"` exist),
`"Runs on the server, also with this page closed. Each scan reads every enabled bookmaker (about 940 requests on 2026-11-17).": "Radi na serveru, i kada je ova stranica zatvorena. Svako skeniranje čita sve uključene knjige (oko 940 zahtjeva 17.11.2026)."`,
`"Schedule saved.": "Raspored sačuvan."`,
`"Could not save the schedule: {error}": "Raspored nije sačuvan: {error}"`.

**Steps.**
0. Read `server/scheduler.py` whole (131 lines), `lifespan` in
   `server/app.py`, `tests/test_scheduler.py` and any test that starts the
   app's lifespan (`grep -rln "lifespan\|scan_loop" tests`). Write under the
   row which tests call `scan_loop` with an integer; each must be updated to
   pass a callable in this row.
1. Those tests plus `tests/test_api_auth.py` pass.
2. Scheduler tests (fail) → the callable, the off-wait, the re-read.
3. Route and persistence tests (fail) → state, route, health block,
   conftest redirect for `_SCHEDULE_FILE`.
4. Frontend tests (fail) → select, post, i18n.
5. `docs/DEPLOYMENT.md` (one paragraph: the dashboard value overrides
   `AUTO_SCAN_PREMATCH_MINUTES` and is kept in `cache/schedule_state.json`),
   `CHANGELOG.md`: "Settings → Scanning can switch the server's own scan of
   upcoming matches on (10, 15, 30 or 60 minutes) or off, without editing
   `.env` (M12-6)."
6. Close-out block.

**Tests.**
- `tests/test_scheduler.py` (fake `asyncio.sleep`, fake `run_scan`):
  off → no scan and a 60 s wait; switched from off to 10 → a scan after the
  next delay; switched to off during the sleep → that scan is skipped; the
  six `next_delay_seconds` cases pass unchanged; the far-slate multiplier
  still applies to a dashboard value.
- Route: each allowed value 200; `5`, `2`, `-1`, `"x"`, `120` → 422 and the
  old value kept; needs the key; survives save / reset / load; with no
  override the env value is reported with `prematch_source: "env"`.
- `test_no_route_sets_the_live_schedule`: the request model has no live
  field and `AUTO_SCAN_LIVE_MINUTES` is not assigned anywhere in `server/`.
- Frontend: the select offers exactly `0, 10, 15, 30, 60`; it posts
  `/api/config/schedule`.

**Acceptance.**
- [x] All tests pass; `git status --short cache` empty after the suite.
- [x] `grep -n '"2"\|value="5"' frontend/index.html` shows no option inside
      `#server-schedule-select` (pasted: every hit is an SVG `stroke-width`
      attribute, the "Nearest 5 KM" rounding option, the browser-tab timer's
      Every 2/5 min — kept by this row's Do-not — and the 2 %/5 % alert
      thresholds; the schedule select itself offers only 0/10/15/30/60).
- [x] Close-out block pasted, 0 failed.

**Do not.** Offer an interval under 10 minutes; make the live schedule
settable; change `next_delay_seconds`, the breaker or `SCAN_RATE_LIMIT`;
start a scan from the route itself; remove the browser-tab timer.

**Notes (2026-11-20).**
- Step 0: three tests called `scan_loop` with an integer, all in
  `tests/test_scheduler.py` — `test_the_loop_runs_one_scan_then_cancels`
  and `test_the_loop_does_nothing_when_the_feed_is_busy` (both prematch, 1)
  and `test_the_live_loop_is_never_stretched` (live, 5); all three now pass a
  callable. `tests/test_app_lifecycle.py` enters the lifespan but starts no
  loop (both `AUTO_SCAN_*` default 0), so it needed no change.
- The restore filter and the route share one allowed set:
  `ScheduleMinutes = Literal[0, 10, 15, 30, 60]` in `server/api_models.py`,
  and `_SCHEDULE_ALLOWED = frozenset(get_args(ScheduleMinutes))` in
  `server/api.py`, so the loader can never accept a value the route refuses
  (a corrupt or off-list file loads as no override).
- `AUTO_SCAN_PREMATCH_MINUTES` left `server/app.py`'s imports: the lifespan
  no longer reads it (`api.prematch_schedule_minutes()` does, in `api.py`
  where the tests patch it); the live loop keeps `lambda:
  AUTO_SCAN_LIVE_MINUTES`, and `test_no_route_sets_the_live_schedule` pins
  that no `server/` module assigns it.
- `tests/test_frontend_xss.py` — the `JSON.stringify` pin raised 8 → 9, the
  new call is the schedule POST body in `saveServerSchedule` (`grep -c` 9).
- An `.env` value off the offered list (say 20) changes no option in the
  select — `loadHealth` only assigns when the value is one of the options —
  and the UX2-9 sentence below states it in words.

### M12-7 "What I missed": the crossings of the last days

Status: Not started · Band B · Gate: — (operator request 2026-11-17) ·
Depends: M12-1 · Size: S/M
Files: `engine/opportunity_metrics.py`, `server/api.py`,
`frontend/index.html`, `frontend/js/app.js`, `frontend/js/i18n.js`,
`tests/test_opportunity_metrics.py`, `tests/test_opportunity_history.py`
(new), `tests/test_frontend_missed.py` (new), `CHANGELOG.md`.

**Why.** The History tab lists scans (time, matches, groups, surebet count).
It cannot answer "what appeared while I was away, on which markets, and how
long did it last?" — the question that tells an operator when it is worth
watching. The server keeps exactly that per board in the lifetime store
(`update_lifetimes`: `first_crossed_at`, `last_crossed_at`,
`disappeared_at`, `last_profit_percent`; 77 prematch records on
2026-11-17, seven-day retention), but a record has no team names, so it
cannot be shown.

**Design.**
- `update_lifetimes`: where a record is created **and** on every later
  crossing, also store five display fields from the `BoardObservation`
  (M10-12 put them there): `home_team`, `away_team`, `league`, `kickoff`,
  `sport`, and `bookmakers` (the sorted list). Records written before this
  row have none of them and are simply not listed.
- Pure `crossing_history(tracked, now, *, limit=100) -> list[dict]` in the
  same module: only records with a non-empty `home_team`; each row is
  `{home_team, away_team, league, kickoff, sport, market_type, line, period,
  settlement, bookmakers, first_crossed_at, last_crossed_at, alive,
  lifetime_seconds, last_profit_percent}` where `alive` is
  `disappeared_at is None` and `lifetime_seconds` runs from
  `first_crossed_at` to `disappeared_at` (or `now` when alive); newest
  `first_crossed_at` first; at most `limit`.
- `GET /opportunities/history?mode=` in `server/api.py` (same auth
  dependency as `get_history`) returns `{"mode", "count", "rows"}` from
  `_crossing_lifetimes[mode]`.
- History tab: under the scans table a second block "Crossings seen in the
  last 7 days" with the fixed line
  `Seen by the scanner at the scanned prices. A price that crossed is not a bet that could have been placed.`
  and a table: First seen · Match · Market · Books · Lasted · Last profit ·
  State (`still there` / `gone`). Pure `missedRowHtml(row)`; loaded by
  `loadHistory` for the current mode.

**i18n.** `"Crossings seen in the last 7 days": "Preklapanja viđena u zadnjih 7 dana"`,
`"Seen by the scanner at the scanned prices. A price that crossed is not a bet that could have been placed.": "Viđeno od skenera po skeniranim kvotama. Kvota koja se preklopila nije opklada koja se mogla uplatiti."`,
`"First seen": "Prvi put viđeno"`, `"Lasted": "Trajalo"`,
`"Last profit": "Zadnji profit"`, `"still there": "još traje"`,
`"gone": "nestalo"`, `"No crossings recorded yet.": "Još nema zabilježenih preklapanja."`
(check `"Match"`, `"Market"`, `"State"` and `"Books"` with `grep` first).

**Steps.**
0. Read `update_lifetimes`, `lifetime_distribution`, `BoardObservation` and
   `_load_opportunity_metrics`. Confirm, and write under the row, that a
   record with extra keys loads unchanged and that `lifetime_distribution`
   reads only the time fields.
1. `tests/test_opportunity_metrics.py` `tests/test_near_misses.py`
   `tests/test_scan_identity.py` pass.
2. Engine tests (fail) → the fields and `crossing_history`.
3. Route test (fail) → the route.
4. Frontend tests (fail) → block, `missedRowHtml`, load, i18n.
5. `CHANGELOG.md`: "History shows the crossings the scanner saw in the last
   seven days: when each appeared, how long it lasted and its last profit
   (M12-7)."
6. Close-out block, populated-ledger suite and cold replay (engine touched).

**Tests.**
- Engine: a new crossing stores the names; a later crossing refreshes them;
  an old record without names is not in `crossing_history`; `alive` and
  `lifetime_seconds` for a gone and a living record; newest first; the limit;
  `lifetime_distribution` returns the same numbers as before for the same
  records (pin with one fixture run before and after).
- Route: rows for the right mode only; empty before a scan; needs the key if
  `get_history` does.
- Frontend: `missedRowHtml` escapes a team name with `<`, prints `gone` for
  a finished row and never renders a `<a>`, a `<button>` or `data-action`.

**Acceptance.**
- [ ] All tests pass; `board_key` and `lifetime_distribution` are unchanged
      (`git diff` shows no line inside them).
- [ ] Close-out block, populated-ledger suite and replay pasted, 0 failed,
      `false_merges: 0`.

**Do not.** Store odds, stakes or links in a lifetime record; change the
retention or the key cap; compute "what you would have won"; make a row
clickable; list a crossing the price guard dropped as if it were served
(the store holds boards, so the fixed line above must stay).

### M12-8 Value list: one book's price against the others

Status: Not started · Band B · Gate: — (operator request 2026-11-17) ·
Depends: M12-4 · Size: M
Files: `engine/value_list.py` (new), `server/api.py`, `frontend/index.html`,
`frontend/js/app.js`, `frontend/js/i18n.js`, `frontend/css/style.css`,
`tests/test_value_list.py` (new), `tests/test_frontend_value.py` (new),
tab-count pins (`tests/test_accessibility_axe.py`,
`tests/test_other_sports_frontend.py`), `docs/OPERATOR_GUIDE.md`,
`CHANGELOG.md`.

**Why.** A surebet needs two books to disagree enough at once: 14 of 10,685
priced boards on 2026-11-17. Far more often one book is simply higher than
everyone else on one outcome. `engine.market_consensus` already removes the
margin from each book's complete market (`devigged`) and compares a book
with the median of the others (`compare`, used by the price guard to *drop*
outliers). The same arithmetic, shown instead of dropped, is a value list —
a single bet with a positive expected value **if** the other books are
right, and a bet that can lose.

**Design.**
- `engine/value_list.py`, pure:
  `value_rows(groups, *, quarantined, min_sources=4, low=0.03, high=0.15, limit=100) -> list[dict]`.
  For each `verified` group and each complete market that
  `market_consensus.complete_market_spec` knows, per board
  (`market_type`, period, settlement): take the books whose market is
  complete, not stale and not quarantined, **one per price source**
  (`config.settings.price_source(book)`, never the `PRICE_SOURCES` dict
  alone: it also returns the twins `engine.skin_detection` measured at
  runtime (`MEASURED_PRICE_SOURCES`), and invariant 8 counts those as one
  source; skins of one feed count once — keep the first; design fixed
  2026-11-28); with fewer than `min_sources` sources, no row. For each book and
  outcome: `fair = median of the other sources' de-vigged probability`,
  `edge = odds × fair − 1`. A row is kept when `low <= edge <= high`
  (above `high` is far more likely a wrong price or a mapping fault than a
  gift — the price guard's own reasoning). Row:
  `{home_team, away_team, league, kickoff, sport, market_type, period,
  settlement, bookmaker, outcome_label, odds, fair_odds (= 1/fair),
  edge_percent, sources}`. Sorted by edge, best first, capped.
- `server/api.py`: computed once per scan in the pricing worker path from
  the same `pricing_groups` the engine prices (so a quarantined or frozen
  book is already out), kept in `_value_rows_by_mode[mode]`, **not
  persisted**, served as `GET /value?mode=` → `{"mode", "count", "rows",
  "scan_time"}`. Not part of `/api/results`.
- A new tab **Value** after "Other sports", with the fixed first line:
  `Not surebets. Each row is a single bet that loses if the outcome does not happen; the edge is an estimate from the other books' prices.`
  A table: Match · Kickoff · Market · Pick · Book · Odds · Fair odds · Edge ·
  Books compared. Pure `valueRowHtml(row)`. No slip, no stake, no link, no
  "Log bet", no count in the tab label beyond the row count.

**i18n.** `"Value": "Vrijednost"`,
`"Not surebets. Each row is a single bet that loses if the outcome does not happen; the edge is an estimate from the other books' prices.": "Ovo nisu sigurni dobici. Svaki red je jedna opklada koja gubi ako se ishod ne dogodi; prednost je procjena na osnovu kvota drugih knjiga."`,
`"Fair odds": "Fer kvota"`, `"Edge": "Prednost"`,
`"Books compared": "Upoređene knjige"`, `"Pick": "Tip"` (check first),
`"No value rows in this scan.": "Nema redova vrijednosti u ovom skeniranju."`.

**Steps.**
0. Read `engine/market_consensus.py` whole and `engine/price_guard.py`
   (`filter_price_outliers`). Write under the row: the exact signature and
   return of `devigged` and `compare`, how a "complete market" is decided,
   and whether `compare` already excludes the book itself from the median.
   If `compare` cannot give the per-outcome median of the *others*, compute
   it in `value_list.py` from `devigged` and say so. Read how UX1-1 added
   the Bets tab (`git log --oneline -1 -- tests/test_frontend_bets.py`, then
   the pins it moved) — a seventh tab moves the same pins.
1. `tests/test_price_check_explain.py` `tests/test_arbitrage.py`
   `tests/test_accessibility_axe.py` `tests/test_other_sports_frontend.py`
   pass.
2. `tests/test_value_list.py` (fail) → the module.
3. Server test (fail) → the per-scan computation and the route.
4. Frontend tests (fail) → tab, panel, `valueRowHtml`, i18n, the moved pins.
5. Guide (one short section "The Value tab" with the fixed line) and
   `CHANGELOG.md`: "A **Value** tab lists single prices that stand clearly
   above the other books' de-vigged consensus — labelled as bets that can
   lose, never as surebets (M12-8)."
6. Close-out block, populated-ledger suite, cold replay.
7. One real prematch scan: paste the row count, the five best rows, and for
   the best one the other books' prices from `cache/last_scan.json`.

**Tests** (`tests/test_value_list.py`, hand-computed).
- Five sources on 1X2, four at 2.00 / 3.40 / 3.80 and one at 2.25 on `1` →
  one row for that book and outcome; assert `fair_odds` and `edge_percent`
  to two decimals from the written arithmetic.
- Three sources → no row. An edge of 25 % → no row. A stale price or a
  quarantined book is neither a row nor part of a median.
- Two skins of one price source count as one source, both a seeded pair
  (`PRICE_SOURCES`) and a pair registered at runtime with
  `register_price_source_twin` (reset with `reset_measured_price_sources`).
- An unverified group gives nothing; overtime and regulation moneylines are
  separate boards; an incomplete market is skipped.
- Server: `/api/results` has no `value` key; the surebet list and
  `surebets_found` are identical with and without value rows
  (`tests/test_scan_identity.py` unchanged and green).
- Frontend: the row is escaped, has no `<a>` / `<button>` / `data-action`;
  the panel's first line is the fixed sentence.

**Acceptance.**
- [ ] All tests pass; `tests/test_scan_identity.py` untouched and green.
- [ ] `grep -n "value_list\|_value_rows" server/alerts.py engine/arbitrage.py`
      → no output (pasted).
- [ ] Step 7 pasted (or the scan error, box unticked).
- [ ] Close-out block, populated-ledger suite and replay pasted, 0 failed.

**Do not.** Put a value row in the surebet list, the KPI tiles, an alert or
a notification; offer a stake, a Kelly fraction or a slip; change the price
guard, its threshold or `market_consensus`; lower `min_sources`; call a row
"safe", "sure" or "recommended".

### M12-9 Middles tab

Status: Not started · Band B · Gate: — (operator request 2026-11-17) ·
Depends: M12-8 · Size: M
Files: `engine/middles.py` (new), `server/api.py`, `frontend/index.html`,
`frontend/js/app.js`, `frontend/js/i18n.js`, `tests/test_middles.py` (new),
`tests/test_frontend_middles.py` (new), tab-count pins,
`docs/OPERATOR_GUIDE.md`, `CHANGELOG.md`.

**Why.** Bosnian books often price different totals lines on the same match.
Over 2.5 at one book and Under 3.5 at another is not a surebet in the
engine's sense (the lines differ, so it is never priced), yet it covers
every result, and when the match ends on exactly 3 goals **both** legs win.
If the two prices lose only a little in the ordinary case, that is a
middle: a small known cost for a chance at a double win.

**Design (football totals only in this row).**
- `engine/middles.py`, pure:
  `middle_rows(groups, *, quarantined, max_cost=0.03, limit=100) -> list[dict]`.
  For each `verified` football group, collect the full-time over/under
  markets (`over_under_<n>_5`, same `period` and `settlement` on both
  sides) per book, non-stale, non-quarantined. A pair is
  `Over L1` at book A and `Under L2` at book B with `L2 > L1`, A and B
  different books **and different price sources**. With stakes split so
  both legs return the same amount: `s = 1/over_odds + 1/under_odds`,
  `cost_percent = (s − 1) × 100` (what is lost when the total falls outside
  the gap; negative means it is already a profit), and
  `middle_profit_percent = (2 / s − 1) × 100` (when the total lands in the
  gap). Keep a pair when `s − 1 <= max_cost`. For each `(L1, L2)` of a group
  keep only the cheapest pair. Row: `{home_team, away_team, league, kickoff,
  low_line, high_line, over_book, over_odds, under_book, under_odds,
  cost_percent, middle_profit_percent, middle_totals}` where
  `middle_totals` is the list of whole totals strictly between the lines
  (2.5 / 3.5 → `[3]`). Sorted by `cost_percent`, cheapest first.
- Server: as M12-8 — per scan from `pricing_groups`,
  `_middle_rows_by_mode`, not persisted, `GET /middles?mode=`.
- A tab **Middles** after "Value", first line fixed:
  `Not surebets. A middle loses the cost shown unless the result lands between the two lines.`
  Table: Match · Kickoff · Over · Under · Wins both on · Cost · If it lands.
  Pure `middleRowHtml(row)`. No slip, stake, link or log.

**i18n.** `"Middles": "Sredine"`,
`"Not surebets. A middle loses the cost shown unless the result lands between the two lines.": "Ovo nisu sigurni dobici. Sredina gubi prikazani trošak osim ako rezultat padne između dvije granice."`,
`"Wins both on": "Oba dobijaju na"`, `"Cost": "Trošak"`,
`"If it lands": "Ako pogodi"`, `"{count} goals": "{count} golova"`,
`"No middles in this scan.": "Nema sredina u ovom skeniranju."`
(check `"Over"` / `"Under"` first).

**Steps.**
0. Read how over/under markets look in a `Match`
   (`grep -n "over_under" models/schemas.py engine/market_registry.py | head -30`)
   and write under the row: the exact `MarketType` values, the odds labels
   of the two sides, and how the line is read (from the type name or a
   field). Measure on `cache/last_scan.json` with a stdlib script how many
   verified football groups have two different totals lines at two different
   books, and how many pairs pass `max_cost` — paste both. **If no pair
   passes on the current cache, finish the row anyway** (the tab then shows
   its empty text) and say so in the log.
1. `tests/test_arbitrage.py` and the tab-pin files pass.
2. `tests/test_middles.py` (fail) → the module.
3. Server test, frontend tests, i18n, pins, guide (one short section with
   the fixed line and one worked example from the tests).
4. `CHANGELOG.md`: "A **Middles** tab lists Over/Under pairs on different
   lines that cost little and win twice when the total lands between them —
   labelled as bets that can lose (M12-9)."
5. Close-out block, populated-ledger suite, cold replay, one real prematch
   scan with the row count and the three cheapest rows pasted.

**Tests** (`tests/test_middles.py`, hand-computed).
- Over 2.5 @ 2.05 (A), Under 3.5 @ 1.95 (B): `s = 0.4878 + 0.5128 = 1.0006`,
  cost 0.06 %, middle profit 99.88 %, `middle_totals [3]` → one row.
- The same line on both sides is never a middle (that is a surebet board);
  `L2 < L1` is never a row; lines 2.5 / 4.5 give `[3, 4]`.
- `s − 1 = 0.05` → no row. Same book on both sides → no row. Two skins of
  one price source → no row. A stale or quarantined leg → no row.
- Different settlement or period on the two sides → no row; a basketball
  group → no row; an unverified group → no row.
- Only the cheapest pair per `(L1, L2)` survives.
- Server and frontend: as M12-8 (not in `/api/results`, scan identity
  unchanged, inert escaped rows, the fixed first line).

**Acceptance.**
- [ ] All tests pass; `tests/test_scan_identity.py` untouched and green;
      `git diff --stat engine/arbitrage.py engine/certainty.py engine/matcher.py`
      empty.
- [ ] Step 0's two counts and step 5's scan pasted.
- [ ] Close-out block, populated-ledger suite and replay pasted, 0 failed.

**Do not.** Price a middle in `ArbitrageEngine`; add Asian-handicap,
basketball or tennis middles (a later row, after this one is used); alert
on a middle; show stakes; raise `max_cost`; pair two lines from one book.

### M12-10 Odds history for the boards that matter

Status: Not started · Band B · Gate: — (operator request 2026-11-17) ·
Depends: M12-4, M12-7 · Size: L
Files: `server/odds_history.py` (new), `server/api.py`,
`server/maintenance.py`, `config/settings.py`, `.env.example`,
`frontend/js/app.js`, `frontend/js/i18n.js`, `frontend/css/style.css`,
`tests/test_odds_history.py` (new), `tests/test_frontend_odds_history.py`
(new), `docs/STORAGE.md`, `CHANGELOG.md`.

**Why.** Every scan overwrites the last one's prices. A slip shows today's
2.12 and cannot say whether it was 2.05 an hour ago and is climbing, or 2.40
and is being cut — the difference between a price that will still be there
when the second leg is placed and one that will not. Keeping **every** price
is not affordable (10,685 boards a scan), so this row keeps only the boards
close to crossing.

**Design.**
- What is recorded, per scan and mode: for each board whose best-price
  margin is **≤ 1.02** (the crossings and the near misses), every source
  book's price per outcome. The set of boards comes from
  `scan_metrics.boards` (`BoardObservation.margin`); the prices come from
  the same `pricing_groups`.
- Store: one SQLite table in `cache/bh_arb.sqlite3`, opened only through
  `server.sqlite_store.connect()` / `connect_readonly()`:

  ```sql
  CREATE TABLE IF NOT EXISTS odds_history (
      scan_time TEXT NOT NULL, mode TEXT NOT NULL, board_key TEXT NOT NULL,
      bookmaker TEXT NOT NULL, outcome_label TEXT NOT NULL, odds REAL NOT NULL
  );
  CREATE INDEX IF NOT EXISTS odds_history_board ON odds_history(mode, board_key, scan_time);
  ```
  `server/odds_history.py`: `OddsHistoryStore(path)` with `initialize()`,
  `append(scan_time, mode, rows)` (one transaction, in a worker thread, in
  the persist stage — a failure is a scan *note*, never a scan error and
  never blocks the results), `series(mode, board_key, *, limit=50)`,
  `prune(days)` and `count()`.
- Budget: `ODDS_HISTORY_ENABLED` (default `true`),
  `RETENTION_ODDS_HISTORY_DAYS` (default `14`), `ODDS_HISTORY_ROWS_BUDGET`
  (default `500000`). `server/maintenance.py` prunes by days and reports the
  row count next to the other budgets; when a scan would pass the budget
  the append is skipped with a note. `docs/STORAGE.md` gets the table, the
  three settings and the measured size from step 0.
- Read path: each served surebet needs its board key. Add
  `Surebet.board_key: str = ""`, filled in `_finalize_stage` by matching the
  surebet to the `BoardObservation` of the same `event_key` and
  `market_type` whose `bookmakers` contain every leg's book — **only when
  exactly one board matches**; otherwise it stays empty and the slip shows
  no history (M12-1 measured that the key cannot be rebuilt from the stake
  fields: 9 of 14).
  `GET /odds-history?mode=&board_key=` → `{"board_key", "points":
  [{"scan_time", "bookmaker", "outcome_label", "odds"}]}`.
- Slip: under each leg's odds, one line from the pure
  `oddsTrend(points, bookmaker, label)` → `{first, last, scans, direction}`:
  `2.05 → 2.12 over 6 scans (3 h)` with class `up` / `down` / `flat`;
  nothing when fewer than two points.
- It is **display only**. The stale-price guard, the price guard and the
  feed-integrity guard do not read the table (that would be a guard change:
  band C).

**i18n.** `"{first} → {last} over {scans} scans ({age})": "{first} → {last} kroz {scans} skeniranja ({age})"`,
`"price history": "historija kvote"`.

**Steps.**
0. Measure first, with a stdlib script on `cache/last_scan.json` and
   `cache/opportunity_metrics.json`, and paste: how many boards of the last
   scan had margin ≤ 1.02 (if the board list is not persisted, run one real
   prematch scan with a temporary log line you remove again, or compute it
   through `ArbitrageEngine` on the cached groups as M10-15 did), and so how
   many rows one scan would append. **Stop and write the number under the
   row if one scan would append more than 20,000 rows** — the threshold or
   the budget then needs the planner. Read `server/storage.py` (how a table
   is created and migrated), `server/maintenance.py` and
   `docs/STORAGE.md`.
1. `tests/test_storage*.py`, `tests/test_maintenance*.py`,
   `tests/test_scan_identity.py`, `tests/test_scan_timing.py` pass
   (`ls tests | grep -i "storage\|maintenance"` for the exact names).
2. Store tests (fail) → `server/odds_history.py`.
3. Scan-path tests (fail) → the append in the persist stage, the budget
   skip, `board_key` on the surebet.
4. Maintenance and route tests (fail) → prune, health count, route.
5. Frontend tests (fail) → `oddsTrend`, the slip line, CSS, i18n.
6. `docs/STORAGE.md`, `.env.example`, `CHANGELOG.md`: "The slip shows how
   each leg's price moved over the recent scans, for the boards close to a
   surebet (M12-10)."
7. Close-out block; this row touches the ledger-adjacent storage, so also
   run the populated-ledger suite; then three real prematch scans — paste
   the table's row count after each, the file size of `cache/bh_arb.sqlite3`
   before and after, and one surebet's trend line.

**Tests.**
- Store: append and read back in order; `series` is per mode and board;
  `prune(14)` removes only older rows; a second `initialize()` on an
  existing database (and on one that still has the retired paper tables)
  works.
- Scan path: a board at margin 1.019 is recorded, one at 1.021 is not; a
  stale price and a quarantined book are not recorded; over budget → no
  append and one note; a failing store → the scan still publishes its
  surebets and adds one note; `ODDS_HISTORY_ENABLED=false` → no write.
- `board_key`: one matching board → set; two matching boards → empty; none
  → empty.
- Route: unknown key → empty `points`; needs the key like `get_history`.
- Frontend: `oddsTrend` — 2.05, 2.08, 2.12 → up, three scans; one point →
  `null`; another book's points are ignored; the line is escaped.
- `tests/test_scan_identity.py` unchanged and green.

**Acceptance.**
- [ ] All tests pass; `git status --short cache config/generated` empty
      after the suite.
- [ ] Step 0's count and step 7's three scans pasted, with the database
      size before and after.
- [ ] `grep -rn "odds_history" engine/` → no output (pasted): no guard or
      pricing code reads it.
- [ ] Close-out block and populated-ledger suite pasted, 0 failed.

**Do not.** Record every board; open SQLite outside `server.sqlite_store`;
write on the event loop; let a history failure fail a scan; feed the
history into any guard, alert or pricing decision; rebuild a board key from
stake fields; draw a chart library in (text and CSS only).

### REL1-9 Remove the Docker path

Status: Done · Band B · Gate: — (operator request 2026-11-21) ·
Depends: — · Size: S
Files: `Dockerfile`, `.dockerignore`, `docker-compose.yml`,
`scripts/docker_smoke.py`, `.github/workflows/docker.yml` (deleted);
`.github/workflows/release.yml`, `.github/dependabot.yml`,
`scripts/find_unused.py`, `scripts/lock_requirements.py`,
`requirements.lock`, `tests/test_deployment_assets.py`,
`tests/test_dependency_lock.py`, `tests/test_ci_hardening.py`,
`tests/test_workflow_pins.py`, `README.md`, `AGENTS.md`, `docs/DEPLOYMENT.md`,
`docs/RELEASE.md`, `docs/CI.md`, `docs/ACCEPTANCE.md`,
`docs/PRODUCTION_READINESS.md`, `fable_roadmap_prompt.md`, `CHANGELOG.md`.

**Why.** The operator never uses Docker and will not (2026-11-21: "remove
anything related to docker in the repo and remove mentions of it from the
documentation"). The image, Compose file, smoke script and Docker workflows
are maintenance with no user. This deletion is outside M11, so it has its
own row.

**Steps.**
1. Delete the five Docker files.
2. Release workflow: drop the `docker-smoke` job (image build, Trivy, smoke);
   the SBOM job stays. Dependabot: drop the `docker` ecosystem.
3. Tests: drop the assertions on the deleted files; keep every systemd,
   launcher, SBOM, lock-install and pin check.
4. Docs: Deployment becomes local checkout + systemd; Release and CI lose
   the Docker gates; the other live docs lose their mentions.
5. Dated records stay as written: `docs/archive/`, `docs/evidence/`,
   `research/` and closed execution-log rows.

**Acceptance.**
- [x] `git ls-files | grep -i docker` → no output (exit 1).
- [x] `git grep -il docker` outside `docs/archive/`, `docs/evidence/`,
      `research/` → `ROADMAP.md` only (this row and its log line).
- [x] Touched test files 73 passed; close-out: `pytest -o addopts=""` 2,938
      passed, 12 skipped in 211.19 s; ruff clean; mypy 329 files; three
      `--check` exit 0.

### REL1-10 Remove files with no further use

Status: Done · Band B · Gate: — (operator request 2026-11-21) ·
Depends: — · Size: S
Files: `fable_roadmap_prompt.md`, `ScraperLogic.md` (deleted);
`session-bcf4e4da-6f24-47c0-a59d-8141369cd421.json` (untracked, deleted);
the stale worktree `.claude/worktrees/recover-session-worktree-7242f2`
(removed); `ROADMAP.md`, `docs/SESSION_BRIEF.md`.

**Why.** The operator (2026-11-21): "remove unneeded files like
fable_roadmap_prompt.md … remove every file that has no use for the future
development". This deletion is outside M11, so it has its own row. Inventory:
`scripts/find_unused.py` reports 0 dead definitions and every
`scripts/*.py` named by CI, tests, code or docs, so no code is deleted. The
loose files:
- `fable_roadmap_prompt.md`: the one-off planning prompt for an earlier
  roadmap rewrite; named only by REL1-9's record.
- `ScraperLogic.md`: hand-written endpoint reference, last checked
  2026-11-12; wrong since SR12-6 (says Mozzartbet, Admiralbet and WWIN use
  Playwright); named only by `docs/archive/` and `research/` records. The
  adapters, `config/bookmaker_markets.json` and `MARKET_MAPPING.md` are the
  reference.
- `session-bcf4e4da-….json`: a 4.4 MB exported OpenCode chat session,
  untracked (operator chose deletion knowing it is not recoverable).
- The worktree at `427ae6a` (an ancestor of `main`, clean): a leftover
  session-recovery checkout that doubles every `grep -r` hit.

**Steps.**
1. `git rm` the two tracked files; delete the untracked export; remove the
   worktree with `git worktree remove` (no `--force`).
2. Leave dated records as written: `docs/archive/`, `docs/evidence/`,
   `research/` and closed execution-log rows (REL1-9's Files list included).
3. Keep: `Start Surebet.bat` / `start.sh` (launchers the dashboard names),
   `.github/workflows/browser.yml`, `scrapers/har_fixtures.py` and
   `scripts/capture_har.py` (the dormant browser path AGENTS.md keeps).

**Acceptance.**
- [x] `git ls-files fable_roadmap_prompt.md ScraperLogic.md` → no output.
- [x] `git worktree list` → `main` only (`3be565c [main]`).
- [x] `grep -rIl -e fable_roadmap_prompt -e ScraperLogic` outside
      `docs/archive/`, `research/` → `./ROADMAP.md` only.
- [x] Reference tests (`test_deployment_assets`, `test_readme_claims`,
      `test_ci_hardening`, `test_version`, `test_layering`,
      `test_find_unused`) 82 passed; ruff clean; full suite
      `pytest -o addopts=""` 2,962 passed, 10 skipped in 146.73 s.

**Do not.** Delete code (that is M11's job, with its rules); touch
`docs/archive/`, `docs/evidence/`, `research/` or `config/generated/`;
remove the worktree with `--force`.

### REL1-11 Delete the roadmap archive and the records nothing reads

Status: Done · Band B · Gate: — (operator request 2026-11-21) ·
Depends: REL1-10 · Size: S
Files: `docs/archive/` (5 files), 34 `docs/evidence/` entries,
`research/01_shared_infra.md`, `research/02_adapters.md`,
`research/03_fixtures_and_pain_points.md`,
`research/07_roadmap_migration_inventory.md` (deleted); `ROADMAP.md`,
`AGENTS.md`, `README.md`, `CHANGELOG.md`, `docs/NEXT_LLM_HANDOFF.md`,
`docs/PRODUCTION_READINESS.md`, `research/00_README.md`, `opencode.json`,
`docs/SESSION_BRIEF.md`.

**Why.** The operator (2026-11-21): "the archive folder isnt needed why not
remove it?", then chose on the dashboard to also remove the orphaned evidence
and the unreferenced research briefs. Measured before deleting: no code, test,
script or CI job reads `docs/archive/` (only docs link to it, plus a no-op
path filter in `scripts/find_unused.py`); 34 of the 58 `docs/evidence/`
entries (1.6 MB) are named by no tracked file outside `docs/archive/`; the
four research briefs are named only by `research/00_README.md`. The 24
evidence entries that tests, scripts or live docs read stay.

**Design.** Closed rows stay readable from git: every live link becomes
`git show 3be565c:docs/archive/<file>` (`3be565c` = `main` before this row).
Dated records that mention a deleted file (`docs/evidence/*.md`, closed log
rows, REL1-9/REL1-10) stay as written.

**Steps.**
1. `git rm -r` the archive, the 34 evidence entries and the four briefs.
2. Rewrite the live links (ROADMAP header table and open sections, AGENTS
   "Read first" and "Do not", README, CHANGELOG, NEXT_LLM_HANDOFF,
   PRODUCTION_READINESS, the research index); drop the `docs/archive/*` edit
   rule from `opencode.json`.

**Acceptance.**
- [x] `git ls-files docs/archive` → no output (55 tracked files removed, 548 → 493).
- [x] `git grep -n 'docs/archive'` outside `docs/evidence/` → only
      `git show 3be565c:` links, closed rows/log rows, this row and the
      `find_unused.py` filter.
- [x] No tracked file outside `docs/evidence/` names a deleted evidence
      entry or brief (only this row's Files list).
- [x] Reference tests 131 passed; `pytest -o addopts=""` 2,962 passed,
      10 skipped in 189.91 s; ruff clean; three `--check` exit 0.

**Do not.** Delete an evidence file a test, script or live doc names; edit
closed rows or log rows; touch `config/generated/`.

### REL1-12 Drop the duplicate Release workflow

Status: Done · Band B · Gate: — (operator request 2026-11-21) ·
Depends: — · Size: S
Files: `.github/workflows/release.yml` (deleted); `.github/workflows/ci.yml`
(a stale comment), `tests/test_deployment_assets.py`,
`tests/test_dependency_lock.py`, `docs/CI.md`, `docs/RELEASE.md`,
`ROADMAP.md`, `docs/SESSION_BRIEF.md`.

**Why.** The operator (2026-11-21) asked whether CI is needed; offered keep /
trim / remove, they chose "Keep CI, drop release.yml". `release.yml`'s one job
(`sbom`) is step for step the `sbom` job of `ci.yml`, and `ci.yml` runs on
every push with no branch or tag filter, so a `v*` tag push already builds the
`sbom-cyclonedx` artifact.

**Steps.**
1. `git rm .github/workflows/release.yml`.
2. `test_release_workflow_generates_the_sbom` checks `ci.yml`'s `sbom` job;
   `test_ci_and_sbom_install_the_locks` drops `release.yml`.
3. `docs/CI.md` and `docs/RELEASE.md`: the release proof is the `CI` run on
   the tag commit.

**Acceptance.**
- [x] `ls .github/workflows` → `browser.yml`, `ci.yml`.
- [x] `git grep -n release.yml` → only closed rows/log rows and this row
      (the "Current state" line now says "the tag's CI run").
- [x] Touched tests 38 passed; `pytest -o addopts=""` 2,962 passed,
      10 skipped in 204.15 s (populated ledger: same, 208.11 s); ruff and
      mypy clean; three `--check` exit 0.

**Do not.** Touch `ci.yml`'s jobs, `browser.yml` or `dependabot.yml`.

### SR12-6 Prematch scan at least 50 % faster end-to-end

Status: Done — prematch 225.1 → 75.6 s (−66 %), live 20.7 → 10.5 s, all
outputs proven identical · Band B · Gate: — (operator request 2026-11-21,
extended the same day) ·
Depends: — · Size: L
Files: `server/api.py` (stage internals), `scrapers/` (transport,
ratelimit, per-book tuning, adapter internals — SR12-6's extension rewrote
`scrapers/mozzartbet.py` onto the Mozzart portal API and moved
`scrapers/admiralbet.py` / `scrapers/wwin.py` to direct HTTP, with
`scrapers/wire_schemas.py` gaining the `MozzartBa*` models and
`scrapers/har_fixtures.py` going dormant), `config/bookmakers.py`
(transports), `engine/` analysis-pipeline internals as measured,
`scripts/record_scan.py`, `scripts/capture_har.py` (trim call),
`tests/` (mozzartbet budget/refresh, portal wire schemas with dated
`tests/fixtures/wire/mozzart_ba_*.json` captures, HAR books set,
admiralbet/wwin seams; the committed HAR fixtures deleted with the browser
pool empty — recoverable in git), `docs/HAR_REPLAY.md` (dormant),
`docs/evidence/2026-11-21-sr12-6-scan/` (new),
`docs/SESSION_BRIEF.md`, `CHANGELOG.md`.

**Why.** Operator request 2026-11-21, quoted: "Make BH_Arb's prematch scan at
least 50 % faster end-to-end without changing what it produces, covering both
halves of the wait: the scrape phase (nine books scraped concurrently; three
run through Playwright) and the analysis half (mapping learn, grouping,
certainty-gate guards, pricing, cache persist)." A fresh baseline is measured
first (whole-scan wall `bh_scan_duration_seconds`, per-stage
`bh_scan_stage_seconds` / `/api/status stage_seconds`, the
`scripts/scan_cost.py --days 7` per-book table, and a frozen
`record_scan` corpus replayed promptly); then the measured dominant costs are
attacked in descending order, re-measuring after each change and keeping only
changes that are faster with identical outputs.

**Design.**
- Allowed levers, quoted from the request: rewriting analysis-pipeline
  internals; concurrency, pagination and transport efficiency within endpoints
  the adapters already call; and SR7-2-style per-book rate/in-flight tuning on
  existing endpoints — provided per-scan request totals do not increase, no
  429/blocked appears, and every rate change is measured before and after.
- Off-limits, quoted: new URLs, parameters or endpoints (band C without a
  written operator approval line), stealth/TLS-impersonation/proxy tricks, and
  any change to the certainty gate, trust invariants, or group/surebet
  semantics — faster never means fewer correct results or a lower bar.
- Operator extension, 2026-11-21 (quoted): "Pay particular attention to
  Mozzartbet. The current implementation scrapes mozzartbet.ba. Investigate
  whether mozzart.ba or mozzartbet.com offer the same betting markets and
  odds, and whether either provides a faster or easier way to retrieve the
  data. Inspect their websites, network requests and available API endpoints.
  Experiment with whichever domain or retrieval method offers the best
  combination of speed, reliability and data coverage." This written
  instruction is the approval the row's unlock line waited for, scoped to the
  Mozzartbet retrieval path: inspecting and experimenting with the mozzart
  domains, their network endpoints and the transport (including moving the
  book off the shared browser when its own API answers plain HTTP), while the
  book's identity stays mozzartbet.ba unless another domain is proven to
  carry the same markets and odds. Every other Do-not below still stands.
- Every kept change must reproduce the same groups signature/counts and
  (when priced) surebets as the pre-change replay of the same frozen corpus,
  and per-scan request totals must not increase.

**Steps.**
1. Baseline: one real prematch scan (and one live scan for the live-path
   timing), pasted wall/stage/per-book numbers; frozen corpus in
   `docs/evidence/2026-11-21-sr12-6/` + cold replay of it before any change.
2. Attack the measured dominant costs in descending order; after each change
   re-measure (stage table, per-book table, request totals) and replay the
   frozen corpus; keep only faster-with-identical-output changes.
3. If the allowed levers are exhausted above a measured floor, report the
   floor, every attempt with before/after numbers, and what would unlock more.

**Tests.** Existing suite plus any new pure-helper tests the rewrites need;
`scripts/replay_mappings.py --cold --check` on the frozen corpus before and
after every kept change (exit 0, `false_merges: 0`); both ledger modes when
`engine/`, the ledger or `config/generated/` is touched.

**Acceptance.**
- [x] Pasted before/after output for whole-scan wall, per-stage and per-book
      timings and request counts — **met after the operator's same-day
      extension**: prematch **225.082 → 75.622 s (−66 %, target ≤ 112.5 s)**;
      stages scrape 136.3 → 30.1 / learn 16.7 → 8.4 / group 33.6 → 17.3 /
      skin 3.7 → 0.9 / integrity 26.0 → 15.4 / pricing 2.3 → 1.7 /
      persist 6.3 → 1.7; requests 1,227 → 147 (no increase anywhere, no rate
      raised, no 429/challenge in any scan). Per-book wall: mozzartbet
      136.3 → 30.1 (1,107 → 34 req) · admiralbet 62.1 → 13.4 (5 → 3) ·
      wwin 60.1 → 19.6 (46 → 45) · mbet 36.4 → 24.7 · betole 25.9 → 19.6 ·
      mdshop 26.0 → 18.3 · sportplus 22.1 → 18.3 · premier 18.8 → 16.2 ·
      maxbet 8.8 → 10.8. The first half of the row (analysis pipeline) had
      reached 192.7 s and was blocked at the floors below; the operator then
      directed the Mozzartbet retrieval investigation, which unlocked the
      scrape half. All tables: `docs/evidence/2026-11-21-sr12-6-scan/README.md`.
- [x] Identical results on the frozen corpus: the sanctioned
      `tests/fixtures/replay/2026-11-03 --cold --check` exits 0,
      `false_merges: 0` on both trees; my dated corpus
      (`docs/evidence/2026-11-21-sr12-6-scan/prematch-corpus.json`) replays
      with **identical reports on the pre-change and changed trees** (every
      field: groups_verified 1820, surebets_count 4, ledger_claims 7748,
      pairs 17803 evidence-backed / 17767 verified / 30 rejected / 6
      unresolved — the 6 unresolved are this corpus's own, present before
      the change, which is why `--check` exits 1 on it on both trees), and
      the offline signature harness is byte-identical (groups sha
      `5e9953cd78ecdbf3`, queue sha `703bc3dffbd310c1`, found 11136 /
      retained 2000 / actionable 64 / closeable 1260).
- [x] Close-out block green (full suite; populated-ledger suite if
      `engine/`/ledger/`config/generated/` touched; ruff; mypy; the three
      `--check` scripts): final state `pytest -o addopts=""` **2,938 passed,
      10 skipped in 145.84 s**; populated-ledger **2,938 passed, 10 skipped
      in 141.69 s (18 snapshots)**; ruff clean; mypy 330 files; three
      `--check` exit 0; `git status --short config/generated cache` empty
      (runtime-state baselines re-recorded by the acceptance scans are
      untracked by design); the sanctioned
      `replay_mappings.py tests/fixtures/replay/2026-11-03 --cold --check`
      exit 0, and the frozen corpus replays identical after the retrieval
      change (1820 / 4 / 7748, `false_merges: 0`, the same 6 own-unresolved
      pairs). The first half's close-out (2,938 passed, 12 skipped, 179 s,
      both ledger modes) also passed and is recorded in the execution log.
- [x] The live feed is not slower: live **20.714 → 10.542 s** (scrape
      12.2 → 5.6) on feeds of 773 → 764 matches, with every live analysis
      stage faster or equal and every live book a direct-HTTP read now
      (wwin 0.7 s, admiralbet 1.2 s; Mozzartbet never scans live, SR8-1).
      The earlier session's comparison (20.7 → 21.5 s on a growing feed,
      every live analysis stage faster) also stands.

**Do not.** Add a URL, parameter or endpoint outside the sanctioned Mozzartbet
retrieval-path exception above; touch the certainty gate, trust invariants or
group/surebet semantics; raise per-scan request totals; use stealth/TLS
impersonation/proxies; delete code outside M11 rules; commit or push (the
operator reviews the working tree).

### SR12-7 SR12-6 audit fixes

Status: Done (2026-11-21) · Band B · Gate: — (operator request 2026-11-21: "do an
audit of the codechange and if something needs improvments improve it";
operator confirmed www.mozzart.ba is another front end for the mozzartbet.ba
book) · Depends: SR12-6 · Size: S
Files: `scrapers/mozzartbet.py`, `scrapers/admiralbet.py`,
`engine/structural_drift.py`, `tests/test_mozzartbet_offer_budget.py`,
`tests/test_structural_drift.py`, `README.md`, this file,
`docs/SESSION_BRIEF.md`, `CHANGELOG.md`.

**Why (audit of `4cc4f81`).**
1. SR11-11's republish collapse was deleted on the grounds that the portal
   list has no duplicate ids. SR11-11 was never about duplicate ids: the book
   lists one match under a *second* event id with identical odds (274 of 767
   on 2026-11-17, 7 fixtures split into two verified groups). The portal is
   the same book, so the same transient state reaches the matcher again.
2. A transport-failed odds batch drops its 50 events with only a log line;
   `last_scrape_note` names it only after `ODDS_FAILURE_LIMIT` in a row
   (SR10-4: no silent truncation).
3. A `rate_limited` or `blocked` batch counts like any transport failure, so
   the walk keeps sending batches into a limiter or a challenge.
4. Batches land in completion order, so the published order (and which copy
   a collapse keeps) is not deterministic.
5. `structural_drift` caches the state file per process with no staleness
   check, so a save from one process overwrites baselines another process
   (an operator script beside the server) wrote.
6. Admiralbet decodes its ~31.5 MB football body on the event loop.
7. `README.md` still describes three browser books.

**Design.** (1) Collapse after the odds are read, on SR11-11's key: teams,
`startTime`, competition id and the sorted `(subgame id, value)` picks; a row
missing any part is never collapsed; the note counts drops. (2) Every failed
batch is counted in the note. (3) `rate_limited`/`blocked` halt the walk at
once (requests can only go down). (4) Results are flattened in batch order.
(5) The cache is keyed on the file's `(mtime_ns, size)`. (6) The decode moves
into the existing `offload`. (7) README text only.

**Tests.** `tests/test_mozzartbet_offer_budget.py`: two event ids with the
same key → one match, note names 1; same teams/kickoff, different odds → two;
one failed batch → note names it; a 429 batch halts at once; output order is
batch order. `tests/test_structural_drift.py`: an out-of-process rewrite of
the state file is seen by the next `observe`.

**Acceptance.**
- [x] Tests above green (7 new tests, each failing on `4cc4f81` and passing
      now); close-out block: `pytest -o addopts=""` **2,945 passed, 10
      skipped in 152.63 s**; ruff clean; mypy 330 files; three `--check`
      exit 0; `replay_mappings.py tests/fixtures/replay/2026-11-03 --cold
      --check` exit 0. Ledger and `config/generated/` untouched, so no
      populated-ledger run.
- [ ] Not measured: a real scan. The collapse only fires while the book
      republishes (transient, 0 on most days), so the next scan's note is
      the check.

**Do not.** Touch the matcher, the gate or the merge pass; dedup on names
alone; add a request.

### SR12-8 Parse the mapping ledger once per scan, not three times

Status: Done (2026-11-21) · Band B · Gate: — (operator request 2026-11-21, "Ledger
load once", from the post-SR12-7 brainstorm) · Depends: — · Size: S
Files: `engine/mapping_evidence.py`, `engine/matcher.py`,
`engine/mapping_learner.py`, `server/api.py` (`learn_scan_mappings`),
`server/mapping_coverage.py`, `tests/test_shared_ledger.py` (new), this
file, `docs/SESSION_BRIEF.md`, `CHANGELOG.md`.

**Why (measured 2026-11-21).** `config/generated/mapping_evidence.json` is
50.5 MB (17,770 claims, 98,047 evidence items); one `MappingLedger().load()`
takes **1.7 s**. A scan parses it three times: `learn_scan_mappings` (its own
copy, which it mutates and saves), the `MatchMatcher()` that `learn()` builds
only to normalize names (normalization never reads the ledger), and the
grouping `MatchMatcher()`. Every `/api/verify` re-check parses it once more.
Stage walls at 18:2x UTC: live learn 6.09 s / group 4.17 s of 18.9 s;
prematch learn 9.38 s / group 11.87 s of 48.6 s.

**Design.** One read-only shared ledger per file version in
`engine.mapping_evidence` (`shared_ledger(path)`), keyed by the file's
`(inode, mtime_ns, ctime_ns, size)` like the existing Diagnostics cache, which
now delegates to it. `MatchMatcher` reads it by default and takes an explicit
`ledger=`; `learn()` hands its own ledger to the normalizing matcher. After
`learn_scan_mappings` saves, it offers its saved ledger to the shared slot,
but only if the file on disk is still the one it wrote (inode, mtime and size
of the written temp file), so a concurrent writer can never pair its file
with another process's claims. The learner still parses its own private copy:
the shared object is never mutated.

**Tests.** `tests/test_shared_ledger.py`: a second read of an unchanged file
is the same object and parses nothing; a rewrite reloads; a saved learner
ledger is offered and the next matcher parses nothing; it is not offered
when another write replaced the file after the save; the offered ledger
answers `is_accepted` exactly like a fresh load for every claim; `learn()`
parses no ledger for normalizing.

**Acceptance.**
- [x] Tests above green (7 in `tests/test_shared_ledger.py`, incl. the
      `engine/../config` spelling the matcher uses — the first real scan
      missed the cache on it and was fixed before acceptance); close-out:
      `pytest -o addopts=""` **2,952 passed, 10 skipped in 145.59 s**;
      populated ledger **2,952 passed, 10 skipped in 143.11 s**; ruff clean;
      mypy 331 files; three `--check` exit 0; sanctioned replay exit 0.
- [x] Parses counted: offline learn + group on HEAD **3**, after **1**; real
      `record_scan.py live prematch` with `MappingLedger.load` counted:
      **2 parses for two scans** (1.82 s, 2.03 s — the learner's own copies).
- [x] Real scans (18:46 UTC, same process, live then prematch), before →
      after: live learn **6.09 → 4.16**, group **4.17 → 2.42**, total
      18.92 → 13.67 s (scrape 7.51 → 6.22; 1,080 → 1,018 listings);
      prematch learn **9.38 → 7.36**, group **11.87 → 10.21**, total
      48.56 → 44.19 s (scrape 19.47 → 18.39; 6,741 → 6,876 listings,
      1,155 → 1,254 groups). Processing (total − scrape): live 11.41 → 7.45 s,
      prematch 29.09 → 25.80 s. No errors; 2 / 1 surebets.

**Do not.** Mutate the shared ledger; change what the gate reads, the
learner's evidence or the save format.

### SR12-9 Cardinality quarantine for football only

Status: Done (2026-11-21) · Band B · Gate: — (operator instruction 2026-11-21,
quoted: "remove the implementation of cardinality_drop for other sports than
football") · Depends: — · Size: S
Files: `engine/coverage_budget.py`, `tests/test_cardinality_floor.py`, this
file, `docs/SESSION_BRIEF.md`, `CHANGELOG.md`.

**Why (measured 2026-11-21 18:46 UTC).** The SR4-5 cardinality floor turns a
flag for any sport into a whole-book `cardinality_drop` quarantine. The
evening prematch scan flagged **tennis** only (maxbet 54 vs baseline 352,
mbet 35 vs 124), which removed both books' football prices from pricing too;
with sportplus still recovering and mozzartbet recovering, the scan priced
1 surebet.

**Design.** `cardinality_book_reasons()` turns only football flags into the
quarantine reason. Every sport is still evaluated and its flags stay in the
coverage report, metrics and Diagnostics; a basketball or tennis drop no
longer quarantines the book. The certainty gate, the coverage budget and the
other feed-integrity reasons are unchanged.

**Tests.** `tests/test_cardinality_floor.py`: a tennis-only event drop is
flagged but quarantines nothing; a football drop still quarantines.

**Acceptance.**
- [x] Tests above green (the tennis test fails on the old code); close-out:
      `pytest -o addopts=""` **2,953 passed, 10 skipped in 147.27 s**; ruff
      clean; mypy 331 files; three `--check` exit 0. Ledger untouched.
- [ ] Not measured: a real scan. The books already quarantined keep their
      SR11-6 recovery streak; the next healthy scans release them.

**Do not.** Drop the non-football flags from the report; change thresholds or
the recovery streak.

### SR12-10 Lift a book's recovery by hand; quarantined books stand out

Status: Done (2026-11-21) · Band B · Gate: — (operator instruction 2026-11-21,
quoted: "add an option to the UI to manually lift the three scan recovery,
also make quarantined books stand out in the user interface") · Depends: — ·
Size: S/M
Files: `engine/feed_integrity.py`, `server/api.py` (one route),
`frontend/js/app.js`, `frontend/js/i18n.js`, `frontend/css/style.css`,
`tests/test_feed_integrity_lift.py` (new), `tests/test_frontend_*.py` as
touched, this file, `docs/SESSION_BRIEF.md`, `CHANGELOG.md`.

**Why.** After an unhealthy scan the SR11-6 recovery keeps a book out of
pricing for `FEED_INTEGRITY_RECOVERY_SCANS` (3) healthy scans. On 2026-11-21
four of nine prematch books were out at once (one recovering, three on
`cardinality_drop`), and the strip that names them is a row of small pills.

**Design.**
- `engine.feed_integrity.lift_recovery(entry, now)`: only a book whose state
  is `quarantined` with `recovering` as its first reason (no critical reason
  in its last scan) is lifted: state `healthy`, streak set to the recovery
  count, `lifted_at` stamped, one history row `manual_lift`. Any other state
  returns `None`; a book quarantined for a current fault cannot be lifted.
- `POST /api/feed-integrity/{mode}/{bookmaker}/lift`, `admin` scope (like the
  book toggles), audited, persisted; 404 unknown book, 409 not recovering.
  It takes effect from the next scan: the cached surebets were priced without
  the book and are not re-priced.
- UI: a quarantined book's pill in the feed-integrity strip is solid red
  with a "not priced" mark, recovering ones show the streak (n/3) and a
  **Lift recovery** button (confirm dialog); the Settings bookmaker chips
  carry a "Quarantined" tag. Bosnian strings added.

**Tests.** `tests/test_feed_integrity_lift.py`: recovering → healthy and the
next healthy scan keeps it healthy; a current fault is not liftable (409);
unknown book 404; the route needs `admin` when a key is configured; the next
unhealthy scan quarantines again.

**Acceptance.**
- [x] Tests above green (`tests/test_feed_integrity_lift.py`, 6 tests);
      close-out: `pytest -o addopts=""` **2,959 passed, 10 skipped in
      153.14 s** (Node 22 frontend tests ran); ruff clean; mypy 332 files;
      three `--check` exit 0.
- [x] UI checked on seeded data (port 8765, saves stubbed, no scan): strip
      title "FEED INTEGRITY — 2 NOT PRICED", solid red pills with "not
      priced", Mozzartbet "recovering (1/3)" with **Lift recovery**; the click
      lifted it (strip → "1 NOT PRICED"); Settings chip "MaxBet ·
      Quarantined"; `cardinality_drop` now reads "football listings dropped".
      `cache/feed_integrity.json` untouched by the check.

**Do not.** Lift a quarantine with a current reason; touch the certainty
gate, the thresholds or the recovery count; re-price cached results.

### SR12-11 Build the review-candidate queue after the surebets are published

Status: Done (2026-11-21) · Band B · Gate: — (operator instruction 2026-11-21,
quoted: "Move the Diagnostics candidate queue off the path to surebets") ·
Depends: — · Size: S
Files: `server/api.py` (`run_scan`, `_finalize_stage`, `_persist_scan_state`,
`_scan_metrics_stage`), `tests/test_scan_candidates.py`, this file,
`docs/SESSION_BRIEF.md`, `CHANGELOG.md`.

**Why.** `_candidates_stage` (the review-queue pair walk) runs between the
integrity stage and pricing, and the dashboard reloads the surebets only when
`is_scanning` turns false. The 2026-11-21 prematch scan spent 5.59 s in the
"integrity" mark, which covers integrity plus this queue; the queue is
diagnostics and never changes what is priced.

**Design.**
- The scan prices, publishes its caches and alerts, and clears `is_scanning`
  first; then the same `run_scan` call builds the queue (worker thread),
  records its gauges and stage time (`candidates`) and writes the history row
  and candidate trend, which carry the queue counts.
- A per-mode tail lock: the next scan of the same mode waits for the
  previous tail before `_scan_setup`, so the queue, `candidate_totals` and the
  status the history row reads are never mixed between two scans.
- A failed scan still writes no history row; a failed queue build is still a
  scan error that empties the queue (in the history row's errors).

**Tests.** `tests/test_scan_candidates.py`: `is_scanning` is already false
when the queue build starts and the surebets are already in the cache; the
history row carries this scan's queue counts; a second scan waits for the
first tail.

**Acceptance.**
- [x] Tests above green (3 new in `tests/test_scan_candidates.py`;
      `tests/test_health_cache.py` now counts the tail's health reset);
      close-out `pytest -o addopts=""` **2,962 passed, 10 skipped in
      151.41 s**; ruff clean; mypy 332 files; three `--check` exit 0.
- [x] One prematch scan (`scripts/record_scan.py prematch`, 2026-11-21):
      `integrity` **1.325 s** (was 5.59 s with the queue inside it),
      `candidates` **4.647 s** after publish; total to publish **41.83 s**
      (scrape 17.29, learn 7.77, group 12.20, skin 0.82, pricing 0.62,
      persist 1.78).

**Do not.** Change what the queue contains, the gate, or pricing.

## Band C — rows that wait for the operator

Each row ends in the exact approval line the operator can paste. The
executor never writes that line and never starts the row without it.

### REL1-7 Licence file and responsible-gambling notice

Status: Not started · **Band C** · Gate: operator (legal wording) ·
Depends: — · Size: S
Files (once approved): `LICENSE` (new), `README.md` (one short section),
`frontend/index.html` + `frontend/js/i18n.js` (one footer line, only if
approved), `tests/test_deployment_assets.py`.

**Why.** `ls LICENSE*` finds nothing, so nobody but the author has a stated
right to use or change the code; and a betting tool that looks professional
normally carries one line saying it is for adults and gives no guarantee.
Since its 2026-11-26 rewrite the README says BH_Arb is advisory only (it
never logs in, places a bet or moves money) and that a listed surebet is not
a guarantee or a recommendation; nothing says it is for adults (`grep -i
"adult\|18+" README.md frontend/index.html`, 2026-11-28: no match). Both are
legal wording, which the 2026-11-16 delegation keeps with the operator.

**Recommended decision (planner Fable, 2026-11-16).** *Licence options:* (a)
keep it private — add a `LICENSE` that says "All rights reserved; private
use by the owner"; (b) a permissive open-source licence (MIT); (c) a copyleft
one (AGPL-3.0, so a hosted copy must publish its changes). *Pick:* (a) unless
the operator intends to publish; it is the only option that changes nothing
about who may use the code today. *Notice options:* (1) no notice; (2) one
neutral line in the README and the Settings drawer: "For adults (18+).
Betting involves risk; a surebet can still lose money if a price moves, a bet
is voided or a stake is limited. This program gives no guarantee." *Pick:*
(2), with the operator's own final wording in English and Bosnian.
*Approval line to paste under this paragraph (edit the choices):*
`Approved REL1-7: licence = all rights reserved; notice = option 2 with this wording: "<text EN>" / "<text BS>", <date>`.

**Design (after approval).** Exactly the approved licence text and the
approved sentence, in the places listed under Files; a test that the README
section and the i18n pair exist.

**Acceptance (after approval).**
- [ ] The approved wording appears verbatim; nothing else was added.
- [ ] Close-out block pasted, 0 failed.

**Do not.** Write, paraphrase or "improve" legal or responsible-gambling
wording yourself; pick a licence; add age verification, self-exclusion
features or links to third parties without the operator's text.

### SR12-2 Two Betradar ids for one fixture

**Status:** Not started · **Band C** · **Gate:** operator (trust rule:
`betradar_mismatch`) · **Depends:** SR12-1 · **Size:** S.

**Why (measured 2026-11-18, 03:01 UTC cache).** Three fixtures are two
verified groups each because the books publish two different 8-digit ids with
identical names, league and kickoff: Vizela–Feirense (MDShop, AdmiralBet,
SportPlus, WWIN `76536152`; Betole, MaxBet `72531680`), Sochaux–Dunkerque
(MDShop/AdmiralBet `72037468`; SportPlus/WWIN/MaxBet `75009686`),
Nantes–Grenoble (`76878922` vs `72037462`). The id-less books (Mozzartbet,
MBet, Premier) can join only one half. SR11-9 recommended keeping the rule.

**Recommended decision.** Keep `betradar_mismatch` a hard reject unless both
listings name both teams exactly (`_exact_raw_teams`), carry the same
categories, kick off at most 5 minutes apart and are in the same or an
equivalent league; then the id conflict is recorded as evidence
(`betradar_conflict_exact_fixture`) and the pair is judged like an id-less
pair. Two different groups with a conflicting id never merge otherwise.
Approval line: `Approved SR12-2 exact-fixture Betradar conflict, <date>`.

### SR12-3 A football group's clock is not one book's clock

**Status:** Not started · **Band C** · **Gate:** operator (trust rule: the
kickoff gate) · **Depends:** SR12-1 · **Size:** S.

**Why (measured 2026-11-18).** `CertaintyGate._group_kickoff_reason` keeps the
first member's clock as the only reference for football. A member that joined
on a shared Betradar id may carry a clock an hour off, and every id-less
listing is then refused `kickoff_delta`: Juárez–Atlas (SportPlus 02:00
anchors; eight books 03:00, so Mozzartbet/MBet/Premier form a second group),
Tijuana–Atlante (03:00 / 04:00 / 05:10 across books), Gazelle–Aigle Moungo
(WWIN 12:00 anchors; SportPlus, Mozzartbet, Premier 13:00).

**Recommended decision.** For football, as for the other sports already, a
candidate passes the group clock when it is inside the verified window of a
member that the group proved on a shared Betradar id or of the anchor itself;
the pair check against that member still runs. Approval line:
`Approved SR12-3 football group clock from id-proven members, <date>`.

### SR12-4 The learner's league-ambiguity rule follows its own comment

**Status:** Not started · **Band C** · **Gate:** operator (accepted evidence
semantics) · **Depends:** SR12-1 · **Size:** S.

**Why (measured 2026-11-18, `config/generated/mapping_evidence.json`).**
**2,597 of 2,834** `league_equivalence` claims are quarantined
`ambiguous_league_name`. `engine/mapping_learner.learn` quarantines a name
that has more than one partner across *all* books, but with nine books one
competition has up to eight spellings, so nearly every name is "ambiguous".
Its comment states the intended rule ("a league name that *one book* uses for
two different competitions"), which `scripts/derive_mappings.py` implements:
ambiguous only when, inside one other book, the name pairs with two names of
different competitions (stage suffixes folded).

**Recommended decision.** Use the per-book, stage-aware rule in the learner;
the claims it releases are still only league evidence (teams, kickoff,
category and links are proven separately). Approval line:
`Approved SR12-4 per-book league ambiguity in the learner, <date>`.

### SR12-5 The learner may use a rule-proven slot as its "exact" slot

**Status:** Not started · **Band C** · **Gate:** operator (accepted evidence
semantics) · **Depends:** SR12-1 · **Size:** S.

**Why (measured 2026-11-18).** The learner learns an alias only when the
other slot is spelled identically. Fixtures whose other slot differs only by a
designator the gate already accepts never teach anything: MaxBet
`Salmantino – CD Puertollano` vs `Salamanca – Puertollano`, `Bengaluru FC –
Mumbai City FC` vs `Bengaluru – Mumbai`, Betole `Holyhead – Bala` vs
`Holyhead Hotspur – Bala Town`. Mozzartbet, MBet and Premier carry no Betradar
id, so for them this is the only way to learn.

**Recommended decision.** A slot the gate proves by `designator` or
`abbreviation` (never `qualifier`, never another learned alias) counts as the
exact slot; corroboration rules are unchanged. Approval line:
`Approved SR12-5 rule-proven slot in the learner, <date>`.

### Follow-up: SR11-10 Nations League recount

SR11-10 (pooled `nations_league` id may match one division on an exact
fixture) is `Done`; its row is archived in `git show 3be565c:docs/archive/ROADMAP_2026-11-20.md`.
One box stays unticked: a real scan counting Nations League split fixtures
before/after was impossible on 2026-11-18 (0 Nations League listings). On the
first scan that lists Nations League games (next window March 2027), count
the split fixtures and paste the result in the execution log. No code change.

### Deferred and waived (N2-4, P1-6)

N2-4 (seven-day opportunity baseline) is **deferred** and P1-6 (24-hour soak)
**waived** by operator decision (2026-11-05, 2026-11-04). Do not start or
un-waive either without an explicit instruction; both block readiness
criteria 2 and 8. Their sections are in `git show 3be565c:docs/archive/ROADMAP_2026-11-11.md`;
the soak harness is in `docs/SOAK.md`.

### Open questions for the operator (no row yet)

- **The two measurement passes** (phone, accessibility) in the Ideas table
  below each need one line from you.

## M11 rules (read before every M11 row)

M11 (codebase reduction) is `Done` and archived
(`git show 3be565c:docs/archive/ROADMAP_2026-11-17.md`; result in
`docs/evidence/2026-11-16-m11-result.md`); no M11 row is open. The rules stay
because `AGENTS.md` points here and any future `M11-*` row works under them.
**The operator's request of 2026-11-16 is the written decision for every M11
row:** a deletion that follows these rules needs no further approval. If the
operator writes "keep <feature>" under a row, mark it `Declined` and move on.

**Never deleted or weakened (keep list).**
1. The trust machinery and the ten invariants: the checks in
   `engine/certainty.py` (except the dead reviewed-alias input M11-6 removes),
   `engine/matcher.py` grouping, `engine/deeplinks.py`,
   `server/deeplink_verifier.py`, `server/leg_link_check.py`,
   `engine/destinations.py`, `engine/price_guard.py`, `engine/stale_price.py`,
   `engine/feed_integrity.py`, `engine/skin_detection.py`, the pricing rules in
   `engine/arbitrage.py` and `engine/pricing_invariant.py`, market identity and
   settlement, and the API key guard (`server/app.py`, `server/auth.py`).
2. Every item in AGENTS.md → "Shared building blocks".
3. Whatever CI or the Verify list runs:
   `generate_market_mapping_doc`, `refresh_fixtures`, `audit_admissibility` (and
   `measure_sports`, which it imports), `lock_requirements`,
   `check_test_isolation`.
4. Scripts an open row, a readiness criterion or an operator doc uses:
   `record_scan`, `pairing_audit`, `price_check`, `replay_mappings`,
   `scan_cost`, `capture_market_fixtures`, `capture_har`, `evaluate_matching`,
   `opportunity_baseline` (N2-4), `soak` (P1-6), `live_canary`,
   `verify_deeplinks`, `sweep_links`, `audit_deeplinks`,
   `candidate_remediation`, `maintenance`, `a11y_audit`,
   `generate_market_registry`.
5. Runtime and operator state: `cache/`, `config/generated/`, and the curated
   `config/*.json`. A config key may go only together with the code that read
   it; human-reviewed data (`config/team_alias_reviewed.json`,
   `team_alias_allowlist.json`, `league_*.json`, `team_mappings.json`) is never
   deleted by M11. An existing SQLite table is never dropped: a retired feature
   just stops reading and writing it.
6. Records: `docs/evidence/`, `docs/ACCEPTED_LIMITATIONS.md`,
   the `research/` briefs, the execution log.
7. Tests that pin a trust invariant, an accepted limitation, fail-closed
   behaviour, the coverage floor or a README claim about kept functionality. A
   test goes only together with the code it tests, or is merged (parametrised)
   without losing a case.
8. `fail_under` in `pyproject.toml` is never lowered.
9. Features in use or needed for unattended running stay: the bet log, alerts,
   the review queue, maintenance, metrics, multi-sport (basketball and tennis
   produced surebets on 2026-11-13).

**Proof before any deletion** (write the evidence under the row):
1. It is listed by `python scripts/find_unused.py` or named by the row, and
   `grep -rnw "<name>" --include=*.py --include=*.js --include=*.html --include=*.json --include=*.yml --include=*.toml --include=*.md . | grep -v "^./.venv/"`
   shows no use outside its own definition, its own tests and docs that only
   describe it.
2. No dynamic use: it is not an `/api` route the frontend calls
   (`grep -n "/api/<path>" frontend/js/app.js`), not named in
   `config/bookmakers.py`, not a string in `getattr` / `monkeypatch.setattr`
   (`grep -rn '"<name>"' tests server`), not an override of a base-class
   method, not a test seam another test needs (reset/inject helpers stay).
3. Restore point recorded before a file is deleted:
   `git log -1 --format=%h -- <path>` (paste it into the log). Until the
   operator commits, `git checkout HEAD -- <path>` restores it.
4. After each batch: the touched test files, `ruff check .`, `mypy .`. At the
   end of the row: the full Verify list; `BH_ARB_TEST_RUNTIME_LEDGER=populated
   python -m pytest` when `engine/` or `config/` changed; and coverage **once**
   (`python -m pytest --cov -q | tail -3`, total ≥ `fail_under`). This is the
   one place an M11 row runs `--cov` (AGENTS.md test cadence allows it).
5. Behaviour identity when `engine/` or scan code in `server/` changed:
   `python scripts/replay_mappings.py tests/fixtures/replay/2026-11-03 --cold --check`
   exits 0 with `false_merges: 0`, `tests/test_e2e_certified.py` passes.
6. No dangling reference: afterwards `grep -rn "<name or path>" README.md
   AGENTS.md ROADMAP.md docs/*.md frontend` finds nothing (or the sentence was
   updated in the same batch; `docs/evidence/` keeps its
   historical mentions). Run `tests/test_readme_claims.py` whenever README.md
   changes, and update the AGENTS.md map table when a listed module goes.

**Batches and stop rules.** One module, script or feature slice per batch,
≤ ~400 deleted lines. A batch that breaks anything is **reverted**, not fixed
forward. A candidate that fails twice is written under the row as `kept:
<reason>` and the row continues with the next candidate (unlike other rows, a
kept candidate does not block an M11 row). Never delete and re-add the same
thing under a new name. Measure each row with the line-count command in the
evidence file (§1) and paste the before/after table into the log.

## Ideas — the operator picks

None is queued. To have one built, write one line here (for example
`Build "phone pass", <date>`) and the planner turns it into a row. Every idea
keeps every trust invariant: no login, no placement, no evasion, identity
gates unchanged.

| Idea | Why it helps | Effort | Why it is not a row yet |
|---|---|---|---|
| **A phone pass** — measure the slip, the Bets tab and the new filters on a 390 px screen in a real browser and fix what does not fit | The operator places bets from a phone | S after the measurement | Needs a browser run against a populated dashboard; UX1-11 measured the six styles at 390 px on 2026-11-17 and fixed one overflow |
| **An accessibility pass** | `scripts/a11y_audit.py`, `docs/ACCESSIBILITY.md` and `tests/test_accessibility_axe.py` exist | S after the measurement | Same: needs the measured list first |

### Considered and not queued (2026-11-15 … 2026-11-17)

- **Splitting `frontend/js/app.js` into modules, or splitting `verify_links`,
  `verify_surebet`, `renderSlip`.** The node tests load the shipped file and
  read functions as text; a split rewrites them for no operator-visible gain.
- **Moving `server/api.py`'s module state into objects** (~70 module-level
  mutable names, 14 `global`s). Tests and `scripts/record_scan.py` patch
  `api.<name>` directly. Revisit when a row must touch that state anyway.
- **Football Asian handicap.** Only SportPlus emits football AH (whole lines,
  2026-11-13); MBet's is three-way and declined (SR10-8). New market work
  needing a capture.
- **New leg-link routes** for the generic cells (SportPlus ×2, Premier ×2,
  Mozzartbet live, Betole live): each needs a dated browser proof
  (`docs/DESTINATIONS.md`).
- **Design tokens.** `style.css` already defines colours on `:root`; three
  fallback hex values remain. Not a row.
- **`/api/results`, `/api/health` cost and the 30 MB JSON state files.**
  Measured 2026-11-17: 18 ms / 75 ms per request, 0.3–0.9 s load and
  0.4–0.5 s dump per file, written off the loop. Not a problem.
- **"Re-check all".** Seven books re-read the whole adapter on a verify
  (Mozzartbet ~835 requests on 2026-11-17); doing that for every row
  multiplies traffic the next scan spends anyway.
- **Grouping the list by match.** Changes the listbox, keyboard handling and
  every row test; the search box already narrows to one match.
- **A hedge calculator or editable stake presets.** The slip already
  re-plans around the odds and stake typed in; UX2-1 keeps the default stake.
- **A help page or guided tour.** UX2-10 hints plus `docs/OPERATOR_GUIDE.md`.
- **Web Push.** Needs VAPID keys, a subscription store and a push service;
  Telegram already does it (`docs/ALERTING.md`), M12-3 makes it checkable.
- **"My books" (UX2-3) and "Hide" (UX2-8) on the Other sports tab.** That tab
  has its own filter code and 0 – 2 surebets a scan; revisit when it is used.

From the 2026-11-12 research on comparable projects, already built:
kickoff-aware scheduling (M10-11), the near-miss list (M10-12, M10-14), "Fit
to book limits" (M10-13), re-alerting only when the edge moves, keeping a
pulled price off the board. Rejected from it: see below.

## Rejected (do not reopen without the operator)

| Option | Reason | Brief |
|--------|--------|-------|
| Adopt Scrapy, Crawlee or Crawl4AI | Own adapters and trust gates; borrow patterns only | `research/04_http_reliability_research.md`, `research/05_browser_automation_research.md` |
| `curl_cffi`, playwright-stealth, camoufox, nodriver, undetected-chromedriver, proxy rotation | Evasion; trust invariant 9 | `research/04_http_reliability_research.md`, `research/05_browser_automation_research.md` |
| `hishel` HTTP caching for prices | Prices must be fresh | `research/04_http_reliability_research.md` |
| `backoff` | Archived | `research/04_http_reliability_research.md` |
| `aiobreaker` / `pybreaker` | Abandoned / sync-only | `research/04_http_reliability_research.md` |
| prometheus-client, structlog, OpenTelemetry | In-house registry and JSON logs cover it | `research/04_http_reliability_research.md` |
| Pact, Schemathesis | Need a cooperating provider or a spec | `research/06_parser_contract_testing_research.md` |
| pandera, Great Expectations | Wrong shape | `research/06_parser_contract_testing_research.md` |
| Browserless | SSPL, remote browser not needed | `research/05_browser_automation_research.md` |
| Selenium, pydoll | No gain over Playwright | `research/05_browser_automation_research.md` |
| Auto-placement, the scanner or the filler logging in to a bookmaker, stored credentials, pressing "place" (or any submit) on a bookmaker page, account-limit evasion (rotating accounts, "mug bets", stake shaping to avoid detection) | Trust invariant 9; "help placing bets" means manual assistance only (2026-11-16 plan). Narrowed by the operator on 2026-11-28: putting the pick on the slip and typing the planned stake is allowed (the ticket filler, `cfde38b`, run by the operator's own click; it never presses place). The operator logging in to their own account in their own browser is not forbidden and the filler works on such a page; only the tool doing the login, or keeping credentials, stays rejected | `AGENTS.md` → Trust invariants; `docs/DESTINATIONS.md` → Ticket filler |
| Reading a bookmaker account (balance, open bets, limits) to fill the bet log or the exposure table | Needs a login; trust invariant 9 | `docs/BET_LOG.md` |
| Auto-settling logged bets from scraped scores | No result feed is captured; a wrong result silently corrupts P/L | UX1-2 |
| "Rotate sports so books do not notice" (vorn-surebet-finder) | Account-limit evasion; trust invariant 9 | 2026-11-12 research |
| Fuzzy-only matching (danielcardeenas/surebet) | A fuzzy score alone never confirms identity; trust invariant 5 | 2026-11-12 research |

## Execution log

Older entries are in the archives: before 2026-11-11 in
`ROADMAP_2026-11-11.md`, 2026-11-11 … 11-13 in `ROADMAP_2026-11-15.md`,
2026-11-15 … 11-17 in `ROADMAP_2026-11-17.md`, 2026-11-17 … 11-18 in
`ROADMAP_2026-11-20.md`.

| Date | Task | Result | Notes |
|------|------|--------|-------|
| 2026-11-21 | SR12-11 review-candidate queue off the path to surebets (operator instruction) | Done | `run_scan` = `_scan_and_publish` (prices, publishes, clears `is_scanning`) then `_candidates_tail` (queue build, its gauges and `candidates` stage time, history row + candidate trend); a per-mode tail lock makes the next scan wait. Prematch scan: integrity 5.59 → 1.33 s, queue 4.65 s after publish, total to publish 41.83 s. Suite 2,962 passed, 10 skipped; ruff, mypy, checks green. |
| 2026-11-21 | SR12-10 manual recovery lift + quarantined books stand out (operator instruction) | Done | `engine.feed_integrity.lift_recovery()` (recovering only; a current fault is refused), `POST /api/feed-integrity/{mode}/{book}/lift` (admin, audited, persisted; effect from the next scan), strip: quarantined first, solid red, n/N streak, Lift recovery button, title counts books not priced; Settings chips tagged Quarantined; `cardinality_drop` label + 7 Bosnian strings. Suite 2,959 passed, 10 skipped; ruff, mypy, checks green; seeded UI check passed. |
| 2026-11-21 | SR12-9 cardinality quarantine for football only (operator instruction) | Done | `cardinality_book_reasons()` skips non-football flags; every sport is still evaluated and reported. Trigger: the 18:46 UTC prematch scan quarantined maxbet and mbet on tennis-only drops (54 vs 352, 35 vs 124). `pytest -o addopts=""` 2,953 passed, 10 skipped; ruff, mypy, three checks green. No real scan. |
| 2026-11-21 | SR12-8 parse the mapping ledger once per scan (operator request) | Done | 50.5 MB ledger, 1.7 s per parse, 3 parses per scan → 1 (offline count 3 → 1; real two-scan run 2 parses). `engine.mapping_evidence.shared_ledger()` (read-only, keyed by resolved path + inode/mtime/ctime/size; the Diagnostics cache delegates to it), `MatchMatcher(ledger=)`, `learn()` lends its ledger to the normalizer, `learn_scan_mappings` offers its saved ledger via `share_saved()` only while the file is the one it wrote. Live processing 11.41 → 7.45 s, prematch 29.09 → 25.80 s (learn 6.09 → 4.16 / 9.38 → 7.36, group 4.17 → 2.42 / 11.87 → 10.21). Suite 2,952 passed in both ledger modes; ruff, mypy, checks, replay green. `/api/verify` now reuses the parse too (not measured). |
| 2026-11-21 | SR12-7 SR12-6 audit fixes (operator request) | Done | Audit of `4cc4f81`. Fixed: SR11-11 republish collapse restored on the portal flow (it was dropped on a duplicate-id argument; SR11-11 is a second event id with identical odds); a failed odds batch is named in the scrape note; a `rate_limited`/`blocked` batch fails the book at once (no further batches); output in batch order, not completion order; `structural_drift` state cache stamped with `(mtime_ns, size)`; Admiralbet's ~31.5 MB decode moved off the event loop; README browser claims updated. Checked and left as is: matcher window pruning (exact against the scorer's `> KICKOFF_WINDOW_MINUTES` gate on `group.kickoff`), learner shallow snapshot and copy, evidence marker cache, skin dict join, json one-shot writes, candidates walk. `pytest -o addopts=""` 2,945 passed, 10 skipped in 152.63 s; ruff clean; mypy 330 files; three `--check` exit 0; sanctioned replay exit 0. No real scan run. |
| 2026-11-21 | SR12-6 prematch scan speed (operator request: ≥50 % faster end-to-end, same outputs) | **Done — prematch 225.082 → 75.622 s (−66 %), live 20.714 → 10.542 s, 1,227 → 147 requests, outputs identical.** Baseline (cold, 23:48 UTC): prematch **225.082 s** (scrape 136.327 / learn-label 16.697 / group 33.648 / skin 3.740 / integrity 26.027 / pricing 2.337 / persist 6.274), 10,884 listings / 1,808 groups / 5 surebets, 1,227 req / 690.8 MB; live 20.714 s. Per-book prematch wall: mozz 136.33 (1,107 req, 317 MB) · admiralbet 62.11 · wwin 60.12 · mbet 36.43 · mdshop 26.02 · betole 25.92 · sportplus 22.11 · premier 18.76 · maxbet 8.83. Offline analysis profile on the frozen corpus: learn (steady ledger) 18.6 · group 30.2 · candidates 19.5 · skin 3.4 · stale 2.6 · cache write 4.3. Kept changes (each measured, outputs byte-identical — groups sha `5e9953cd78ecdbf3`, queue sha `703bc3dffbd310c1`, found 11136 / retained 2000): matcher league/sport-date kickoff-window pruning + lazy Betradar-first generator (scorer calls 2,196,232 → 1,070,459; group 30.2 → ~23); candidates walk (tokens once per match, `isdisjoint`, pooled iteration, hoisted book; 19.5 → ~16.4); skin dict join (3.4 → 0.42); learner (per-match prepared values, shallow diff snapshot — the deep copy was 1.3 M object copies, evidence-marker cache — 320 k `json.dumps` per scan, compact one-shot save; steady learn 18.6 → 11.7); one-shot `dumps`+write for the scan cache and the ledger (in-scan persist 6.27 → 3.22); Mozzartbet offer accounting moved to the request (the slot no longer waits on the one parse worker; per-offer pool work 24.5 → 18.4 ms offline via drift-walk sort-only-when-truncating and the observe state-file cache). Rejected by measurement: in-flight 96 (per-call 1.98 → 5.63 s, same ~17.2/s; kept 32); `--disable-quic` (no change, reverted); reset-after-decode (breaks the sequential reset contract the budget tests pin — replaced by reset-on-response-arrival, identical in every reachable state because a non-JSON body raises and drops the book, M9-10; all 5 offer-budget tests green). Floor evidence (first half): localhost pipe 184 req/s at 32 in flight (10× the book's pace) → our side was not the cap; the book's offer round trip ~1.8–2.0 s, ~17.6 offers/s at 32 and 96 in flight and with QUIC off; in the full scan the offer phase inflated to ~128 s because the three browser books shared one Chromium and one CDP pipe (SR3-3) — admiralbet's ~30 MB sync frames head-of-line-blocked the offer frames (loop mostly idle; loop-lag max 4.245 → 2.92 s). After the first half (restored state, 01:02 UTC): prematch **192.721 s** (scrape 127.879 / learn 11.856 / group 25.416 / skin 0.606 / integrity 21.500 / pricing 2.202 / persist 3.220), 10,795 listings / 1,803 groups / 14 surebets, 1,222 req, live 21.499 s on a growing feed with every live analysis stage faster. **Operator extension (same day), quoted: "Pay particular attention to Mozzartbet. The current implementation scrapes mozzartbet.ba. Investigate whether mozzart.ba or mozzartbet.com offer the same betting markets and odds, and whether either provides a faster or easier way to retrieve the data. Inspect their websites, network requests and available API endpoints. Experiment with whichever domain or retrieval method offers the best combination of speed, reliability and data coverage."** Investigation (bounded probes, no stealth; full tables in `docs/evidence/2026-11-21-sr12-6-scan/README.md`): mozzartbet.ba's own API answers plain HTTP but an openresty limiter gave anonymous bursts a ~45-min 429 penalty (a 99-request paced walk with a page-GET cookie jar stayed clean at 0.7/s; the scan needs ~1,103 — a standing risk); www.mozzartbet.com has a bulk list endpoint (specialMatches, 100 events inline, no challenge) but prices the Serbian market (RSD, "Srbija 1") — disqualified on market grounds; **www.mozzart.ba is the same book**: login via members.mozzartbet.ba, the same ki/ds/ug/tgg/1pp taxonomy, the **same numeric event id on all 1,062 shared list rows**, 99.8 % event overlap (1,027/1,029 .ba events), byte-equal team names, league names equal except one locale spelling (NEMAČKA/NJEMAČKA), and **identical odds on every close-in-time comparison** (455/455 legs over 30 events × the five scanner families; the only cross-snapshot diffs were one match's prices moving between snapshots 40–90 min apart — re-fetched seconds apart they agreed exactly — and one started match the portal suspends while .ba's offer lingers). Coverage matches the .ba corpus family-for-family (O/U 4.5: 936/1,034 vs 953/1,046); the portal has no Under-5.5 (0-5) subgame and the baseline .ba feed carried zero O/U-5.5 markets anyway (measured in the corpus). Adopted: the mozzartbet adapter reads the portal (`POST /betOffer2` 100-row pages → `GET /getAllGames` → one discovery probe against the union group that learns the five families' subgame ids per deployment → `POST /getBettingOdds` batches of 50, null cells = suspended picks), synthesizing the platform's own wire shape so the parser, registry, labels and mozzartbet.ba links/ids are unchanged; new `MozzartBa*` wire schemas with dated captures (`tests/fixtures/wire/mozzart_ba_*.json`); the stale mozzartbet drift baselines removed per the drift doc's rule (shapes deliberately changed with the row). Same lever, same endpoints: admiralbet reads bihoffer.admiralbet.ba directly (one request per sport; the whole football feed is one 31.5 MB response measured at 3.2 s anonymous) and wwin reads sport-livecontent directly (the same day×bet-group requests the in-page fetch made; 200-with-empty-body stays "no rows"). **The shared browser pool now serves no book**; the committed HAR fixtures (3 pairs) were deleted as obsolete transport recordings (git-recoverable) and `docs/HAR_REPLAY.md` documents the dormant flow. Final scan (restored state, 03:11 UTC): prematch **75.622 s** (scrape 30.128 / learn 8.440 / group 17.297 / skin 0.870 / integrity 15.430 / pricing 1.726 / persist 1.701), 11,038 listings / 1,829 verified groups / 20 surebets, **147 req** (mozz 34, wwin 45, betole 32, mbet 17, admiralbet 3, mdshop 3, maxbet 3, premier 9, sportplus 1), all nine books success, **no 429, no challenge**; per-book wall: mozz 30.13 · mbet 24.68 · betole 19.59 · wwin 19.58 · mdshop 18.30 · sportplus 18.30 · premier 16.20 · admiralbet 13.41 · maxbet 10.78. Live **10.542 s** (scrape 5.573), 764 matches, wwin 0.75 s / admiralbet 1.22 s. Mozzartbet stayed inside SR11-6's three-scan recovery this scan (pre-existing state: this was its second consecutive healthy scan), so it was quarantined from pricing exactly as in the baseline — the next healthy scan exits the recovery. Correctness: sanctioned `replay_mappings.py tests/fixtures/replay/2026-11-03 --cold --check` exit 0; the frozen corpus replays **identical after the retrieval change** (1820 groups / 4 surebets / 7,748 claims / `false_merges: 0`, the same 6 own-unresolved pairs). Close-out (final tree): `pytest -o addopts=""` **2,938 passed, 10 skipped in 145.84 s**; **populated ledger 2,938 passed, 10 skipped in 141.69 s (18 snapshots)**; ruff clean; mypy 330 files; three `--check` exit 0. The 47 MB corpus (`prematch-corpus.json`) may not belong in git — the operator decides. Remaining structure (all below the met target): the in-scan mozz wall is 30.1 s where the same reads take ~14 s standalone (in-scan contention with eight other books' decodes), and the analysis half is ~45 s of GIL-bound CPU — a multi-process worker would be the next lever if the operator ever wants more. |
| 2026-11-20 | ROADMAP.md shortened (operator request) | Done | Operator: shorten this file and make it more readable. Closed rows (UX2-1 … UX2-10 with the UX2 introduction, M10-17, SR11-3, SR11-6, SR11-8, SR11-9, SR11-10, SR11-11, SR12-1), the 2026-11-17 state text, checklist, task table, the answered question and the 21 log rows of 2026-11-17 … 11-18 moved verbatim to `docs/archive/ROADMAP_2026-11-20.md`. Rules deduplicated against `AGENTS.md`, the 2026-11-17 additions merged into the working rules, the three "considered" lists merged, two research rejections moved into the Rejected table, SR11-10's open recount kept as a follow-up. Open rows M12-1 … M12-10, REL1-7, SR12-2 … SR12-5 byte-identical (scripted compare); REL1-8 only drops its band-A dependency. `wc -l -c ROADMAP.md`: 3,537 lines / 237,615 B → 1,808 lines / ~107 KB. Re-measured for the rules: `wc -l` `server/api.py` 5,414, `frontend/js/app.js` 4,417; `grep -c "JSON.stringify" frontend/js/app.js` 7. No code, test or scan run. |
| 2026-11-20 | AGENTS.md corrected and shortened (operator request) | Done | Every claim checked against the code. Fixed: retry rule (every 4xx except 408/425/429 is not retried), map (`js/i18n.js`, scan loops in `server/scheduler.py`, missing shared scraper modules and `engine.destinations`), test count and scan cost replaced with measured figures (2,823 tests; 669 requests / 423.1 MB on 2026-11-18), `NEXT_LLM_HANDOFF.md` captures line. Duplicates merged; archive list points to the table at the top of this file. `wc -l -c AGENTS.md`: 297 lines / 18,157 B → 277 / 15,989 B. Doc-claim and layering tests exit 0. Commit 2c711bd. |
| 2026-11-20 | M10-18 correctness pass (operator request) | Done | Baseline: `pytest` exit 0 (2m47s), ruff clean, mypy 324 files, three `--check` exit 0. Sieve: `ruff --select PLE,PLW,RUF,ASYNC,DTZ,BLE,PIE,SIM,PERF,ARG,TRY,FBT,RET,PGH` 639 findings (style; 64 bug-shaped read by hand), `mypy --check-untyped-defs` 4 (all in `scripts/find_unused.py`, `end_lineno` is always set). Fixed with failing tests first: registry `del`/`clear()` (`KeyError: 'mbet'`; `len(SCRAPERS)` 9 → 9 after `clear()`), non-ASCII API key (500 → 401/429), `parse_local_dt("…+0200")` (16:45 → 18:45). Also seven `naive_utc()` conversions, two docstrings, seeded-dashboard recipe restored in `AGENTS.md`/this file. Six findings left for the operator under the row. Close-out: `pytest -o addopts="" -q` **2,826 passed, 12 skipped in 148.65s**; `BH_ARB_TEST_RUNTIME_LEDGER=populated pytest` exit 0; ruff clean; mypy 324 files; three `--check` exit 0. No scan run. |
| 2026-11-20 | M10-18 follow-ups (operator approval: "i apprve you to do the changes that you left for me to decide") | Done | Tests first, each failed before its fix: unpinned verify picked the overtime book (`{'maxbet', 'mbet'}`), an overtime DC leg paired with a regulation "1" (1 surebet, expected 0), slip vs Python on labels without a line (3 values vs 7), `API_KEY` read as `'  secret\n'`, contract age from the local date. Fixed: `_group_settlement` for the DC pairing and the unpinned `evaluate_market` branches; `outcomeReturns` line parsing; `API_KEY.strip()`; `stale_contracts` on `utcnow().date()`; `normalize_team` loses the ignored `league_scope`. Not changed: a missing `fetched_at` as stale (39 fixture failures; unreachable, every adapter sets it and `run_scan`/`/api/verify` stamp it). CHANGELOG `[Unreleased]` line added. Close-out: `pytest -o addopts="" -q` **2,831 passed, 12 skipped in 152.63s**; populated ledger **2,831 passed, 12 skipped in 151.13s**; ruff clean; mypy 324 files; three `--check` exit 0. No scan run. |
| 2026-11-20 | M10-19 audit findings added (operator request: "add the findings to the roadmap.md") | Done | Read-only whole-repo audit (load: one operator, loopback, a few bets a day); 12 items written under M10-19, none fixed. Measured in a scratch directory: bankroll `1000.0` (30 days) vs `1100.0` (365 days) for one September bet; 1,001 bets at +1 KM → summary profit `1000.0`; a one-character typo in the key file → `has_any_keys()` `False`. Betole batch count from the last cache: 1,194 football listings / 40 = 30 batches. Ruled out: an NSoft 600-listing cap (MDShop totals 919 and 845 recorded). No code, test, scan or probe run. |
| 2026-11-20 | M10-19 audit findings fixed (operator pick: all items, one commit each) | Done | Items fixed in severity order, every behaviour fix seen failing first (fails pasted under the row): 1 bankroll all-time (`1000.0 == 1006.0`), 2 uncapped report reads (`1000 == 1001`), 3 unreadable key store fails closed and refuses to write (`KeyStoreError` import, routes answer 503; `docs/AUTH.md`), 4 failed alert not deduped, 5 one `bets-archive.json` (two runs, two days → one file), 10 Betole cancels sibling batches (30 requested → 8, the `fetch_pages` pattern), 11 each browser close guarded (crashed page → browser closed; also the identical `leg_link_check` close), 12 `sweep_links` saves through `POST /api/link-sweeps` (`append_report` deleted, `--out` gone). No behaviour change: 7 `aware_utc(scan_time)` replaces five copied ternaries (+ test), 8 the three aware-now age branches use `utcnow() − naive_utc` (arbitrage `_is_expired` collapsed), 9 shutdown docstring says `127.0.0.1`. Close-out: `pytest -o addopts="" -q -rs` **2,842 passed, 12 skipped in 157.15s** (frontend not skipped, Node 22); populated ledger **2,842 passed, 12 skipped in 160.37s**; ruff clean; mypy 324 files; three `--check` exit 0; cold replay exit 0, `false_merges: 0`; `git status --short config/generated cache` empty. Commits 7158a5c … 76a7779, one per item. No scan run. |
| 2026-11-20 | M12-1 first seen (planner decision 2026-11-17) | Done | Implemented as written: `update_first_seen` (failing tests first — all five under the row's Tests), `Surebet.first_seen_at`, `_stamp_first_seen` in `_finalize_stage`, persisted beside the lifetimes (`"first_seen"` in `cache/opportunity_metrics.json`, shape-checked on load), the `new` / `seen for {age}` row mark, the slip's `First seen {when}` line, `newest` in `PREF_SORTS` + `#filter-sort`, four i18n entries, CHANGELOG. One deviation (under the row): one `escapeHtml` wraps both row labels, and the test pins the exact expression. `tests/test_frontend_reach.py`'s node driver needed two stub lines (`firstSeenInfo`, `freshnessAgeText`). Two real prematch scans (19:57:48 and 20:00:50 UTC, both exit 0, 0 errors; scan 1: 10,928 matches / 1,835 groups / 4 surebets): scan 2 served **6 surebets — 4 with `first_seen_at` earlier than `found_at` (all stamped by scan 1, age 3.1 min, in a fresh process so the persisted store survived the restart) and 2 new**. Close-out: **2,860 passed, 12 skipped in 156.06s** clean ledger, **2,860 passed, 12 skipped in 160.79s** populated; ruff clean; mypy 326 files; three `--check` exit 0; cold replay exit 0, `false_merges: 0`; `grep -n "first_seen" engine/arbitrage.py engine/certainty.py engine/matcher.py` → no output. |
| 2026-11-20 | M12-2 cancel / reopen (planner decision 2026-11-17; operator said go) | Done | Step-1 baseline green: `pytest tests/test_bet_log.py tests/test_frontend_bets.py tests/test_api_auth.py tests/test_frontend_review.py` 105 passed. Store tests first (all failed on `BetStore has no cancel`), then `cancel`/`reopen` after `settle` (both one `with self._connect()`; `UPDATE … WHERE status='open'` guard) and `summary()` skipping cancelled + `cancelled_bets` (`bets` = not-cancelled rows; `export_csv` unchanged, asserted). Route tests failed (404 unknown path), then `POST /bets/{id}/cancel`, `POST /bets/{id}/reopen` (`Depends(_require_scope("scan"))`, 404/409). Frontend tests failed, then the three-state status cell (`tr()` for the three known states, raw escaped otherwise — hostile-status test), the Cancel bet / Reopen link buttons, `changeBetState` (confirm first, the `shutdownServer` pattern), eight i18n entries, `docs/BET_LOG.md` endpoint rows + "Correcting the log", `docs/OPERATOR_GUIDE.md` bullet, CHANGELOG. `DELETE FROM bets`: 0 before → 0 after. Deviations under the row: `refreshLoggedBets()` after `loadBets()` (the Why's logged mark), `test_reopen_allows_a_cancelled_bet`. UX2 baseline block 0 failed, no node skips; live Chromium axe audit also ran (`BH_ARB_TEST_BROWSER=1`, 11 passed). Close-out: `pytest -o addopts="" -rs` **2,878 passed, 12 skipped in 153.01s**; ruff "All checks passed!"; mypy 326 files; three `--check` exit 0; `git status --short config/generated cache` empty. Row touches no `engine/` module: no populated-ledger / cold-replay run required. Commits 49095de (+ this one). No scan run. |
| 2026-11-20 | M12-3 alerts state + test button (planner decision 2026-11-17) | Done | Step-1 baseline green: `pytest tests/test_alerts.py tests/test_api_auth.py tests/test_manage_endpoints.py` 35 passed + UX2 baseline block 0 failed. Route tests first (five, all 404 on the missing route; fake-transport manager patched over `api.alert_manager`), then `POST /alerts/test` after `get_status`: `snapshot()["enabled"]` → 409 "No alert transport is configured", `Alert` added to the existing `server.alerts` import, signature `test:{minute}` so the manager's own dedupe allows one test per minute (second press `queued: false`), response exactly `{queued, transports}` — the no-secret test also greps the fake's `SUPERSECRET`. `iso_seconds` takes an argument → `utcnow().strftime("%Y-%m-%dT%H:%M")` (the design's named fallback). Frontend tests first (seven, new file `tests/test_frontend_alert_settings.py`, node-driven `alertsStatusText` — driver extracts the shared `NO_ALERTS_HELP` const the `SETTLE_RESULTS` way), then the Alerts drawer section after Scanning, `alertsStatusText` beside `serverScheduleText`, `loadHealth` writes `#alerts-status` as text and un-hides `#alerts-test-btn` only when `alerts.enabled`, `sendTestAlert` (409 → the not-set-up sentence; queued false → "less than a minute ago"), dispatch case, seven i18n entries, `docs/ALERTING.md` "Check it" gains the button + the route, CHANGELOG. `grep "ALERT_TELEGRAM_BOT_TOKEN\|ALERT_WEBHOOK_URL" server/api.py` → no match (exit 1). Live Chromium axe audit with the new section (`BH_ARB_TEST_BROWSER=1`, 11 passed). Close-out: `pytest -o addopts="" -rs` **2,890 passed, 12 skipped in 151.76s**; ruff "All checks passed!"; mypy 327 files; three `--check` exit 0; `git status --short config/generated cache` empty. No `engine/` module touched. Commits 347e5ff (+ this one). No scan run. |
| 2026-11-20 | M12-4 odds comparison for one verified match (planner decision 2026-11-17) | Done | Step 0 re-measured on the then-current cache (stdlib): **9,805 members — found exactly once 9,805, same order 9,801, reversed 4, neither 0, skipped 0 (0.000 %)**, well under the 1 % stop. Step-1 baseline green (`test_frontend_evidence`, `test_scan_endpoint`, `test_api_auth`). `tests/test_group_odds.py` first (collection ImportError → per-test fails), then `group_odds_table` in `server/feed_views.py`: one board per `(market_type, period, settlement)`, orientation proven from raw names (same / crosswise via the one shared flip `swap_match_teams_and_odds` / skip `orientation_unknown`), `listing_not_found` / `ambiguous_listing` / `listing_not_readable` skips, stale and quarantined never best, boards need ≥ 2 books, no `margin`/`profit`/`stake`/`url`/`surebet` key. Fixture note: the group row's member entries are in the group's order, so a reversed *listing* is crosswise to its own entry — the first draft had them swapped and the flip test caught it. Route next to `get_group` (404 unknown, 409 non-verified, `asyncio.to_thread`). Frontend: `#evidence-odds` container in `renderEvidenceDetail`, `loadGroupOdds` gated on `group.status === 'verified'`, pure `oddsTableHtml` (caption, `scan-cost-table`, `odds-best`/`odds-stale` + `frozen price` title, `odds-unpriced`, skipped lines), CSS three rules, four i18n entries (`"Odds": "Kvote"` already existed). Close-out needed two type fixes: `Iterable` from `collections.abc` (ruff UP035) and the test markets on the `MarketType` enum (mypy arg-type). `pytest -o addopts="" -rs` **2,905 passed, 12 skipped in 154.37s**; ruff clean; mypy 328 files; three `--check` exit 0; `git diff --stat engine/` → 0 lines; live axe audit 11 passed. Step 7 (real prematch scan 20:51:51 UTC via `record_scan.py`, restored state first: 10,072 listings, 1,806 groups, 3 surebets, `errors: []`, nine books in the feed): three groups opened; group 1 "ostersund vs varberg" — the route's mbet row 1.98/3.2/3.5 and wwin row 2.02/3.35/3.5 equal the cache listings byte-for-byte (`is_swapped` false both, no flip). Live quarantine proof: Mozzartbet fell to `cardinality_drop` (30 matches) that scan and group 10 shows its row `priced: false` with best "1" mdshop/admiralbet 2.36 over the quarantined 2.35. Commits 18a5d41 (+ this one). |
| 2026-11-20 | REL1-8 cut version 1.1.0 (planner decision 2026-11-17; deps M12-1 … M12-4 all Done) | Done | Step-1 baseline green: `tests/test_version.py tests/test_deployment_assets.py tests/test_readme_claims.py` 67 passed. `CHANGELOG.md`: `## [1.1.0] — 2026-11-20` inserted under the `[Unreleased]` heading with every former `[Unreleased]` entry moved below it in the same order; `[Unreleased]` stays, empty, first. `config/settings.py`: `APP_VERSION = "1.1.0"`. The three test files pass unchanged (the only `1.0.0` in them is the negative pin `assert 'version="1.0.0"' not in APP`, still true) — no pin edit needed. Close-out: `pytest -o addopts="" -rs` **2,905 passed, 12 skipped in 170.91s**; ruff "All checks passed!"; mypy 328 files; three `--check` exit 0; `git status --short config/generated cache` empty. **Not tagged, not pushed** — `docs/RELEASE.md` steps 2–6 (CI green, sbom, smoke, tag and push, Release workflow) stay with the operator. Commits: this one's pair (changelog + version). |
| 2026-11-20 | M12-5 book balances you type in (planner decision 2026-11-17) | Done | Step-1 baseline green: `test_bet_log` + `test_frontend_bets` + `test_frontend_fit_limits` + `test_api_auth` 100 passed; UX2 block 57 passed, 2 Chromium-only skips. `_BOOK_BALANCES_FILE` added to the conftest redirect map before any route test (asserted per-test, and the real `cache/` holds no `book_balances.json` after the suite). Server tests first (16 errors on the missing attribute), then `_BOOK_BALANCES_FILE` / `_book_balances` / `_load_book_balances` / `_save_book_balances` in `server/api.py` beside the bookmaker state, `BalanceUpdateRequest` in `server/api_models.py` (finite 0…1_000_000, `mode="before"` bool rejection — pydantic would read `true` as 1.0), `GET /balances` + `PUT /balances/{book}` (404 unknown book, `null` removes, `scan` scope, `iso_now()` stamp, 2-decimal rounding; NaN/Infinity tested through raw JSON content because httpx refuses to serialize them) and `_load_book_balances()` in `_restore_state()` (`server/app.py`, one import + one call — the row's design names it but missed the file). Frontend tests first (11 failed), then: `freeBalance` / `overBalanceLegs` / `effectiveLegLimit` pure (a non-positive free balance cannot be handed to `fitInvestmentToLimits`, where a non-positive limit means "no limit" — it stays with the alert), the exposure table's Balance input (saved on change, `data-balance-input`) + Free column + every configured book once any balance exists, the slip's escaped over-balance alert with the same Fit button, `fitSlipToLimits` now passes `effectiveLegLimit(...)` in, `openStakeByBook` from `refreshLoggedBets`/`loadBets`, `loadBalances` at init, six i18n entries, `JSON.stringify` pin 7 → 8 (the PUT body), `docs/BET_LOG.md` "Balances you type in" + Storage/Tests, `docs/OPERATOR_GUIDE.md` bullet, CHANGELOG. Two finds by the close-out, both pre-existing and both reproduced on a clean tree: `test_candidates_api.py`'s fixture never cleared `unmapped_markets` at setup, so the opt-in Mozzartbet HAR replay (`BH_ARB_TEST_BROWSER=1`, sorted before it) leaked `{'mozzartbet:180': 7, 'mozzartbet:404': 12}` into the health assertion (fixed with the setup clear); and `test_frontend_logged_mark.py`'s node driver needed the new `openExposure`/`openStakeMap` lifts after `refreshLoggedBets` gained a callee. Close-out: `pytest -o addopts=""` **2,934 passed, 12 skipped in 223.26s**; full suite with `BH_ARB_TEST_BROWSER=1` **2,942 passed, 4 skipped in 189.35s** (live axe + keyboard path + 3 HAR replays included); ruff "All checks passed!"; mypy 330 files; three `--check` exit 0; `git status --short config/generated cache` empty; `roundedSplit` sha256 pin unchanged and `git diff` shows no line inside `fitInvestmentToLimits`. Row touches no `engine/` module: no populated-ledger / cold-replay run required. No scan run. |
| 2026-11-20 | M12-6 server scan schedule from the dashboard (planner decision 2026-11-17) | Done | Step 0: `server/scheduler.py` read whole (131 lines), `lifespan` read; three tests called `scan_loop` with an integer (all in `tests/test_scheduler.py` — prematch 1 ×2, live 5), `test_app_lifecycle.py` starts no loop (both `AUTO_SCAN_*` default 0). Step-1 baseline green: scheduler + app-lifecycle + `test_api_auth` 27 passed. Scheduler tests first (7 failed), then `scan_loop(mode, minutes_source)`: `<= 0` → `await asyncio.sleep(60)` and continue, the delay sleep re-reads the source and skips the scan when it was switched off, `next_delay_seconds` untouched; the far-slate multiplier proven against a dashboard value (slept `[1800]`). `_SCHEDULE_FILE` added to the conftest redirect map before any route test; route tests first (23 errors on the missing attribute), then `_schedule_override` + `prematch_schedule_minutes()` + `_load/_save_schedule_state` in `server/api.py`, `ScheduleMinutes` Literal + `ScheduleUpdateRequest` in `server/api_models.py` (the loader's allowed set is `frozenset(get_args(ScheduleMinutes))` — one source), `POST /config/schedule` (scan scope; 0/10/15/30/60 → 200, 5/2/-1/"x"/120 → 422 with the old value kept; survives save/reset/load; corrupt or off-list file → no override; needs the key), health `scheduler` block now `prematch_minutes` effective + `prematch_source: "dashboard"|"env"`, `lifespan` starts the prematch loop unconditionally with `api.prematch_schedule_minutes` and live only when `AUTO_SCAN_LIVE_MINUTES > 0` with `lambda: AUTO_SCAN_LIVE_MINUTES` (`AUTO_SCAN_PREMATCH_MINUTES` left app.py's imports). `test_no_route_sets_the_live_schedule`: the model has only the prematch field and no `server/` module assigns `AUTO_SCAN_LIVE_MINUTES`. Frontend tests first (6 failed, new file `tests/test_frontend_schedule.py`), then the `#server-schedule-select` select (exactly 0/10/15/30/60) + cost hint above the UX2-9 line, `saveServerSchedule` posts the route then re-reads health, `loadHealth` selects the effective value only when it is an offered option, the change case in `handleDataChange`, seven i18n entries, `JSON.stringify` pin 8 → 9 (the schedule POST body), `docs/DEPLOYMENT.md` Configuration paragraph, CHANGELOG. One edit mishap caught immediately: the change-case insertion briefly swallowed the M12-5 balance case's opening line; restored before any test ran. Close-out: `pytest -o addopts=""` with `BH_ARB_TEST_BROWSER=1` **2,956 passed, 4 skipped in 245.44s** (live axe audit, keyboard path and 3 HAR replays included; 2,934 + 12 skipped is the M12-5 plain-suite baseline this row's 22 new tests add to); ruff "All checks passed!"; mypy 330 files; three `--check` exit 0; `git status --short config/generated cache` empty. No `engine/` module touched: no populated-ledger / cold-replay run required. No scan run (the loop reads the value each turn; the off-wait is proven with a fake clock). |
| 2026-11-21 | REL1-9 remove the Docker path (operator request 2026-11-21) | Done | Deleted `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `scripts/docker_smoke.py`, `.github/workflows/docker.yml`. `release.yml` keeps only the `sbom` job (image build, Trivy scan and smoke gone); Dependabot drops the `docker` ecosystem (yaml parse: jobs `['sbom']`, ecosystems `['pip', 'github-actions']`). Tests: nine Docker-only tests removed from `test_deployment_assets.py`, the base-image digest test from `test_workflow_pins.py`, the Dockerfile half of the lock-install test and the smoke `nosec` count; README deployment test now pins `./start.sh`. Docs: `DEPLOYMENT.md` is local checkout + systemd; `RELEASE.md`, `CI.md`, `ACCEPTANCE.md`, `PRODUCTION_READINESS.md`, `README.md`, `AGENTS.md`, `fable_roadmap_prompt.md`, the lock headers and `find_unused.py` lose their mentions; M11 keep-list item 3 drops `docker_smoke`. Dated records (`docs/archive/`, `docs/evidence/`, `research/`) left as written. Touched tests 73 passed; `pytest -o addopts=""` **2,938 passed, 12 skipped in 211.19 s**; ruff clean; mypy 329 files; three `--check` exit 0. Release proof no longer includes a built-artifact `/api/health` smoke or a Chromium-launch check. |
| 2026-11-21 | REL1-10 remove files with no further use (operator request 2026-11-21) | Done | `scripts/find_unused.py`: 0 dead definitions, every script referenced, so no code deleted. Deleted `fable_roadmap_prompt.md` (one-off planning prompt) and `ScraperLogic.md` (stale since SR12-6) with `git rm`; deleted the untracked 4.4 MB OpenCode session export (operator chose deletion); removed the clean worktree `.claude/worktrees/recover-session-worktree-7242f2` (`427ae6a`, ancestor of `main`) with `git worktree remove`. Dated records left as written. `git worktree list` → main only; reference grep → `ROADMAP.md` only; 82 reference tests passed; ruff clean; `pytest -o addopts=""` **2,962 passed, 10 skipped in 146.73 s**. |
| 2026-11-21 | REL1-11 delete the roadmap archive and the records nothing reads (operator request 2026-11-21) | Done | Measured first: no code, test, script or CI job reads `docs/archive/`; 34 of 58 `docs/evidence/` entries and research briefs 01/02/03/07 named by no live file. `git rm -r` of the 5 archive files, the 34 evidence entries (46 files, 1.6 MB) and the 4 briefs: 55 tracked files, 548 → 493. Live links (ROADMAP header and open sections, AGENTS, README, CHANGELOG, NEXT_LLM_HANDOFF, PRODUCTION_READINESS, research index) now read `git show 3be565c:docs/archive/<file>`; `opencode.json` drops the archive edit rule. Reference tests 131 passed; ruff clean; three `--check` exit 0; `pytest -o addopts=""` **2,962 passed, 10 skipped in 189.91 s**. |
| 2026-11-21 | REL1-12 drop the duplicate Release workflow (operator request 2026-11-21) | Done | Operator asked whether CI is needed and chose "Keep CI, drop release.yml". `release.yml`'s `sbom` job duplicated `ci.yml`'s, and `ci.yml` runs on every push including `v*` tags. Deleted it; `test_release_workflow_generates_the_sbom` now checks `ci.yml`'s trigger and `sbom` job; `test_ci_and_sbom_install_the_locks` drops it; `docs/CI.md`, `docs/RELEASE.md` and a stale Docker comment in `ci.yml` updated. Touched tests 38 passed; ruff, mypy clean; three `--check` exit 0; `pytest -o addopts=\"\"` **2,962 passed, 10 skipped in 204.15 s** (populated: 208.11 s). |
| 2026-11-21 | Agent rules relaxed (operator request 2026-11-21: "run the tests a lot less … make the agents.md less restrictive") | Done | `AGENTS.md`: operator requests need no row; small fixes and checked deletions allowed; band C needs an OK in chat; the full suite runs once and only for a big change, never twice, not again before a push (CI covers both ledger modes); docs-only changes run only the test that reads the doc. Trust invariants, scraper rules, auth and shared building blocks unchanged. `ROADMAP.md` "How to use", bands, Done and the close-out block, and `docs/CI.md` match. Only `tests/test_ci_hardening.py` run (it reads `docs/CI.md`): passed. |
| 2026-11-21 | CI made manual-only (operator request 2026-11-21: "stop CI running on github", chose manual-only) | Done | `ci.yml` trigger `push`/`pull_request` → `workflow_dispatch`; run with `gh workflow run ci.yml` or Actions → Run workflow. Trigger tests in `test_ci_hardening.py` / `test_deployment_assets.py` updated; `AGENTS.md`, `docs/CI.md`, `docs/RELEASE.md`, `dependabot.yml`, `ADMISSIBILITY_AUDIT.md`, `MULTISPORT_EVIDENCE.md` say so. Touched tests 50 passed. |
| 2026-11-21 | pytest-xdist for the full suite (operator request 2026-11-21: "try out implementing pytest-xdist for tests") | Done | `pytest-xdist==3.8.0` (+ `execnet==2.1.2`) in `requirements-dev.txt` and, as two added lines only, `requirements-dev.lock` (a fresh resolution would also bump 8 unrelated transitives; not taken). Full suite serial 214 s wall → `-n auto` 56 s (12 workers; `-n 6` 61 s), 2,962 passed, 10 skipped on every run; `-n auto --cov` 112 s, 89.13% (floor 87.05%); populated ledger `-n auto` 41 s, 2,962 passed. A single file is slower with `-n auto` (`test_matcher.py` 5.2 s → 9.1 s), so `-n` is not in `addopts`. Snapshot asserts still fail under xdist (tampered value checked, file restored); syrupy's unused-snapshot report needs a serial run. CI: 3.11 coverage and populated runs use `-n auto`; 3.12 and the load budgets stay serial. `AGENTS.md`, README, `docs/CI.md`, handoff and close-out block updated. Touched tests 128 passed, 1 skipped. |
| 2026-11-26 | No-captcha rule removed; stale browser-era text updated (operator request 2026-11-26: "remove the projects no captcha rule and update the out of date text") | Done | Rule text only, no code: "captcha solving" dropped from `AGENTS.md` → Scraper rules, `docs/NEXT_LLM_HANDOFF.md` rule 7, this file's Rejected table and `docs/BOOK_ADAPTER.md`; dated records (`docs/evidence/`, `research/`, log rows) left as written. A challenged book is still reported `blocked`. Stale text: `start.sh` Chromium note, `.env.example` (browser comments, dead `HUMAN_MAPPING_ENABLED`), `config/settings.py` comments, `docs/OPERATOR_GUIDE.md`, `docs/DEPLOYMENT.md` (clone URL `BH_Arb_Opus`, `requirements.lock`, Chromium only for link checks), dashboard schedule hint 940 → about 150 requests (2026-11-21 measurement) with its test, scan-progress default label, experimental-markets section hidden unless `/api/config` lists one, brief and handoff browser lines. Tests reading the touched files: 607 passed, 2 skipped (Chromium); `tests/test_find_unused.py` fails only with the snap `git` on `PATH` (4 passed with `/usr/bin` first); ruff clean. |
| 2026-12-04 | Stale pre-Rust-default text rewritten (operator request: "explore the codebase, make sure you understand the rust implementation and rewrite all code/files which are stale") | Done | Audit first: `src/` has no orphan module (all 24 in `lib.rs` plus `main.rs`), no TODO/stale markers; `config/engine_capabilities.json` carries 11 books and `second_half_ou`; 19 committed parity scenarios; `scripts/find_unused.py` reports only two false positives (`market_consensus.complete_market_spec` is the planned M12-8 seam, named in that row's design; `a11y_audit._QuietHandler.log_message` is a stdlib override), so no code was stale. Rewritten (rule text only, no behaviour change): `AGENTS.md` (engine-boundary and Rust-core rows in Map and testing area table, engine selection in the scan flow, `docs/RUST_PORT.md` in the reading list, a "Rust core" shared-building-blocks block), `docs/NEXT_LLM_HANDOFF.md` (Rust core in the intro, setup, scan steps and file table; counts to 2026-12-04), `docs/DEPLOYMENT.md` (optional build at install, rebuild after `git pull`, unit cannot build under `ProtectSystem=strict`, `BH_ARB_ENGINE` in the settings list, no `target/` backup), `docs/RELEASE.md` (checklist step 4 and local equivalents gain the Rust checks CI does not run), `docs/OPERATOR_GUIDE.md` scan timing (about 65 s with the core, measured 2026-12-04, quiet Python fallback). `docs/HANDOFF.md` stays as written (already banner-marked historical). Measured: `cargo test --locked --all-targets` **303 unit + 8 invariant tests pass**; `scripts/differential_post_scrape.py` **19/19 PASS, exit 0** (debug binary); doc tests `tests/test_deployment_assets.py` + `tests/test_version.py` **23 passed**. Docs-only change: no Python code touched, no scan run, CI not started. |
