# Operator guide

How to run one betting session with BH_Arb. Everything here is manual: the
program reads odds and shows you surebets, and **you** open each bookmaker and
type every stake. Nothing is placed for you.

## Start and stop

- Linux and macOS: run `./start.sh` in the project folder.
- Windows: double-click `Start Surebet.bat`.
- Either launcher starts the server and opens <http://localhost:8000>.
- Stop it with **Ctrl+C** in the terminal that is running the launcher, or from
  the dashboard: Settings → Server → **Stop server**.
- The dashboard shows its version under Settings → Server.

## Scan

- **Scan now** reads the books you have turned on. On 2026-11-21 a prematch
  scan of nine books took about 45–75 seconds; on 2026-11-28 a scan of all
  eleven took 98.1 seconds on the Python pipeline, and the same scan shape
  took about 65 seconds with the Rust core built (measured 2026-12-04).
  Without the built binary the scan quietly uses the Python pipeline.
  **Live** (the switch beside **Upcoming** at the
  top) is a separate feed and faster (about 10–15 seconds on 2026-11-21).
- Live reads 8 of the 11 books: Mozzartbet, Formula and EVLBet are not read
  live and are skipped (accepted limitations, `docs/ACCEPTED_LIMITATIONS.md`).
- The dashboard only prices match groups the certainty gate could prove are the
  same match (`README_FULL.md` → "Match & mapping certainty").
- Prices age. When the last scan is older than the odds TTL, the freshness
  banner says so and the prices are historical: re-check before you use a slip.

## Read a surebet

- The row shows the profit percentage, the market, the kickoff, one pill per
  leg (book, pick, odds) and `Match links: N/M` — how many legs have a link
  that opens the match or a filled ticket.
- Open a row to get the slip: the total stake, the legs **in the order to place
  them**, and for each leg the bookmaker, pick, odds, the stake to type and the
  kind of link (ticket, match page, search or competition).
- The **Evidence** tab shows every book's last-scan price for any verified
  event (open a group): one board per market, the best price per outcome
  marked, frozen and not-priced rows labelled. It is what the scan read —
  not re-checked, and not a list of surebets.

The summary strip (hover a tile for the same text):

- **Best edge** — The highest profit among the surebets shown, before stakes are rounded.
- **Surebets** — Surebets at or above your minimum profit. Only matches proven to be the same event at every book are priced.
- **Crossing rate** — Share of the priced markets where the best odds across books add up to a profit. Well under 1 % is normal.
- **Matches scanned** — Listings read from all books in the last scan, and how many matches were proven to be the same event at two or more books.
- **Surebets last** — Surebet prices that cross often close again within minutes. Median and 90th percentile of how long a crossing stayed open, measured between scans; one seen by a single scan counts 0s.
- **Last scan** — When these odds were read and how long the oldest price stays inside the freshness limit; after that the list is historical. The next server scan is an estimate: the last scan plus the server interval (a manual scan does not move it, and with no kickoff near the server may wait longer).

## Before you place

- Press **Re-check odds** on every slip, every time. It re-reads the books and
  re-prices the exact outcomes the slip was built on.
- The banner then says one of: **Still a surebet** (with the new profit),
  **Was a surebet** (the check is older than the freshness window — re-check
  again), **Gone** (the prices moved, do not place) or **Could not confirm**
  (a book could not be read; treat it as gone).
- A kickoff warning appears when the match has started (a prematch price is
  then closed or has changed) or starts within ten minutes.
- **Check links** opens each leg's link once so you can see whether it really
  reaches the match or a filled ticket.

## Place by hand

Place the legs top to bottom. The first has the longest odds — the price most
likely to move or be limited.

**Fill ticket** on a prematch leg opens the bookmaker's page with that pick and
copies a leg code. There, click the **BH_Arb fill** bookmark (drag it to the
bookmarks bar once from Settings → **Ticket filler**): it puts the pick on the
slip, types the stake and says whether it filled, the odds changed, or you must
place by hand. **Fill pick** means the book takes only the pick (Formula):
type the stake yourself. It never presses the book's place button, and live
legs get no filler (`docs/DESTINATIONS.md` → "Ticket filler").

On the bookmaker site, check the odds still match before you confirm. If they
dropped, or the book accepted only part of the stake, type what you actually
got into **Odds taken** and **Stake accepted**, then press **Mark placed**: the
remaining stakes are re-planned around the amount the book really took.

If a later leg is gone or the profit turns red, stop. Either hedge the placed
leg at the best price you can find or accept the single bet — do not chase.

## Log and settle

- **Log bet** records the slip in the bet log (`docs/BET_LOG.md` is the API
  reference). Nothing is sent to a bookmaker.
- The **Bets** tab lists what you logged: the window picker sets the period,
  the summary strip shows bets settled, staked, profit, ROI, bankroll and CLV,
  and the open-stake table shows what is still tied up at each book (advisory
  only).
- Type each book's **balance** into that table's Balance column. The scanner
  never reads an account and never changes what you type; the slip warns when
  a leg needs more than is free at a book you track, and **Fit to book
  limits** respects it. Clear the input to stop tracking a book
  (`docs/BET_LOG.md` → "Balances you type in").
- Settle each leg with its result (won / half won / half lost / lost / void)
  and press **Settle bet**; the profit appears in the list and the summary.
- Logged the wrong slip, or settled a leg with the wrong result? **Cancel bet**
  takes an open bet out of every total (it stays in the log as cancelled), and
  **Reopen** clears a settled bet's results so you can settle it again.
  Nothing is deleted (`docs/BET_LOG.md` → "Correcting the log").
- **Export CSV** downloads the legs for the chosen window.

## When something looks wrong

- **No surebets.** The empty panel says why (no scan yet, no verified groups,
  no market above the floor, …); the counts behind it are in Diagnostics.
- **A book is missing.** Diagnostics → **Book health** shows each book's state
  and the reason the server recorded. In Live, Mozzartbet, Formula and EVLBet
  are always skipped (see "Scan").
- **Check links or a link sweep cannot start a browser** (Playwright reports
  "Executable doesn't exist"). Run `.venv/bin/python -m playwright install
  chromium` as the user that starts the server, or set
  `PLAYWRIGHT_BROWSERS_PATH` in `.env` to the existing install. `start.sh`
  prints a note when Chromium cannot start. Scans do not use a browser, so
  this never takes a book out of a scan.
- **A book is quarantined.** The feed-integrity strip above the tabs says why.
  After an unhealthy scan a book needs three clean scans before it is priced
  again (a "missing markets" warning alone still counts; an outlier warning
  restarts the count); **Lift recovery** ends that wait by hand (from the
  next scan).
- **The scanner stopped.** The terminal that runs the launcher prints the
  server's log; the dashboard's stop screen says how to start it again.
- **A known gap.** `docs/ACCEPTED_LIMITATIONS.md` lists what the operator
  decided not to cover.

## What the program never does

- It never logs in to a bookmaker.
- It never places a bet.
- It never moves money.
- Every stake on this screen is one you type yourself.
