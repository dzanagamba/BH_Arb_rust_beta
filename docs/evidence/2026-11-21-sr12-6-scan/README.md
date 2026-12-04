# 2026-11-21 scan evidence — SR12-6 (prematch speed work)

**Corpus:** `prematch-corpus.json` — the frozen prematch feed of the 2026-11-20
23:48 UTC **baseline** scan (10,884 listings, the matches payload of
`cache/last_scan.json` after that scan). Kickoffs are shifted by the replay
harness; replay it promptly after capture so prices are not stale-dropped.

**Reports:** `prematch-scan.json` / `live-scan.json` hold the first after-scan
(2026-11-21 01:02 UTC, restored state — the analysis-pipeline work).
`prematch-scan-portal.json` / `live-scan-portal.json` hold the final scan
(2026-11-21 03:11 UTC, restored state — after the Mozzartbet retrieval-path
change below). The baseline numbers are recorded here and in
`cache/scan_cost.json`'s history rows (scan_time 2026-11-20 23:48:32 =
baseline prematch, 23:52:18 = baseline live).

## Baseline (cold start, 2026-11-20 23:48 UTC)

| mode | wall | scrape | learn | group | skin | integrity | pricing | persist | matches | groups | surebets | requests |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| prematch | 225.1 | 136.3 | 16.7 | 33.6 | 3.7 | 26.0 | 2.3 | 6.3 | 10,884 | 1,808 | 5 | 1,227 |
| live | 20.7 | 12.2 | 5.0 | 2.0 | 0.0 | 0.1 | 0.0 | 1.3 | 773 | 11 | 0 | — |

Baseline per-book prematch wall: mozzartbet 136.3 (1,107 req, 317 MB) ·
admiralbet 62.1 · wwin 60.1 · mbet 36.4 · mdshop 26.0 · betole 25.9 ·
sportplus 22.1 · premier 18.8 · maxbet 8.8.

## After the analysis-pipeline work (restored state, 2026-11-21 01:02 UTC)

| mode | wall | scrape | learn | group | skin | integrity | pricing | persist | matches | groups | surebets | requests |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| prematch | 192.7 | 127.9 | 11.9 | 25.4 | 0.6 | 21.5 | 2.2 | 3.2 | 10,795 | 1,803 | 14 | 1,222 |
| live | 21.5 | 14.3 | 4.1 | 2.2 | 0.0 | 0.1 | 0.0 | 0.7 | 787 | 14 | 0 | — |

## After the retrieval-path change (restored state, 2026-11-21 03:11 UTC)

The operator's 2026-11-21 extension ("Pay particular attention to
Mozzartbet … Investigate whether mozzart.ba or mozzartbet.com offer the same
betting markets and odds … Experiment with whichever domain or retrieval
method offers the best combination of speed, reliability and data coverage")
was answered with the investigation below, and the mozzartbet book now reads
the Bosnian Mozzart portal API. Admiralbet and WWIN's own APIs were probed the
same way and answered plain HTTP, so the shared browser pool is empty now.

| mode | wall | scrape | learn | group | skin | integrity | pricing | persist | matches | groups | surebets | requests |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| prematch | **75.6** | 30.1 | 8.4 | 17.3 | 0.9 | 15.4 | 1.7 | 1.7 | 11,038 | 1,829 | 20 | **147** |
| live | **10.5** | 5.6 | 2.8 | 1.6 | 0.0 | 0.1 | 0.0 | 0.5 | 764 | 10 | 0 | — |

Final per-book prematch wall: mozzartbet **30.1** (34 req) · mbet 24.7 ·
betole 19.6 · wwin **19.6** (45 req) · mdshop 18.3 · sportplus 18.3 ·
premier 16.2 · admiralbet **13.4** (3 req) · maxbet 10.8. All nine books
`success`, no 429, no challenge; live wwin 0.7 s / admiralbet 1.2 s.
Mozzartbet was still inside SR11-6's three-scan recovery during this scan
(pre-existing state from state-A: one healthy scan at restore time, this was
the second), so it was quarantined from pricing exactly as it was in the
baseline and the 01:02 scan; the next healthy scan exits the recovery.

## The Mozzartbet retrieval investigation (2026-11-21)

