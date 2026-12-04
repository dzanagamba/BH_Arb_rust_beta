# 2026-11-28 — first- and second-half goal totals

Captured 2026-11-28 (about 11:00–12:30 UTC) to add `first_half_ou` (already a
market type, until now read only by Premier and never priced) and the new
`second_half_ou`. Each `*.json.gz` holds the raw blocks for three matches
(Real Betis – Rayo Vallecano, 1.FC Köln – Elversberg, Frosinone – Parma),
trimmed to the half-total markets. The full payloads were not kept.

## What each book sends and how it is read

| Book (price source) | 1st half | 2nd half | Read from |
|---|---|---|---|
| Admiralbet, MDShop (NSoft) | betTypeId 143, sBV 0.5–3.5 | 144, sBV 0.5–3.5 | outcome type ids 473/472 (over/under) and 475/474; the list payload the adapters already fetch |
| MBet | `ofb:fhg` ranges | `ofb:shg` ranges | "1+"/"0" = 0.5, "2+"/"0-1" = 1.5, "3+"/"0-2" = 2.5; already in the `markets=ofb` payload |
| Premier Kladionica | setTip 1478 "1. POLUVRIJEME - ZBROJ GOLOVA" | 1492 "2. POLUVRIJEME - ZBROJ GOLOVA" | codes `1p-v`/`1p-m`, `2p-v`/`2p-m`; line in setTipVar |
| SportPlus | 298 "ZBROJ GOLOVA 1. POL. 1.5" (Manje/Više); 20 "DA LI ĆE BITI GOL U 1.POL." (Da = goal in the first half = Over 0.5) | not offered | the prematch offer already fetched |
| MaxBet | odd type 62 (Betradar 68), 62001 više / 62002 manje | 82 (Betradar 90), 82001 / 82002 | `ot=62&ot=82` added to the one prematch request (`maxbet.json.gz` has the `/rest/v2/odd_types` entries) |
| Mozzartbet | game "1ug" (id 8), ranges | "2ug" (id 9), ranges | subgames added to the existing `getBettingOdds` batches |

Event counts on the 28 Nov reads (complete Over/Under pairs per line):
NSoft ~1,030 (1H) / ~990 (2H); MBet ~1,080 / ~1,080; Premier 860–870 / 240–465;
SportPlus 230 (0.5) and 749 (1.5); MaxBet ~1,135 / 543; Mozzartbet 100 of 100
sampled for both.

Lines priced: 0.5, 1.5 and 2.5 only (`engine.arbitrage.FIRST_HALF_OU_LINES`),
one `Market` per line, complete pairs only.

## Meaning cross-checked against prices

MBet's ranges and Premier's codes were checked against NSoft's labelled 143/144
blocks on the same events, e.g. Frosinone – Parma first half 0.5: NSoft
1.22/4.45, MBet 1.18/4.5; second half 1.5: NSoft 1.55/2.45, MBet 1.56/2.35.
Betis – Rayo first half 0.5: NSoft 1.31/3.55, Premier 1.27/3.55, MaxBet
1.30/4.0.

## Not wired

- **Formula** (428/431): the list payload carries only the "Više" side of each
  line ("0.5 Više", no "Manje"), so there is never a complete pair.
- **EVLBet** (12181/12182 found via `v3/match/offers`, `evlbet_not_wired.json.gz`):
  each would need its own 18-request pass; the operator chose to skip them.
- **WWIN** (wired for both halves, `wwin.json.gz`): the site's
  `PrematchEvents/staticContent` markets table names football bet types.
  446 is "1. pol. - zbir golova" (first-half goals) and 710 "2. pol. - zbir
  golova" (second-half goals); 53, left unread earlier, is "1. pol. - zbir
  kartona" (first-half cards; the earlier sample is `wwin_unresolved.json.gz`). The operator's slip (Man.Utd – Brentford,
  first-half Under 0.5 at 3,45) matches 446 on the match page
  (`PrematchEvents/event?id=4728106`), and the adapter endpoint
  (`PrematchEvents/events?bets=446,710`) serves both. 446 shares id 2's
  request at no cost; 710 takes its own group, one more request per day
  window (45 to 60 `events` requests per prematch scan, operator-approved).
  A WWIN prematch read with both gave 2,344 first-half lines (2,114 matched
  another book's line: median implied-probability gap 0.010, p95 0.031, max
  0.064) and 1,511 second-half lines (1,298 matched: median 0.009, p95
  0.027, max 0.047).
- **Betole**: market ids carry no names; not checked.

## Requests sent for this capture

One prematch scrape of each of ten books (Mozzartbet twice), MaxBet
`/rest/v2/odd_types` and one `ot=62&ot=82` matches call, one EVLBet
`match/offers` call (plus the site's index and main script), two Mozzartbet
`getBettingOdds` batches with the half subgames, and about 76 WWIN
`PrematchEvents/events` calls (plus its index and scripts) while looking
for the bet ids. Later: 120 more WWIN `events` calls (ids 1–240 in pairs,
one-hour window), one headless page load of the Man.Utd – Brentford match
page (its usual site requests, including `staticContent` and `event`), one
`events?bets=446,710` call and two adapter prematch reads.
