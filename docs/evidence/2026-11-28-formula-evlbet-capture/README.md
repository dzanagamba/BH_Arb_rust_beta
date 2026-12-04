# Formula.ba and EVLBet football prematch capture — 2026-11-28

Captured on request of the operator, to decide how to onboard two books
(Formula.ba, new; EVLBet, dropped 2026-11-13 in SR4-3g because its old
`matches/flat` feed served no odds). Football prematch only.

How: the endpoints were first found by loading each book's own page in
headless Chromium and recording only the calls the page made. Every payload
in this folder was then fetched again over **plain HTTP (httpx)**, the
transport an adapter would use, with no cookie, login or token. 27 requests in
all (`manifest.json`: URL, status, bytes, sha256, timing, request headers).
Requests were sequential, 1 s apart. No challenge or block was seen.

Files are gzipped raw response bodies, except
`evlbet_full_pass_12008_summary.json.gz` (see below).

## Formula.ba (NSoft sports-sm distribution API)

Company `95408b8e-1a6c-43ae-b32b-157848cc670a`, host
`sports-sm-distribution-api.de-2.nsoftcdn.com`. This is NSoft's newer
platform, not the `bihoffer` API that Admiralbet and MDShop use, so
`parse_nsoft_bets` does not apply.

| File | Call |
|---|---|
| `formula_events_football.json.gz` | `GET /api/v1/events?filter[sportId]=18&offerTemplate=WEB_OVERVIEW&shortProps=1…`: the whole football prematch list in one response (612 events, 2.0 MB raw, 0.8 s) |
| `formula_meta.json.gz` | `GET /api/v1/meta?…dataStructure=flat`: market catalogue (names, descriptions, outcome ids). It needs the page's exact params; a shorter param set got HTTP 500 (that body is listed in the manifest, not kept). |
| `formula_event_3717027.json.gz`, `formula_event_3736674.json.gz` | `GET /api/v1/events/{id}`: full per-event offer (Stuttgart v Eintracht Frankfurt, Kashiwa v Hiroshima) |

Findings:

- `shortProps=1` uses one-letter keys; the response's `data._mapping` decodes
  them (event `a`=id, `j`=name, `n`=startsAt, `o`=markets, `p`=competitors,
  `q`=rootEventId, `d`/`g`=category/tournament names; market `b`=marketId;
  outcome `b`=outcomeId, `e`=name, `g`=odd).
- `startsAt` is UTC with milliseconds and `Z` (all 612).
- **`rootEventId` is the Betradar id.** All 612 events carry one; 565 matched
  `betradar_id`s in the operator's 2026-11-26 saved scan (e.g. 72513330
  Stuttgart v Frankfurt, also on MDShop, Admiralbet, Betole, SportPlus, WWIN,
  MaxBet).
