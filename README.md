<p align="center">
  <img src="frontend/icons/icon-192.png" alt="BH_Arb" width="96" height="96">
</p>

<h1 align="center">BH_Arb</h1>

<p align="center">
  <strong>Football surebets across eleven Bosnian bookmakers, shown only when
  they can be proven.</strong><br>
  One scan, one dashboard, every stake worked out for you, and no bet ever
  placed on your behalf.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/sport-football%20only-2E7D32" alt="Football only">
  <img src="https://img.shields.io/badge/feed-prematch-1565C0" alt="Prematch">
  <img src="https://img.shields.io/badge/bookmakers-11-2E7D32" alt="11 bookmakers">
  <img src="https://img.shields.io/badge/rust--core-default-orange" alt="Rust post-scrape core, Python fallback">
  <img src="https://img.shields.io/badge/python-3.11%20%7C%203.12-3776AB?logo=python&logoColor=white" alt="Python 3.11 | 3.12">
  <img src="https://img.shields.io/badge/mode-advisory%20only-555555" alt="Advisory only">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#finding-a-surebet">Finding a surebet</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#code-tour">Code tour</a> ·
  <a href="#documentation">Docs</a>
</p>

---

> [!IMPORTANT]
> **Advisory only.** BH_Arb never logs in to a bookmaker, never places a bet
> and never moves money. Odds move and books can cut or void a stake, so check
> every price on the book's own site before you bet. The full operator guide is
> [`README_FULL.md`](README_FULL.md).

## What it does

BH_Arb reads the prematch football offer of eleven bookmakers (Admiralbet,
Betole, EVLBet, Formula, MaxBet, MBet, MDShop, Mozzartbet, Premier Kladionica,
SportPlus and WWIN), decides which listings are the same match, and prices
every market where the best odds across different books add up to a
guaranteed profit. It shows those surebets best first, with the stake for each
leg, a link to each book and a ticket filler that puts the pick on the book's
slip.

It is deliberately strict. A surebet built on two different matches, or on a
regulation-time market paired with an overtime one, loses real money, so a
match is priced only after a certainty gate has proven it is one event. Matches
it cannot prove are listed in Diagnostics with the reason, never guessed.

## Quick start

You need Python 3.11 and internet access to the bookmaker sites. The Rust core
(Rust 1.85+) is optional; without it the Python pipeline runs unchanged, only
slower (a full scan took about 100 seconds on Python on 2026-11-28 and about
65 seconds with the core on 2026-12-04).

**Windows**

```powershell
py -3.11 -m venv .venv
.venv\Scripts\pip install -r requirements.lock
cargo build --release --locked --bin bh-arb-rust   # optional, recommended
copy .env.example .env                              # optional
```

Then double-click `Start Surebet.bat`.

**Linux / macOS**

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.lock
cargo build --release --locked --bin bh-arb-rust   # optional, recommended
cp .env.example .env                                # optional
./start.sh
```

The dashboard opens at <http://127.0.0.1:8000>. Press **Scan now**; on
2026-12-11 reading the eleven books took 42 seconds before the post-scrape
stage. Nothing scans on its own until you set a schedule in
**Settings → Scanning**. A scan needs no browser; only the link checks need
Chromium, installed once with `python -m playwright install chromium` from the
virtualenv.

## Finding a surebet

1. **Scan.** Press **Scan now** or set the server schedule (it keeps scanning
   with the page closed). A one-time banner offers to turn on the chime and
   browser notifications; **Settings → Scanning** sets when they fire (3 % by
   default, down to 0.5 % or your own Min filter). Clicking a notification
   opens its surebet. Telegram or a webhook can carry the alert to your phone
   ([`docs/ALERTING.md`](docs/ALERTING.md)).
2. **Pick one.** The Surebets tab lists every proven surebet at or above your
   minimum profit (0.5 % by default), best first, for matches kicking off in
   the next 9 days (`PREMATCH_HORIZON_DAYS`). Filter by market, book, kickoff
   window or search. A board that just missed is listed as a near miss, which
   is information only. The summary tiles show how long surebets have been
   lasting and count down how long the current prices stay valid.
3. **Re-check.** Open the slip: it re-reads only the books in that surebet, at
   the same time, and re-prices the exact outcomes. Each leg shows how old its
   price is. A re-check that could not confirm every price says so in amber
   ("Partial re-check") instead of showing **re-checked ✓**. Prices older than
   10 minutes are treated as history and cannot be copied or filled.
4. **Place top to bottom.** The first leg has the longest odds, the price most
   likely to move. **Fill ticket** opens the book and the bookmarklet puts the
   pick (and on most books the stake) on the slip. You press the book's own bet
   button.
5. **Record what you got.** Type the odds and stake you actually got, press
   **Mark placed** (the remaining stakes are re-planned), then **Log bet** to
   keep it in the Bets tab with your balances and open stake per book.

Football markets priced: 1X2, double chance, both teams to score, over/under
0.5 to 5.5, first-half 1X2, first- and second-half over/under (0.5, 1.5, 2.5)
and Asian handicap. A double-chance leg can pair with a 1X2 leg. On the
2026-12-11 scan only SportPlus offered Asian handicap, so it could not form a
surebet, and MaxBet publishes full-time over/under for only about 5 % of its
matches.

## How it works

```
┌──────────────────────────────────────────────────────────────────────────┐
│ TRIGGER        Scan now (POST /api/scan) or the server schedule          │
│                (server/scheduler.py)                                     │
│                run_scan(mode) ──► _scan_and_publish()     server/api.py  │
└─────────────────────────────────────┬────────────────────────────────────┘
                                      ▼
