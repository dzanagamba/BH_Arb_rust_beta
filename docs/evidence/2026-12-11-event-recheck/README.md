# E7 event-scoped re-check — capture evidence (2026-12-11)

Operator-approved task E7 (`docs/IMPROVEMENT_IDEAS_2026-12-11.md`): give the
eight books whose verify re-runs the whole adapter an event-scoped
`refresh_events`, **capture first**. Every request below went through the
adapter's own `transport_client` + `fetch_with_retry` (its limiter and
retry policy), one book at a time, against events taken from the 10:37 UTC
scan cache (`cache/last_scan.json`) — no full scan was run. Scoped/window
responses were parsed with the adapter's own parser and compared with the
cached listing for the same event: identity and market types match
everywhere; prices differ only by normal movement between 10:37 and the
capture (~12:36–12:44 UTC). Trimmed responses keep only the target event.

## Per-book verdicts

| Book | Server-side id filter? | Mechanism implemented | Verify requests | Capture |
|---|---|---|---|---|
| maxbet | **Yes — `matchId=`** on the list endpoint | `matchId` param, same endpoint/headers/parser | 1 → **1** (11 KB scoped vs the whole list) | `maxbet/` (`matchId.response.json` parses to the cache listing) |
| mbet | No — `id`/`eventId`/`ids`/`event_id` ignored (100 events returned each time) | Walk the scrape's `offset` pages (`startTimeAsc`) until the event is in hand | ~17 → **pages walked** (measured: page 2 of 2; near-term legs usually 1–2) | `mbet/` (`walk-capture.json`) |
| wwin | No — `eid`/`eventId`/`id` ignored (identical 136-event body) | Walk the scrape's day windows, all bet groups per day, stop at the day holding the event | 60 (40 at the current horizon) → **4/day walked** (same-day measured) | `wwin/` (`walk-capture.json`) |
| evlbet | No — `EventIds`/`EventId`/`MatchIds` ignored (`Count` 1363 unchanged) | Walk `DateFrom`/`DateTo` day windows; per pass, pages only until the event is found | 39 → **3/day walked** when page 0 holds it (measured same-day); 6 if the day needs page 1 | `evlbet/` (`day-window-capture.json`, parses byte-identical to cache) |
| formula | No — `filter[id]`/`filter[eventId]` ignored (659 events) | Walk Sarajevo day windows (`filter[from]`/`filter[to]`) after the one unscoped meta read | 2 → **2** (meta + 1 day window; events body 2.1 MB → 0.4 MB measured) | `formula/` (`walk-capture.json`) |
| mdshop | No — `eventId`/`id`/`eventIds` ignored (718 events) | Shared NSoft day-window walk (`dateFrom`/`dateTo`) | 1 → **1/day walked** (25 MB/718 events → 4.5 MB/136 measured) | `mdshop/` (`walk-capture.json`) |
| admiralbet | No — `eventId` ignored (717 events, 58 MB) | Same shared NSoft day-window walk | 1 → **1/day walked** (58 MB → 9.4 MB measured) | `admiralbet/` (`walk-capture.json`, `eventId.summary.json`) |
| sportplus | No — `matchId`/`id` ignored (1,849 matches); `/offer/<id>` is 404 | **None** — the scrape is already one request; a refresh could only re-fetch the same 27 MB and save parse CPU | 1 → 1 | `sportplus/` (`probe-summary.json`) |

Notes on the walks (the Mozzartbet SR11-3 precedent: walk only until found):

- A walk never costs more than its book's scrape **in the typical near-term
  case**, and stops early by construction. The tail is bounded by the
  fourteen-day windows every book's scrape already uses — except EVLBet,
  whose theoretical worst (event on the last day, second page: 14 days ×
  3 passes × 2 pages) exceeds its 39-request scrape; legs are priced from
  scans inside the server's prematch horizon, and the verify deadline still
  bounds the whole refresh.
- For the one-request books (MDShop, Admiralbet, Formula) the win is bytes
  and parse time on near-term legs, not request count; a far-future leg
  walks several day windows instead of one full read. Flagged for the
  operator rather than hidden.
- Missing/unpriced event after the walk raises `ScrapeError(PARSE_ERROR)`
  and any failed request raises the book's own kind — the verify path
  already turns both into a book error and an unknown verdict. This is
  stricter than Betole/Mozzartbet, which drop a gone event silently; the
  task prescribed raising, and the dashboard/verdict outcome is the same.
- The NSoft captures were parsed while B5's draw-no-bet parser change was
  landing in the working tree, so the fresh parses include the new
  `asian_handicap` (DNB) market the 10:37 cache does not have yet. Identity
  and every previously-cached market agree.

## Files

- `<book>/probe-summary.json` — every id-filter attempt: URL, status, bytes,
  event count, hit/miss.
- `<book>/*.summary.json` — one file per attempt (same content, split out).
- `<book>/walk-capture.json` — the window/page capture per book: requests
  made, where the event was found, parse-vs-cache comparison.
- Trimmed responses: `maxbet/matchId.response.json` (whole scoped response),
  `mbet/page-containing-event-trimmed-response.json`,
  `wwin/day-window-trimmed-response.json`,
  `evlbet/day-window-trimmed-response.json`,
  `formula/day-window-trimmed-response.json`,
  `mdshop/day-window-trimmed-response.json`,
  `admiralbet/day-window-trimmed-response.json`.
