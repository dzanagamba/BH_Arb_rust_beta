# CI, coverage and security scans

P1-4/N1-4 hardening. CI is **manual-only** (operator, 2026-11-21): pushes and
pull requests do not start it. Run it from GitHub → Actions → CI → "Run
workflow" (pick the branch), or `gh workflow run ci.yml --ref <branch>`. A run
has four jobs:

| Job | What it does |
|---|---|
| `quality` | Ruff, MyPy, the generated-market-doc check and the dated sport/market admissibility audit on Python 3.11. |
| `tests` | Full pytest suite on Python 3.11 and 3.12. The 3.11 leg runs it in parallel (`-n auto`, pytest-xdist) and also measures coverage, writes a markdown summary to the workflow run page, and uploads `coverage.xml`. The 3.11 leg then runs the opt-in property load budgets separately, serially because they measure time. The 3.12 leg runs the suite serially, which keeps syrupy's unused-snapshot report. |
| `security` | `pip-audit` against both requirement files and Bandit at medium severity and above. |
| `sbom` | CycloneDX JSON from the resolved runtime environment (a clean venv with `requirements.txt` installed), verified to cover the whole resolved set and uploaded as `sbom-cyclonedx`. |

Python 3.11 stays the required runtime (it is what a checkout and the systemd
unit use). 3.12 is a forward-compatibility check, not a second support promise.

## Hermetic tests and runtime state

The offline suite must give the same result on a clean checkout and on an
operator machine with a populated `config/generated/mapping_evidence.json`,
`cache/` and SQLite store (N0-1). `tests/conftest.py` enforces this:

* An autouse fixture redirects `engine.matcher.MAPPING_EVIDENCE_FILE`,
  `engine.mapping_evidence.DEFAULT_PATH`, `config.settings.CACHE_DIR`, every
  JSON cache file in `server/api.py`, and `STORAGE_PATH` into a per-test
  temporary tree.
* A session-scoped guard fingerprints `config/generated/` and `cache/` at the
  start and fails the run if any test added, removed or changed a file there.
  SQLite's `-shm` and `-wal` sidecars are derived connection state
  (a concurrent scanner can create or remove them), so the guard ignores them
  and still compares the database file itself.
* Shipped config inputs (`config/bookmaker_markets.json`, the deeplink
  declarations, the reviewed allowlist) are not redirected: they are source, not
  runtime state.
* A session-scoped socket guard makes a real network connection fail the test
  (loopback test servers stay allowed). HTTP-level adapter tests serve their
  captures through `respx`, so an adapter that loses its mock fails loudly
  instead of reaching the live bookmaker (SR4-1).

A test that intentionally reads this machine's runtime state is marked
`@pytest.mark.real_runtime_state` and is skipped unless
`BH_ARB_TEST_RUNTIME_STATE=1` is set. Never delete or rewrite the operator's
ledger to make a test pass; redirect the path instead.

The CI `tests` job runs the suite twice on Python 3.11: once with no generated
ledger (the coverage run) and once with
`BH_ARB_TEST_RUNTIME_LEDGER=populated`, which seeds the redirected ledger with
the one alias claim that used to break `tests/test_e2e_certified.py`. Run both
modes locally with:

```bash
python scripts/check_test_isolation.py
```

CI does not invoke the script itself: the two 3.11 test steps above run the
same two ledger modes, so a third and fourth suite run would repeat them. The
script is not part of the routine task loop either (SR1-4): the populated mode
and the coverage floor are left to CI. Run the script locally only when the
change touches the ledger, `config/generated/` or the isolation guard itself.

The routine local loop is the test files a change touches plus the checks that
apply (`AGENTS.md` → "Testing — keep it fast"); the full suite (about 1 min
with `-n auto`, about 3.5 min serially) runs once, only for a big change. CI
runs every Python check, but only when started; it does not build or test the
Rust core (run `cargo test --locked --all-targets` yourself).

## Parser contracts

The 3.11 leg also runs `python scripts/refresh_fixtures.py --check`. It fails
when a frozen market fixture no longer matches its dated contract (top-level
keys, source-id set, labels, nested shape), when an enabled book has no
contract, when a capture is older than the 120-day policy, or when a fixture is
missing its SR4-2 metadata header (or carries a credential-shaped key). A
capture failure is reported separately and never treated as a feed change. See
`docs/PARSER_CONTRACTS.md` for the refresh cadence and the diff format.

## Transport-level adapter tests

