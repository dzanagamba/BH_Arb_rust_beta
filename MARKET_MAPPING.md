# Football Market Mapping

This is the canonical market audit for the eleven configured bookmakers in
`config/settings.BOOKMAKERS`. The market registry maps nine of the seventeen
`MarketType` values in `models/schemas.py`. Seven of the rest model the expanded
multi-sport scanner and the measured extra football lines:
`over_under_0_5`, `over_under_4_5`, `over_under_5_5`, `moneyline`,
`moneyline_3way`, `handicap` and `total`. A non-football market is always scoped
by the listing's `sport`, so `total` means points in basketball and games in
tennis and the two can never be paired. First-half 1X2 (`first_half_1x2`) and
Asian handicap (`asian_handicap`) are parsed directly by individual scrapers and
were proven on the 2026-11-03 real scan (1,875 and 1,368 rows, 0 price outliers
across 4,374 comparisons). First- and second-half over/under (`first_half_ou`,
`second_half_ou`, added 2026-11-28) are parsed directly by NSoft (Admiralbet,
MDShop), MBet, Premier Kladionica, MaxBet, Mozzartbet and WWIN (bet ids
446/710), plus SportPlus for the first half, at the 0.5/1.5/2.5 lines, one market per line
(`docs/evidence/2026-11-28-half-totals/`); the cross-book price guard compares
each line on its own. Any offer with a
similar-looking outcome label is ignored unless its settlement meaning and
complete outcome set are known.

Audit date: 2026-08-14; prematch and live captures re-taken 2026-10-20; MaxBet
captured 2026-10-27; the per-book notes below were re-checked against the
parsers and the committed captures on 2026-11-13 (D1-1). EVLBet was dropped on
2026-11-13 (its old feed served no odds) and re-added on 2026-11-28 on
SportsOfferApi v3, mapped by Betradar UOF key
(`docs/evidence/2026-11-28-formula-evlbet-capture/`). The half-total notes in
the per-book sections were added on 2026-11-28 from
`docs/evidence/2026-11-28-half-totals/`. Live sources were checked where the bookmaker API was reachable.
Decimal odds are for the regular match settlement, not extra time, penalties,
or a different period.

**The table below is the authority on which source ID maps to which market.** It
is generated from `config/bookmaker_markets.json` — the same file
`engine/market_registry.py` loads — so it cannot drift from the IDs the parsers
resolve. Where the hand-written field notes at the bottom of this file disagree
with it, it wins: fix the registry and regenerate rather than editing either.

<!-- GENERATED FROM bookmaker_markets.json -->

<!-- Everything between these two markers is written by
     scripts/generate_market_mapping_doc.py.  Do not edit it by hand:
     hand edits here are lost on the next regeneration. -->

Regenerate: `python scripts/generate_market_mapping_doc.py`  
Verify without writing: `python scripts/generate_market_mapping_doc.py --check`

## Registry table (generated)

Source of truth: `config/bookmaker_markets.json`, loaded by
`engine/market_registry.py`. Values below are resolved through the loader,
so registry defaults (outcome labels, min legs, settlement) are included.
Covers 11 bookmakers and 154 book/mode/market rows.

Scope: these are the IDs the **registry declares**. It is the authority on
the declared mapping, not on parser dispatch — a book's parser may read a
subset of the IDs listed for it, because some parsers dispatch on a
hardcoded pick table rather than iterating the registry. Where a row lists
more IDs than the book actually consumes, the per-book field notes at the
bottom of this file say so.

### Mapped markets

