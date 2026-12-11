# Changelog

What changed for the person running BH_Arb. Contributor detail is in
`ROADMAP.md` (execution log; older rows in git, `git show 3be565c:docs/archive/<file>`). The version is
`APP_VERSION` in `config/settings.py`; the dashboard shows it under
Settings → Server.

## [Unreleased]

- **Draw no bet and faster re-checks (2026-12-11):**
  - Draw no bet is now priced at MDShop, Admiralbet, MBet, WWIN and Premier
    as Asian handicap 0, so it pairs with SportPlus's AH 0 and with other
    books' draw-no-bet prices (B5).
  - "Re-check" now asks most books only for the bet's own event (MaxBet one
    scoped request; the others stop walking once the event is found)
    instead of re-reading the whole feed (E7).
  - Surebets on the same match are grouped under one header, which names a
    shared leg when one price feeds several surebets (D6).
  - Premier was re-probed: its event pages have no web address (an event
    expands in place on the offer page), so Premier legs keep opening the
    competition page (D7).
- **More of each scan reaches you (2026-12-11):**
  - Every crossing double-chance partition and half-total line is served as
    its own surebet, not only the best one per group (B4).
  - A leg priced at least 1.5× the other books' de-vigged consensus shows a
    "market ≈ …: likely error" badge on the slip, before you place a bet a
    book may void (D5).
  - The dashboard loads Diagnostics only while its tab is open, pauses its
    30-second polling while the page is hidden (and catches up on return),
    and the browser-tab auto-rescan stands down while the server schedule
    is on (F8/E5).
  - Formula, MaxBet, EVLBet and WWIN now parse on the shared worker instead
    of the event loop, so one book's parsing no longer stalls the others
    (E3).
- **Cleanup (2026-12-11):**
  - Live (in-play) mode is removed everywhere, not just refused: the
    dashboard's Upcoming/Live toggle, the History "Feed" column, the live
    settings (`AUTO_SCAN_LIVE_MINUTES`, `LIVE_ODDS_TTL_SECONDS`; an old `.env`
    still loads, the values are ignored), the live parsers, routes, links and
    the live parts of `/api/health`. `mode=live` on the API answers 400/422.
  - Admiralbet skips one malformed event instead of failing its whole read,
    as MDShop already did (the two books now share one NSoft reader).
  - A malformed market in Formula, MaxBet, EVLBet, WWIN or the NSoft half
    totals is skipped instead of crashing the book's parse.
  - The health bar's age reads like the rest of the page ("2h ago").

- **Alerts and the slip (2026-12-11, second batch):**
  - Telegram/webhook alerts now arrive as one message per scan with each
    surebet's kickoff, stake split, oldest price age and leg links; they go
    out before the scan's large cache write, and what was already sent
    survives a restart (`cache/alert_dedupe.json`).
  - Dashboard alerts can fire from 0.5 % or from your Min filter; a one-time
    banner offers to turn on the chime and notifications; clicking a
    notification opens its surebet.
  - Each leg shows how old its price is; a re-check that could not confirm
    every price says "Partial re-check" in amber, and the badge reads
    "re-checked ✓" instead of "live ✓".
  - A new "Surebets last" tile shows how long surebets survive (median and
    90th percentile); the "Last scan" tile counts down how long the prices
    stay valid and estimates the next server scan.
- **Books stay in the scan (2026-12-11, approved guard changes):**
  - A quarantined book whose only warning is "missing markets" (MaxBet,
    Formula, EVLBet carry it every scan) now recovers after the usual
    healthy-scan count and shows as degraded, instead of needing Lift
    recovery. Any other warning or critical reason still resets recovery.
  - Betole: one failed odds batch now leaves only its own events unpriced
    (with a scan note) instead of dropping the whole book; after 3 failed
    batches in a row it stops asking.
  - Stricter guards: skin detection compares every half-time line, the price
    guard matches outliers by fixture instead of team names, and the
    double-chance two-source cap counts only books with a complete market.
