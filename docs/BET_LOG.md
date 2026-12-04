# Bet log, bankroll and CLV (P3-2)

The scanner **never places a bet**. This is a manual record of what the operator
says was actually accepted, used to measure whether the edges are real.

## Logging

The slip has **Log bet**. It posts the current plan to `POST /api/bets`:
surebet id, feed, match, market, investment and one leg per bookmaker with
planned odds/stake and accepted odds/stake. The accepted fields are what P/L
uses; a partial stake or a missing leg is representable. The payload also carries
the stable `event_key`, `kickoff`, league, sport and each leg's exact source
market (`market_type`, `line`, `settlement`, `period`), so a later scan can
capture a closing line without guessing which bet it belongs to. The server
fills those fields from the cached surebet when an older client omits them.

| Endpoint | Purpose |
|---|---|
| `POST /api/bets` | Create an open bet from the slip (API key required). |
| `GET /api/bets?days=30` | Open and settled bets in the window. |
| `POST /api/bets/{id}/settle` | One `won`/`half_won`/`half_lost`/`lost`/`void` per leg; computes staked, payout and profit. |
| `POST /api/bets/{id}/cancel` | Mark an open bet `cancelled` (409 otherwise); it stays in the log and the CSV but is in no total. |
| `POST /api/bets/{id}/reopen` | Clear a settled or cancelled bet's results and profit (409 on an open one) so it can be settled again. |
| `POST /api/bets/{id}/closing` | Record closing odds per leg for CLV without settling. |
| `GET /api/bets/summary?days=30` | Bankroll, ROI, CLV and explicit denominators. |
| `GET /api/bets/export.csv` | CSV round-trip of the leg rows. |
| `GET /api/balances`, `PUT /api/balances/{book}` | The balances you typed in ("Balances you type in" below). |

## P/L

- A `won` leg pays `accepted_stake × accepted_odds`.
- A `half_won` leg (a quarter line that split) pays `accepted_stake ×
  accepted_odds / 2 + accepted_stake / 2` — e.g. 100 @ 1.90 → **145.00**, profit
  +45.00.
- A `half_lost` leg pays `accepted_stake / 2` — 100 @ 1.90 → **50.00**, profit
  −50.00.
- A `lost` leg pays 0.
- A `void` leg returns its accepted stake.
- One helper, `engine.pricing_invariant.leg_payout(result, stake, odds)`, is the
  only place these formulas live (M10-10); the same shapes are what
  `outcome_returns` uses for a quarter line.
- The bet stays `open` until every leg has a result; a partial settlement never
  reports a profit.
- `profit = payout - staked`; `roi = profit / settled stake`.
- `bankroll = bankroll_start + profit` (`BANKROLL_START = 1000.0` in
  `server/bets.py`; a constant, not an `.env` setting).

### Accepted odds and stake are a pair

The accepted fields are what P/L uses, so their zero has one meaning: the leg
was **not placed**. `accepted_odds: 0` and `accepted_stake: 0` together are that
sentinel — a rejected leg, or a stake the book did not take. `null` means "not
typed" and falls back to the planned odds or stake.

A **positive** accepted stake with `accepted_odds: 0` is an impossible claim: a
stake cannot be accepted at a price that does not exist. `POST /api/bets`
refuses it with `422` and writes no row, because the old leniency silently
treated it as not placed and dropped the operator's money from P/L without a
warning. The guard is create-time only: a row already stored with that pair still
settles as not placed, and nothing is rewritten. A zero accepted stake with a
real price stays accepted — the price is known, no money is at stake.

## Correcting the log

A bet logged by mistake — the wrong slip, a double click, a leg the book
refused — is **cancelled** (`POST /api/bets/{id}/cancel`, or **Cancel bet** on
the Bets tab). A leg settled with the wrong result is fixed by **reopening**
the bet (`POST /api/bets/{id}/reopen`, or **Reopen**): its results and profit
are cleared and it is `open` again, so you settle it with the right results.
Nothing is ever deleted:

- A cancelled bet keeps its legs and stamps, stays in the list and the CSV
  with status `cancelled`, but is in no total: not in staked, profit, ROI,
  bankroll or CLV, and the closing-line capture no longer offers it.
