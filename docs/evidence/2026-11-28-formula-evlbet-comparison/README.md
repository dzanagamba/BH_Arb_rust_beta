# Formula.ba and EVLBet vs the scanned books — 2026-11-28

A real prematch scan (`scripts/record_scan.py prematch`, all nine enabled
books) and a fresh plain-HTTP capture of Formula.ba and EVLBet ran at the same
time: scan 07:29:55–07:30:52 UTC, capture 07:29:42–07:30:54 UTC
(`capture-manifest.json`: 55 requests, all HTTP 200). Football prematch only.
Endpoints and headers are the ones in `../2026-11-28-formula-evlbet-capture/`.

Files: `prematch-scan.json` (the scan's report), `comparison.json` (output of
`compare.py`), `formula_events_football.json.gz` (raw list response),
`evlbet_prices.json.gz` (every EVLBet event from the 12008, 12151 and 12016
passes, reduced to identity and UOF-keyed prices; raw pages not kept).

## The scan

9,531 listings, 1,721 verified groups, 9 surebets, 57 s.
**Mozzartbet dropped out** (`mozzart.ba list stopped at offset 993 of 995`,
failed closed), so it is missing from every comparison below.

## Feeds

| | Formula.ba | EVLBet |
|---|---:|---:|
| Football events | 972 (612 at 06:55 UTC; the list grew) | 1,767 |
| With a Betradar id | 972 | 1,053 (`TrackerId`) |
| 1X2 / double chance | 972 / 972 | 1,766 / 1,766 |
| O/U 2.5 | 972 | 1,228 (main line only; from a full 12151 pass) |
| BTTS | not in list call | 1,753 |

## Identity (Betradar id) and kickoff

Overlap = events sharing a Betradar id with the book; kickoff = same UTC minute.

| Pair | Overlap | Kickoff equal |
|---|---:|---:|
| Formula ~ WWIN | 924 | 924 |
| Formula ~ MDShop / Admiralbet | 898 | 898 |
| Formula ~ SportPlus | 677 | 676 |
| Formula ~ MaxBet | 659 | 657 |
| Formula ~ Betole | 319 | 318 |
| EVLBet ~ WWIN | 771 | 764 |
| EVLBet ~ MDShop / Admiralbet | 649 | 647 |
| EVLBet ~ Betole | 552 | 552 |
| EVLBet ~ SportPlus | 475 | 470 |
| EVLBet ~ MaxBet | 386 | 386 |
| Formula ~ EVLBet | 575 | 571 |

The 2026-11-26 kickoff gaps seen in the first capture did not recur at this
size on same-minute data (at most 7 of 771).

## Price source (skins)

Share of events whose whole market is identical (baseline: MDShop ~ Admiralbet,
declared one source, 1,088/1,088 on 1X2; other existing pairs 0–2.5 %).

- **Formula.ba quotes its own prices.** 1X2 identical with any book on at
  most 15/924 (WWIN, 1.6 %); median absolute price difference 0.04–0.05.
- **EVLBet ~ Betole looks like a shared feed with small adjustments.** 1X2
  identical on 253/550 events (46 %), O/U 2.5 on 121/398, median absolute
  difference 0.01, median margin difference 0.0000. Where 1X2 differs, most
  outcomes are within ±0.05 (outcome-level differences: 0.00 ×417,
  ±0.01 ×130, ±0.02 ×91). The identical share varies by country (Italy 44/89,
  Spain 42/89, England 24/79, Saudi Arabia 9/11). Per-outcome agreement is
  about 70 %, under `engine/skin_detection.py`'s 95 % suspicious and 99 %
  twin thresholds, so it would **not** be caught automatically. Whether the two
  should be one price source (invariant 8) is an operator decision; one
  capture cannot tell a shared feed with per-book shading from timing.
- EVLBet with every other book: 0–3.8 % identical (DC with MDShop/Admiralbet
  24/624).

## Indicative arbitrage (not gate-verified)

`compare.py` joins rows by Betradar id only, takes the best price per outcome
over 1X2, O/U 2.5 and BTTS, and counts sum(1/odds) < 1. No gate, guards,
settlement or link checks: these are not surebets. Existing books: 10.
With both new books: 11. The one new edge uses Formula: Arsenal v Manchester
City 1X2, Betole 1 @ 2.15, Formula X @ 3.75 and 2 @ 3.75, 0.16 %.
