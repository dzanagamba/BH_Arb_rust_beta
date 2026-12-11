<p align="center">
  <img src="frontend/icons/icon-192.png" alt="BH_Arb" width="96" height="96">
</p>

<h1 align="center">BH_Arb</h1>

<p align="center">
  <strong>A football surebet scanner for the Bosnian bookmaker market that only
  shows what it can prove.</strong><br>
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
  <a href="#quick-start">Quick start</a> ·
  <a href="#a-betting-session">A betting session</a> ·
  <a href="#the-ticket-filler">Ticket filler</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#documentation">Docs</a>
</p>

---

> [!IMPORTANT]
> **BH_Arb is advisory only.** It never logs in to a bookmaker, never places a
> bet and never moves money. You decide on and place every bet yourself.
>
> **A listed surebet is not a guarantee or a recommendation.** Odds move, a
> bookmaker can refuse or cut a stake, limit an account or void a bet, and the
> scanner only sees what the books published at the moment it read them.
> Always check the odds on the bookmaker's own site before you bet.

## What is a surebet?

A **surebet** (or arbitrage) is a set of bets, one on every outcome of a
market and each at a different bookmaker, whose odds are high enough that
you win more than you staked whatever the result.

A made-up example with 100 KM, over/under 2.5 goals:

| Outcome | Book | Odds | Stake | Pays out |
|---|---|---:|---:|---:|
| Over 2.5 | Book A | 2.10 | 49 KM | 102.90 KM |
| Under 2.5 | Book B | 2.00 | 51 KM | 102.00 KM |
| | | | **100 KM** | **at least 102.00 KM** |

Whichever way the match goes, you get back at least 102 KM: a 2 % profit. That
2 % is only the worked example; the scanner's default floor is 0.5 %, so it
hunts any surebet above that, and it still records cheaper boards down to
0.2 %. Such gaps are rare and short-lived, and they are only real when both
listings really are the same match and the same market. Finding them is
what BH_Arb does, and proving the "same match" part is what it is strictest
about.

## How it works

```mermaid
flowchart LR
    A["Read<br/>eleven books"] --> B["Match<br/>group the listings"]
    B --> C{"Certainty gate<br/>provably one event?"}
    C -- "yes: verified" --> D["Price<br/>best odds per outcome"]
    C -- "no" --> R["Diagnostics tab<br/>with the reasons"]
    D --> E["Guards<br/>outliers, frozen prices,<br/>unhealthy feeds"]
    E --> F["Dashboard<br/>best surebet first"]
```

1. **Read.** A scan reads each enabled bookmaker's offer in parallel. A book
   that cannot be read, times out or blocks the scanner is left out of that
   scan. It is never filled with older or guessed prices.
2. **Match.** Listings from different books are grouped into candidate
   matches. Before a group can be priced, the certainty gate must prove it is
   one event: same sport, league, kickoff and teams, the right home/away
   orientation, and each book's link rule. A fuzzy name score alone never
   proves anything, because a wrong merge produces a fake surebet. A group
   the gate cannot prove is not priced; it goes to the Diagnostics tab with
   the reasons.
3. **Price.** Only `verified` groups are priced. A surebet takes the best
   price for each outcome from different books, with at most one leg per
   bookmaker and one per price source (books that share one odds feed count
   as one source). Settlement is part of the market: a regulation-time market
   never pairs with one that includes overtime.
4. **Guard.** A surebet is dropped when a leg is a price outlier against the
   other books, when a price has stopped moving while its peers moved, or when
   the profit is implausibly high (over 20 %, or 10 % or more when fewer than
   three independent price sources support it). A book whose feed is
   quarantined as unhealthy is kept out of pricing until it recovers.
5. **Show.** Surebets at or above the minimum profit (0.5 % by default) appear
   on the dashboard, best first.

