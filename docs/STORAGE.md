# SQLite storage v2 (P3-1)

Runtime state used to be a set of JSON files. `cache/bh_arb.sqlite3` is now the
query store for scan history and the decision mirror; the JSON files remain
compatibility exports and the rollback path.

## Schema

| Table | Purpose |
|---|---|
| `meta` | Schema version and one-shot migration markers. |
| `scans` | One row per completed scan: mode, time, matches, groups, surebets, per-book counts, errors, candidate queue/actionable counts. Indexed by `scan_time` and `(mode, scan_time)`. |
| `decisions` | Candidate id, decision, premise, decided time. Read-only since M5-3 dropped the decisions route; the table keeps the operator's history (M9-12 removed the unused writer). |
| `bets` | The manual bet log (P3-2, `server/bets.py`): id, created and settled time, status, profit and the JSON payload. Indexed by `created_at`. See `docs/BET_LOG.md`. |

The retired `recorded_opportunities` and `paper_positions` tables stay in an
older database but are no longer created (see "Retention and maintenance").

SQLite runs in WAL mode with `synchronous=NORMAL`. `server/sqlite_store.py` is
the one connection helper: every store and the maintenance runner open this file
through it, so the same database never runs under two durability policies. The
trade is durability across an application crash, not a power-loss guarantee,
which suits one scanner process whose data is reproducible from feeds. Read-only
opens (`connect_readonly`) deliberately set no pragmas and do not create the
file. Each call uses a short-lived connection; a scan's history append is one
transaction.

## Migration

On startup `_load_history()` creates the database and calls
`Storage.migrate_json()` once:

1. `cache/scan_history.json` → `scans`;
2. `cache/suppressed_candidates.json` → `decisions`.

Migration is idempotent: each source is marked in `meta`. Source files are
**never deleted**. A count check is in `tests/test_storage_migration.py`:
inserted rows must equal the JSON source counts.

## Query

`GET /api/history?days=30` reads the SQLite window, optionally filtered by
`mode`; no large JSON file is loaded. `days=0` returns the in-memory recent
list. The dashboard's History tab still uses the default 30-day query.

## Persisted representations and their consumers (M2-5)

Timestamps are naive UTC produced by `server/timeutil` (which re-exports
`engine.timeutil`): `utcnow()` for the clock, `naive_utc()` to normalize an
aware value, and `iso_now()` / `iso_seconds()` for the written
second-precision string. Do not hand-write
`datetime.now(UTC).replace(tzinfo=None)` in `server/`; the one helper keeps
the store shapes comparable.

Runtime state is written for a machine, not a person. The large stores (the
scan caches, the diagnostics stores below and the mapping ledger) are compact
JSON (`indent=None`), because every consumer parses them; the mapping ledger
was the last indented large file, which cost 44 MB and put the operator's
ledger over `MAPPING_LEDGER_BUDGET_BYTES` for no reader. Small stores keep the
readable `indent=2` default: `cache/scan_history.json`, the toggle and balance
stores (`bookmaker_state.json`, `market_state.json`, `book_balances.json`,
`schedule_state.json`), the deep-link verification and decision stores,
`cache/link_sweeps.json`, the bets archive and
`config/generated/api_keys.json`.

| Representation | Form | Consumers |
|---|---|---|
| `cache/last_scan.json`, `cache/last_live_scan.json` | compact JSON | `_load_cache` → `/api/status`, `/api/surebets`, `/api/matches`, health; diagnostics read the same payload |
| `cache/opportunity_metrics.json` | compact JSON (aggregates and bounded crossing keys, never the full board) | `/api/health`, `scripts/opportunity_baseline.py` |
| `cache/coverage_budget.json`, `cache/feed_integrity.json`, `cache/scan_cost.json`, `cache/stale_price_state.json` | compact JSON | health diagnostics and alerting; `feed_integrity.json` and `stale_price_state.json` also restore the feed-integrity and stale-price guards' state after a restart, and `coverage_budget.json` the cardinality history that feeds feed integrity. None is a certainty-gate input |
| `cache/scan_history.json` | indented JSON, newest 50 scans | compatibility export and the one-shot migration source for `scans`; read at startup only when that table is empty |
| `cache/suppressed_candidates.json` | indented JSON, no longer written (M9-12) | migration source for `decisions`, and the decision restore's fallback when that table is empty |
| `cache/alert_dedupe.json` | indented JSON, the alert signatures sent inside `ALERT_DEDUPE_MINUTES` (D4) | `server.alerts.AlertManager`: read on first alert after a start so a restart does not re-send; written by the alert worker; only exists once a transport is configured |
| `cache/link_sweeps.json` | indented JSON, small and human-inspectable | sweep history (capped at 200; the SQLite `link_sweeps` table was removed in M5-2) |
| `config/generated/mapping_evidence.json` | **compact JSON since M2-5** | `MappingLedger.load()` (gate, learner, replay), `engine/league_resolver.py` (`detail["teams"]`), `candidate_remediation` / `mapping_coverage` (evidence types), `scripts/generate_market_registry.py` (last evidence detail), maintenance prune and health bytes |
| `cache/bh_arb.sqlite3` | compact payloads in normalized tables | `/api/history`, the bet/CLV endpoints, maintenance |