- **Faster scrapes, same requests:** Mozzartbet reads its list pages 4 at a
  time and EVLBet runs its three passes at once.
- **9-day kickoff horizon:** fixtures more than `PREMATCH_HORIZON_DAYS`
  (default 9, 0 = no cap) after the scan are left out before matching and
  pricing, with a scan note per book; WWIN asks for 40 day-window requests
  instead of 60.
- **MaxBet:** full-time totals stay thin because MaxBet itself publishes them
  for only ~5 % of events (approved probe, `docs/evidence/2026-12-11-maxbet-ft-totals/`);
  a false "unreadable kickoff" log line is gone.
- **Mozzartbet (2026-12-11, third batch):**
  - Odds are fetched as each list page arrives instead of after the whole
    list (one read: 8.7 s → 5.7 s, the same 23 requests).
  - A fixture the book re-listed under a new event id is read once, from the
    newest id, even when the two copies' prices differ; the scan note counts
    the older copies left out. On the 05:23 scan 99 fixtures were listed
    twice and the older, retiring copy was the one used.
- **"Price last changed" on the slip:** a MaxBet leg shows when MaxBet last
  changed that price (its `updateDate`). Display only: a price can stand
  unchanged for hours and still be on offer, so it is never refused for it.

- **Fixes and faster acting (2026-12-11):**
  - The bet slip no longer wipes the odds and stake you typed into a leg
    when it redraws itself (re-check expiring, a kickoff phase, a bets
    refresh) before you press Mark placed.
  - Re-check odds reads the surebet's books at the same time, so it takes as
    long as the slowest book instead of all of them added up (same requests).
  - A scheduled scan that finds a re-check running now retries for up to two
    minutes instead of waiting a whole interval; it gives up if another scan
    finished meanwhile.
  - A failing book's backoff now follows the schedule set in the dashboard,
    not only the `.env` value.
- **More matches proven (2026-12-11):** league names were cleaned up from the
  books' shared fixtures. The BiH Premijer Liga is one competition at every
  book (it was split in two groups), WWIN's pooled Segunda Federación no
  longer poses as group 5, Israel's Liga Alef North/South and Kuwait 1 are
  sorted out, and the competitions and spellings the books' shared fixtures
  proved were added after a hand review (proposals that merged different
  groups or tiers were split or dropped). On the 2026-12-11 scan this puts 106 more listings in verified
  groups (7,074 → 7,180). The matcher also stops discarding a listing whose
  league matches another member of the group, and stops favouring
  allowlisted names the certainty gate would refuse anyway. The gate itself
  is unchanged.

- **Football only (2026-12-11).** Basketball and tennis are removed end to
  end: the scrapers no longer request or parse them, the moneyline /
  three-way / handicap / total market families are gone from both engines,
  and the dashboard's Other sports tab and sport filters are deleted. Only
  football matches are scanned, grouped and priced, so scans are smaller
  and the ~3 basketball surebets a typical scan used to show are gone.
  A cache written before this change cannot be read back (its market types
  no longer exist) and is discarded at startup rather than priced.