| Bookmaker | Mode | Market | Source IDs | Outcome labels | Min legs | Line | Settlement |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `mdshop` | prematch | Full-time 1X2 (`1x2`) | `135` | 1, 2, X | 3 | — | full_time |
| `mdshop` | prematch | Double Chance (`double_chance`) | `152` | 12, 1X, X2 | 2 | — | full_time |
| `mdshop` | prematch | BTTS (`btts`) | `151` | GG, NG | 2 | — | full_time |
| `mdshop` | prematch | Over/Under 1.5 (`over_under_1_5`) | `137`, `138` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `mdshop` | prematch | Over/Under 2.5 (`over_under_2_5`) | `137`, `138` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `mdshop` | prematch | Over/Under 3.5 (`over_under_3_5`) | `137`, `138` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `mdshop` | prematch | Over/Under 0.5 (`over_under_0_5`) | `137`, `138` | Over 0.5, Under 0.5 | 2 | 0.5 | full_time |
| `mdshop` | prematch | Over/Under 4.5 (`over_under_4_5`) | `137`, `138` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `mdshop` | prematch | Over/Under 5.5 (`over_under_5_5`) | `137`, `138` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `mdshop` | live | Over/Under 1.5 (`over_under_1_5`) | `22` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `mdshop` | live | Over/Under 2.5 (`over_under_2_5`) | `22` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `mdshop` | live | Over/Under 3.5 (`over_under_3_5`) | `22` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `mdshop` | live | Over/Under 0.5 (`over_under_0_5`) | `22` | Over 0.5, Under 0.5 | 2 | 0.5 | full_time |
| `mdshop` | live | Over/Under 4.5 (`over_under_4_5`) | `22` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `mdshop` | live | Over/Under 5.5 (`over_under_5_5`) | `22` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `admiralbet` | prematch | Full-time 1X2 (`1x2`) | `1639` | 1, 2, X | 3 | — | full_time |
| `admiralbet` | prematch | Double Chance (`double_chance`) | `152` | 12, 1X, X2 | 2 | — | full_time |
| `admiralbet` | prematch | BTTS (`btts`) | `151` | GG, NG | 2 | — | full_time |
| `admiralbet` | prematch | Over/Under 1.5 (`over_under_1_5`) | `137`, `138` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `admiralbet` | prematch | Over/Under 2.5 (`over_under_2_5`) | `137`, `138` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `admiralbet` | prematch | Over/Under 3.5 (`over_under_3_5`) | `137`, `138` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `admiralbet` | prematch | Over/Under 0.5 (`over_under_0_5`) | `137`, `138` | Over 0.5, Under 0.5 | 2 | 0.5 | full_time |
| `admiralbet` | prematch | Over/Under 4.5 (`over_under_4_5`) | `137`, `138` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `admiralbet` | prematch | Over/Under 5.5 (`over_under_5_5`) | `137`, `138` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `admiralbet` | live | Over/Under 1.5 (`over_under_1_5`) | `22` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `admiralbet` | live | Over/Under 2.5 (`over_under_2_5`) | `22` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `admiralbet` | live | Over/Under 3.5 (`over_under_3_5`) | `22` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `admiralbet` | live | Over/Under 0.5 (`over_under_0_5`) | `22` | Over 0.5, Under 0.5 | 2 | 0.5 | full_time |
| `admiralbet` | live | Over/Under 4.5 (`over_under_4_5`) | `22` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `admiralbet` | live | Over/Under 5.5 (`over_under_5_5`) | `22` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `wwin` | prematch | Full-time 1X2 (`1x2`) | `95` | 1, 2, X | 3 | — | full_time |
| `wwin` | prematch | Double Chance (`double_chance`) | `6` | 12, 1X, X2 | 2 | — | full_time |
| `wwin` | prematch | BTTS (`btts`) | `3` | GG, NG | 2 | — | full_time |
| `wwin` | prematch | Over/Under 1.5 (`over_under_1_5`) | `11` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `wwin` | prematch | Over/Under 2.5 (`over_under_2_5`) | `11` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `wwin` | prematch | Over/Under 3.5 (`over_under_3_5`) | `11` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `wwin` | prematch | Over/Under 0.5 (`over_under_0_5`) | `11` | Over 0.5, Under 0.5 | 2 | 0.5 | full_time |
| `wwin` | prematch | Over/Under 4.5 (`over_under_4_5`) | `11` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `wwin` | prematch | Over/Under 5.5 (`over_under_5_5`) | `11` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `wwin` | live | Full-time 1X2 (`1x2`) | `95` | 1, 2, X | 3 | — | full_time |
| `wwin` | live | Double Chance (`double_chance`) | `6` | 12, 1X, X2 | 2 | — | full_time |
| `wwin` | live | BTTS (`btts`) | `3` | GG, NG | 2 | — | full_time |
| `wwin` | live | Over/Under 1.5 (`over_under_1_5`) | `11` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `wwin` | live | Over/Under 2.5 (`over_under_2_5`) | `11` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `wwin` | live | Over/Under 3.5 (`over_under_3_5`) | `11` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `wwin` | live | Over/Under 0.5 (`over_under_0_5`) | `11` | Over 0.5, Under 0.5 | 2 | 0.5 | full_time |
| `wwin` | live | Over/Under 4.5 (`over_under_4_5`) | `11` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `wwin` | live | Over/Under 5.5 (`over_under_5_5`) | `11` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `premier_kladionica` | prematch | Full-time 1X2 (`1x2`) | `UTAKMICA_1X2` | 1, 2, X | 3 | — | full_time |
| `premier_kladionica` | prematch | Double Chance (`double_chance`) | `UTAKMICA_DC` | 12, 1X, X2 | 2 | — | full_time |
| `premier_kladionica` | prematch | BTTS (`btts`) | `OBA_DAJU_GOL` | GG, NG | 2 | — | full_time |
| `premier_kladionica` | prematch | Over/Under 1.5 (`over_under_1_5`) | `ZBROJ_GOLOVA` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `premier_kladionica` | prematch | Over/Under 2.5 (`over_under_2_5`) | `ZBROJ_GOLOVA` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `premier_kladionica` | prematch | Over/Under 3.5 (`over_under_3_5`) | `ZBROJ_GOLOVA` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `premier_kladionica` | prematch | Over/Under 0.5 (`over_under_0_5`) | `ZBROJ_GOLOVA` | Over 0.5, Under 0.5 | 2 | 0.5 | full_time |
| `premier_kladionica` | prematch | Over/Under 4.5 (`over_under_4_5`) | `ZBROJ_GOLOVA` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `premier_kladionica` | prematch | Over/Under 5.5 (`over_under_5_5`) | `ZBROJ_GOLOVA` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `premier_kladionica` | live | Full-time 1X2 (`1x2`) | `LIVE_UTAKMICA` | 1, 2, X | 3 | — | full_time |
| `premier_kladionica` | live | Double Chance (`double_chance`) | `LIVE_UTAKMICA_DC` | 12, 1X, X2 | 2 | — | full_time |
| `premier_kladionica` | live | BTTS (`btts`) | `LIVE_OBA_DAJU_GOL` | GG, NG | 2 | — | full_time |
| `premier_kladionica` | live | Over/Under 1.5 (`over_under_1_5`) | `LIVE_ZBROJ_GOLOVA` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `premier_kladionica` | live | Over/Under 2.5 (`over_under_2_5`) | `LIVE_ZBROJ_GOLOVA` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `premier_kladionica` | live | Over/Under 3.5 (`over_under_3_5`) | `LIVE_ZBROJ_GOLOVA` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `premier_kladionica` | live | Over/Under 0.5 (`over_under_0_5`) | `LIVE_ZBROJ_GOLOVA` | Over 0.5, Under 0.5 | 2 | 0.5 | full_time |
| `premier_kladionica` | live | Over/Under 4.5 (`over_under_4_5`) | `LIVE_ZBROJ_GOLOVA` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `premier_kladionica` | live | Over/Under 5.5 (`over_under_5_5`) | `LIVE_ZBROJ_GOLOVA` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `mbet` | prematch | Full-time 1X2 (`1x2`) | `ofb:fs` | 1, 2, X | 3 | — | full_time |
| `mbet` | prematch | Double Chance (`double_chance`) | `ofb:dc` | 12, 1X, X2 | 2 | — | full_time |
| `mbet` | prematch | BTTS (`btts`) | `ofb:gg` | GG, NG | 2 | — | full_time |
| `mbet` | prematch | Over/Under 1.5 (`over_under_1_5`) | `ofb:tg` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `mbet` | prematch | Over/Under 2.5 (`over_under_2_5`) | `ofb:tg` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `mbet` | prematch | Over/Under 3.5 (`over_under_3_5`) | `ofb:tg` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `mbet` | prematch | Over/Under 4.5 (`over_under_4_5`) | `ofb:tg` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `mbet` | prematch | Over/Under 5.5 (`over_under_5_5`) | `ofb:tg` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `mbet` | live | Full-time 1X2 (`1x2`) | `lfb:ft` | 1, 2, X | 3 | — | full_time |
| `mbet` | live | Double Chance (`double_chance`) | `lfb:dc` | 12, 1X, X2 | 2 | — | full_time |
| `mbet` | live | BTTS (`btts`) | `lfb:bttsny` | GG, NG | 2 | — | full_time |
| `mbet` | live | Over/Under 1.5 (`over_under_1_5`) | `lfb:tg` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `mbet` | live | Over/Under 2.5 (`over_under_2_5`) | `lfb:tg` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `mbet` | live | Over/Under 3.5 (`over_under_3_5`) | `lfb:tg` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `mbet` | live | Over/Under 4.5 (`over_under_4_5`) | `lfb:tg` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `mbet` | live | Over/Under 5.5 (`over_under_5_5`) | `lfb:tg` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `sportplus` | prematch | Full-time 1X2 (`1x2`) | `1` | 1, 2, X | 3 | — | full_time |
| `sportplus` | prematch | Double Chance (`double_chance`) | `1` | 12, 1X, X2 | 2 | — | full_time |
| `sportplus` | prematch | BTTS (`btts`) | `6` | GG, NG | 2 | — | full_time |
| `sportplus` | prematch | Over/Under 1.5 (`over_under_1_5`) | `800`, `802` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `sportplus` | prematch | Over/Under 2.5 (`over_under_2_5`) | `768`, `800`, `802` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `sportplus` | prematch | Over/Under 3.5 (`over_under_3_5`) | `800`, `802` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `sportplus` | live | Full-time 1X2 (`1x2`) | `POBJEDNIK` | 1, 2, X | 3 | — | full_time |
| `sportplus` | live | Double Chance (`double_chance`) | `DVOSTRUKA_PRILIKA` | 12, 1X, X2 | 2 | — | full_time |
| `sportplus` | live | BTTS (`btts`) | `OBA_DAJU_GOL` | GG, NG | 2 | — | full_time |
| `sportplus` | live | Over/Under 1.5 (`over_under_1_5`) | `ZBROJ_GOLOVA` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `sportplus` | live | Over/Under 2.5 (`over_under_2_5`) | `ZBROJ_GOLOVA` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `sportplus` | live | Over/Under 3.5 (`over_under_3_5`) | `ZBROJ_GOLOVA` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `betole` | prematch | Full-time 1X2 (`1x2`) | `1`, `2`, `3`, `135` | 1, 2, X | 3 | — | full_time |
| `betole` | prematch | Double Chance (`double_chance`) | `2`, `7`, `8`, `9`, `152` | 12, 1X, X2 | 2 | — | full_time |
| `betole` | prematch | BTTS (`btts`) | `130`, `151`, `272`, `273` | GG, NG | 2 | — | full_time |
| `betole` | prematch | Over/Under 1.5 (`over_under_1_5`) | `3`, `21`, `137`, `138`, `242` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `betole` | prematch | Over/Under 2.5 (`over_under_2_5`) | `3`, `22`, `24`, `137`, `138` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `betole` | prematch | Over/Under 3.5 (`over_under_3_5`) | `3`, `25`, `137`, `138`, `219` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `betole` | prematch | Over/Under 4.5 (`over_under_4_5`) | `27`, `453` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `betole` | prematch | Over/Under 5.5 (`over_under_5_5`) | `223`, `266` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `betole` | live | Full-time 1X2 (`1x2`) | `1`, `2`, `3` | 1, 2, X | 3 | — | full_time |
| `betole` | live | Double Chance (`double_chance`) | `7`, `8`, `9` | 12, 1X, X2 | 2 | — | full_time |
| `betole` | live | BTTS (`btts`) | `272`, `273` | GG, NG | 2 | — | full_time |
| `betole` | live | Over/Under 1.5 (`over_under_1_5`) | `21`, `242` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `betole` | live | Over/Under 2.5 (`over_under_2_5`) | `22`, `24` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `betole` | live | Over/Under 3.5 (`over_under_3_5`) | `25`, `219` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `betole` | live | Over/Under 4.5 (`over_under_4_5`) | `27`, `453` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `betole` | live | Over/Under 5.5 (`over_under_5_5`) | `223`, `266` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `mozzartbet` | prematch | Full-time 1X2 (`1x2`) | `1` | 1, 2, X | 3 | — | full_time |
| `mozzartbet` | prematch | Double Chance (`double_chance`) | `2` | 12, 1X, X2 | 2 | — | full_time |
| `mozzartbet` | prematch | BTTS (`btts`) | `130` | GG, NG | 2 | — | full_time |
| `mozzartbet` | prematch | Over/Under 1.5 (`over_under_1_5`) | `3` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `mozzartbet` | prematch | Over/Under 2.5 (`over_under_2_5`) | `3` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `mozzartbet` | prematch | Over/Under 3.5 (`over_under_3_5`) | `3` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `mozzartbet` | prematch | Over/Under 4.5 (`over_under_4_5`) | `3` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `mozzartbet` | prematch | Over/Under 5.5 (`over_under_5_5`) | `3` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `mozzartbet` | live | Full-time 1X2 (`1x2`) | `1` | 1, 2, X | 3 | — | full_time |
| `mozzartbet` | live | Double Chance (`double_chance`) | `2` | 12, 1X, X2 | 2 | — | full_time |
| `mozzartbet` | live | BTTS (`btts`) | `130` | GG, NG | 2 | — | full_time |
| `mozzartbet` | live | Over/Under 1.5 (`over_under_1_5`) | `3` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `mozzartbet` | live | Over/Under 2.5 (`over_under_2_5`) | `3` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `mozzartbet` | live | Over/Under 3.5 (`over_under_3_5`) | `3` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `mozzartbet` | live | Over/Under 4.5 (`over_under_4_5`) | `3` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `mozzartbet` | live | Over/Under 5.5 (`over_under_5_5`) | `3` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `maxbet` | prematch | Full-time 1X2 (`1x2`) | `1` | 1, 2, X | 3 | — | full_time |
| `maxbet` | prematch | Double Chance (`double_chance`) | `10` | 12, 1X, X2 | 2 | — | full_time |
| `maxbet` | prematch | BTTS (`btts`) | `27` | GG, NG | 2 | — | full_time |
| `maxbet` | prematch | Over/Under 1.5 (`over_under_1_5`) | `17` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `maxbet` | prematch | Over/Under 2.5 (`over_under_2_5`) | `17` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `maxbet` | prematch | Over/Under 3.5 (`over_under_3_5`) | `17` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `maxbet` | prematch | Over/Under 0.5 (`over_under_0_5`) | `17` | Over 0.5, Under 0.5 | 2 | 0.5 | full_time |
| `maxbet` | prematch | Over/Under 4.5 (`over_under_4_5`) | `17` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `maxbet` | prematch | Over/Under 5.5 (`over_under_5_5`) | `17` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `maxbet` | live | Full-time 1X2 (`1x2`) | `1` | 1, 2, X | 3 | — | full_time |
| `maxbet` | live | Double Chance (`double_chance`) | `10` | 12, 1X, X2 | 2 | — | full_time |
| `maxbet` | live | BTTS (`btts`) | `27` | GG, NG | 2 | — | full_time |
| `maxbet` | live | Over/Under 1.5 (`over_under_1_5`) | `17` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `maxbet` | live | Over/Under 2.5 (`over_under_2_5`) | `17` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `maxbet` | live | Over/Under 3.5 (`over_under_3_5`) | `17` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `maxbet` | live | Over/Under 0.5 (`over_under_0_5`) | `17` | Over 0.5, Under 0.5 | 2 | 0.5 | full_time |
| `maxbet` | live | Over/Under 4.5 (`over_under_4_5`) | `17` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |
| `maxbet` | live | Over/Under 5.5 (`over_under_5_5`) | `17` | Over 5.5, Under 5.5 | 2 | 5.5 | full_time |
| `formula` | prematch | Full-time 1X2 (`1x2`) | `6` | 1, 2, X | 3 | — | full_time |
| `formula` | prematch | Double Chance (`double_chance`) | `368` | 12, 1X, X2 | 2 | — | full_time |
| `formula` | prematch | Over/Under 2.5 (`over_under_2_5`) | `443` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `evlbet` | prematch | Full-time 1X2 (`1x2`) | `12005` | 1, 2, X | 3 | — | full_time |
| `evlbet` | prematch | Double Chance (`double_chance`) | `12008` | 12, 1X, X2 | 2 | — | full_time |
| `evlbet` | prematch | BTTS (`btts`) | `12016` | GG, NG | 2 | — | full_time |
| `evlbet` | prematch | Over/Under 1.5 (`over_under_1_5`) | `12151` | Over 1.5, Under 1.5 | 2 | 1.5 | full_time |
| `evlbet` | prematch | Over/Under 2.5 (`over_under_2_5`) | `12151` | Over 2.5, Under 2.5 | 2 | 2.5 | full_time |
| `evlbet` | prematch | Over/Under 3.5 (`over_under_3_5`) | `12151` | Over 3.5, Under 3.5 | 2 | 3.5 | full_time |
| `evlbet` | prematch | Over/Under 4.5 (`over_under_4_5`) | `12151` | Over 4.5, Under 4.5 | 2 | 4.5 | full_time |