┌──────────────────────────────────────────────────────────────────────────┐
│ 1. SCRAPE      _scrape_phase() ──► _scrape_book() × 11, all at once      │
│                                                                          │
│  • plain HTTP through scrapers/transport (retry, rate limit, breaker)    │
│  • fail closed: a book that cannot be read is left out of the scan,      │
│    never filled with old prices; a failed batch leaves only its own      │
│    events unpriced, with a scan note                                     │
│  • kickoff horizon: listings more than PREMATCH_HORIZON_DAYS (9) ahead   │
│    are dropped here, so both engines see the same list                   │
└─────────────────────────────────────┬────────────────────────────────────┘
                                      ▼
                       server/rust_engine.py picks one
                 ┌────────────────────┴───────────────────┐
                 ▼                                        ▼
┌─────────────────────────────────┐     ┌──────────────────────────────────┐
│ RUST CORE  (default)            │     │ PYTHON PIPELINE  (the oracle)    │
│ src/ → bh-arb-rust              │     │ engine/                          │
│ when the release binary is      │     │ no binary, BH_ARB_ENGINE=python, │
│ built                           │     │ or a core failure (fallback)     │
└────────────────┬────────────────┘     └─────────────────┬────────────────┘
                 │    same output, proven by the          │
                 │    differential harness                │
                 └────────────────────┬───────────────────┘
                                      ▼
┌──────────────────────────────────────────────────────────────────────────┐
│ 2. ANALYSE     the same steps, in this order, in either engine           │
│                                                                          │
│  a learn        aliases and league equivalences this scan proves         │
│  b group        the matcher proposes pairs; the certainty gate checks    │
│                 each one: sport, league, kickoff, teams, home/away and   │
│                 links. Only "verified" groups go on                      │
│  c skins        books that share one odds feed count as one source       │
│  d guards       frozen prices are refused; feed integrity quarantines    │
│                 a book whose feed looks broken (stale, empty, sudden     │
│                 drop in fixtures, prices out of line)                    │
│  e price        arbitrage on verified groups: profit, rounded stakes,    │
│                 a link and ticket-filler hand-off per leg                │
│  f price guard  drops a surebet whose leg is a consensus outlier         │
└─────────────────────────────────────┬────────────────────────────────────┘
                                      ▼
┌──────────────────────────────────────────────────────────────────────────┐
│ 3. PUBLISH                                                               │
│                                                                          │
│  • Telegram / webhook alert queued first, one message per scan           │
│    (server/alerts.py)                                                    │
│  • closing prices of logged bets, how long each surebet lived            │
│  • apply to FeedState, write cache/last_scan.json and SQLite             │
│  • /api/results ──► dashboard: list, chime, browser notification         │
└─────────────────────────────────────┬────────────────────────────────────┘
                                      ▼
┌──────────────────────────────────────────────────────────────────────────┐
│ 4. AFTER PUBLISH   _candidates_tail()   (the surebets are already shown) │
│                                                                          │
│  • Diagnostics review queue: the pairs the gate refused, and why         │
│  • the scan's history row                                                │
└──────────────────────────────────────────────────────────────────────────┘

  Re-check odds (POST /api/verify): re-reads only the surebet's books, all
  at once, and re-prices its exact outcomes. Never part of a scan.
