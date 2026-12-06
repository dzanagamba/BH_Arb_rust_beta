# Deployment

Two supported shapes: a local checkout started with `./start.sh` (Windows:
`Start Surebet.bat`; or `python main.py`), and a systemd unit for an always-on
Linux host. Both keep
runtime state in `cache/` and `config/generated/`, and health-check
`/api/health`. The systemd unit runs the scanner as a non-root user.

The scanner never logs in, moves money or places a bet. It still holds an API
key and cached bookmaker data, so treat the host and the backup archive as
sensitive.

## Local checkout

Prerequisites: Python 3.11 and a clone of this repository.

```bash
git clone https://github.com/dzanagamba/BH_Arb_Opus.git BH_Arb
cd BH_Arb
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.lock
.venv/bin/python -m playwright install --with-deps chromium
cp .env.example .env
# Optional, for the Rust post-scrape core (the default engine when built;
# needs Rust 1.85+). Without it the server quietly uses the Python pipeline.
cargo build --release --locked --bin bh-arb-rust
# Optional, the native response decoder for MBet and Mozzartbet (same Rust
# toolchain; maturin is fetched by pip). Without it the adapters parse in Python.
.venv/bin/pip install ./parsers
./start.sh        # runs in the foreground and opens the dashboard

# from a second terminal:
curl -fsS http://127.0.0.1:8000/api/health
```

Chromium is used only by the link checks (**Check links**, link sweeps,
`scripts/verify_deeplinks.py`) and the capture scripts; no scan uses a browser,
and the ticket filler runs in your own browser, so you can skip that line if
you do not use them. The first Chromium install downloads roughly
400 MB, including its system libraries. The dashboard is at
`http://127.0.0.1:8000/`. The server binds to
loopback by default; binding it on `0.0.0.0` is only safe behind a firewall
and with `API_KEY` set.

### Persistence

| Path | Why it must persist |
|---|---|
| `cache/` | Scan results, history, opportunity metrics, feed integrity, deep-link proofs and decisions, bookmaker/market toggles |
| `config/generated/` | Learned mapping ledger (`config/generated/mapping_evidence.json`), named API keys (`api_keys.json`), wire-shape baselines (`wire_fingerprints.json`) |
| `config/team_alias_allowlist.json`, edited `config/*.json` | Human-approved aliases and any edited declarations |

A restart keeps the files even though the process starts fresh. Note that
`_load_cache` still applies its 30-minute TTL: an old scan file stays on disk
but is not replayed into the dashboard after that window.

### Configuration

Settings come from the repository `.env` (systemd: `/etc/bh-arb.env`).
`.env.example` lists the common variables (`config/settings.py` reads every
setting, with its default), notably
`API_KEY`, `AUTO_SCAN_PREMATCH_MINUTES`, `AUTO_SCAN_LIVE_MINUTES`,
`LOG_LEVEL`, `LOG_FORMAT`, `HEADLESS`, `PRICE_GUARD_ENABLED` and the
post-scrape engine block (`BH_ARB_ENGINE`, `BH_ARB_RUST_BINARY`,
`BH_ARB_RUST_FALLBACK`; see [`docs/RUST_PORT.md`](RUST_PORT.md)).

The scheduled prematch scan can back off when nothing kicks off soon:
`AUTO_SCAN_FAR_MULTIPLIER` (default `1`, maximum `6`) makes the loop wait that
whole multiple of `AUTO_SCAN_PREMATCH_MINUTES` while no **verified** kickoff
falls inside `AUTO_SCAN_NEAR_WINDOW_HOURS` (default `3`). It is opt-in, it can
only lengthen the wait — a near kickoff, an unknown slate or a multiplier of 1
keeps the configured interval — and the live loop is never stretched.

The dashboard can also set the prematch schedule without editing `.env`:
Settings → Scanning → "Server scans upcoming matches" offers Off, 10, 15, 30
or 60 minutes and `POST /api/config/schedule` saves it. The value overrides
`AUTO_SCAN_PREMATCH_MINUTES` for as long as it is set, is kept in
`cache/schedule_state.json` (restored on restart) and applies without a
restart — the loop re-reads it every turn, and Off simply parks the loop.
The live schedule stays `.env`-only (`AUTO_SCAN_LIVE_MINUTES`).

### Health and metrics

```bash
curl -fsS http://127.0.0.1:8000/api/health
curl -fsS -H "X-API-Key: $API_KEY" http://127.0.0.1:8000/api/metrics
```

`/api/health` is exempt from the API key so health checks work
unconditionally. Its `retention` block reports each store's bytes/rows, the
configured windows, the last maintenance time and any crossed budget.
`/api/metrics` (Prometheus text, `docs/METRICS.md`) is protected like every
other `/api` route.

### Retention and backups

The lifespan starts a daily bounded maintenance job
(`MAINTENANCE_ENABLED=true`, `MAINTENANCE_INTERVAL_HOURS=24`; the first run
waits `MAINTENANCE_STARTUP_DELAY_SECONDS`, default 60, and a run is skipped
while a scan is in progress). It prunes old scans/link sweeps, applies the
mapping-evidence prune rule, archives old settled bets without deleting them,
and vacuums the SQLite store. A manual run vacuums only with `--vacuum` and
writes a backup only with `--backup DIR`:

```bash
python scripts/maintenance.py --dry-run
python scripts/maintenance.py --vacuum --backup cache/backups
```

`--dry-run` changes nothing. The detailed windows and the restore drill are in
`docs/STORAGE.md`. Bets are never deleted; the archive is an extra copy.