### Deliberately unmapped source IDs

The `_excluded` block of the registry: offers that are recognised and
deliberately not mapped, mostly advance/qualification, half-time,
handicap, period and combination markets. Listing an ID here suppresses
the unmapped-market health diagnostic for it, so an operator does not
chase a market the project intends to ignore. It is a declaration of
intent, not a rejection mechanism: a parser still has to decline the
offer on its own, and no ID may appear both here and in the table above.
A name pattern applies to any source ID that matches it.

| Bookmaker | Excluded IDs / name patterns |
| --- | --- |
| `admiralbet` | `1`, `6`, `9`, `10`, `11`, `12`, `14`, `16`, `17`, `18`, `24`, `27`, `28`, `30`, `33`, `35`, `37`, `38`, `39`, `41`, `42`, `43`, `44`, `54`, `56`, `57`, `59`, `60`, `136`, `140`, `143`, `144`, `148`, `149`, `153`, `154`, `161`, `162`, `166`, `174`, `261`, `303`, `304`, `418`, `419`, `437`, `534`, `688`, `689`, `973`, `974`, `975`, `976`, `977`, `978`, `995`, `1064`, `1065`, `1066`, `1067`, `1112`, `1236`, `1237`, `1238`, `1239`, `1240`, `1241`, `1242`, `1243`, `1244`, `1245`, `1246`, `1247`, `1248`, `1249`, `1250`, `1251`, `1252`, `1685`, `1686`, `1687`, `1688`, `1690`, `1691` |
| `betole` | `284`, `285`, `286`, `295`, `296`, `316`, `317`, `335`, `336`, `363`, `364`, `615`, `50244`, `50310`, `50311`, `50685`, `51568`, `53171`, `55173`, `55182`, `55352`, `55353` |
| `formula` | `407`, `413`, `428`, `431`, `434`, `479`, `488`, `899`, `4737`, `5366`, `5369` |
| `mbet` | `lfb:3waagn`, `lfb:atg`, `lfb:atgi1sth`, `lfb:bhats`, `lfb:bhhts`, `lfb:btts1hny`, `lfb:cs`, `lfb:dc1sth`, `lfb:dc2ndh`, `lfb:dcag`, `lfb:dnb`, `lfb:dnb1sth`, `lfb:dnb2ndh`, `lfb:eg`, `lfb:eg1sth`, `lfb:eo`, `lfb:gg3ny`, `lfb:h`, `lfb:hf`, `lfb:htg`, `lfb:htgi1sth`, `lfb:hwmg1ste2nd`, `lfb:ng`, `lfb:tco`, `lfb:tg1sth`, `lfb:tg2ndh`, `lfb:tw1sth`, `lfb:tw2ndh`, `lfb:wag`, `ofb:1hfg`, `ofb:2hfg`, `ofb:acar`, `ofb:asom`, `ofb:asot`, `ofb:atc`, `ofb:atfo`, `ofb:atg`, `ofb:atgc`, `ofb:aweh`, `ofb:btrc`, `ofb:btrc2`, `ofb:car1`, `ofb:cgg`, `ofb:coh`, `ofb:cor`, `ofb:corfh`, `ofb:cr`, `ofb:crfh`, `ofb:ctg`, `ofb:dcg`, `ofb:dchtft2`, `ofb:dchtft3`, `ofb:dchtft32`, `ofb:dnb`, `ofb:dnbfh`, `ofb:dnbsh`, `ofb:dw`, `ofb:etc`, `ofb:etcfh`, `ofb:fgm`, `ofb:fgs`, `ofb:fhatg`, `ofb:fhcar`, `ofb:fhg`, `ofb:fhhtg`, `ofb:fhoff`, `ofb:fi`, `ofb:frcor`, `ofb:fsg`, `ofb:fsgg`, `ofb:fts`, `ofb:gg2+`, `ofb:ggg`, `ofb:ggi`, `ofb:ggii`, `ofb:hcar`, `ofb:hsom`, `ofb:hsot`, `ofb:htc`, `ofb:htdc`, `ofb:htfo`, `ofb:htft`, `ofb:htftg`, `ofb:htfthcg`, `ofb:htg`, `ofb:htgc`, `ofb:hthc`, `ofb:hweh`, `ofb:hwmg`, `ofb:lts`, `ofb:mbc1`, `ofb:oe`, `ofb:or`, `ofb:owg`, `ofb:paaw`, `ofb:paho`, `ofb:pn`, `ofb:rc`, `ofb:sh`, `ofb:shatg`, `ofb:shdc`, `ofb:shg`, `ofb:shhtg`, `ofb:som`, `ofb:sot`, `ofb:sott`, `ofb:sw`, `ofb:t1g`, `ofb:tc`, `ofb:tcfh`, `ofb:tfo`, `ofb:tgra`, `ofb:tgrh`, `ofb:tof`, `ofb:tofa`, `ofb:tofh`, `ofb:toq`, `ofb:twfb`, `ofb:wma`, `ofb:wmh` |
| `mdshop` | `1`, `6`, `9`, `10`, `11`, `12`, `14`, `16`, `17`, `18`, `24`, `27`, `28`, `30`, `33`, `35`, `37`, `38`, `39`, `41`, `42`, `43`, `44`, `54`, `56`, `57`, `59`, `60`, `136`, `140`, `143`, `144`, `148`, `149`, `153`, `154`, `161`, `162`, `166`, `174`, `261`, `303`, `304`, `418`, `419`, `437`, `534`, `688`, `689`, `973`, `974`, `975`, `976`, `977`, `978`, `995`, `1064`, `1065`, `1066`, `1067`, `1112`, `1236`, `1237`, `1238`, `1239`, `1240`, `1241`, `1242`, `1243`, `1244`, `1245`, `1246`, `1247`, `1248`, `1249`, `1250`, `1251`, `1252`, `1685`, `1686`, `1687`, `1688`, `1690`, `1691` |
| `mozzartbet` | `5`, `7`, `8`, `9`, `16`, `19`, `20`, `26`, `128`, `129`, `131`, `132`, `139`, `140`, `141`, `142`, `143`, `153`, `154`, `179`, `297`, `*DALJE*`, `*KVALIFIKACIJE*`, `*PROLAZ*` |
| `premier_kladionica` | `1435`, `1440`, `*DAJE GOL*`, `*DVOZNAK*`, `*FINALE*`, `*GOL+*`, `*HENDIKEP*`, `*HT/FT*`, `*IGRAČ*`, `*IZMJENU*`, `*JEDANAESTERAC*`, `*KARTICE*`, `*KARTON*`, `*KLAĐENJE*POBJEDU*`, `*KOMBINACIJA*`, `*KORNER*`, `*KUTOVI*`, `*PAR/NEPAR*`, `*PENAL*`, `*POBJEDA*`, `*POL -*`, `*POL-*`, `*POL.*`, `*POL/*`, `*POLUVREM*`, `*POLUVRIJEME*`, `*POLUVRIJEME*KRAJ*`, `*PREKRŠ*`, `*PROLAZ*`, `*RASPON*`, `*REZULTAT*`, `*STRIJELAC*`, `*STRIJELCI*`, `*TIP + *`, `*TIP I *`, `*TOČAN*`, `*UDAR*`, `*ZALE*`, `BROJ GOLOVA *`, `KOJI TIM*`, `OBA TIMA DAJU 2 ILI*`, `POBJEDNIK OSTATKA*`, `PRVI *`, `PRVIH 10*`, `RAZDOBLJE *`, `RAZLIKA *`, `TIM S VIŠE*`, `TIM SA VIŠE*`, `TKO *`, `TOČAN REZULTAT`, `UTAKMICA I *`, `UTAKMICA/ZBROJ`, `VRIJEME POSTIZANJA*`, `X-TI GOL`, `ZADNJI GOL`, `ZBROJ GOLOVA I *`, `ZBROJ GOLOVA MANJI*`, `ZBROJ GOLOVA VEĆI*` |
| `sportplus` | `5`, `178`, `308`, `309`, `310`, `311`, `1285`, `*ADVANCE*`, `*DAJE GOL*`, `*DALJE*`, `*DVOZNAK*`, `*FINALE*`, `*GOL+*`, `*IGRAČ*`, `*IZMJENU*`, `*JEDANAESTERAC*`, `*KARTON*`, `*KORNER*`, `*KVALIFIKACIJE*`, `*PENAL*`, `*POBJEDA*`, `*POL -*`, `*POL-*`, `*POL.*`, `*POL/*`, `*POLUVREM*`, `*POLUVRIJEME*`, `*PREKRŠ*`, `*PROLAZ*`, `*QUALIF*`, `*STRIJELAC*`, `*TIP + *`, `*TIP I *`, `*UDAR*`, `*ZALE*`, `BROJ GOLOVA *`, `KOJI TIM*`, `PRVI *`, `PRVIH 10*`, `RAZDOBLJE *`, `RAZLIKA *`, `TIM S VIŠE*`, `TIM SA VIŠE*`, `TKO *`, `TOČAN REZULTAT`, `UTAKMICA I *`, `ZADNJI GOL`, `ZBROJ GOLOVA I *`, `ZBROJ GOLOVA MANJI*`, `ZBROJ GOLOVA VEĆI*` |
| `wwin` | `4`, `7`, `10`, `51`, `443`, `476` |
<!-- END GENERATED FROM bookmaker_markets.json -->

