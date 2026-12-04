# Push-feed discovery and decision (P2-10)

## Method

The (now removed, 2026-11-16, git history `ed91141`) discovery script loaded a
bookmaker page in headless Chromium and recorded transport metadata for 15–30
seconds: WebSocket URLs, frame counts,
byte totals, text/binary opcode mix and inter-frame gaps, plus XHR/fetch URLs
and response sizes. It never stores odds payloads, cookies or headers. The raw
reports were `docs/evidence/2026-11-04-push-<book>.json` (maxbet, mozzartbet,
sportplus, wwin); they were deleted in REL1-11 (commit `0f3bd98`) and are read
with `git show 3be565c:docs/evidence/2026-11-04-push-<book>.json`.

## Measured decisions (2026-11-04)

| Book | Transport observed | Frames / bytes | Decision |
|---|---|---|---|
| maxbet | no WebSocket; 8 XHR/fetch | — | **polling** |
| mozzartbet | `socket.io` WebSocket + 15 XHR | 4 frames / 108 B over 30 s; longest gap 25 s | **polling** — heartbeat only, not odds |
| wwin | no WebSocket; 21 XHR/fetch | — | **polling** |
| sportplus | `rabbit.sportplus.ba` WS + live-chat WS | 8 binary frames / 205 B over 15 s; live-chat separate | **polling for now** — no measured odds cadence or coverage gain |

No candidate measured materially fresher than the REST path, so **no WebSocket
adapter is enabled** and scan behavior is unchanged. A socket.io connection that
carries four tiny frames in 30 seconds is a heartbeat, not a price stream;
treating it as one would add a reconnect surface with no freshness benefit.
The operator accepted this as a written limitation on 2026-11-12 (SR8-1): live
Mozzartbet is not covered, and a live scan skips it by declaration. See
[`docs/ACCEPTED_LIMITATIONS.md`](ACCEPTED_LIMITATIONS.md).

## The seam was removed (M9-12)

P2-10 shipped `engine/live_feed.py` as a feature-flagged state machine for a
future adapter: sequence continuity, snapshot/delta coalescing to the latest row
per event/market/line/outcome, a bounded latest-row store, explicit heartbeat
staleness, and a `priceable()` that stayed false while disabled, gapped,
duplicated or stale. `config.settings.LIVE_FEED_FLAGS` was off for every book
and nothing in the scan called it.

No book was ever wired to it, so it was a module plus its test suite that no
route could reach. The operator deleted it and the flag under M9-12
(2026-11-12). A future adapter reintroduces the state machine together with the
book that needs it; the measured decision above is what still governs transport.
`tests/test_live_mode.py` remains the polling path's regression suite.

## Re-running a capture

The discovery script was removed on 2026-11-16 (git history `ed91141`); the
2026-11-04 reports in git history (see "Method") are the record. Re-deriving
them means restoring that script from history first.

A book qualifies for an adapter only after a capture shows odds-sized, frequent
frames and a measured improvement in time-to-first-price or update cadence over
the current REST path.

## Books outside the probe

- `premier_kladionica`: the event rows and market rows use different sport
  dimensions (see `docs/MULTISPORT_EVIDENCE.md`); a push adapter would need a
  proven non-football and football mapping first, so it was not probed.
- `betole`: disabled at the time of the probe; its desk feed is football-only
  and the public SPA rendered blank in the browser session. It has since been
  enabled (`config/bookmakers.py`) and is read by polling its HTTP API, prematch
  and live.
- `mbet`, `mdshop`, `admiralbet`: direct HTTP feeds already return the full
  prematch snapshot in one request; no browser push surface was observed.
- `formula`, `evlbet`: added on 2026-11-28, football prematch only, after the
  probe; both are polled over HTTP and declared `live_coverage=False`.