- **Home/away must come from competitor `type`** (1 = home, 2 = away): in 315
  of 612 list events the away competitor is listed first. The event name `j`
  is always "home - away" in `type` order (0 reversed), but competitor names
  are often a different spelling (e.g. name "Bucheon FC 1995 - Gimcheon Sangmu
  FC", competitors "Bucheon FC" / "Sangju Sangmu Phoenix"). Which spelling the
  adapter keeps is an adapter decision.
- Markets in the list call, by catalogue id (outcome ids are the same on
  every event):

  | marketId | Name | Catalogue description | Outcomes (id: label) | Events |
  |---|---|---|---|---|
  | 6 | 1X2 | "…pobjednika meča regularnog dijela utakmice" (regular time) | 6: 1, 9: X, 12: 2 | 612 |
  | 368 | DVOZNAK | double chance | 1004: 1X, 1007: 12, 1013: X2 | 612 |
  | 443 | ZBROJ GOLOVA (`totalOverUnder`) | match goal total | 1364: 2.5 Manje, 1415: 2.5 Više (also 1361/1373 for 1.5, 1385/1427 for 3.5) | both 2.5 sides on 612 |
  | 425 | OBA DAJU GOL (`bothTeamsToScore`) | BTTS | 1205: DA, 1208: NE | list carries only DA (570); NE only in the per-event call |

  Market 443 holds every goal-total outcome ("2-3", "1 gol", …) in one block
  with empty `specialValues`, so O/U lines must be taken by outcome id, not by
  a line field.
- Per-event payloads give the same prices as the list for every market/outcome
  above (0 differences on both events), and add BTTS NE.
- All markets and outcomes were active. 14 events carry a `description`
  (e.g. "Play out - revanš utakmica (3:3)", "Finale - Montevideo").

## EVLBet (SportsOfferApi v3)

Host `sportapis.evlbet.com`. Needs the page's plain app headers
(`TerminalId: 1`, `LanguageId: srl`, `Device-Type: desktop`, `Origin`,
`Referer`); without them the offer call returns `[]` (HTTP 200, 2 bytes).

| File | Call |
|---|---|
| `evlbet_bettype_categories.json.gz` | `GET /v3/bettypes/categories` |
| `evlbet_offer_12008_o0_l200.json.gz` | `GET /v3/sports/offer?SportIds=388&Offset=0&Limit=200&BetTypeKey=12008&DateFrom…&DateTo…`: first page |
| `evlbet_offer_12008_o1700_l100.json.gz` | last page (55 events) |
| `evlbet_offer_12151_o0_l200.json.gz` | same, `BetTypeKey=12151` (total goals) |
| `evlbet_offer_12016_o0_l200.json.gz` | same, `BetTypeKey=12016` (BTTS) |
| `evlbet_full_pass_12008_summary.json.gz` | all 18 pages of the full 12008 pass, reduced to identity + 1X2 + double-chance prices per event (the raw pages are not kept) |

Findings:

- **`Limit` is capped at 100**: `Limit=200` returned 100 events. A full pass
  is 18 requests per `BetTypeKey`; `Count` was 1755 on every page and the
  pass returned 1755 unique events, all `SportId` 388.
- Each event carries the 1X2 `BasicOffer` (`BetTypeKey` 12005) plus exactly
  one extra market, the one named by `BetTypeKey`. Outcomes carry Betradar
  UOF keys: `1/1X2/1|X|2`, `1/DOUBLE_CHANCE/1X|12|X2`,
  `1/TOTAL_GOALS/Under?sbv=2.5`, `1/BOTH_TEAMS_TO_SCORE/Y|N`. The 1X2
  description says only "Domaći tim će pobijediti utakmicu"; it does not say
  regular time in words (the UOF key `1/1X2` is Betradar's regular-time 1X2).
- 1754 of 1755 events had 1X2 and double chance; one (PSG v Lorient) had no
  `BasicOffer` and no offers. All odds active.
- **Total goals (12151) gives one line per event, the book's main line**:
  2.5 on 52 of 100, 3.5 on 39, 1.5 on 7, 4.5 on 2. So O/U 2.5 exists for
  about half the events this way.
- BTTS (12016): 96 of 100 events, labels GG/NG.
- `MatchStartTime` is UTC with `Z` (all 1755).
- **`TrackerId` looks like the Betradar id**: present on 1050 of 1755 (it was
  11 of 100 an hour earlier, so the book fills it in over time). 482 matched
  `betradar_id`s in the 2026-11-26 saved scan; 474 of those had the same
  kickoff. The other 8 differ by 15 min to 3 h (e.g. Esteghlal v Sanat Naft
  13:45 vs Betole 12:45); with a two-day-old scan that may be rescheduling,
  not checked.
- **`Id` is not stable.** On the 1050 events with a `TrackerId`, `Id` equals
  the `TrackerId` (positive); on the other 705, `Id` is `-BetxId` (e.g.
  `-108045958`). Since `TrackerId` gets filled in over time, an event's `Id`
  changes when the book links it. `BetxId` was present on all 1755 and is the
  candidate stable key; `EventCode` is the short ticket code (19136).

## Not done here

- No price-source (skin) check against the other books at the same moment;
  the saved scan was two days old. Needs a fresh scan next to a fresh capture.
- No deep-link or destination evidence; both books stay unverified until
  `scripts/verify_deeplinks.py` proves their links.
- No registry rows, market fixtures (`tests/fixtures/markets/`) or wire
  schemas: those are written when an adapter exists.