---

## Per-book field notes (hand-written)

Everything below this line is hand-written analysis of the live bookmaker
catalogs: which endpoint each book uses, how each feed encodes outcome labels and
thresholds, and why a market that looks like a match result must be refused. The
generator above never touches this section — edit it freely.

It deliberately contains **no ID-to-market tables**: those now live in the
generated table, which is machine-checked against the registry. What remains here
is the knowledge the registry cannot hold — feed shape, label vocabularies,
filtering rules and the history of past mapping mistakes.

## Live (In-Play) Feeds

The app supports two scan modes: `prematch` (future matches) and `live`
(in-play matches). Live feeds use their own market structures and their own ID
space, verified against the live APIs (2026-08-14). The live source IDs for each
book are in the generated table above; the operational details are here.

| Bookmaker | Live feed | Operational notes |
| --- | --- | --- |
| MDShop / Admiralbet | `getwebevents?isLive=true` | Different ID space from prematch. **Only the match total (`22`, threshold in `sbv`) is read.** The live "rest of match" 1X2 (`6`), BTTS (`995`) and double chance (`18`/`42`) are excluded since 2026-10-20: even at `sbv` 0-0 they disagreed with three or four independent books (a Thai FA Cup game priced 11.5 / 5.4 / 1.23 against 2.7 / 2.95 / 2.7 everywhere else) and produced a fake 19.8% double-chance surebet. They return only once checked against a live score. `59` ("Oba tima daju gol") looks like a full-match BTTS and is the first candidate. SRL simulated events skipped; dead sides (e.g. under 2.5 at 3-0) are dropped |
| Premier Kladionica | same `PrSync` JSON-RPC feed, rows named `LIVE - …` | Live mode reads only the `LIVE -`-prefixed blocks: `LIVE - UTAKMICA` (result and double chance), `LIVE - OBA TIMA DAJU GOL` (BTTS) and `LIVE - ZBROJ GOLOVA` (totals). Each has its own registry id since 2026-10-20; the live totals block is declared but still has no captured payload (see the Premier section) |
| MBet | `events_cached?live=true` | `finished` events and CLOSED markets skipped; the first-half totals key `lfb:tg1sth` is excluded |
| SportPlus | `/api/v1/live/offer` | Markets are keyed by name, not ID: `Pobjednik`, `Dvostruka Prilika`, `Oba daju gol` (outcomes `1(D)`/`2(N)`), `Zbroj golova X.5` (outcomes `1(M)`/`2(V)`). Matches with `betting: false` skipped; `ML/`-style team prefixes stripped |
| Mozzartbet | `betting/matches` with `date:"live"` | The feed also returns upcoming fixtures — only events whose `startTime` has passed are kept |
| WWIN | `sport-livecontent` REST | Same endpoint family as prematch, filtered by the live market-id group |
| Betole | same desk feed, `live: true` events | Same pick codes as prematch; SRL simulated events skipped |