```

The scrape step reads each book over plain HTTP; on 2026-12-11 that was 198
requests and about 325 MB for 7,792 listings, with Mozzartbet the slowest
book (42 s). (WWIN has asked for 20 fewer day windows since the 9-day
horizon.) Only `verified` groups are priced. `verified` means every part of the identity
claim is proven: sport, league, kickoff, teams, home/away orientation and each
book's link rule. A fuzzy name score alone never proves anything. A surebet
takes at most one leg per bookmaker and one per price source (books that share
one odds feed count as one source). The full rule set is the "Trust
invariants" section of [`AGENTS.md`](AGENTS.md).

## Code tour

```
BH_Arb/
├── main.py                 uvicorn on server.app:app
├── config/                 settings.py (env), bookmakers.py (one declaration
│                           per book), curated JSON (markets, deep links,
│                           destinations, risk, team/league mappings);
│                           generated/ is runtime-learned state (gitignored)
├── scrapers/               one adapter per book + shared transport, retry,
│                           rate limit, breaker, wire schemas, parsing
├── engine/                 pure domain logic: names, matcher, certainty gate,
│                           market registry, guards, arbitrage, destinations;
│                           the correctness oracle for the Rust core
├── src/                    Rust post-scrape core (bh-arb-rust), driven by
│                           config/engine_capabilities.json
├── parsers/                optional Rust extension that decodes MBet and
│                           Mozzartbet bodies faster
├── server/                 FastAPI app, /api routes, scheduler, storage,
│                           bet log, alerts, rust_engine.py boundary
├── models/schemas.py       shared Pydantic types
├── frontend/               vanilla-JS PWA (no build step) + the ticket-filler
│                           bookmarklet (js/bharb-fill.js)
├── scripts/                operator and CI tools
├── tests/                  offline suite, fixtures in tests/fixtures/
├── cache/                  runtime state (gitignored): last scan, SQLite, proofs
└── docs/                   operator and contributor docs, dated evidence
```

| If you want to… | Start at |
|---|---|
| Follow one scan | `server/api.py` `run_scan`, then `server/rust_engine.py` |
| Change how matches are grouped | `engine/matcher.py`, `engine/certainty.py`, then mirror in `src/` |
| Change the surebet math | `engine/arbitrage.py`, `engine/pricing_invariant.py` |
| Add a market | `config/bookmaker_markets.json`, `engine/market_registry.py`, [`docs/BOOK_ADAPTER.md`](docs/BOOK_ADAPTER.md) |
| Add a bookmaker | [`docs/BOOK_ADAPTER.md`](docs/BOOK_ADAPTER.md), `config/bookmakers.py`, `scrapers/<book>.py` |
| Change a leg's link or the ticket filler | `config/bookmaker_destinations.json`, `engine/destinations.py`, `frontend/js/bharb-fill.js` |
| Change the dashboard | `frontend/js/app.js`, `frontend/index.html`, `frontend/js/i18n.js` |

The two engines are kept output-identical: Python in `engine/` is the oracle,
the Rust core in `src/` is the default, and
`scripts/differential_post_scrape.py` proves them equal. Rules for changing
the code, the test commands per area, and the shared building blocks to reuse
are in [`AGENTS.md`](AGENTS.md).

## Documentation

| Document | For |
|---|---|
| [`README_FULL.md`](README_FULL.md) | The operator guide: install, a betting session, settings, security, API, the certainty reference |
| [`docs/OPERATOR_GUIDE.md`](docs/OPERATOR_GUIDE.md) | One betting session, step by step |
| [`docs/DESTINATIONS.md`](docs/DESTINATIONS.md) | Where each leg's link goes and how each book is filled |
| [`docs/ACCEPTED_LIMITATIONS.md`](docs/ACCEPTED_LIMITATIONS.md) | Gaps the operator decided not to close |
| [`AGENTS.md`](AGENTS.md) | Rules for changing the code, human or agent |
| [`docs/SESSION_BRIEF.md`](docs/SESSION_BRIEF.md) | Where work currently stands |
| [`ROADMAP.md`](ROADMAP.md) | Planned work and the execution log |
| [`docs/RUST_PORT.md`](docs/RUST_PORT.md) | The Rust core, its parity harness and measurements |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed for the operator |
