# SR10-5 — MBet football `ofb:hc` is a three-way handicap (2026-11-12)

Row: SR10-5. One authorised read of MBet's public offer; no scan, no login, no
ticket.

## Capture

```
url    https://api.mbet.ba/events_cached?live=false&offer_plan=true&fields=all
       &lang=ba&limit=100&offset=0&start=2026-11-12T13:07:00.000Z
       &end=2026-11-26T13:07:00.000Z&orderBy=startTimeAsc
status 200, 4,606,505 bytes, 100 events, 18 unfinished football
```

`scripts/capture_market_fixtures.py --books mbet` re-captured
`tests/fixtures/markets/mbet_{prematch,live}.json` from the same endpoint on the
same day. The prematch fixture keeps one complete `ofb:hc` line group
(`H1|1.0` 1.51, `HX|1.0` 4.33, `H2|1.0` 4.33 — the most balanced line) and
records `unpriced_families: {ofb:hc: ...}`. It contributes no
`expected_markets` row: the scanner does not price it.

## What the keys are

Every football handicap line appears as three keys sharing one line value:

```
ofb:hc:H1|-1.0  4.33     ofb:hc:H1|1.0  1.51
ofb:hc:HX|-1.0  4.33     ofb:hc:HX|1.0  4.33
ofb:hc:H2|-1.0  1.50     ofb:hc:H2|1.0  4.33
```

`H1` is the home side, `H2` the away side, `HX` the draw **at the line**. The
key line is the home team's: at `|-1.0` home −1 pays 4.33 (the weak side), at
`|1.0` home +1 pays 1.51 (the strong side). `HX` exists at every group, so a
line has three outcomes and no "push" case — the case a two-way Asian handicap
would call a push is `HX` here.

## Measured over the 18 events

| reading | implied sum | median | lines under 1.00 |
|---|---:|---:|---:|
| `H1` + `H2` (the old two-way parse) | 0.824 – 1.039 | 0.955 | **64 / 84** |
| `H1` + `HX` + `H2` (the real market) | 1.064 – 1.182 | 1.127 | 0 / 84 |

Measured commands:

```python
# every hc line group, H1/HX/H2 only, ACTIVE odds above 1.01
2way = 1/H1 + 1/H2 ; 3way = 2way + 1/HX
min/median/max 2way = 0.824 / 0.955 / 1.039 ; under 1.00: 64 of 84
min/median/max 3way = 1.064 / 1.127 / 1.182 ; under 1.00: 0 of 84
groups with HX present: 112 of 112
```

A 0.9 implied sum inside one book is not an arbitrage; it is a three-outcome
market read as two. Reported as one, MBet's `1 -1` at 4.33 prices against
another book's `2 +1`, and the pair loses with no cover when the home side wins
by exactly the line (that margin is `HX`).

## The old parser's two defects

1. **Sign guessed from the prices.** `home_line = -line if home_odd < away_odd
   else line` is a coin flip on a balanced line, and it disagrees with the key
   on every group whose two prices straddle 2.00.
2. **Duplicate labels.** The offer carries both signs of each line. For
   `H1|1.0` (1.51) the rule produced `1 -1` at 1.51 in the same market as the
   real `1 -1` at 4.33, so one market held two prices for one label.

## Fix

`scrapers/mbet.py` no longer reads `ofb:hc` on football at all: the family is
dropped instead of being re-signed, because the two-way reading would still be
the wrong market. The prefix stays in the dispatched set as known-and-unpriced
so the mapping learner does not propose it. The sport path
(`H1|line` / `H2|line`, e.g. basketball `obb:hc:H1|-6.5` / `H2|6.5`) is
unchanged — those keys really are signed per side.

Coverage is lost rather than mis-stated; pricing the three-way market needs a
three-way line `MarketType` (**SR10-8**, gated on an operator decision).

## Reproduce

```bash
python scripts/capture_market_fixtures.py --books mbet
python -m pytest tests/test_mbet_three_way_handicap.py -q
```