The arbitrage engine keeps in-play groups (past kickoffs) in live mode; the
prematch mode still expires matches that started more than 15 minutes ago.

## WWIN

Platform: `sport-livecontent` REST API, read over plain HTTP since SR12-6
(2026-11-21; it used a Playwright session before).
Football sport id is `2`; events expose `brid` (Betradar id).

Each bet carries its numeric offer id in `idBt` and its outcome label in `t`:
`1`/`X`/`2` for the result, `1X`/`12`/`X2` for double chance, `Yes`/`No` for
BTTS, and `Over`/`Under` for totals. The totals threshold arrives in the bet's
`spec` field as `total=0,5` through `total=5,5` and is normalised before the
registry lookup, so all six half-goal lines resolve; a whole or quarter line
(`4,25`, `6,5`) is a different bet and is not mapped. A 1X2 offer is
accepted only with all three `1`/`X`/`2` sides; double chance needs at least two
valid legs.

The IDs below are excluded, and the reason each is excluded is audit knowledge the
generated table cannot hold — the table records *that* they are excluded, not
*what they are*:

- `idBt=7` — draw no bet.
- `idBt=10` — three-way handicap.
- `idBt=4` — half-time / full-time.
- `idBt=476` — "Prolaz", the advance market.
- `idBt=443` — Asian totals, including quarter lines such as `2.25` and `2.75`
  that have no representation in the supported Over/Under set.