Compaction is a representation change, never a retention one: the ledger's
schema, claim set and evidence records are unchanged, and `save()` writes every
evidence record it holds. Dropping evidence is only `MappingLedger.prune()`,
which the maintenance job runs explicitly. Measured on the operator's real
ledger (16,649 claims): **93,981,475 → 50,054,456 bytes (−46.7 %)**, under the
67.1 MB budget, with load **1.83 → 1.73 s** and save **4.45 → 4.01 s** (best of
three and two runs). No claim or evidence record was removed.

All of these documents go through `server/json_store.py` (M3-1 stage 3):
`atomic_write_json` replaces a file whole through a temp file in its directory,
so a reader never sees a partial write, and `read_json` reads a missing,
unreadable or malformed document as `None` so the store's owner starts from its
own default. The layer carries no schema, lock or merge policy; shape checks,
TTLs and decisions stay with each store.

## Retention and maintenance (N1-1)

Every runtime store now has a configured window in `config/settings.py`:

| Store | Window | Behaviour |
|---|---|---|
| `scans` | `RETENTION_SCANS_DAYS` (90) | Rows older than the window are deleted. |
| `recorded_opportunities`, `paper_positions` | retired (M11-7) | The paper ledger is gone: nothing reads, writes or prunes these two tables. An existing database keeps them; a new one does not create them. |
| `bets` | never deleted | Settled rows older than `RETENTION_BETS_ARCHIVE_DAYS` (365) are copied to `cache/archives/bets-archive.json`, one fixed file rewritten as a full superset each run; the database row stays. |
| mapping evidence | existing claim prune rule | `MappingLedger.prune()` keeps the strongest, newest evidence per claim. |
| generated logs | `RETENTION_LOG_DAYS` (30) | Only `*.log` / `*.log.*` files under `LOG_DIR` are removed; the default deployment logs to stdout. |

Run the job manually or from a daily task:

```bash
python scripts/maintenance.py --dry-run
python scripts/maintenance.py
python scripts/maintenance.py --vacuum --backup cache/backups
```

`--dry-run` reads through read-only SQLite connections and writes nothing: no
prune, archive, backup, vacuum or maintenance marker. The report is JSON with
the before/after counts, the rows pruned, the archive/backup paths and any budget
warnings.

The FastAPI lifespan starts `server.scheduler.maintenance_loop`, which waits
`MAINTENANCE_STARTUP_DELAY_SECONDS` (60), runs once, then repeats every
`MAINTENANCE_INTERVAL_HOURS` (24). Set `MAINTENANCE_ENABLED=false` to disable it.
The loop skips a tick while a feed is scanning. The runner also holds a
process-wide guard that makes `start_scan_if_idle` refuse a new scan, so a prune
or `VACUUM` cannot overlap a scan write.

`/api/health` exposes `retention`: SQLite bytes and table row/payload counts,
bet row budgets, mapping-ledger bytes, log bytes, the configured
windows, the last maintenance time and a `warnings` list. Crossing a budget is a
warning; it never stops a scan.

## Backup and restore

```bash
# Consistent SQLite copy plus the generated ledger
python scripts/maintenance.py --backup cache/backups

# Restore into a stopped deployment
cp cache/backups/bh_arb-YYYYMMDDTHHMMSS.sqlite3 cache/bh_arb.sqlite3
cp cache/backups/mapping_evidence-YYYYMMDDTHHMMSS.json \
   config/generated/mapping_evidence.json
```

The SQLite copy is made with `sqlite3.Connection.backup`, not by copying a WAL
file mid-write. A restore drill is a row-count comparison: before restoring,
record `Storage.counts()` and the newest `scan_time`; after restoring, the
same queries must return identical values. The test
suite performs this drill in `tests/test_maintenance.py`.

`cache/scan_history.json` is still written and can be used for a manual
comparison. `cache/suppressed_candidates.json` is no longer written (M9-12
removed the writer); it keeps the decisions it held when that happened.

## Rollback

Stop the scanner, keep the SQLite file for audit, and start the previous build.
The JSON exports are still valid; the old code reads them. No migration flag is
reversed, and the old build ignores the database.

## Concurrency

One scanner process is assumed, as in the rest of this project. WAL covers a
reader (health/dashboard) during a write. Do not run two writers against the
same database file.