- Code review fixes (2026-12-06):
  - **Fewer false surebets.** A price-source twin measured between one NSoft
    skin and another book used to split MDShop and Admiralbet into two
    sources, so they could price against each other; a measured twin now
    only ever merges sources. The Rust core also received measured twins in
    the wrong form, and priced a listing that quoted one Asian-handicap or
    half-total outcome twice (Python refused it); both engines now agree.
  - **Windows.** The Rust core was never found on Windows (`.exe`), so every
    scan quietly ran the Python pipeline; it now runs once built. The
    dependency locks install on Windows (`uvloop` is Linux/macOS only), and
    runtime files are no longer left locked or half-replaced when a reader or
    an antivirus holds them.
  - **Books.** WWIN and Premier stop sending requests as soon as one fails;
    Betole leaves an event unpriced (with a scan note) instead of pricing it
    from its smaller desk offer; Admiralbet drops an event with no sport
    instead of calling it football; SportPlus Over/Under 1.5 and 3.5 no
    longer hand the ticket filler another market's code (the filler refuses
    them; 2.5 still fills).
  - **Bets and recovery.** Only an open bet can be settled (409 otherwise;
    reopen it first), a closing price saved while a scan runs is no longer
    overwritten, and "Lift recovery" is refused while a scan runs instead of
    being silently undone. A cached result without a readable scan time is
    no longer restored at startup.
  - **Dashboard.** Surebets from a scheduled scan alert again; the arrow keys
    move the list only when it has focus; the review queue stops asking for
    the API key every 30 s; Google Fonts load again with the service worker
    active; "Re-check odds" cannot be double-clicked; stopping the server no
    longer switches auto-rescan off; more of the dashboard is translated; a
    half-cent stake now rounds exactly as the server does.
- Live (in-play) matches were removed: only upcoming matches are scanned,
  priced and shown. The Live tab is gone, `mode=live` answers 400 and
  `AUTO_SCAN_LIVE_MINUTES` has no effect.
- Rust scans spend about 3.6 s less per scan outside the core on a large
  mapping ledger (8.6 s → 5.0 s for handoff plus core on a 92 MB benchmark
  envelope). The core now reads the mapping ledger from its file and writes
  the learned one to a temporary file that the server renames into place,
  under the same "another writer won" check. Python no longer parses or
  re-encodes the ledger, and the core's output is parsed with `orjson`
  (a new runtime dependency). **Rebuild the binary after pulling**
  (`cargo build --release --locked --bin bh-arb-rust`): an older binary is
  refused with a scan error and the scan uses the Python pipeline until it
  is rebuilt.
- The repository `README.md` is now a tour of how the code fits together: the
  big picture, the scan flow, the conventions worth knowing and where to start.
  The full operator guide — install, betting session, settings, security,
  deployment, the API and the certainty reference — moved unchanged to
  `README_FULL.md`.
- Dead-code sweep (2026-12-04): the reachability audit
  (`docs/REACHABILITY_REPORT.md`) removed every production helper that only
  tests reached: five Python helpers (`mapping_learner._delta_minutes`,
  `pricing_invariant.exact_profit_percent`,
  `mapping_evidence.market_mapping_key`, `errors.is_failure_kind` with
  `_NON_FAILURE_KINDS`, `structural_drift.optional_paths`), the dormant
  browser page-fetch cluster in `scrapers/base.py` (with three test files),
  the whole forensics capture subsystem (module, `FORENSICS_*` settings,
  failure-note wiring, and its test), `market_consensus.compare` (with its
  test), and the Rust items `evidence::market_mapping_key`,
  `arbitrage::{exact_profit_percent, leg_payout, rounded_stakes,
  round_stake}`,
  `candidates::name_score`, `matcher::{candidate_ledger,
  _calculate_confidence}`, `guards::{explain_outliers, lift_recovery,
  evaluate_stale_prices}`, `diagnostics::build_mapping_coverage`,
  `deeplinks::{declares_no_event_id, declares_route_pattern_verified,
  declaration_audit, effective_deeplink_declarations,
  deeplink_declaration_source}` and `sports::display_name`, with the private
  helpers they orphaned. A round-3 pass then removed the eleven fixture-time
  wire-schema validators in `scrapers/wire_schemas.py` (their runtime
  counterparts stay), their 69 tests, and two dead CSS selectors. No
  behaviour change.
- Docs now match the Rust default engine. The upgrade steps
  (`docs/DEPLOYMENT.md`) rebuild `target/release/bh-arb-rust` after a
  `git pull` — a pulled checkout does not rebuild it, and a stale binary keeps
  running the old core; without a binary the scan quietly uses the Python
  pipeline as before. The release checklist (`docs/RELEASE.md`) gains the
  Rust checks CI does not run (fmt, clippy, tests, release build,
  differential), and the agent rulebook and contributor handoff describe the
  two-engine setup.