`tests/test_transport_adapters.py` joins the parser-contract and transport
layers (SR4-1). For each HTTP adapter it inserts the captured payload from
`tests/fixtures/markets/` into the response envelope the adapter actually
requests, serves it through `respx`, and runs the real `scrape()`. The market
families the capture declares must be exactly the families the scrape returns.
The same module drives 403, 429, 5xx and timeout responses through every
adapter and asserts the shared `ScrapeError` kind from `scrapers/errors.py`, so
a refused feed can never be mistaken for an empty one.

`respx` is a dev-only pin in `requirements-dev.txt`.

## Strict wire schemas

Every enabled book validates its raw payload with a pydantic
`strict=True, extra="allow"` model in `scrapers/wire_schemas.py` before the
parser sees it. MDShop was first (SR4-3); the other books followed in
`SR4-3b`…`SR4-3j`, and Formula and EVLBet came with their own models on
2026-11-28. A renamed price field, a string price or a non-JSON body is
`schema_drift` and the book drops out; unknown keys are counted in
`bh_wire_unknown_keys_total` and logged, not fatal. The per-book models and
the pattern for a new book are in `docs/WIRE_SCHEMAS.md`.

## Parser snapshots

`tests/test_parser_snapshots.py` runs every fixture that declares
`expected_markets` through its real parser and snapshots the **normalised**
result: market type, settlement, period and price rows (source ids, context,
outcome ids and timestamps are left out). The snapshot file is
`tests/__snapshots__/test_parser_snapshots.ambr`, generated with the dev-only
`syrupy` pin. `pytest --snapshot-update` is a human action; the commit that
updates a snapshot must say why the normalised output changed, and CI never
updates one.

## Structural drift alarm

Every adapter also feeds its raw JSON boundary to `engine/structural_drift.py`
(SR4-4). The first informative response per `(book, endpoint)` is stored as a
fingerprint baseline; a later payload whose key paths or JSON types change
increments `bh_wire_structure_drift_total{book,endpoint}` and logs the
added/removed paths. List pages are heterogeneous (SR4-12): only the paths
common to every item are required, a type that varies across items is unioned,
`null` is ignored when a real type is also present, and per-item-only paths are
recorded as optional. An optional key on some rows therefore does not alert; a
common key removed or renamed still does. It is alert-only — it never rejects a
payload — and the last good baseline is kept until an operator reviews the
change. Changing the signature semantics bumps `FINGERPRINT_VERSION`, which
re-records each existing baseline once without an alert.

## Cardinality floor

The coverage budget already flags a missing market family. SR4-5 extends the
same rolling-median report with an event/market count per `book|sport`. A book
below 50 % of its median (with an absolute guard) while a peer book still
publishes that sport is quarantined through the existing feed-integrity state
machine as `cardinality_drop`; a peer-wide dip is a calendar effect and is not
flagged. The report and its bounded history live in
`cache/coverage_budget.json`, the counters are `bh_cardinality_flags` /
`bh_cardinality_flags_total`, and `/api/health` exposes `cardinality_floor`.

## Admissibility audit

The `quality` job runs `python scripts/audit_admissibility.py --check` (N3-2).
It compares a fresh offline report with
`docs/evidence/2026-11-28-admissibility-baseline-half-totals.json` and fails when an admitted
sport/market/family disappears, a settlement changes or the three-book rule was
lowered. New families are warnings and are never auto-admitted. The live
bookmaker probe (`scripts/measure_sports.py`) stays out of CI; see
`docs/ADMISSIBILITY_AUDIT.md` for the weekly operator procedure.

## Property tests and load budgets

The fast suite includes the property-based pricing and identity tests
(`tests/test_properties_pricing.py`, `tests/test_properties_identity.py`).
`tests/test_properties_parsers.py` (SR4-7) mutates every captured parser
payload after the wire schema accepts it and checks the parser's safety
invariants: no unhandled exception, finite positive prices, no duplicate leg
label, and no sport/settlement outside the clean capture. The duplicate-label
defect it found was fixed in SR4-7a and is now enforced by the property and a
direct regression test.
A separate 3.11 step runs the opt-in load budgets:

```bash
BH_ARB_TEST_SLOW=1 python -m pytest tests/test_perf_budgets.py
```

Without `BH_ARB_TEST_SLOW=1` those two tests are skipped, so the normal suite
keeps its runtime. See `docs/PROPERTY_TESTS.md` for the invariants, the budgets
and the local commands.