* **www.mozzartbet.ba itself** serves its API to plain HTTP (no Cloudflare
  challenge on the API path), but an openresty rate limiter sits in front:
  a small burst of anonymous requests earned a ~45-minute HTTP 429 penalty,
  while the scan's browser path sustains ~17.6 req/s with session cookies.
  A paced plain-HTTP walk (99 requests at 0.7/s with a page-GET cookie jar)
  worked cleanly — evidence in `/tmp/opencode/ba_ab_run.log` (not committed) —
  but the per-scan volume (~1,103 requests) made the limiter a standing risk.
* **www.mozzart.ba** (the Bosnian "Mozzart" portal) is the same betting
  platform: login via `members.mozzartbet.ba`, the same game taxonomy
  (ki/ds/ug/tgg/1pp), and — the decisive measurements — **the same numeric
  event id on every shared fixture (1,062 of 1,062 list rows), 99.8 % event
  overlap (1,027 of 1,029 .ba events), byte-equal team names, and identical
  odds on a close-in-time A/B (455/455 legs over 30 events and the five
  scanner families; the only cross-snapshot differences were one match's
  prices moving between snapshots 40–90 minutes apart, which re-fetched
  seconds apart agreed exactly, and one started match the portal suspends
  while the .ba offer lingers with last prices)**. Evidence:
  `mozzart-ba-overlap.json` and `mozzart-ba-parity.json` (the 30-event A/B)
  plus the fresh-pair checks recorded under the ROADMAP row. Its API is
  unauthenticated, unchallenged, batched (`getBettingOdds`, 50 ids/call) and
  needed ~34 requests for the whole feed. Coverage matches the .ba corpus
  family-for-family (e.g. O/U 4.5: .ba 936/1,034 vs portal 953/1,046); the
  portal prices no Under-5.5 (0-5) subgame, and the baseline .ba feed carried
  zero O/U-5.5 markets anyway (measured in the corpus).
* **www.mozzartbet.com** (the Serbian Mozzart site) has a fast bulk list
  endpoint (`POST /betting/specialMatches`, 100 events with inline odds per
  request, no challenge) — but it prices the **Serbian** market (RSD, "Srbija
  1" league, Serbia-centric competitions); odds identity with the Bosnian
  book was neither measured nor needed, because the market itself is wrong
  for a Bosnian scanner. Disqualified on market grounds; recorded as the
  bulk-endpoint finding.

**Adopted:** the mozzartbet adapter reads www.mozzart.ba
(`POST /betOffer2` fixture list → `GET /getAllGames` catalog → one discovery
probe → `POST /getBettingOdds` batches of 50). Links, destinations, book
identity and the market registry stay mozzartbet.ba. New wire schemas
(`MozzartBa*`) freeze the three payload shapes from the dated captures in
`tests/fixtures/wire/mozzart_ba_*.json`.

**Also adopted (same lever, same endpoints):** admiralbet reads
`bihoffer.admiralbet.ba` directly (one request per sport; the whole football
feed is a single 31.5 MB response measured at 3.2 s) and wwin reads its
`sport-livecontent` API directly (the same day × bet-group requests the
in-page fetch made). The shared browser pool now serves no book; the HAR
fixtures and replay are dormant (`docs/HAR_REPLAY.md`).

## Identity and verification (2026-11-21)

* Frozen-corpus replay (analysis half unchanged): `groups_verified 1820`,
  `surebets_count 4`, `ledger_claims 7748`, `false_merges: 0` — identical to
  the values recorded before the retrieval change; the 6 unresolved pairs are
  this corpus's own, present before any change (which is why `--check` exits 1
  on it on every tree). The sanctioned
  `replay_mappings.py tests/fixtures/replay/2026-11-03 --cold --check`
  exits 0, `false_merges: 0`.
* Scrape-half identity is the parity evidence above (same book, same event
  ids, same odds), not a byte diff: the corpus is the .ba feed by
  construction.
* Full suite: `pytest -o addopts=""` **2,938 passed, 10 skipped in 143.6 s**;
  populated-ledger mode **2,938 passed, 10 skipped in 143.5 s**; ruff clean;
  mypy 330 files; the three `--check` scripts exit 0.
* Per-scan requests fell from 1,227 to 147; no rate was raised anywhere.

The 47 MB corpus may not belong in git; the operator decides (it is the
frozen baseline the replays above were measured against).