- The daily canary (`scripts/live_canary.py`, default `--books all`) no longer
  probes a book you turned off in Settings → Bookmakers; the report lists it
  under `skipped_disabled`. Name the book in `--books` to probe it anyway.
- Ticket filler: drag the "BH_Arb fill" link from Settings → Ticket filler to
  the bookmarks bar once. On a surebet leg, **Fill ticket** opens the book and,
  after one click on the bookmark there, the pick is on that book's slip with
  the planned stake typed in and the slip read back ("filled", "ODDS CHANGED",
  or "NOT filled – place by hand"). It never places a bet: you check the slip
  and press the book's button yourself. Prematch, on all eleven books; Formula
  fills the pick only (type the stake), SportPlus needs a second click after
  its page reloads, live is not covered yet. Proven per market on 44 real
  legs (docs/DESTINATIONS.md, "Ticket filler").
- First- and second-half over/under (0.5, 1.5 and 2.5 goals) are priced from
  Admiralbet, MDShop, MBet, Premier Kladionica, MaxBet, Mozzartbet and WWIN,
  plus SportPlus for the first half. Each half and each line is its own market,
  never paired with the full-time total or the other half, and the price-outlier
  check now compares each half line on its own. MaxBet's one request asks for
  two more market types. WWIN reads both halves too; the second half adds 15
  requests to its prematch scan (45 to 60). Formula, EVLBet and Betole are not
  read for halves yet.
- Formula.ba is read as a tenth book: football prematch 1X2, double chance
  and over/under 2.5, two requests per scan, with Betradar ids on every event.
  Its match link was browser-proven on 6 sampled events, so its groups verify
  and price like MaxBet's. Live Formula is an accepted limitation.
- A book's link declaration may name `payload_hosts`: exact platform API hosts
  whose JSON the link check accepts as the book's own (Formula's events come
  from NSoft's CDN, not formula.ba).
- EVLBet is back as an eleventh book, on its newer offer API: football
  prematch 1X2, double chance, both teams to score and the book's main
  over/under line. It is its own price source, not a Betole copy. Its links
  open the home page only (no per-event link is known). Live EVLBet is an
  accepted limitation.

- The Rust post-scrape core now carries the product work above: the capability
  registry has all eleven books (Formula, EVLBet) and `second_half_ou`, Rust
  compares each half-time total line on its own, and every leg gets the
  ticket-filler `fill` hand-off when its market proof is confirmed. The merged
  differential corpus is 19/19 and the merged Python oracle on the operator
  capture replays with zero differences.
- The Rust post-scrape core is about half its former wall time on a real scan:
  7,983.8 → 3,977.6 ms wall and 4,527.1 → 2,748.4 ms core (9 runs, release,
  same machine and load, rebuilt 115 MB offline corpus), which puts a scan at
  about 18.6 s of unchanged scrape + 2.7 s post-scrape instead of + 4.5 s.
  mimalloc, thin LTO with one codegen unit, a buffered stdout write, one stdin
  read, a clone-free pairing audit, hoisted stale timestamps, parallel learner
  row normalization, prepared identity profiles for the similarity scorer, an
  owned ledger parse, `rustc-hash` on maps whose order never reaches output and
  two fewer name folds account for it.  Domain output is unchanged:
  differential 19/19 in debug and release, the Python oracle on the corpus
  replays with zero differences, `false_merges: 0`, and before/after binaries
  differ only in a 1e-8 feed-age rounding that now matches Python's
  microsecond arithmetic.  `timings` gains `ledger`, `pairing_trend` and
  `stdin.parse`; the stdout write reports its own clock on stderr.  See
  [`docs/RUST_PORT.md`](docs/RUST_PORT.md).