The opt-in Chromium checks have their own switch:

```bash
BH_ARB_TEST_BROWSER=1 python -m pytest \
    tests/test_accessibility_axe.py tests/test_browser_route_leak.py \
    tests/test_page_fetch_browser.py tests/test_browser_har_replay.py
```

`tests/test_browser_route_leak.py` (SR3-2) loads six image-heavy pages through
the real `launch_browser()` route and fails if completed asyncio tasks accumulate
per intercepted request. On 2026-11-08 the measured growth was 0 (baseline 1,
after 1); playwright-python#3121 was a CPython 3.14 asyncio bug fixed upstream,
and this project supports 3.11/3.12.

`tests/test_page_fetch_browser.py` (SR4-8a) proves the browser-path JSON
calls are page-initiated: a route serves the document and then sees the
in-page `fetch` (with its POST body) that `measured_api_get/post` issue, which
is what makes HAR record/replay possible. No book uses that path since SR12-6
moved every book to direct HTTP; the helpers and their tests stay for the
dormant machinery.

`tests/test_browser_har_replay.py` (SR4-8) replays each committed HAR through
the real `scrape()` with `route_from_har(not_found="abort")`. See
`docs/HAR_REPLAY.md` for the fixture format, the scrubbing rules and the refresh
command. The CI job is `.github/workflows/browser.yml`, on `workflow_dispatch`
only, because `ci.yml` does not install Chromium. Since SR12-6 (2026-11-21)
`config.bookmakers.BROWSER_BOOKMAKERS` is empty and no HAR is committed, so
the replay test has no book to replay (pytest skips its empty parameter set)
until a browser book returns.

## Coverage

Coverage is measured with **branch coverage** (`branch = true` in
`[tool.coverage.run]`, M6-1), so an `if` whose false arm never runs counts
against the number. Measured 2026-11-11 on the Python 3.11 clean-mode suite:
**88.05%** across `engine`, `server`, `scrapers`, `config` and `models`
(14,255 statements, 5,260 branches, 863 partial branches). `pyproject.toml` sets
`fail_under = 87.05`, exactly one point below that measurement, so an ordinary
refactor does not turn CI red but a real regression does.

The rule stays: do not set an arbitrary high threshold that forces low-value
tests; use the current measured baseline and raise the floor as coverage
improves. The populated-ledger run does not pass `--cov`; the floor is enforced
on the clean-mode 3.11 leg.

Tests, operator scripts and generated runtime state are outside the measured
packages. The suite itself is not the product.

Reproduce locally:

```bash
python -m pytest -n auto --cov --cov-report=term-missing
python -m coverage report --format=markdown
```

pytest-cov merges the workers' data, so `-n auto` measures the same total
(2026-11-21: 89.13% with `-n auto`).

`coverage.xml` is gitignored build output; the CI job uploads it as an
artifact.

## Dependency locks

`requirements.txt` and `requirements-dev.txt` are the manifests: the eight direct
runtime pins and CI's tools. `requirements.lock` and `requirements-dev.lock` are
the resolved sets, transitives included, and they are what a checkout, CI and
the SBOM install:

```bash
pip install -r requirements.lock        # a checkout and the SBOM
pip install -r requirements-dev.lock    # CI's quality/tests/security jobs
```

Regenerate both after any manifest change and commit them together:

```bash
python scripts/lock_requirements.py
python scripts/lock_requirements.py --check   # network: resolves a fresh venv
```

CI does not run `--check` (it needs network and can move when a new transitive
is released). `tests/test_dependency_lock.py` runs with the suite and fails
when a direct manifest pin is not carried at the same version by its lock,
when a lock is unsorted or unpinned, or when CI stops installing the lock. That is
what makes a Dependabot manifest PR fail until the lock is regenerated.

## Dependency audit

```bash
python -m pip_audit -r requirements.lock --progress-spinner off
python -m pip_audit -r requirements-dev.lock --progress-spinner off
```

Both files must be clean. `pip-audit` fails the job on any advisory with an
available resolution.

The first audit found `pytest 8.4.1` affected by `PYSEC-2026-1845`, fixed in
`9.0.3`. The dev dependency was upgraded rather than allowlisted, and the full
suite was re-run on pytest 9.

If a future advisory has **no fixed version**, or is provably not reachable in
this project, add `--ignore-vuln <ID>` to the relevant CI step **and** record
the id, the reason and the review date here. Never silently skip an advisory.