These rules are never relaxed to show more results. The exact rules are in
[Match & mapping certainty](#match--mapping-certainty), and
[`AGENTS.md`](AGENTS.md) lists every trust rule.

## At a glance

| | |
|---|---|
| **Bookmakers** | Eleven, all read over plain HTTP: Admiralbet, Betole, EVLBet, Formula, MaxBet, MBet, MDShop, Mozzartbet, Premier Kladionica, SportPlus and WWIN |
| **Sports** | Football only. Basketball and tennis are not scanned (removed 2026-12-11). |
| **Feeds** | Upcoming (prematch) only. Live (in-play) matches were removed on 2026-12-06. |
| **Football markets** | 1X2, double chance, both teams to score, over/under 0.5 to 5.5, first-half 1X2, first- and second-half over/under (0.5, 1.5 and 2.5), Asian handicap |
| **Bet slip** | Stakes for your total, rounded to whole KM, a link to each leg, and a [ticket filler](#the-ticket-filler) that puts the pick (and, where the book allows it, the stake) on the book's slip |
| **Interface** | Installable web dashboard in English and Bosnian, plus a JSON API with its OpenAPI schema at `/openapi.json` |
| **Runs on** | Python 3.11 on your own computer, at `127.0.0.1:8000` by default, with a Rust post-scrape core that is used when built and a Python fallback otherwise |

Odds are European decimal odds; stakes and balances are in KM (BAM).

## Quick start

**You need** Python 3.11 and internet access to the bookmaker sites. (CI also
tests 3.12; newer versions are untested and the pinned dependencies may not
install on them.)

**1. Install** (once):

```bash
git clone https://github.com/dzanagamba/BH_Arb_Opus.git BH_Arb
cd BH_Arb
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.lock
.venv/bin/python -m playwright install chromium   # for link checks
cp .env.example .env                               # optional; defaults work locally
```

**Optional: the Rust core.** With Rust 1.85+ and `cargo` installed,
`cargo build --release --locked --bin bh-arb-rust` makes scans run the Rust
post-scrape core; without the build the Python pipeline runs unchanged. See
[`docs/RUST_PORT.md`](docs/RUST_PORT.md).

**2. Start it:** `./start.sh` on Linux or macOS, or double-click
`Start Surebet.bat` on Windows. Both start the server if it is not running
yet and open the dashboard. (`.venv/bin/python main.py` starts only the
server.)

**3. Press Scan now.** On 2026-11-28 a scan of all eleven books took about 100
seconds on the Python pipeline (about 65 seconds with the Rust core built,
measured 2026-12-04). On 2026-12-11, football only, reading the eleven books
took 42 seconds before the post-scrape stage.
Nothing scans on its own until you turn on a schedule (see
[Configuration](#configuration)).

| Page | Address |
|---|---|
| Dashboard | <http://127.0.0.1:8000> |
| API schema | <http://127.0.0.1:8000/openapi.json> |
| Health check | <http://127.0.0.1:8000/api/health> |

Stop it with Ctrl+C in its terminal or from **Settings → Server → Stop
server**.

<details>
<summary>Windows, uv and Linux notes</summary>

- On Windows, create the environment with `py -3.11 -m venv .venv`, use
  `.venv\Scripts\` in place of `.venv/bin/`, and `copy` in place of `cp`.
- With [uv](https://docs.astral.sh/uv/) and no system Python 3.11:
  `uv venv -p 3.11 .venv && uv pip install -p .venv/bin/python -r requirements.lock`.
- On Linux, add `--with-deps` to the Playwright command if Chromium is missing
  system libraries.
- A scan needs no browser. Playwright's Chromium is used only by the link
  checks (**Check links** in the bet slip, link sweeps and
  `scripts/verify_deeplinks.py`) and a few developer tools.

</details>

## A betting session

The top bar shows the scan status and has **Scan now** and **Settings**. A
full walk through one session is in
[`docs/OPERATOR_GUIDE.md`](docs/OPERATOR_GUIDE.md).

A good session in short: keep the server schedule on, turn on the chime and
browser alerts at a threshold you would act on, open the best surebet, let the
slip re-check it, fill the legs top to bottom, mark each one placed with what
you actually got, and log the bet.

### The tabs

| Tab | What it shows |
|---|---|
| **Surebets** | Priced surebets for the selected feed, best profit first, with summary tiles (best edge, count, crossing rate, matches scanned, last scan) and filters for search, minimum profit, bookmaker and market. Boards that only just missed are listed collapsed as near misses; they would not return a profit and are not surebets. |
| **Diagnostics** | Why a book or a match is missing: pairings the gate could not prove, with the evidence and a proposal of what would close each one, the top recurring blockers, a coverage trend, per-book health and the last scan's per-book cost. Read-only. |
| **History** | One row per scan: matches, groups, surebets, queue size and errors. |
| **Bets** | A manual record of bets you placed yourself: open and settled bets, open stake per bookmaker, advisory stake limits, balances you type in, and a CSV export. The scanner never reads a bookmaker account. |
| **Evidence** | Every matched event and the proof that its listings are the same match, plus each member book's last-scan prices for a verified group. Filtered by status or search. |

### The bet slip

Click a surebet to open its slip, then:

1. **Let it re-check the odds.** The slip re-reads only the books in that
   surebet and re-prices the exact outcomes it was built on.
2. **Place the legs top to bottom.** The first leg has the longest odds, the
   price most likely to move or be limited. Each leg shows the stake to type,
   rounded to whole KM by default (or to 5 KM, or exact). Rounding picks the
   combination of rounded stakes with the best guaranteed return instead of
   rounding each leg on its own.
3. **Open the leg at its book.** **Fill ticket** opens the book and, with one
   click on the bookmarklet there, puts the pick on the slip with the stake
   typed in ([the ticket filler](#the-ticket-filler)). Each leg also links to
   the best destination with a dated browser proof: a ticket with the pick
   already on the slip, the match page, or a labelled fallback (the book's
   competition page, or its spelling of the match to search for). Nothing is
   ever submitted; you press the book's own button. **Check links** opens each
   leg in a fresh browser and reports whether the page showed the fixture; it
   is advisory only. The per-book table is in
   [`docs/DESTINATIONS.md`](docs/DESTINATIONS.md).
4. **Mark each leg placed.** If you got different odds or a smaller stake,
   type what you actually got first; the remaining stakes are re-planned to
   cover it.
5. **Log the bet** to keep it in the Bets tab.

The slip shows the **exact** profit (unrounded stakes) and the **realized**
worst case of the rounded stakes side by side. On a whole handicap or total
line the worst case includes a push (both stakes refunded, profit 0), and on a
quarter line a half win or half loss. Profit figures assume the book pays the
full payout with no stake fee or tax on winnings (operator decision,
2026-11-12); check that this holds for you.

### Settings

| Section | What you can set |
|---|---|
| **Language**, **Appearance** | English or Bosnian; six layouts and a light, dark or system theme. Each slip leg shows how its book lists the fixture; the main list uses the canonical name. |
| **Staking** | Default total stake (100 KM) and stake rounding. |
| **Scanning** | An automatic rescan timer for this browser tab, the server's own prematch schedule (runs with the page closed), a chime, and browser notifications above a chosen profit. |
| **Alerts** | Where server alerts go, how many were sent or failed, and a test message. |
| **Ticket filler** | The bookmarklet to drag to your bookmarks bar. |
| **Bookmakers** | Turn a book off for the next scans. |
| **Diagnostics** | Per-book link sweeps, the match report, the bets CSV and the health endpoint. |
| **Server** | Stop the server; shows the app version. |

Server-side alerts by webhook or Telegram are configured in `.env`; see
[`docs/ALERTING.md`](docs/ALERTING.md). The dashboard installs as an app; its
service worker caches only the static shell, never odds or `/api` responses.

## The ticket filler

Typing a pick and a stake into eleven different bet slips by hand is slow,
and slow is how a surebet disappears. The ticket filler is one bookmarklet
that does that part for you on every book.

**Set it up once per browser:** open **Settings → Ticket filler** and drag
the **BH_Arb fill** link to your bookmarks bar.

**Use it on each leg:**

1. Press **Fill ticket** on the leg. The book opens in a new tab.
2. Click the **BH_Arb fill** bookmark on that tab.
3. Read the banner it shows: **filled**, **ODDS CHANGED** (the slip price is
   not the planned price, so the surebet may be gone), **type the stake by
   hand**, or **NOT filled – place by hand**.
4. Check the slip and press the book's own bet button yourself.

> [!NOTE]
> The filler never places a bet. Every click it makes goes through one guard
> that refuses anything that reads like a submit, login or payment button,
> and it never logs in. If it cannot find the exact pick, it says so instead
> of choosing a nearby one.

Good to know:

- **All eleven books**, and only for markets with a dated proof (44 real legs
  on 2026-11-28).
- **Formula** fills the pick only (**Fill pick**); type the stake yourself.
- **SportPlus** needs two clicks: the page reloads after the first.
- **Start from an empty slip.** Mozzartbet, WWIN, MBet, MaxBet and SportPlus
  replace what is on the slip; MDShop, Admiralbet, Premier Kladionica and
  EVLBet refuse to add while other picks are on it, so a stake never lands on
  an accumulator. Betole adds the pick but then refuses the stake if the slip
  was not empty ("clear them and retry").
- **Firefox**: if the bookmark asks for a leg code, paste it (**Fill ticket**
  copied it to the clipboard).
- A site redesign can stop a book's filler; it then reports "NOT filled",
  never a wrong pick.

How each book is filled, and the proof per market, is in
[`docs/DESTINATIONS.md`](docs/DESTINATIONS.md) under "Ticket filler".

## Fewer results, on purpose

BH_Arb would rather show nothing than show a surebet that isn't real. That
means:

- **Prices expire.** Odds count as current for 10 minutes. After that the
  list is labelled historical, copying and filling are disabled, and
  **Re-check odds** is the only way to get current prices.
- **Frozen prices are refused.** A price whose feed timestamp is older than
  that limit, or that has not moved for three scans while another book's
  price did, is not used.
- **Unhealthy books are kept out of pricing.** The feed-integrity strip above
  the tabs names every degraded or quarantined book with the reason. A
  quarantined book needs three clean scans in a row before it is priced
  again (no fault; a "missing markets" warning alone still counts, since a
  book that always lists fewer markets than its peers would otherwise never
  return); an admin can lift a recovering book by hand, which takes effect
  from the next scan.
- **A missing book is reported, not hidden.** A book that fails, times out or
  is blocked is simply absent from that scan, and Diagnostics → **Book health**
  says why.
- **Many real matches stay unpriced.** A match that cannot be proven the same
  at every book stays in Diagnostics instead of being priced.
- **Links vary by book and feed.** A leg's link opens a ticket with the pick
  on the slip (MDShop, Admiralbet, MaxBet), the match page, or only the book's
  competition page with its spelling to search for (SportPlus and Premier
  Kladionica, for example). [`docs/DESTINATIONS.md`](docs/DESTINATIONS.md) has
  the table per book and feed.
- **Accepted gaps.** MBet's football three-way handicap is not priced, and
  half-time totals are not read from Formula (it lists only the Over side),
  EVLBet (it would cost extra requests) or Betole (its market ids are
  unnamed). These are recorded in
  [`docs/ACCEPTED_LIMITATIONS.md`](docs/ACCEPTED_LIMITATIONS.md).
- **No AI.** There is no model or AI component; nothing approves a pairing
  except the evidence the gate checks.

## Configuration

Copy `.env.example` to `.env` and set only what you need. The table lists the
common settings; [`config/settings.py`](config/settings.py) has the Python
settings with their defaults and comments, and the engine selection is read by
`server/rust_engine.py`.

| Variable | Default | Purpose |
|---|---|---|
| `HOST` / `PORT` | `127.0.0.1` / `8000` | Address and port the server listens on. Read [Security](#security) before changing `HOST`. |
| `API_KEY` | *(empty)* | Admin key. When set, every `/api` route except `/api/health` needs a key. |
| `CORS_ORIGINS` | *(empty)* | Allowed origins for a separately hosted frontend; empty means same-origin only. |
| `BH_ARB_ENGINE` | `rust` | Post-scrape engine: `rust` runs the built core, `python` pins the Python oracle/fallback. See [`docs/RUST_PORT.md`](docs/RUST_PORT.md). |
| `BH_ARB_RUST_BINARY` | `target/release/bh-arb-rust` | Path to the core when it is not built into this checkout's `target/release`. |
| `BH_ARB_RUST_FALLBACK` | `true` | Fall back to Python when the core fails before applying output; `false` makes that failure fail the scan. |
| `AUTO_SCAN_PREMATCH_MINUTES` | `0` | Scheduled prematch scans; `0` is off. The dashboard can override it. |
| `AUTO_SCAN_LIVE_MINUTES` | `0` | No effect since live (in-play) matches were removed (2026-12); still read, so an old `.env` loads. |
| `SCAN_RATE_LIMIT` | `3` | Scans one client may start per minute. |
| `SCRAPER_REQUESTS_PER_SECOND` | `5` | Request ceiling per bookmaker, retries included (`SCRAPER_BOOK_RATES` overrides it per book). |
| `SCRAPER_BOOK_TIMEOUT_SECONDS` | `240` | Time budget for one book; a book that overruns is left out of that scan. |
| `VERIFY_SSL` | `false` | Verify TLS certificates on requests to the bookmakers. |
| `LOG_LEVEL` / `LOG_FORMAT` | `INFO` / `text` | Log level, and `json` for one JSON object per line. |
| `ALERT_WEBHOOK_URL`, `ALERT_TELEGRAM_BOT_TOKEN`, `ALERT_TELEGRAM_CHAT_ID` | *(empty)* | Alert transports; see [`docs/ALERTING.md`](docs/ALERTING.md). |
| `ALERT_MIN_PROFIT_PERCENT` | `3.0` | Minimum profit for an alert. |
| `BOOK_MAX_STAKE_<BOOK>` | from `config/bookmaker_risk.json` | Advisory per-book stake ceiling shown in the slip; see [`docs/BOOK_RISK.md`](docs/BOOK_RISK.md). |
| `PLAYWRIGHT_BROWSERS_PATH` | *(Playwright's default)* | Where Chromium is installed, when the server runs as another user than the one that installed it. |

Pricing defaults are set in `config/settings.py` rather than `.env`: minimum
profit `MIN_PROFIT_PERCENT` (0.5), default stake `DEFAULT_INVESTMENT` (100
KM), kickoff window `KICKOFF_WINDOW_MINUTES` (120), profit sanity cap
`MAX_SUREBET_PROFIT_PERCENT` (20), the freshness limit `ODDS_TTL_SECONDS`
(600) and the dust floor `DUST_PROFIT_PERCENT` (0.2), below which a crossing
is not listed at all.

## Security

- **Local by default.** The server listens on `127.0.0.1` only. With no
  `API_KEY` and no stored key the API is open to anyone who can reach that
  address, which is intended for single-user local use only.
- **Set `API_KEY` before exposing the port.** Use `HOST=0.0.0.0` only behind a
  firewall and with a key set. The server speaks plain HTTP; put a TLS reverse
  proxy in front of it if it is reachable from other machines.
- **Named keys and scopes.** Besides the admin key you can create named,
  revocable keys with the scopes `read`, `scan` and `admin`. They are stored
  as PBKDF2 hashes in `config/generated/api_keys.json`, key actions are
  audited, and repeated wrong keys are throttled. The dashboard asks for a key
  once per browser tab and sends it as `X-API-Key`. See
  [`docs/AUTH.md`](docs/AUTH.md).
- **Runtime state stays local.** Scan results, learned mappings, link proofs,
  the bet log and API keys live in `cache/` and `config/generated/`. Most of
  it is not in git, so back it up yourself
  ([`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) lists what to keep).

## Deployment

For a machine that keeps BH_Arb running, install it as in
[Quick start](#quick-start), start it with `./start.sh` (which runs the
server in the foreground), and check it from a second terminal:

```bash
curl -fsS http://127.0.0.1:8000/api/health
```

[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) covers the systemd unit in
`deploy/bh-arb.service` (non-root, writes only `cache/`,
`config/generated/` and the reviewed alias allowlist), health checks, and
backup and restore.
[`docs/RELEASE.md`](docs/RELEASE.md) covers release checks.

## API

Everything the dashboard does goes through the JSON API under `/api`. The
OpenAPI schema is at `/openapi.json`. The main entry points:

| Endpoint | What it does |
|---|---|
| `GET /api/results?mode=prematch` | The last scan's surebets, with freshness, feed integrity and opportunity metrics. |
| `POST /api/scan?mode=prematch` | Start a scan in the background (`mode=live` answers 400: live matches were removed). |
| `GET /api/status` | Whether a scan is running, and per-book progress. |
| `POST /api/verify` | Re-check one surebet against fresh odds from its own books. |
| `POST /api/recalculate` | Re-plan stakes for another total or rounding (`exact`, `1` or `5`). |
| `GET /api/groups`, `GET /api/groups/{group_id}` | Matched groups and the evidence for one group. |
| `GET /api/candidates` | The Diagnostics queue of pairings the gate refused. |
| `GET /api/history` | Per-scan history for both feeds. |
| `/api/bets` | The manual bet log (create, settle, cancel, reopen, CSV export). |
| `POST /api/verify-links` | Browser proof of per-event links. |
| `POST /api/link-sweeps` | Store one completed link sweep for Diagnostics. |
| `GET /api/health` | Feed, breaker, link and queue state. Needs no key. |
| `GET /api/metrics` | Prometheus metrics; see [`docs/METRICS.md`](docs/METRICS.md). |

Every response carries an `X-Request-ID`, and each scan has its own
`scan_id` in the logs.

## Operator tools

Run scripts from the repository root with the virtualenv active (or use
`.venv/bin/python`). The ones marked "contacts books" send real requests to
the bookmakers, so run them when you need current data, not as a routine
check.

```bash
# Record the prematch scan's metrics to a folder (contacts books).
python scripts/record_scan.py prematch --out <dir>

# Prove a book's per-event links until every event is decided (contacts books;
# needs the server running).
python scripts/sweep_links.py --bookmaker mozzartbet --mode prematch --check

# List the dated "no per-event route" declarations; --check fails when one is overdue.
python scripts/audit_deeplinks.py --check

# Rank the Diagnostics queue's recurring blockers from the cached scan.
python scripts/candidate_remediation.py --top 20

# Propose league and team spellings from fixtures the books share; writes a
# report, and only --apply changes the config files.
python scripts/derive_mappings.py cache/last_scan.json --report proposals.json

# Rebuild the ticket-filler bookmarklet after editing frontend/js/bharb-fill.js.
python scripts/build_bookmarklet.py
```

The daily per-book canary is described in
[`docs/LIVE_CANARY.md`](docs/LIVE_CANARY.md).

## Development

```bash
.venv/bin/pip install -r requirements-dev.lock

python -m pytest tests/test_matcher.py   # the tests for what you changed
python -m pytest -n auto                 # the full suite in parallel
python -m ruff check .
python -m mypy .
python scripts/generate_market_mapping_doc.py --check

cargo fmt --all
cargo clippy --all-targets -- -D warnings
cargo test --locked --all-targets
cargo build --release --locked --bin bh-arb-rust
.venv/bin/python scripts/differential_post_scrape.py
```

- Tests are offline. They never contact a bookmaker, and they run against a
  redirected copy of the runtime state, never the real `cache/` or
  `config/generated/`.
- The frontend tests run the shipped JavaScript under Node 22 and are skipped
  without it.
- `cargo test --locked --all-targets` builds `target/debug/bh-arb-rust`, which
  the Rust integration tests need; without it `tests/test_rust_engine.py`
  skips.
- CI on GitHub runs only when started by hand and does not build or test the
  Rust core; see [`docs/CI.md`](docs/CI.md).
- Rules for anyone changing the code, human or agent, are in
  [`AGENTS.md`](AGENTS.md).
- A new bookmaker or market starts from a captured payload; see
  [`docs/BOOK_ADAPTER.md`](docs/BOOK_ADAPTER.md). `MARKET_MAPPING.md` is
  generated by `scripts/generate_market_mapping_doc.py`; never edit it by
  hand.
- The Rust post-scrape core is the default engine, with the Python pipeline as
  its fallback and correctness oracle; the capability schema, parity commands
  and `BH_ARB_ENGINE` selection are documented in
  [`docs/RUST_PORT.md`](docs/RUST_PORT.md).

## Match & mapping certainty

This section is the precise reference for how BH_Arb decides that listings
are the same match. `tests/test_readme_claims.py` checks its high-risk claims
against the code.

“These two listings are the same match” is not a fuzzy score with a threshold.
It is a claim that has to be proven. The certainty gate in
`engine/certainty.py`, used by `engine/matcher.py`, is the only authority.
Each check appends a `MatchEvidence` record, and the reasons left over decide
the status:

| Status | Meaning | Reason vocabulary |
|---|---|---|
| `verified` | Zero reasons. Every part of the claim is proven, links included. Only these groups reach pricing. | — |
| `suggested` | At least one reason is outstanding: plausible but incomplete. Shown in Diagnostics only, never priced. | `kickoff_missing`, `kickoff_delta`, `team_unresolved`, `link_unverified`, `no_event_link` |
| `rejected` | A hard rule contradicts the claim. | `league_mismatch`, `category_mismatch`, `betradar_mismatch`, `leg_mismatch`, `orientation_unresolved`, `sport_mismatch` |

The strings above are the vocabulary the gate actually emits, and
`tests/test_readme_claims.py` proves it by running the gate over one broken
claim per reason. `sport_mismatch` is the one reason not in
`HARD_REJECT_REASONS`: the gate returns it as an explicit `rejected` result
before that set is consulted, because a sport boundary is a contradiction no
other evidence can override. Every member of `HARD_REJECT_REASONS` is
reachable and appears in the table.

### What the gate trusts

- **Evidence, not a score.** Team aliases and league equivalences are learned
  from shared fixtures and Betradar ids on scans with at least
  `MIN_LEARN_MATCHES` listings (when mapping learning is enabled), and stored
  in `config/generated/mapping_evidence.json`. The evidence ledger is the trust
  source; `config/team_alias_allowlist.json` supplies reviewed seed pairs.
  Nothing in the dashboard approves a pair.
- **Name and group proof.** Lossless differences (club designators, token
  abbreviations, punctuation) are accepted; a shared city token is not
  enough. A candidate can be proved by any supporting member of the group, not
  only its anchor, and a shared Betradar id proves the event, though home/away
  orientation still has to be proved separately.
- **A link is a machine fact.** It is never by a human approval that
  `deep_link_verified` is set; only a real browser check by
  `scripts/verify_deeplinks.py` or `POST /api/verify-links` may set it. The
  slip's **Check links** is advisory and does not set it.
- **A second fixture is not a name match.** Different provider ids reject. A
  feed-declared `leg` (doubleheader or rematch) that differs rejects as
  `leg_mismatch`; it is never inferred from names. The same teams outside the
  kickoff window are a `kickoff_delta`, not one event.

### What `verified` means for links

> A surebet is shown only for a match group the certainty gate marks `verified`,
> and `verified` includes the link half of the claim. The rule is per book, from
> `config/bookmaker_deeplinks.json`:
>
> * A book that declares **no per-event route** (`supports_event_id: false`,
>   eight of the eleven books) has **no per-event URL** to prove. The declaration
>   is the proof: the group carries a `no_event_link` evidence note and is verified on identity alone — league, kickoff, category, teams and orientation. That note is settled, not an outstanding reason. A book with no declaration at all is refused; the gate fails safe.
> * **Mozzartbet** and **MaxBet** declare a path-based route, browser-proven on
>   2026-11-03 for sampled events. A listing with an event id verifies with a
>   `route_pattern_verified` note; one without an id still blocks.
>   **Formula** (added 2026-11-28) declares an id-only route too, proven the
>   same day on 6 sampled listings; its event payload comes from NSoft's API
>   host, which its declaration names in `payload_hosts` (exact host only).
>   MDShop's and Admiralbet's declared `?event=<id>` routes are
>   **inert** — the served page is byte-identical to the plain football page —
>   so on 2026-10-20 they were re-declared `supports_event_id: false`.
>
> The inertness itself is a dated browser measurement, not a repo fact: taken on
> 2026-09-25 and re-checked on 2026-10-20. The verifier's module docstring records the findings
> (`server/deeplink_verifier.py`), and `scripts/verify_deeplinks.py` re-measures
> them. `tests/test_readme_claims.py` keeps these claims aligned with the code.

### Diagnostics

Pairings the gate refused are collected on every scan into a queue.
There is no dedicated URL: Diagnostics is the second tab, so open
`http://127.0.0.1:8000` and click **Diagnostics**. It is populated by
`GET /api/candidates?mode=prematch` and is read-only: there is no approve or reject endpoint. Each card carries a
proposal of the exact aliases or league equivalence that would close it, what
the evidence ledger already says about them, and the gate's reasons. Nothing
in the tab applies a mapping. The ranking and denominator rules are in
[`docs/CANDIDATE_REMEDIATION.md`](docs/CANDIDATE_REMEDIATION.md).

### Deep-link verification

`scripts/verify_deeplinks.py` proves a bookmaker's per-event links with real
browser navigations. It reads the cached prematch scan (`cache/last_scan.json`),
so run a scan first:

```bash
python scripts/verify_deeplinks.py mozzartbet --limit 3
```

Verdicts go to `cache/deep_link_verifications.json`, and the next scan reads
them. The check is not part of a scan because each event costs a browser
navigation. Edits to `config/bookmaker_deeplinks.json` are picked up without a
restart; a malformed file clears the declarations and every book blocks (the
gate fails safe), and `/api/health` says why.

**A sweep advances; it is not a one-shot operation.** `build_targets` takes
`settled` (event ids the caller has already decided) and `offset` (a positional
resume, for a caller with no store of its own — which is the CLI), and the
`settled` ids are skipped *before* the window is cut. `POST /api/verify-links`
fills `settled` from `cache/deep_link_decisions.json`; once a book is fully
decided the response reports `remaining: 0`.

**A sweep does converge.** Both stores must outlive one pass. The proof is the longer of the two:
`DEEP_LINK_VERIFICATION_TTL_SECONDS` (24h) outlives a pass, while
`DEEP_LINK_DECISION_TTL_SECONDS` (6h) only needs to outlive it, because a
decision says "a check completed" and carries no verdict.

### Regression guards

Two parsing defects from the former live feed stay pinned by tests
(`tests/test_market_fixtures.py`, `tests/test_live_mode.py`) while the parser
code that carries the fixes remains.
`premier_kladionica` reads live BTTS under its own market name,
`NAME_BTTS_LIVE`. The NSoft live window (`mdshop`, `admiralbet`) comes from
`nsoft_event_window` instead of `dateFrom=now`: measured on 2026-09-25, the
old request returned no events while 35 live football events
were available with a 12 hours lookback.

## Project layout

| Path | What it holds |
|---|---|
| `main.py` | Starts the server on `HOST`/`PORT`. |
| `server/` | FastAPI app: `/api` routes, authentication, scan orchestration, scheduling, storage, bet log and alerts; `rust_engine.py` is the boundary that runs the Rust core and applies its output. |
| `scrapers/` | One adapter per bookmaker plus shared HTTP, retry, rate-limit and parsing code. |
| `engine/` | Name and league resolution, mapping learner and evidence ledger, matcher, certainty gate, market registry, guards, pricing and leg destinations; the Python correctness oracle for the Rust core. |
| `src/`, `Cargo.toml` | Rust post-scrape core and its invariant tests; consumes the same declarative configuration and state. |
| `models/schemas.py` | Data models shared by every Python layer and mirrored by the Rust JSON contract. |
| `config/` | Settings, bookmaker and market declarations, deep-link and destination records (including the ticket-filler proofs), curated mappings; `config/generated/` holds runtime-learned state. |
| `frontend/` | The dashboard, served at `/` (plain JavaScript, no build step), and the ticket-filler bookmarklet source `js/bharb-fill.js`. |
| `scripts/` | Operator and maintenance tools. |
| `tests/` | Offline test suite and captured fixtures. |
| `cache/` | Runtime state (not in git): last scan per feed, history, link proofs, guard and diagnostics state, the SQLite store. |
| `deploy/bh-arb.service` | systemd unit for a long-running install. |
| `start.sh`, `Start Surebet.bat` | Launchers for Linux/macOS and Windows. |

## Documentation

**Using and running it**

| Document | What it covers |
|---|---|
| [`docs/OPERATOR_GUIDE.md`](docs/OPERATOR_GUIDE.md) | One betting session, step by step. |
| [`docs/DESTINATIONS.md`](docs/DESTINATIONS.md) | Where each book's leg link goes, and how the ticket filler fills each book, with dated browser proofs. |
| [`docs/ACCEPTED_LIMITATIONS.md`](docs/ACCEPTED_LIMITATIONS.md) | Gaps the operator decided not to close. |
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | Local install, systemd, health checks, backup and restore. |
| [`docs/AUTH.md`](docs/AUTH.md) | API keys, scopes and throttling. |
| [`docs/ALERTING.md`](docs/ALERTING.md) | Webhook and Telegram alerts. |
| [`docs/BET_LOG.md`](docs/BET_LOG.md) | The bet log, balances and closing-line value. |
| [`docs/BOOK_RISK.md`](docs/BOOK_RISK.md) | Advisory book risk profiles and stake ceilings. |
| [`docs/METRICS.md`](docs/METRICS.md) | Every Prometheus metric. |
| [`docs/SCAN_COST.md`](docs/SCAN_COST.md) | What a scan costs per book: requests, time and size. |
| [`docs/LIVE_CANARY.md`](docs/LIVE_CANARY.md) | The daily per-book canary run. |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed for the operator, release by release. |

**How it decides**

| Document | What it covers |
|---|---|
| [`docs/CANDIDATE_REMEDIATION.md`](docs/CANDIDATE_REMEDIATION.md) | Ranking rules for the Diagnostics queue. |
| [`docs/SKIN_DETECTION.md`](docs/SKIN_DETECTION.md) | How books that share one odds feed are counted as one source. |
| [`docs/ADMISSIBILITY_AUDIT.md`](docs/ADMISSIBILITY_AUDIT.md) | Which sports and markets are admitted, and the audit baseline. |
| [`docs/RUST_PORT.md`](docs/RUST_PORT.md) | Rust core, capability schema, differential oracle, server fallback and shadow-scan commands. |
| [`docs/PARSER_CONTRACTS.md`](docs/PARSER_CONTRACTS.md) | Dated contracts for the captured market payloads. |
| [`docs/WIRE_SCHEMAS.md`](docs/WIRE_SCHEMAS.md) | The strict schemas every book's payload must pass before it is parsed. |
| [`MARKET_MAPPING.md`](MARKET_MAPPING.md) | Generated market id tables per book. |

**Contributing**

| Document | What it covers |
|---|---|
| [`AGENTS.md`](AGENTS.md) | Rules for changing the code, including the trust rules. |
| [`ROADMAP.md`](ROADMAP.md) | Open work and the execution log. |
| [`docs/SESSION_BRIEF.md`](docs/SESSION_BRIEF.md) | Where work currently stands. |
| [`docs/BOOK_ADAPTER.md`](docs/BOOK_ADAPTER.md) | The contract for a new bookmaker adapter. |
| [`docs/STORAGE.md`](docs/STORAGE.md) | The SQLite store and the JSON files beside it. |
| [`docs/CI.md`](docs/CI.md) | CI jobs, the coverage floor and accepted security-scan exceptions. |
| [`docs/PROPERTY_TESTS.md`](docs/PROPERTY_TESTS.md) | Property-based tests and load budgets. |
| [`docs/ACCESSIBILITY.md`](docs/ACCESSIBILITY.md) | Accessibility checks and reviewed exceptions. |
| [`docs/NEXT_LLM_HANDOFF.md`](docs/NEXT_LLM_HANDOFF.md) | Background for a new contributor (parts are dated; the code wins). |

Dated measurements are in `docs/evidence/`, and research briefs are indexed in
[`research/00_README.md`](research/00_README.md).