- The Rust post-scrape core is now the default engine. With `BH_ARB_ENGINE`
  unset a scan runs `target/release/bh-arb-rust` (or `BH_ARB_RUST_BINARY`) when
  it exists, and otherwise uses the Python pipeline with one info log line and
  no scan note, so a fresh clone without cargo scans exactly as before.
  `BH_ARB_ENGINE=python` pins the Python engine, which stays the correctness
  oracle: `scripts/post_scrape_oracle.py` and `scripts/capture_rust_shadow.py`
  set it for their own process and `tests/conftest.py` pins it for the suite.
  An explicit `BH_ARB_ENGINE=rust` with no binary keeps the loud behaviour (a
  scan note plus Python fallback, or a failed scan when
  `BH_ARB_RUST_FALLBACK=false`). See [`docs/RUST_PORT.md`](docs/RUST_PORT.md).
- The optional Rust core's mapping-learning and stale-price phases are about
  half their former cost on a real scan: `learn` 3,201.3 → 1,452.3 ms and
  `stale` 1,708.4 → 852.1 ms (9 runs, release) on the frozen 6,926-listing
  capture, taking the post-scrape core from 9.4 s to 6.6 s and process wall
  from 11.5 s to 8.6 s. Claim writes no longer copy the stored claim, the
  evidence marker set is kept per claim instead of rebuilt, the alias
  contradiction pass no longer clones a component set per name, team names are
  tokenised once per scan, the learner copies listings without their markets,
  the stale store is handed over instead of deep-copied, and rows the store cap
  drops are never built. Domain output is unchanged: differential 19/19 in
  debug and release, shadow replay 0 differences, `false_merges: 0`, and three
  release runs agree byte for byte after `timings` is removed. Learning and
  the stale guard now report `learn.*` and `stale.*` sub-phases in `timings`.
  Python remains the correctness oracle and fallback. See
  [`docs/RUST_PORT.md`](docs/RUST_PORT.md).
- The optional Rust core's grouping phase is 77 % faster on a real scan:
  9,725.9 → 2,273.0 ms (9 runs, release) on the frozen 6,926-listing prematch
  capture, taking the whole post-scrape pass from 16.1 s to 8.7 s and process
  wall from 18.1 s to 10.7 s (Python's post-scrape plus candidate tail on that
  scan was 21.9 s). The gain comes from an interned, allocation-free similarity
  memo, scoring only the leg of a pair whose first leg can still pass, borrowed
  instead of cloned scorer references, per-name token and raw-key memos, and an
  allowlist index with the same semantics and no per-lookup allocation. Domain
  output is unchanged: differential 19/19 in debug and release, shadow replay 0
  differences, `false_merges: 0`, and three release runs agree byte for byte
  after `timings` is removed. Python remains the correctness oracle and
  fallback. The group phase now reports its own `group.*` sub-phases in
  `timings`, and
  `scripts/bench_rust_pipeline.py` defaults to the release binary and prints
  which binary it measured. See [`docs/RUST_PORT.md`](docs/RUST_PORT.md).
- The optional Rust core is materially faster on a realistic scan: one shared
  normalizer and one deep-link declaration set per scan, a memoized team
  normalizer, a parallel kickoff-bucket review-candidate walk, parallel pricing
  and row normalization, and no per-pair listing clones in candidate
  remediation. On a 15,300-listing corpus the release binary's post-scrape pass
  fell 34.1 s → 12.9 s (candidate walk 22.2 s → 4.0 s, grouping 3.2 s → 1.6 s,
  pricing 2.5 s → 0.9 s) with byte-identical domain output; the differential
  corpus is still 19/19 in debug and release and both mapping replays report
  `false_merges: 0`. Python remains the correctness oracle and fallback.