## SBOM

A checkout installs `requirements.lock`, the resolved 28-package runtime set
(the venv adds pip and setuptools). The `sbom` job installs that file into a
clean venv and generates CycloneDX JSON from the resolved set, so the artifact
describes exactly what the runtime contains rather than the 8-line manifest:

```bash
python -m venv .sbom-venv
.sbom-venv/bin/pip install -r requirements.lock
.sbom-venv/bin/pip freeze --all > sbom-requirements.txt
cyclonedx-py requirements sbom-requirements.txt \
  --of JSON --output-reproducible -o sbom.cdx.json
```

The job asserts `bomFormat == "CycloneDX"`, a spec version, at least 27
components (the lock had 27 packages when the floor was set; FastAPI 0.162.2
added `opentelemetry-api` on 2026-11-11), and that `starlette` and
`pydantic-core` (resolved transitives) are
present, so a regression back to the 8-component manifest-only output fails. It
then uploads `sbom-cyclonedx` for 90 days. `--output-reproducible` keeps the
document stable for the same resolved set. Run CI on the tagged commit; the release
artifact is this job's artifact from that run.
`cyclonedx-bom==8.0.1` is in `requirements-dev.txt`; it is not part of the
runtime set.

The SBOM is an inventory, not a vulnerability report. `pip-audit` remains the
vulnerability gate.

## Release and dependency updates

There is no separate release workflow (REL1-12 removed the duplicate): start
CI on the `v*` tag (`gh workflow run ci.yml --ref v<version>`), `sbom`
included. `.github/dependabot.yml` groups runtime dependencies, dev
dependencies and GitHub Actions into separate weekly PRs; `respx`, `syrupy`,
`httpx2` and `rjsmin` match no group pattern, so each comes as its own PR.
Start CI on a PR's branch before merging it. See `docs/RELEASE.md` for the
checklist and local equivalents.

Every `uses:` is pinned to a 40-character commit SHA with a `# vX.Y.Z` comment.
Dependabot's `github-actions` ecosystem rewrites the SHA and its version
comment. Never replace a pin with a moving tag: `tests/test_workflow_pins.py`
fails on an unpinned action.

## Static security scan

```bash
python -m bandit -r engine server scrapers config models main.py scripts -ll -q
```

`-ll` means medium and above fail the job; low-severity style findings are still
printed in a non-`-q` run but do not block. The baseline has only
low-severity findings (measured 2026-11-28: 26 low, 0 medium or high):
best-effort `try/except/pass` and `try/except/continue` cleanup in the link
checkers and the metrics reader, five `assert`s (type narrowing in
`scrapers/`, `server/app.py` and `scripts/derive_mappings.py`, a resolution
check in `scripts/lock_requirements.py`), a B105 false positive on
`server/app.py`'s `_ASSET_TOKEN` placeholder, and fixed-argument
`subprocess` calls in the operator scripts. They are accepted, not hidden.

### Allowlist

The allowlist is inline `# nosec` with a short reason, so it is visible at the
call site and in review. There are five accepted entries:

| Location | Rule | Why it is accepted |
|---|---|---|
| `scripts/capture_market_fixtures.py` (`main`) | `B501` (`verify=False`) | Capture-only developer tool. Some bookmaker hosts present an invalid chain from a developer machine; it reads public pages and never sends credentials. |
| `scripts/soak.py` (`_get_json`, `_post`) | `B310` (`urlopen`) | Operator-supplied scanner endpoint, normally loopback HTTP. |
| `server/alerts.py` (webhook/Telegram `send`) | `B310` (`urlopen`) | Operator-configured HTTPS webhook or the fixed Telegram Bot API endpoint; URL/token are never logged. |
| `scripts/sweep_links.py` (`_post_json`) | `B310` (`urlopen`) | Operator-supplied scanner endpoint, normally loopback HTTP. |
| `server/maintenance.py` (SQLite row and payload counts) | `B608` (SQL built with an f-string) | The table name comes from the fixed `_TABLES` / `_PAYLOAD_TABLES` allowlists in that module, never from input. In the code since 2026-11-06; this row was added on 2026-11-28. |

The SHA-1 pair id (`candidate_id()` in `server/candidate_scoring.py`) was not
allowlisted: it is a stable queue key, not a security primitive, and passes
`usedforsecurity=False` to make that explicit.

Adding a `# nosec` requires the same review as changing the rule itself: put the
reason in the surrounding comment and add a row to the table above.