- `idBt=51` — correct score.

`idBt=2` was previously listed here as excluded. It is not: in prematch the
parser reads it as `first_half_1x2`, an experimental market retained outside the
core registry, the same treatment `ofb:ht` gets at MBet.

Half goal totals are read in prematch only, outside the registry, at the
0.5/1.5/2.5 lines, one market per line: `idBt=446` is "1. pol. - zbir golova"
(`first_half_ou`) and `idBt=710` "2. pol. - zbir golova" (`second_half_ou`),
both with `Over`/`Under` outcomes and the line in `spec`. The names come from
the site's own `PrematchEvents/staticContent` markets table (2026-11-28). A line
needs exactly one bet with one `Over` and one `Under`; quarter and whole lines
(`0,75`, `1`, `1,25`) are skipped. `idBt=53` looks like a half total (an
unnamed 0.5/1.5/2.5 Over/Under) but is "1. pol. - zbir kartona", **first-half
cards**, and is never read.

The prematch `events` endpoint serves at most two bet ids per call, so the
scraper fetches the requested ids in pairs (`95,6`, then `3,11`, then `2,446`
for the first-half result and totals, then `710`) and merges by event id. Over
the 15 day windows that is 60 requests per prematch scan; the `710` group added
15 (operator-approved, 2026-11-28).

## Premier Kladionica

Platform: `PrSync` JSON-RPC (`svc-web.premier-kladionica.com/PrSync/PrSync.ashx`,
method 7). Positional response sections are indexed by:
`execRes, tipIgre, sport, grupaDog, setDog, dog, grupaTip, setTip, setTipVar,
setTipTip, not used, dogVar, dogTipK, pravila, dogLiveScore`.

Odds arrive via the delta sync (`dogadjajIDs` + `clientVer`) as `dogTipK` rows:
`[dogID, grupaTipID, setTipID, setTipVarID, setTipTipID, koef, naPon, ...]`.
Market names come from `setTip`, lines (e.g. `(-2,5+)`) from `setTipVar`, and
outcome codes (e.g. `1/X/2`, `da/ne`, `m/v`) from `setTipTip`. Football is
`grupaTipID=2`.

The feed's own vocabulary is richer than the registry keys, so the parser derives
a normalised source ID before looking anything up. Do not expect the feed to
contain `UTAKMICA_1X2`: the feed says `UTAKMICA`, and the outcome codes decide
which market it is — `1`/`X`/`2` for the result, `1X`/`X2`/`12` for double chance
from the same name. `OBA DAJU GOL` spells its outcomes `da`/`ne` or `o-da`/`o-ne`,
and `ZBROJ GOLOVA` spells them `m`/`v` with the line in `setTipVar` as
`(-1,5+)`/`(-2,5+)`/`(-3,5+)`. The live variants arrive as `LIVE - UTAKMICA`,
`LIVE - OBA TIMA DAJU GOL` and `LIVE - ZBROJ GOLOVA`, and are only used in live mode.
Since 2026-10-20 each has its own live registry id (`LIVE_UTAKMICA`,
`LIVE_UTAKMICA_DC`, `LIVE_OBA_DAJU_GOL`, `LIVE_ZBROJ_GOLOVA`). The live totals row
is **not yet proven against a captured payload** (the 2026-09-25 live capture has
no such block); its prices agreed with the other books on the 2026-10-19 live
scan. Re-capture it and run `scripts/price_check.py --live` before trusting it.

Two more prematch blocks are read as experimental families outside the
registry: `1. POLUVRIJEME` is the first-half result (`first_half_1x2`) and
`1. POLUVRIJEME - ZBROJ GOLOVA` (also spelled `ZBROJ GOLOVA 1. …`) the
first-half totals (`first_half_ou`, codes `1p-v`/`1p-m`), and
`2. POLUVRIJEME - ZBROJ GOLOVA` the second-half totals (`second_half_ou`, codes
`2p-v`/`2p-m`, 2026-11-28). Only the 0.5/1.5/2.5 lines are kept, one market
per line.