- Reopen is allowed on a settled **or** a cancelled bet. Every closing price
  already captured is kept, and each reopen is stamped in the payload
  (`reopened_at`), so correcting a result does not lose the CLV record.
- `cancel` is refused (409) on anything but an open bet; `reopen` is refused
  (409) on an open one. Both need the API key like every write route.
- The summary reports `cancelled_bets` beside `bets` and `settled_bets`;
  `bets` counts the rows that are not cancelled.

## Balances you type in (M12-5)

Which surebets can be placed is decided by where your money sits, and the
scanner can never read an account (Rejected table). A balance is therefore a
number **you** type and keep true:

- The Bets tab's "Open stake per bookmaker" table has a **Balance** column
  with one input per book. Type an amount and the change is saved through
  `PUT /api/balances/{book}` (API key required, `0 … 1 000 000`, stored
  rounded to 2 decimals). Clear the input to stop tracking that book. Once
  any balance exists, every configured book gets a row.
- The **Free** column is `balance − open stake` (`—` for an untracked book).
  The table shows when there is an open stake **or** a balance.
- The slip warns — advisory, nothing is blocked — when an unplaced leg needs
  more than is free at a book you track, and **Fit to book limits** then uses
  the smaller of the advisory limit and the free balance. A book without a
  typed-in balance never warns: it makes no claim about your money.
- **No program path ever changes a balance.** Log bet and settle write the
  bet log only. Balances live in `cache/book_balances.json`
  (`GET /api/balances` reads them) and are restored on restart.

## CLV

`clv = accepted_odds / closing_odds - 1`, weighted by accepted stake, over legs
whose closing price was recorded. It is `null` when no such leg exists. The
summary states the denominator (`clv_legs`) and does not mix open and settled
bets for ROI.

### Automatic closing capture (N0-4)

Every scan captures the latest pre-kickoff price for each open bet's legs from
the same verified groups it prices. Matching is exact:

* the event must match the bet's stable `event_key` (or, for older bets, the
  canonical teams and kickoff);
* the bookmaker must still be in the scan and not quarantined;
* the market type, settlement, line and outcome label must match the leg's exact
  source market;
* a market refused by the frozen-price rule (N0-2) is not used.

The closing record freezes at kickoff (or `CLOSING_CAPTURE_CUTOFF_MINUTES` before
it). A scan never writes a price after that point, never overwrites a manual
entry, and never touches a settled bet. A missing or mismatched price leaves
`closing_odds` null and records a `closing_reason` such as `no_kickoff`,
`after_kickoff`, `event_not_in_scan`, `book_not_in_scan`, `book_quarantined`,
`market_not_offered`, `settlement_mismatch`, `line_mismatch`,
`outcome_not_offered` or `stale_price`.

Each leg carries `closing_source` (`scan` or `manual`) and
`closing_captured_at`. `POST /api/bets/{id}/closing` is still the manual
override and is labelled `manual`; a later scan leaves it alone.
`GET /api/bets/summary` reports `closing_legs`, `closing_sources`,
`closing_capture` (legs total / with closing / missing, by source and reason)
and the last scan's `last_capture` counts. The bet-log line in Settings →
Diagnostics shows the same numerator and denominator.

## Storage

Rows live in the P3-1 `cache/bh_arb.sqlite3` (`bets` table, one JSON payload plus
status/profit). The typed-in balances are a separate JSON store,
`cache/book_balances.json` (M12-5) — the bet store and the balance store never
write each other. The same backup/restore and rollback rules in `docs/STORAGE.md`
apply.

## Tests

`tests/test_bet_log.py` covers create/list, accepted-stake settlement, missing
legs, voids, CSV and the slip/API wiring. `tests/test_clv.py` covers weighted
CLV, bankroll, ROI and the denominators. `tests/test_auto_clv.py` covers
pre-kickoff capture, missing/mismatched prices, wrong settlement and line, a
missing book, a missing kickoff, the post-kickoff freeze, settled bets, manual
override and the summary sources. `tests/test_book_balances.py` covers the
balance routes and store; `tests/test_frontend_balances.py` covers the table,
the slip warning and that no bet path writes a balance.