- The optional Rust core now judges odds age at the phase that runs, not at
  scan start: stale prices and pricing use their own clocks (frozen in the
  parity harness, wall clock in production), so a long scrape can no longer
  price a row the Python engine refuses as stale. The Rust wire no longer
  repeats the cache and history payloads, returns only changed bets, and is
  about 11 % smaller on the measured corpus; per-phase timings are reported
  and `scripts/bench_rust_pipeline.py` replays a captured input. The
  differential corpus is 19 scenarios with zero differences.
- The complete post-scrape pipeline is ported to a Rust core.
  Python scrapers, API schemas, dashboard and runtime-state formats are
  unchanged; Python remains the correctness oracle and fallback. A
  committed differential corpus covers every current book, sport, admitted
  market family, link state, guard, ledger mode, rounding edge and false-merge
  veto with zero unexplained differences. A frozen-clock real prematch scan was
  also replayed offline in Rust with zero unexplained domain differences; see
  [`docs/RUST_PORT.md`](docs/RUST_PORT.md) and
  [`docs/evidence/2026-11-28-rust-shadow/README.md`](docs/evidence/2026-11-28-rust-shadow/README.md).
  On that scan the Rust post-scrape pass took 47.0 s against 54.4 s in Python
  (38.0 s to publish plus a 16.4 s candidate tail), a measured 13.6 % improvement
  for this corpus, not a general speed claim.
- With `BH_ARB_ENGINE=rust`, a scan that queues review candidates no longer
  breaks the Review tab, `/api/health` or the scan history; prematch and live
  Rust scans no longer undo each other's diagnostics or the mapping ledger;
  the scan metrics, stage timings and closing-line cutoff match the Python
  engine.
- A prematch scan is about two-thirds faster (225 s → 76 s) and a live scan
  about twice as fast (21 s → 11 s), with the same matches, groups and
  surebets as before. Mozzartbet now reads the Bosnian Mozzart portal
  (mozzart.ba — the same book: same event ids, same odds, measured), and
  Admiralbet and WWIN read their APIs directly, so no book needs the shared
  browser any more and a scan spends 1,227 → 147 requests (SR12-6).
- Mozzartbet again reads a match the book lists twice (a second event id with
  the same odds) once, so it no longer splits into two groups; a failed odds
  batch is named in the scan notes, and a rate-limited or blocked batch drops
  the book at once instead of sending more requests (SR12-7).
- Scans spend less time between scraping and showing results (live about
  4 s, prematch about 3 s less): the 50 MB mapping ledger is read once per
  scan instead of three times, and a "Re-check odds" reuses that read
  (SR12-8).