The remaining `setTip` names on the football tip group are excluded by name
pattern; see the excluded table above. They are the original Bosnian feed names,
so they are worth recognising on sight: `HENDIKEP` (handicap),
`KLAĐENJE NA POBJEDU` (draw-no-bet), `POLUVRIJEME / KRAJ` (half-time/full-time),
`TOČAN …` (exact score), `RASPON …` (goal range), `PAR/NEPAR` (odd/even),
`KUTOVI` (corners), `KARTICE` (cards), `STRIJELCI` (scorers), `KOMBINACIJA`
(combinations) and `NAČIN PROLAZA` (advance).

## MDShop

Platform: NSoft `getwebevents`, standard NSoft IDs in the bet's `betTypeId`
field, threshold in lowercase `sbv`. Outcome labels arrive as `1`/`X`/`2`,
`1X`/`12`/`X2`, `GG`/`NG` and a localised over/under pair that the parser
normalises before the registry lookup.

The one ID pair is shared by every Over/Under line, so the threshold in
`sbv` is part of the lookup key, not a separate market: all six half-goal lines
from 0.5 to 5.5 are mapped, and a whole or quarter line (`6.5`, `4.25`) has no
market and is not read. Advance/qualification, half-time, team totals,
DNB, handicap, correct-score and combination offers are excluded by ID; see the
excluded table above for the full list.

The half-period totals are read for football since 2026-11-28, outside the
registry (`scrapers.common.parse_nsoft_half_totals`, shared with Admiralbet):
`143` is the first-half total (outcome `473` over, `472` under) and `144` the
second-half total (`475` over, `474` under), line in `sbv`/`sBV`, 0.5/1.5/2.5
only. Outcomes are told apart by `betTypeOutcomeId`, never by label; a bet with
any other outcome id drops that line. `161`/`162` are team totals and stay
excluded.

## Admiralbet

Platform: NSoft `getwebevents`, but Admiralbet uses `sBV` (note the capital `B`,
unlike MDShop) and has a bookmaker-specific full-time result ID.

Football half totals (`143`/`144`) are read exactly as at MDShop; the two
books share one price source, so they never form two legs of one surebet.

Admiralbet live runs on the same NSoft feed as MDShop live, so it reads the same
live ids, including the match total `22` (declared since 2026-10-20; the
capture holds it at 3.5 only).

The live catalog confirmed `1639` is the real Admiralbet 1X2 offer. The old
`136 -> double_chance` mapping was incorrect and caused qualification odds to
pollute cross-market arbitrage. `136` is the two-way "Ide dalje"
advance/qualification market and is now excluded, which is why the full-time
result needed its own ID here.

## MBet

Platform: Alea `events_cached`. Football market metadata was also checked via
`/markets?platform=web&lang=ba&extended=true`.

Odds arrive as colon-separated keys. Prematch uses `o<sport>:<market>:<outcome>`,
so the registry key is the middle two segments — `ofb:fs` is `Konacan ishod` (the
full-time result), `ofb:dc` is `Dupla sansa`, and `ofb:gg` is BTTS. The prematch
totals market uses outcome codes rather than words: `ofb:tg:2+` with `ofb:tg:0-1`
for 1.5, `ofb:tg:3+` with `ofb:tg:0-2` for 2.5, `ofb:tg:4+` with `ofb:tg:0-3`
for 3.5, `ofb:tg:5+` with `ofb:tg:0-4` for 4.5 and `ofb:tg:6+` with `ofb:tg:0-5`
for 5.5. Only those ten sides are read, so any other `ofb:tg:*` key is silently
ignored and 0.5 is not priced at all. Live drops the `o` prefix and the sport
segment: the keys are `lfb:ft:1`, `lfb:dc:1X`, `lfb:bttsny:Yes`, and the totals
carry the direction and threshold in the side name — `lfb:tg:over|1.5`,
`lfb:tg:under|5.5`, and so on, where the `|` is a literal part of the key and not
a separator.

Eight prefixes are dispatched: `fs`, `dc`, `gg`, `tg`, `ht`, `hc`, `fhg` and
`shg`. `ofb:ht`, `ofb:fhg` and `ofb:shg` are **not** full-time markets; they are
parsed directly, outside the registry, in prematch only:

- `ofb:ht` with sides `1`/`X`/`2` becomes `first_half_1x2`.
- `ofb:fhg` (first-half goals) and `ofb:shg` (second-half goals) are goal
  ranges, read as half totals only where both sides are exact complements:
  `1+`/`0` is 0.5, `2+`/`0-1` is 1.5 and `3+`/`0-2` is 2.5 (`first_half_ou`,
  `second_half_ou`, 2026-11-28). A range such as `1-2` is never read. The
  prices agreed with NSoft's labelled `143`/`144` blocks on the same events.

`ofb:hc` is **not read at all** (SR10-5). The 2026-11-12 capture of 18 football
events shows it is a **three-way** handicap keyed `H1|<line>` / `HX|<line>` /
`H2|<line>`, where the key line is the home team's and `HX` is "home wins by
exactly the line". All 112 captured line groups carried `HX`; the three legs sum
to an overround (1.064–1.182) but `H1`+`H2` alone sum to 0.824–1.039, so reading
the pair as an Asian handicap invents an edge on 64 of 84 lines. The prefix stays
listed as known-and-unpriced so the mapping learner does not propose it. Pricing
it would need a three-way line market type; the operator declined new market
types on 2026-11-12, so it stays unpriced (SR10-8).

Two other prefixes look like the result market and are genuinely not mapped:
`ofb:fts` is first team to score (its labels can be `1`/`X`/`2`), and `ofb:fi` is
a baseball first-inning market that the football feed still carries. `ofb:sh` is
the second-half result. All three are in the registry's `_excluded` block, so
their unmapped-market diagnostic is suppressed on purpose.

## MaxBet

Platform: Singular sportsbook REST API
(`sportsbook.maxbet.ba/sportsbook/rest/v2/matches`), one request per mode and no
browser. Football is sport id `1`; prematch omits `status` and keeps only
`status: 1` events, live sends `status=Live` and keeps `status: 3`. Events whose
`eventType` is not `Match`, and `antepost` events, are skipped.

Only four odd types are requested (repeated as `ot`), so nothing else can reach
the parser: `1` = `Konačan ishod` (1X2, regular time; outcome ids
1001/1002/1003), `10` = `Dupla šansa` (10001/10002/10003), `27` = `GG - NG`
(27001/27002) and `17` = `Ukupno golova` (17001 over / 17002 under, with the
line in `specifiers.total`). Outcomes are keyed by `outcomeId`, and the label
text (`Više {total}` / `Manje {total}`) is only cross-checked against it.

