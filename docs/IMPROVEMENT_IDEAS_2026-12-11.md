# Improvement ideas — finding football surebets (2026-12-11)

A brainstorm, not a plan: nothing here is approved or scheduled. It comes from
a read-only pass over the frontend, the engine and the scrapers/server, plus
the operator's cached prematch scan of 2026-12-11 05:23 UTC (football only,
Betole down with HTTP 503). Every idea aims at one thing: help the operator
find real football surebets and act on them before the price moves.

**Tags.** *Safe*: touches no firm rule in `AGENTS.md`. *Approval*: touches a
firm rule, a guard or market identity; the risk is stated. (When written,
*Approval* also covered request volume and new URL probes; the operator
removed those rules on 2026-12-11.) Effort is S (hours), M (a day or two),
L (several days).

**Evidence.** Figures marked ✔ were checked directly in code or the cache in
this session. The others come from the exploration passes (one cached scan,
the matcher and gate re-run in memory) and should be re-measured before a row
is opened.

## Progress

The operator asked for every idea, approval items included (2026-12-11).
Done so far, each with tests:

| # | Status |
|---|---|
| D1 | Done: `captureSlipDrafts` / `restoreSlipDrafts` in `frontend/js/app.js`; `tests/test_frontend_slip_drafts.py` |
| C3 | Done: `_book_backoff_interval` reads `prematch_schedule_minutes()`, `_breaker` re-applies the base cooldown |
| C4 | Done: `server/scheduler._claim_feed_for_tick` (4 retries, 30 s apart; stops if a scan finished or the schedule went off) |
| D2 | Done: `/api/verify` refreshes its books with `asyncio.gather` |
| A1, A2 | Done: `config/league_mappings.json` (hand-reviewed `derive_mappings.py` proposals; group-merging proposals split or dropped); new guard `test_no_league_label_is_claimed_by_two_ids`. Cached scan: 7,074 → 7,180 listings in verified groups, 204 → 180 two-book groups; both false-merge replays exit 0 |
| A3 | Done in both engines: `MatchMatcher._league_blocks`, any KNOWN member league is a reference; differential 21/21 |
| A4 | Done in both engines: `CertaintyGate._allowlist_surface_holds` shared by the gate and the scorer; differential 21/21 |
| A5 | Done: the book re-lists a fixture under a higher id and retires the old copy (05:23 cache: 99 pairs, all prices different; a later read: new id still listed for 93, old for 0). `collapse_republished` keeps the highest id of two main listings with the same teams, kickoff and competition, whatever the odds; scan note. `docs/evidence/2026-12-11-mozzartbet-republish/` |
| B1 | Closed, no fix possible: approved probe (`docs/evidence/2026-12-11-maxbet-ft-totals/`) shows odd type 17 is MaxBet's only full-time total and the feed carries it for 38 of 740 events; type 501 (goal ranges) is not an over/under. The false "unreadable kickoff" log on `updateDate` is fixed. `updateDate` is when MaxBet last *changed* a price: 96.5 % of 17,746 prices were unchanged for more than the 10-minute TTL (median 66 min) in one read, so as a price age it would refuse nearly all of MaxBet. Operator decision (2026-12-11): show it, don't refuse. Done in both engines: `OddsValue.price_changed_at` → the exact leg's `SurebetStake.price_changed_at` (attached with the destination), "price last changed …" on the slip; no guard reads it; differential scenario `price-changed-at-b1` (23/23) |
| D3 | Done: 0.5 % and "My Min filter" thresholds, one-time enable banner, notification click opens `#sb=<id>` (`sw.js`); `tests/test_frontend_alert_reach.py` |
| D4 | Done: `server/alerts.py` one batched message per scan (kickoff, `rounded_stakes` split, oldest leg age, links), dedupe persisted in `cache/alert_dedupe.json`, sent before the cache persist; `tests/test_alerts_d4.py` |
| D8 | Done: per-leg price age, re-check `errors` / `stale_prices` shown (amber "Partial re-check"), "re-checked ✓"; `tests/test_frontend_leg_ages.py` |
| D9 | Done: "Surebets last" tile (lifetime p50/p90), prices-valid countdown, estimated next server scan (the server does not publish its next tick); `tests/test_frontend_lifetime_countdown.py` |
| C1 | Done in both engines (approved): `missing_markets` alone no longer resets the recovery streak (`RECOVERY_TOLERATED_WARNINGS`); a recovered book with it is `degraded`. Ratio-over-read-families rejected: MaxBet 0.569 and EVLBet 0.351 would still exceed 0.35 |
| C2 | Done (approved): Betole `BULK_FAILURE_LIMIT = 3`, a failed batch leaves only its events unpriced with a scan note; `refresh_events` stays strict |
| E1 | Done: list pages 4 at a time (`LIST_CONCURRENCY`); the catalog and discovery start right after the first page, and each page's odds batches start as soon as it arrives (a short page still fails the whole book and cancels the rest). One real read: 8.7 s → 5.7 s, 23 requests both times, 679 matches both times |
| E2 | Done: EVLBet's three passes concurrent, optional passes wait for the required pass's first page |
| E4, E6 | Done together (operator: "no surebets too far in the future"): `PREMATCH_HORIZON_DAYS` (default 9, 0 = off) drops listings past the horizon in `server/api._scrape_succeeded` (after the book's health is classified, with a scan note), so both engines see the trimmed list; WWIN requests `horizon + 1` day windows (`wwin.prematch_day_windows`, 60 → 40 requests). The 2026-12-11 05:23 cache showed WWIN does list fixtures to day 12 (54 past 9 days), so days 10–14 were not empty; beyond 9 days: EVLBet 109, WWIN 54, MaxBet 46, Premier 39, SportPlus 30, 1 of 27 surebets. Largest per-book cut 9 % (EVLBet), far under the 50 % cardinality floor. The suite pins the cap off (`tests/conftest.py`); `tests/test_prematch_horizon.py` |
| F6 | Done in both engines (approved): skin key uses `market_line`, price guard keys by event identity (name fallback), DC cap counts complete partitions only; new differential scenario `guard-precision-c1-f6` (22/22) |
| F1 | Done (cleanup pass, 2026-12-11): live removed from the dashboard, adapters (`refuse_live` gone, the `live=` kwarg dropped from the adapter contract), server (`ScanMode` is `"prematch"`), config (`live_coverage`, live timeouts, `LIVE_ODDS_TTL_SECONDS`, `AUTO_SCAN_LIVE_MINUTES`, live registry/destination/deep-link rows), both engines (live TTL, `is_live`) and the parity corpus (`live-end-to-end` deleted, 22/22); `config/team_alias_reviewed.json` deleted. The per-mode keyed server state keeps its shape (F2-sized) |
| F3 (part) | Done: one `slipPlan(sb)` for the five `planStakes(placementOrder(...))` copies; the health bar uses `formatAgo`. No module split |
| F4 | Done: `scrapers/nsoft.py` shared by MDShop and Admiralbet; fixtures parse byte-identically |

| B4 | Done in both engines: every crossing DC partition and half-total line is served (per-board guards, distinct ids); differential scenario `multiple-crossings-b4` (23/23) |
| D5 | Done: server-stamped `consensus_odds` per leg (`engine/market_consensus.leg_consensus_odds`, both engines; differential normaliser drops the server stamp); slip badge at ≥1.5× consensus |
| E3 | Done: Formula/MaxBet/EVLBet/WWIN decode+parse via `scrapers.base.offload` (plain bytes only, same requests/errors); sync entry points kept |
| F8, E5 | Done: Diagnostics load only on its tab, 30 s polling pauses while hidden with catch-up on return; browser auto-rescan suppressed while the server schedule is on (`/api/health` already served it) |

| B5 | Done in both engines: draw no bet read as `asian_handicap` line 0 at MDShop/Admiralbet (NSoft 154), MBet (`ofb:dnb`), WWIN (`idBt=7`, spec empty only, +0 requests) and Premier (`kp1`/`kp2`); SportPlus AH 0 settlement text is the DNB≡AH 0 proof. Scenario `draw-no-bet-ah0-b5` (24/24); evidence `docs/evidence/2026-12-11-dnb/`; new admissibility baseline there. No AH fill proofs yet |
| D6 | Done: surebets grouped by match (`event_key`) with shared-leg hints on group headers; display only, every surebet still renders once |
| D7 | Closed, no route exists: Premier's event view is in-page state on `/ponuda` (no URL ever changes; all candidate forms 404/empty, probed 2026-12-11 in headless Chromium). Competition rung kept and pinned by tests; evidence `docs/evidence/2026-12-11-premier-event-route/` |
| E7 | Done for 7 books: MaxBet scoped by `matchId=` (1 request); MBet/WWIN/EVLBet/Formula/MDShop/Admiralbet walk pages/days until the event is found (same endpoint/parsers); SportPlus has no scoped read and stays a full 1-request scrape. Evidence `docs/evidence/2026-12-11-event-recheck/` |

Everything else in the tables below is still open, in the suggested order.

## The scan these ideas were measured on

| | |
|---|---|
| Listings | 7,792 football listings, 10 of 11 books (Betole 0 after one 503) ✔ |
| Groups | 1,103 verified groups; 204 of them have only 2 books ✔ |
| Boards | 14,267 priced, 35 crossed, 32 at or above 0.2 %, 27 served, 2 dropped by the price guard ✔ |
| Scrape | 198 requests, ~325 MB, 42 s elapsed (Mozzartbet slowest, MBet 120 MB) ✔ |
| Crossing lifetime | 35 of 44 tracked crossings were still alive after the 45 min between the only two scans ✔ (a lower bound, not a measured lifetime) |
| Not grouped | 718 listings; 140 refused against their best group, 125 of them `league_mismatch` (106 unmapped labels) |
| Split fixtures | 8 fixtures in two verified groups each (3 BiH Premijer Liga games) |

What the 27 surebets look like ✔:

- Premier Kladionica is a leg in 6 of the 7 most profitable, and every Premier
  leg lands on a competition page (no per-event link).
- Several surebets share one mispriced leg (Boluspor–Istanbulspor: a 1X2 and a
  double-chance surebet both use SportPlus "2" @ 2.30).
- The best one (9.82 %, BTTS, a women's match, EVLBet GG 4.10 vs Premier NG
  1.50) is just under the 10 % two-source cap: the kind of price a book may
  void.

## A. Prove more real matches (data, not a looser gate)

| # | Idea | Why it helps | Effort | Tag |
|---|---|---|---|---|
| A1 | Fix the league-mapping data bugs: WWIN's pooled `"Španija - Segunda Federacion"` sits under `spain_segunda_federacion_5` (`config/league_mappings.json:1149`) although the note at `:1081` says pooled labels stay unmapped ✔; `auto_israel_liga_alef` mixes the pooled label with North (`:2687-2690`) ✔; duplicate ids for the BiH Premijer Liga (`premier_liga_bih` vs `auto_bosnia_and_herzegovina_premijer_liga_bih`) and Kuwait; Mozzartbet `"B I H 1"` / MBet `"BOSNIA & HERZ. 1"` unmapped | ~15 hard refusals and the 3 BiH splits per scan; the home league is where the operator knows the teams best | S | Safe (curated data; run both false-merge replays) |
| A2 | League-label sweep: run `scripts/derive_mappings.py` in report mode over recent caches, add a duplicate-id / contradicting-note audit to it | 106 refusals per scan come from a league label nobody mapped | M | Safe (report first, operator reviews before `--apply`) |
| A3 | Make the scorer's league filter accept any member's league, as the gate does (`engine/matcher.py:736-753` vs `engine/certainty.py:1203-1244`), in both engines | 5 listings the gate would verify are scored 0 and never reach it | S–M | Safe (gate unchanged; replays + differential) |
| A4 | Flag or fix the 465 `team_alias_allowlist.json` entries that score below the gate's fuzzy 90 | They look curated but do nothing; the scorer rates them 1.0, so they reach the gate and are refused | S | Safe |
| A5 | Explain Mozzartbet's duplicate fixtures (99 fixtures under two event ids, different odds); today the lower id wins by sort order | A stale duplicate can lose a better price or block a group slot | S–M | Safe (read captured payloads) |
| A6 | SR12-2 … SR12-5 (Betradar conflicts, group clock, learner league ambiguity — 1,179 quarantined league equivalences — and rule-proven slots) | Each closes a known class of split | S each | Approval (each row names its risk) |

## B. Read more of the offer

| # | Idea | Why it helps | Effort | Tag |
|---|---|---|---|---|
| B1 | MaxBet full-time totals: 35 over/under 2.5 rows for 705 events ✔ (half totals arrive fine). Capture the `ot=17` payload and fix the parse | MaxBet is a ticket-filled book (one click to a filled slip); its totals are almost absent | S–M | Safe (captured payload, no new request) |
| B2 | Asian handicap has one source (SportPlus, 756 rows) ✔, so it can never price. Add a second source from captured payloads, or stop computing it | Either a new market that can actually cross, or less work per scan | M | Safe for parsing an already-fetched payload; Approval if it needs a new parameter |
| B3 | Premier first-half 1X2 shows 0 rows although a parser branch exists; EVLBet O/U 1.5 (47) and 3.5 (294) are thin against 2.5 (861) | More books per board means more crossings | S–M | Safe |
| B4 | Serve every crossing double-chance partition and half-total line, not only the best per group (`engine/arbitrage.py:1003-1004`) ✔ | 3 crossing boards (0.68 %, 1.58 %, 2.62 %) were computed and thrown away last scan | S–M | Safe (both engines + a differential scenario) |
| B5 | Draw no bet (the operator's own pending request: NSoft 154, MBet `dnb`, WWIN 7, Premier kp1/kp2); DNB ≡ AH 0 pairs with SportPlus's AH 0 | A market every book prices; new crossings | M | Approval (new market type; settlement must be proven equal per book) |
| B6 | A general partition table (DNB1 + X2, 1X + DNB2, first-half DC + first-half 1X2) on top of `pricing_invariant.outcome_returns` | More cross-market crossings from prices already read | L | Approval |

## C. Keep books in the scan

| # | Idea | Why it helps | Effort | Tag |
|---|---|---|---|---|
| C1 | Feed-integrity recovery trap: a recovering book needs scans with no warnings (`engine/feed_integrity.py:280`) ✔, but MaxBet, Formula and EVLBet carry `missing_markets` on every scan ✔. Once quarantined they never recover without **Lift recovery**. Compute the missing ratio over the families each book actually reads, or let warning-only scans count | Three books, one of them ticket-filled, can drop out of pricing indefinitely after one bad scan | S | Approval (guard) |
| C2 | Betole: one failed `by-ids` batch drops all ~1,230 listings ✔. Leave only that batch's events unpriced with a scan note (the Mozzartbet `ODDS_FAILURE_LIMIT` pattern) | Betole priced 0 on 2026-12-11 05:23 for one 503 | S–M | Approval (revisits SR10-4) |
| C3 | Breaker backoff reads the `.env` schedule instead of the dashboard schedule (`server/api.py:1437`) ✔ | A failing book is retried on the wrong interval | S | Safe |
| C4 | Scheduler: a tick that finds the feed busy (a re-check) waits a whole interval; retry once after 30–60 s instead | A missed scheduled scan is up to an hour of missed surebets | S | Safe (never more often than configured) |

## D. Act faster: from alert to placed bet

| # | Idea | Why it helps | Effort | Tag |
|---|---|---|---|---|
| D1 | **Bug:** the slip is rebuilt when the 120 s re-check freshness expires (`frontend/js/app.js:2823-2826`) and the "Odds taken" input is re-created with its default (`app.js:2481`) ✔, so a value typed but not yet marked placed is lost | It happens exactly while the operator is placing legs | S–M | Safe |
| D2 | Re-check books in parallel: `/api/verify` refreshes them one after another (`server/api.py:5187`) ✔. Use `gather_or_cancel`; same requests | Re-check time becomes the slowest book instead of the sum (tens of seconds for a WWIN + EVLBet surebet) | S | Safe (same request count; mention the timing change) |
| D3 | Alerts that reach the operator: offer 0.5 % / "my Min filter" as thresholds (default 3 % hides most surebets), prompt once to enable the chime and notifications, make a notification open its surebet (`sw.js` + `#sb=<id>`) | The alert is the start of the race | S | Safe |
| D4 | Richer Telegram/webhook alerts: kickoff, stake split, oldest leg age, link, one message per scan, dedupe that survives a restart, queued before the ~80 MB persist step | Act from the phone without opening the dashboard first | S–M | Safe |
| D5 | Price-sanity badge per leg: the leg's price against the de-vigged consensus of the other books (`engine/market_consensus`), e.g. "EVLBet GG 4.10, market ≈ 2.3: likely error" | Warns before a bet a book is likely to void; display only | S–M | Safe |
| D6 | Group surebets by match and by shared leg ("SportPlus 2 @ 2.30 → 1X2 5.21 % or DC 4.05 %") | Pick the best way to use one mispricing; avoid stacking exposure on one game | M | Safe |
| D7 | Premier Kladionica per-event route (it is in 6 of the top 7 surebets, always a competition page) | The slowest leg to find by hand is in most of the best surebets | M | Approval (new URL probe, browser proof) |
| D8 | Show each leg's odds age (`stakes[].fetched_at`, already sent) and the re-check's `errors` / `stale_prices` (ignored by the UI today); rename the "live ✓" badge to "re-checked ✓" | Trust each price before placing it; a partial re-check no longer looks clean | S | Safe |
| D9 | Show how long surebets last (`opportunity_metrics.lifetime` p50/p90, already served) and a "prices valid for mm:ss" countdown with the next scheduled scan | Tells the operator how fast to act and when the list goes historical | S | Safe |
| D10 | Funding: a server-side "fundable" flag from typed balances minus open stake, usable as an alert filter; record observed limits when a book accepts less than planned; per-book P/L and turnover; configurable `BANKROLL_START` (hard-coded 1000) | Only surebets the operator can actually fund get attention | M | Safe (typed-in data only, invariant 9 intact) |
| D11 | Show the sister NSoft book (MDShop ↔ Admiralbet, one price source) as an alternate place for the same leg | When one account is limited, the same price is one click away; one leg per source unchanged | S–M | Safe |
| D12 | Keyboard and mobile: R/F/C/P/L shortcuts, focus moves to the next leg, phone Back closes the slip, sticky "next leg" bar | Fewer clicks per leg | S–M | Safe |

## E. Faster scans without more requests

| # | Idea | Why it helps | Effort | Tag |
|---|---|---|---|---|
| E1 | Mozzartbet: walk list pages concurrently once the total is known and start odds batches as pages arrive (the docstring at `scrapers/mozzartbet.py:132` claims overlap that does not happen) | It sets the scrape time (42 s) | S–M | Safe (same requests, under the limiter) |
| E2 | EVLBet: run its three BetTypeKey passes concurrently | ~37 s today against a limiter floor of ~8 s | S | Safe |
| E3 | Move on-loop parsing (Formula, MaxBet, EVLBet, WWIN) to the parse worker | 3.9 s event-loop stalls slow every other book | S | Safe |
| E4 | WWIN: stop asking for days 8–14 that come back as empty bodies | Up to ~28 fewer requests per scan | S–M | Safe (fewer requests; handle the coverage edge) |
| E5 | One scheduler: hide or merge the browser-tab auto-rescan when the server schedule is on (a 2-minute browser timer is ~325 MB every 2 minutes per open tab) | Less traffic, no double scans | S | Safe |
| E6 | Kickoff-horizon filter at pricing time (optionally narrower request windows) | Far-off fixtures carry low limits and most of the traffic | M | Safe at pricing time; Approval for request windows |
| E7 | Event-scoped re-check for the 8 books that re-run their whole adapter on a verify (WWIN 60 → 1 request, EVLBet 39 → 1, MBet 17 → 1) using parameters they already send | Much faster re-check, far fewer requests | M | Approval (new parameter values; capture first) |

## F. Code health

| # | Idea | Why it helps | Effort | Tag |
|---|---|---|---|---|
| F1 | Remove live and multi-sport leftovers: frontend (single "Upcoming" toggle, live branches, `*_live` copy, unused i18n keys, History "Feed" column, dead Evidence filters and slip badge), server (`ScanMode` live, `cached_live_*`, ~12 `{prematch, live}` dicts, `_browser_sem`), scrapers (~600 lines of live parsers), config (`live_coverage`, live registry rows, `LIVE_ODDS_TTL_SECONDS`), Rust (live TTL), `config/team_alias_reviewed.json` (unread) | Less code to keep in parity; fewer misleading paths | Frontend S; the rest L | Frontend Safe; the rest Approval (large removal, parity scenarios) |
| F2 | Split `server/api.py` (6,074 lines, 39 routes) into routers, keeping module state where tests patch it | Easier changes to scan, verify and bets | M | Ask first (large) |
| F3 | Split `frontend/js/app.js` (4,877 lines) into ES modules; keyed row rendering and a debounced search instead of `innerHTML=''` rebuilds; merge the five `planStakes(placementOrder(...))` copies and three age formatters | Keeps scroll/focus, enables odds-movement arrows | L | Safe (node tests extract functions by name: plan that first) |
| F4 | One shared NSoft adapter for MDShop and Admiralbet (`mdshop.py:201-266` ≈ `admiralbet.py:174-243`), one shared `scrape()` wrapper and headers | Fewer copies to fix per payload change | M | Safe (fixtures must stay byte-identical) |
| F5 | One market-spec module feeding arbitrage, pricing invariant, consensus and the capability JSON (five copies today) | A new market (DNB) touches one table, not five | M | Safe |
| F6 | Stricter-only fixes: skin detection collapses half-total lines (`skin_detection._market_key` checks a `line` field `Market` does not have); the price guard keys by team names, not event; the double-chance two-source cap counts incomplete partitions | Removes ways one group's data leaks into another | S each | Approval (guard edits, each stricter) |
| F7 | The cache: `cache/last_scan.json` is 50 MB against a 40 MB budget ✔; persist stage timings into the history | Faster publish, measurable stages | S | Safe |
| F8 | Lighter dashboard polling: load Diagnostics data only when its tab is open, pause while the page is hidden, optionally a scan-finished event (SSE) instead of a 30 s poll | Alerts for scheduled scans arrive up to 30 s sooner | S–M | Safe |

## A suggested order

1. **Bugs and data first** (all Safe, small): D1 slip wipe, C3 backoff interval,
   A1 league data, B1 MaxBet totals, D2 parallel re-check, D8 leg ages and
   re-check errors.
2. **Reach the operator:** D3 alerts, D4 Telegram content, D9 lifetime and
   countdown, D5 price-sanity badge.
3. **Decisions for the operator:** C1 recovery trap and C2 Betole (both guard
   changes with a large effect on how many books are priced), B5 draw no bet,
   D7 Premier route, E7 event-scoped re-check.
4. **Cleanup when convenient:** F1 frontend leftovers, F4/F5, then the larger
   F1 removal and F2/F3 splits.

Already on the roadmap and not repeated above: M12-7 (crossings history),
M12-8 (value list), M12-9 (middles), M12-10 (odds history).