- A drop in a book's basketball or tennis listings no longer removes its
  football prices from surebets; only a football drop quarantines the book
  (the other sports' drops still show in Diagnostics) (SR12-9).
- Books out of pricing stand out: the feed-integrity strip lists them first in
  solid red with how many are not priced, and Settings tags them
  "Quarantined". A book that is only waiting out its three-scan recovery has
  a **Lift recovery** button (admin key); it is priced again from the next
  scan, and a fault in that scan takes it out again (SR12-10).
- Surebets show about 4–5 s sooner after a prematch scan: the Diagnostics
  review-candidate queue and the scan's history row are now built after the
  results are published (SR12-11).
- Type each book's balance in the Bets tab; the slip warns when a leg needs
  more than is free there (M12-5).
- Settings → Scanning can switch the server's own scan of upcoming matches
  on (10, 15, 30 or 60 minutes) or off, without editing `.env` (M12-6).
- The container deployment (image, its smoke test and CI jobs) is gone; run
  from a checkout with `./start.sh` or with the systemd unit (REL1-9).

## [1.1.0] — 2026-11-20

- The Evidence tab shows every book's price for any matched event, with
  the best price per outcome marked (M12-4).
- Settings → Alerts shows where alerts go and how many were sent or failed,
  and can send one test message through the real channel (M12-3).
- The Bets tab can cancel a bet logged by mistake and reopen a settled one
  to correct a result; nothing is deleted (M12-2).
- Each surebet now says how long the scanner has been seeing it — "new" or
  "seen for 26h 15m" — in the list and on the bet slip, and the list can be
  sorted newest first (M12-1).
- Corrected money numbers and safer internals from the audit pass (M10-19):
  the Bets tab's bankroll now counts every settled bet, not only the ones
  inside the selected window; the summary and the CSV export cover the whole
  window instead of stopping at the first 1,000 bets; an alert that failed to
  send is retried on the next scan instead of being silenced for an hour;
  a bet-archive file that cannot be read fails closed instead of opening the
  API, and no key record can be lost to a broken store file; the link sweep
  script saves through the server like the dashboard does.
- Fixes from a correctness pass (M10-18): an API key with a non-ASCII
  character is refused with 401 instead of a server error, and counts toward
  the failed-attempt limit; an `API_KEY` with a trailing newline (common in env
  files) works; a 1X2 + Double Chance surebet and a re-check never combine
  prices that settle differently; the bet slip's push/half-win table reads a
  label without its line the same way the server does; a SportPlus kickoff
  written with an offset like `+0200` is no longer two hours early.
- More of the same match is recognised across books when they spell it
  differently: reserve sides written "Jong Ajax", "Ajax 2", "Sevilla [B]",
  "Sevilla B", "Celta Fortuna" or (in Belgium's second tier) "Gent U23" are one
  club; "O'Higgins" and "O Higgins" are one club; team aliases the scanner had
  already learned now apply to women's, youth and reserve sides; and 127 more
  league spellings are mapped (Wales, Egypt, Cameroon, Australia's
  Championship, Northern Ireland, Czech and Croatian second tiers, cups).
  A senior side still never pairs with its reserve side (SR12-1).
- A Nations League match listed as "Liga Nacija" by some books and under its
  division (League A, B, …) by others is now one group, when both teams and
  the kickoff agree exactly; two divisions are never joined (SR11-10).
- Re-checking a Mozzartbet surebet leg reads only that match: about 2 requests
  and 4 seconds instead of the whole Mozzartbet offer (SR11-3).
- A scan whose browser could not start no longer sends the three browser
  books into their three-scan recovery; they keep their previous state and
  price again on the next good scan (SR11-6).
- MBet prematch pages ask only for football, basketball and tennis odds; the
  same listings arrive with about 6 % less download (SR11-8).
- When Mozzartbet lists the same match twice with the same odds, the scan reads
  it once: one offer request instead of two, and one group instead of a split
  fixture. The scan note says how many were collapsed (SR11-11).
- The summary tiles and the Diagnostics and Evidence tabs explain themselves
  on hover, in both languages (UX2-10).
- Settings → Scanning says whether the server's own scan schedule is on, and
  that 'Rescan automatically' only runs while the page is open (UX2-9).
- A **Hide** button on the slip puts a surebet aside until a day after its
  kickoff; 'Show all' under the list brings every hidden one back (UX2-8).
- A surebet on a match and market you already logged shows a 'logged' tag,
  and its slip says when you logged it (UX2-7).
- After a scan with failures the banner names the books that could not be
  read and points to Diagnostics → Book health, instead of printing the raw
  error text (UX2-6).
- A new surebet at or above the threshold you pick (1, 2, 3 or 5 %) raises a
  browser notification as well as the chime, once you have pressed Enable
  browser alerts (UX2-5).
- Leagues the scanner named on its own now show the bookmaker's league name
  instead of an `auto_…` id (UX2-4).
- Book chips above the surebet list hide the surebets that need a book you
  do not use; the book is still scanned (UX2-3).
- A kickoff filter (any / 24 h / 48 h / 7 days) on the surebet list, and a
  line that says how many surebets your filters hide (UX2-2).
- The dashboard remembers your default stake, minimum profit, sort order
  and market filter across reloads (UX2-1).
- Fewer matches are split in two: MDShop and AdmiralBet no longer pass
  another provider's event number off as a Betradar id, which had kept some
  fixtures (e.g. Fredericia–Hillerød) from being compared across all books
  (SR11-9).
- Scans finish much sooner: the mapping learner now compares only listings
  whose kickoffs are within its five-minute window, with the same result.
  On a real prematch scan the learn stage fell from 62.1 s to 14.0 s and the
  whole scan from 174.6 s to 97.3 s (M10-17).
- The dashboard's script and style URLs carry a hash of the files, and the
  browser revalidates them, so after an upgrade the page never runs old
  JavaScript against the new server (UX1-12).
- Diagnostics → Book health gains an **Unreadable** column: listings a
  book's parser could not read and dropped; above 5 % the scan adds a note.
  MDShop now fails as a whole when one sport cannot be read (M10-16).
- A missing Chromium is reported once per scan as "Chromium is not installed
  for this user" with the install command, instead of three parse errors with
  Playwright's banner; `start.sh` warns about it before starting (SR11-5).
- Scans keep the dashboard more responsive: every book's payload is decoded
  and parsed off the server's event loop (max loop stall ~2.2 s → ~1.8 s,
  SR11-2).
- README: both launchers, a `CHANGELOG.md` link, and where the dashboard
  shows the version.
- An operator guide for one full session (`docs/OPERATOR_GUIDE.md`, linked
  from the README) and upgrade steps in `docs/DEPLOYMENT.md`.
- The bet slip's **Fit to book limits** button lowers the total stake until
  every leg fits its advisory book limit (it never raises it).
- A collapsed "near misses" list under the surebets shows how close the
  boards that did not qualify were — clearly labelled as not surebets.
- Optional back-off for scheduled prematch scans: `AUTO_SCAN_FAR_MULTIPLIER`
  waits longer when no verified kickoff is near. Off by default; it can only
  lengthen the wait, never shorten it.
- **Re-check odds** still re-prices a surebet whose two books spell the fixture
  differently (the scan had a third book bridging them); before, it answered
  "Match not found in fresh data".
- **Settings → Appearance:** six interface styles to pick from (Classic,
  Compact, Terminal, Betting shop, Cards, High contrast) and a Theme select.
  Only the look changes; the choice is remembered on this device.
- On a phone the surebet list no longer scrolls sideways.
- More fixtures are matched across books: Betole's `Country, League` names and
  the play-off / group labels of Mozzartbet and Premier are now known leagues,
  and a fixture that ended up as two separate groups is joined when every
  listing passes the same certainty check. The check itself is unchanged.

## [1.0.0] — baseline of 2026-11-16

The state of the program when this file was started (not a tagged release).

### What it does
- Reads prematch and live odds from nine Bosnian bookmakers (six over HTTP,
  three through a headless browser) and shows surebets only for match groups
  the certainty gate marks `verified`.
- Bet slip: re-check of the odds, legs in placement order, stakes rounded to
  the best worst-case split, push and half-result worst case, a link per leg
  and an on-demand link check.
- Manual bet log with settlement (including half won / half lost), ROI,
  bankroll, closing-line value and CSV export.
- English and Bosnian interface, installable as a PWA.

### Recent changes (2026-11-15 … 2026-11-16)
- A surebet keeps its id across rescans, so an open slip is not closed.
- Women's teams written "Wom" / "Wom." pair with "(W)"; a second grouping
  pass pairs listings the first pass left alone.
- Re-check pins each leg's settlement; the slip names a non-default one.
- A re-check of a Betole leg asks for that one event instead of the whole feed.
- Scan timing records the real elapsed time, per-stage times and event-loop lag.

### Removed
- Paper trading and the record-only run modes, the AI candidate ranking,
  market discovery and the reviewed-alias gate input (2026-11-16).
- EVLBet (2026-11-13: its feed never served a football event).

### Known limits
- Live Mozzartbet is not covered; MBet's three-way football handicap is not
  priced (`docs/ACCEPTED_LIMITATIONS.md`).
- The program never logs in, never places a bet and never moves money.