Prematch also requests two half-total odd types in the same request
(2026-11-28, names from `/rest/v2/odd_types`): `62` = `Ukupno golova 1.
poluvrijeme` (62001 više / 62002 manje, `first_half_ou`) and `82` = `Ukupno
golova II poluvrijeme` (82001 / 82002, `second_half_ou`). They are parsed
outside the registry at 0.5/1.5/2.5, one market per line, and the outcome text
must start with `Ug 1P` / `Ug 2P` plus the matching side, or the line is
dropped. Live does not request them.

Totals are priced at the six half-goal lines 0.5-5.5 in both modes; the
0.5/4.5/5.5 rows were added from the 2026-11-04 measurement. A whole or quarter
line, like any other odd type, is a known id that is skipped rather than counted
as an unmapped market; an outcome whose `status` is not `0` is suspended and is
dropped like any inactive price.

## SportPlus

Platform: REST prematch offer. Football was found under `sportName=NOGOMET`.

The prematch feed is keyed by a numeric `id` field, and one id carries two
markets: the `NOGOMET` block (id `1`) is a combined full-time result and double
chance, accepted only when the complete label set is present. BTTS arrives as
`OBA TIMA DAJU GOL` (id `6`) with `Da`/`Ne` outcomes. The totals arrive twice
over: id `768` is a plain `ZBROJ GOLOVA 2,5` with `Vise`/`Manje` outcomes, and
ids `800`/`802` are the `RASPON GOLOVA` goal-range block whose `2+`/`01`,
`3+`/`02` and `4+`/`03` sides cover 1.5, 2.5 and 3.5. The parser keeps one
canonical market per `MarketType`, so a duplicate Over/Under 2.5 from the two
blocks is consolidated rather than emitted twice.

First-half totals (`first_half_ou`, 2026-11-28) come from two blocks, each
accepted only when both its id and its exact name match: id `298`
`ZBROJ GOLOVA 1. POL. 1.5` (`Više`/`Manje`) is the 1.5 line, and id `20`
`DA LI ĆE BITI GOL U 1.POL.` (`Da` = a goal in the first half, `Ne`) is the 0.5
line. Each is its own market. SportPlus publishes no second-half total.

`id=4` (`PRVO POLUVRIJEME`) and `id=25` (`AZIJSKI HENDIKEP`) are supported
experimental markets, parsed directly rather than through the registry — an
earlier version of this file wrongly listed them as excluded. Everything else on
this book that is not a result/DC/BTTS/total is excluded by id or name pattern:
`TKO DA PRVI GOL` (first team to score, id `5`), the `HENDIKEP` block (ids
`308`-`311`), `NAČIN PROLAZA` advance (id `1285`), `POLUVRIJEME ILI KRAJ`
(half-time-or-full-time, id `178`), plus scorers, exact scores, corners, cards
and period markets.

## Mozzartbet

Platform: the mozzart.ba portal API over plain HTTP since SR12-6 (2026-11-21;
`betOffer2` → `getAllGames` → `getBettingOdds`), synthesised into the
`betting/matches` wire shape the parser reads. Games are
identified by a numeric `id` with a short name: id `1` / `ki` is
`Konacan ishod`, id `2` / `ds` is `Dupla šansa`, id `3` / `ug` is
`Ukupno golova`, id `4` / `1pp` is `Prvo poluvreme` (a supported experimental
first-half result, parsed directly rather than through the registry) and
id `130` / `tgg` is `Oba tima daju gol`. The totals game names its sides by range
rather than by line — `2+` / `0-1` for 1.5, `3+` / `0-2` for 2.5, `4+` / `0-3`
for 3.5, `5+` / `0-4` for 4.5 and `6+` / `0-5` for 5.5 — so the parser matches on
the game's short name and resolves the line from the side names; a line whose
two legs are not both present is dropped. The combination outcomes inside the
BTTS game (`gg3+`, `gg4+`, …) are ignored, the `kmb` combination game (id `141`)
is excluded, as are games named `dalje`, `prolaz` or `kvalifikacije`.

Half totals (2026-11-28, prematch only) are the families `1ug` (game id `8`,
`Ukupno golova prvo poluvrijeme`, `first_half_ou`) and `2ug` (game id `9`,
`Ukupno golova drugo poluvrijeme`, `second_half_ou`). Their ranges are read as
exact complements only: `1+`/`0` is 0.5, `2+`/`0-1` is 1.5, `3+`/`0-2` is 2.5.
They are matched by exact short name **before** the full-time totals branch,
whose name test (`ukupno golova`) would otherwise read a first-half `2+` as a
full-time Over 1.5; any game whose name holds both `poluvrijeme` and `ukupno
golova` is kept out of the full-time branch. Both are `OPTIONAL_FAMILIES`: a
discovery probe that finds no half-time offer costs no extra probe and no scan
note.

## Betole

Betole is enabled. Its direct prematch feed is not NSoft `betTypeId` data; odds
are keyed by numeric pick codes in `esMatches[].odds`, and the result pick codes
carry the source labels `KI_1`/`KI_X`/`KI_2`. The scraper reads `kickOffTime` and
keeps `brMatchId` as a Betradar id. On 2026-11-03 it returned 1,239 timestamped
matches. The live feed and the `ttg_lang` market definitions were checked
directly.

The scraper uses `/restapi/offer/ba/sport/S/desk`, skips live/blocked events, and
paginates with the feed's `from` offset. Pick codes `4`/`5`/`6` are a supported
experimental first-half result rather than an excluded market, and the period and
combination codes (`10`-`18`, `284`-`286`, `295`-`296`) are not mapped and are
declared excluded in the registry, so they stay out of the unmapped diagnostic. The
`IDE DALJE` advance/qualification pair is `335`/`336`. Synthetic tests also
cover the legacy reference resolver and the verified pick-code mappings.

Note that the registry declares more pick codes per market than the desk parser
reads: alongside Betole's own codes the rows also carry the NSoft catalogue ids
for the same families (`135` for 1X2, `152`/`2` for double chance, `151`/`130`
for BTTS, `137`/`138`/`3` for the three lowest totals), left over from the
ExeFeed/NSoft `bets[]` fallback that the full-offer rewrite of 2026-11-08 no
longer uses. Those extra codes are harmless supersets but they are not
exercised, so treat the Betole row of the generated table as the declared union
rather than a description of what Betole currently parses.
