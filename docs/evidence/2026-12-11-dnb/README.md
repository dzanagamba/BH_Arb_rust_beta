# Draw no bet — evidence and verdicts (B5, 2026-12-11)

Task B5 (`docs/IMPROVEMENT_IDEAS_2026-12-11.md`): read the draw-no-bet offer
of NSoft 154, MBet `dnb`, WWIN 7 and Premier `kp1`/`kp2`, and pair it with
SportPlus's AH 0. Settlement had to be proven equal per book before any
mapping (`docs/BOOK_ADAPTER.md`: a market whose settlement rule cannot be
proven from captures is a blocker).

## Captures

All captures are from 2026-12-11, from the endpoints the adapters already
call, trimmed to the blocks that prove identity. No new endpoint was
invented. The older captures did not contain these blocks (the half-totals
capture of 2026-11-28 is trimmed to half-total blocks; the market fixtures
carry only one-sided/excluded controls), so fresh reads were taken:

| File | Endpoint (as the adapter calls it) | What it proves |
|---|---|---|
| `mdshop.json.gz`, `admiralbet.json.gz` | NSoft `getwebevents` `sportId=1` | `betTypeId 154` is named **"Draw No Bet"** (Admiralbet: "Draw no bet"), outcomes `1`/`2` (`betTypeOutcomeId` 505/506), no `sBV`/threshold. 657 of 718 events carry it. The neighbours are different bets at different prices on the same events: 153 "Pobeda sa nulom" (win to nil), 166 "Prvi daje gol", 174 "Dupla pobeda" — the old comment lumping 153/154/166/174 was wrong about 154 only. |
| `mbet.json.gz` | MBet `events_cached` (first page, `markets=ofb` as the adapter sends) | `ofb:dnb:1` and `ofb:dnb:2` ACTIVE on 37 of the first 100 football events, always as a pair; prices sit between the 1X2 and double-chance prices of the same event. |
| `wwin.json.gz` | WWIN `PrematchEvents/events` with `bets=4,7` (the group `scripts/capture_market_fixtures.py` already requests) merged with `bets=95,6` | `idBt=7` always carries `spec=""` (120 of 136 events in the day window), outcomes `t=1`/`t=2`. `MARKET_MAPPING.md` already names id 7 "draw no bet" from the site's staticContent table; prices corroborate: on every captured event the id-7 price lies between that side's double-chance price and its 1X2 price, which a handicap line other than 0 would not do. |
| `premier_kladionica.json.gz` | Premier PrSync full sync + delta for the same event ids (the adapter's calls) | `setTip 1437` is named **"KLAĐENJE NA POBJEDU"** (spelling verified in the payload), outcome codes **`kp1`/`kp2`**, no line variant. On the captured events (Utrecht–Fortuna Sittard etc.) each `kp` price lies between the same side's double-chance and 1X2 prices from the `UTAKMICA` block of the same event. |
| `sportplus.json.gz` | SportPlus `prematch/offer` | Id 25 "AZIJSKI HENDIKEP" states its settlement in its own fields: description "1 = pobjeda domacina; 2 = pobjeda gosta, u slucaju nerješenog rezultata obracunava se KV.1", each odd "pobjeda …, neriješeno kvota 1,00" — a draw refunds at odds 1.00. 978 football matches carry it. This is AH 0 by name and by settlement. |

## Verdicts

| Book | Source | Verdict |
|---|---|---|
| MDShop | NSoft 154 | **Mapped** → `asian_handicap`, line 0, labels `1 0`/`2 0` |
| Admiralbet | NSoft 154 | **Mapped** → `asian_handicap`, line 0 (same feed, one price source with MDShop) |
| MBet | `ofb:dnb:1/2` | **Mapped** → `asian_handicap`, line 0 |
| WWIN | `idBt=7`, `spec=""` only | **Mapped** → `asian_handicap`, line 0. A non-empty `spec` is refused (a handicap line would be a different bet). |
| Premier Kladionica | `KLAĐENJE NA POBJEDU`, `kp1`/`kp2` | **Mapped** → `asian_handicap`, line 0. Exact name and exact code pair required. |
| SportPlus | id 25 | Already AH 0; now declared in the registry (`25`, line 0) and resolves through it like every other book. |

No book was excluded: every candidate block proved to be the two-way
"side wins, draw refunds" bet. The lookalikes (NSoft 153/166/174, WWIN
id 10 three-way handicap, MBet `ofb:hc` three-way handicap, SportPlus
ids 308–311 "HENDIKEP") stay unmapped and excluded where they were.

## Design

DNB is emitted as `asian_handicap` at line 0 (`"1 0"`/`"2 0"`), the
preferred design: labels and line prove compatible (SportPlus's own
description is the settlement proof), so DNB↔DNB and DNB↔AH 0 pair through
the existing `_check_line_market`, and the draw push is the existing
`outcome_returns` whole-line push — no new market type in either engine.
`market_consensus.market_line`/`market_complete_spec` gained the AH
complementary pair (half-totals shape), so skin detection, feed-integrity
comparable counts and the price guard key AH per line and compare complete
AH boards; the Rust mirror is in `src/guards.rs`. `engine_capabilities.json`
needed no change: `asian_handicap` already exists there (`family:
handicap`, `push: true`) and the enabled-market set already includes it.

Settlement/period identity is unchanged: every registry row is
`full_time`/`full_time`, lines are part of the board key, and a mismatched
settlement is dropped by the dominant-settlement rule (tested).

Ticket fill / destinations: `build_fill` fires only with a confirmed fill
proof in `config/bookmaker_destinations.json`. No AH/DNB fill proof covers
the newly mapped books, so their DNB legs get no fill hand-off — acceptable
and unchanged in kind (no proof was fabricated). Follow-up: browser-prove
an AH 0 pick on each book's slip before adding any fill proof.

## WWIN request delta

**Zero.** The prematch walk requests id groups of at most two. Before B5 the
groups were `[95,6] [3,11] [2,446] [710]` — the 710 group had a free slot.
Id 7 now rides it: `[95,6] [3,11] [2,446] [710,7]`. Same number of groups ×
same day windows (60 requests at 15 windows, 40 at the default horizon cap)
before and after; only the 710-group payloads grow. NSoft, MBet, Premier
and SportPlus DNB blocks were already inside the payloads their adapters
fetch, so the scan-wide request delta is 0.

## Admissibility

`scripts/audit_admissibility.py --check` against the previous baseline
(`2026-12-11-admissibility-baseline-football-only.json`) exited 0 with six
`new_family_without_evidence` warnings: `asian_handicap` became a declared
family for admiralbet, mbet, mdshop, premier_kladionica, sportplus and wwin
(it was admitted as a market but declared by no book). A new dated baseline
was written with `--write-baseline` to
`docs/evidence/2026-12-11-dnb/admissibility-baseline.json` (the fresh report
also drops the stale empty `live` declaration lists the football-only
baseline still carried), `engine.admissibility.DEFAULT_BASELINE` now points
at it, and `--check` reports `status: ok`, no failures, no warnings.

## Follow-ups (not done here)

1. **MARKET_MAPPING.md hand narrative.** The generated table was regenerated
   (`scripts/generate_market_mapping_doc.py`), but the hand-written notes
   outside the generated block still say idBt 7 / 154 / KLAĐENJE NA POBJEDU
   are excluded. This agent's file tool refuses edits to the generated
   document, so the main agent should apply these replacements (all outside
   the `BEGIN/END GENERATED` markers):
   - Intro: "maps nine of the thirteen … other four" → ten/three; the
     first-half-1X2/AH sentence → add that AH joined the registry at line 0
     on 2026-12-11 with the six DNB blocks above (evidence: this directory).
   - WWIN section: delete the "`idBt=7` — draw no bet" excluded bullet; the
     pairs sentence `…then \`710\`` → `…then \`710,7\`` (7 rides the free
     slot; +0 requests).
   - Premier section: remove "`KLAĐENJE NA POBJEDU` (draw-no-bet)" from the
     excluded-names list.
   - MDShop section: remove "DNB," from the excluded list; add that `154`
     "Draw No Bet" is read as AH 0 since 2026-12-11 (`153`/`166`/`174` stay
     excluded).
2. **Fill proofs** for AH 0 picks on the six books (browser proof per book)
   before any `build_fill` hand-off; destinations proofs untouched.
3. **B6** (general partition table: DNB1+X2, 1X+DNB2, …) stays out of scope.
4. `scripts/capture_market_fixtures.py` still treats WWIN 7 and MBet `dnb`
   as excluded controls; refresh its control lists (WWIN: keep 4, drop 7;
   MBet: the one-sided `ofb:dnb:1` remnant) next time fixtures are captured.
   The committed fixtures' metadata was annotated for B5 instead (captured
   bets unchanged): WWIN fixture now declares `asian_handicap`, MBet/WWIN
   `excluded_ids_present` emptied.