## Bare metal (systemd)

The example unit is `deploy/bh-arb.service` (installed as
`/etc/systemd/system/bh-arb.service`).

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin bh-arb
sudo git clone https://github.com/dzanagamba/BH_Arb_Opus.git /opt/bh-arb
sudo chown -R bh-arb:bh-arb /opt/bh-arb

sudo -u bh-arb python3.11 -m venv /opt/bh-arb/.venv
sudo -u bh-arb /opt/bh-arb/.venv/bin/pip install -r /opt/bh-arb/requirements.lock

# Only for the link checks. The browser install needs root for apt packages;
# put the browsers under the same path the unit exports, then hand ownership
# back to the service user.
sudo PLAYWRIGHT_BROWSERS_PATH=/opt/bh-arb/playwright-browsers \
  /opt/bh-arb/.venv/bin/playwright install --with-deps chromium
sudo chown -R bh-arb:bh-arb /opt/bh-arb/playwright-browsers

sudo -u bh-arb mkdir -p /opt/bh-arb/cache /opt/bh-arb/config/generated
sudo install -m 0644 /opt/bh-arb/deploy/bh-arb.service /etc/systemd/system/bh-arb.service
sudo systemctl daemon-reload
sudo systemctl enable --now bh-arb
systemctl status bh-arb --no-pager
curl -fsS http://127.0.0.1:8000/api/health
```

Put secrets and settings in `/etc/bh-arb.env` (same names as `.env.example`),
then `sudo systemctl restart bh-arb`. The unit ignores a missing file and keeps
its defaults; a value set in the file overrides the unit's own `Environment=`
lines.

The unit runs with `ProtectSystem=strict` and `ProtectHome=true`. Only
`cache/`, `config/generated/` and `config/team_alias_allowlist.json` are
writable, so the service cannot build the Rust core itself: build
`cargo build --release --locked --bin bh-arb-rust` when installing or
upgrading, run outside the unit as a user that can write the checkout (Rust
1.85+ on the host). The server finds the binary at
`target/release/bh-arb-rust` relative to the checkout, or wherever
`BH_ARB_RUST_BINARY` points. No scan uses a
browser since SR12-6, so scanning needs no Playwright
browser install. Chromium (and the `PLAYWRIGHT_BROWSERS_PATH` wiring above) is
needed only for the link checks — **Check links**, link sweeps and
`scripts/verify_deeplinks.py` — and the capture tools. If a link check reports
Playwright's "Executable doesn't exist", the service's `HOME` or
`PLAYWRIGHT_BROWSERS_PATH` does not point at the install.

## Upgrading

Stop the server first and back up (see the next section). Then, for a plain
checkout:

```bash
git pull
.venv/bin/pip install -r requirements.lock      # or: uv pip install -p .venv/bin/python -r requirements.lock
.venv/bin/python -m playwright install chromium # needed when the Playwright pin changed
cargo build --release --locked --bin bh-arb-rust # needed when the Rust core changed (Rust 1.85+)
.venv/bin/pip install ./parsers                  # needed when parsers/ changed (optional decoder)
./start.sh
curl -fsS http://127.0.0.1:8000/api/health
```

A `git pull` does **not** rebuild `target/release/bh-arb-rust`: a stale
binary keeps running the old core against the new checkout. Rebuild it after
pulling (or delete the binary, and the scan quietly uses the Python pipeline
until you rebuild). `docs/RUST_PORT.md` has the parity commands to run when
the core changed.

Read `CHANGELOG.md` for what changed. `cache/` and `config/generated/` are kept
as they are; storage changes are described in `docs/STORAGE.md` → Migration.

## Backup and restore

Back up these paths (stop the service first, or at least a scan, so a JSON file
is not being replaced mid-copy):

- `cache/` — scan caches, history, opportunity metrics, feed integrity,
  deep-link verification and decision stores, runtime toggles, and
  `cache/bh_arb.sqlite3` (the P3-1 query store).
- `config/generated/mapping_evidence.json` — the learned mapping ledger. It is
  gitignored and rebuilt only by scans; losing it loses learned aliases.
- `config/generated/api_keys.json` — named API keys (salted hashes only) and
  the audit log (`docs/AUTH.md`). Gitignored; losing it revokes every named
  key.
- `config/team_alias_allowlist.json` — human-approved aliases.
- `config/bookmaker_deeplinks.json` — declarations, if the deployment edited
  them.
- `.env` / `/etc/bh-arb.env` — configuration and the API key. Store separately
  and encrypted; never commit it.

Nothing under `target/` needs backing up: the Rust binary is rebuild output,
recreated by `cargo build --release --locked --bin bh-arb-rust`.

```bash
# Backup (from the checkout)
tar -czf bh-arb-backup-$(date +%F).tar.gz \
  cache config/generated/mapping_evidence.json config/generated/api_keys.json \
  config/team_alias_allowlist.json config/bookmaker_deeplinks.json
```

```bash
# Restore into a stopped deployment
tar -xzf bh-arb-backup-2026-11-04.tar.gz -C /path/to/BH_Arb
./start.sh
```

For systemd, untar under `/opt/bh-arb`, then
`sudo chown -R bh-arb:bh-arb /opt/bh-arb/cache /opt/bh-arb/config && sudo systemctl start bh-arb`.

The mapping ledger and allowlist are trust inputs: restoring an old copy can
re-introduce an alias a later run removed. Prefer restoring them together with
the cache from the same point in time.
