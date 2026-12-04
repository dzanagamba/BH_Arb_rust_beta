# Accepted limitations

An accepted limitation is a known gap the operator has decided **not** to close
today. It is written here once, dated, with the measurement that justifies it
and the code that carries it, so no later reader mistakes the gap for a bug, and
no later contributor quietly closes it without the operator.

Accepting a limitation never waives a trust invariant. The certainty gate,
market identity, settlement rules and fail-closed scraper behaviour stay exactly
as they are: a limitation can only remove a source or a route, never add a
group, a price or a claim.

## Rules

1. Each entry names its roadmap row, the operator words, the date and the
   evidence. "Not covered" means not covered — never "probably fine".
2. If the code encodes it, a test pins the encoding and fails when the
   declaration and this file disagree.
3. Revisit it when the evidence changes (the book starts serving the mode, or
   the operator buys or builds the transport). Removing an accepted limitation
   needs an operator instruction, like adding one.

## 2026-11-12 — Live Mozzartbet is not covered (SR8-1)

Operator: "Accept a written limitation — 'live Mozzartbet is not covered' — and
make that official."

**Why.** Mozzartbet's live desk is served over Socket.IO (`wss://…?EIO=3`,
`livematches`, `sr_live_<sport>` and `streamPbpList` frames). The HTTP path the
adapter uses (`POST /betting/matches` with `date:"live"`) answers with 14 items,
all of them future fixtures, and six other HTTP candidates in the page session
carried no in-play item either. (Since SR12-6, 2026-11-21, the adapter reads
the `www.mozzart.ba` portal API instead and has no live path: a live call
raises `skipped` without a request. The limitation is unchanged.) Reading it
would mean a Socket.IO snapshot collector with captured frames, strict schemas
and fail-closed behaviour — a transport of its own scope. Evidence:
[`docs/evidence/2026-11-11-sr8-1-live.md`](evidence/2026-11-11-sr8-1-live.md);
transport measurements in [`docs/PUSH_FEEDS.md`](PUSH_FEEDS.md).

**Official state.**

- `config/bookmakers.py` declares `live_coverage=False` for `mozzartbet`.
- A live scan **skips** the book: no request is sent, its scan-cost row is
  `skipped` with the note `live not covered (accepted limitation)`, and
  the dashboard shows the same note instead of the old
  `Mozzartbet: returned no matches` failure.
- Prematch is unaffected — Mozzartbet remains a full prematch source, and the
  live skip costs nothing there.
- Live coverage on 2026-11-12 was **8 of the 9 enabled books**; the ninth was
  Mozzartbet. Betole live, the other half of SR8-1, was fixed on 2026-11-11.
  (Formula and EVLBet, added 2026-11-28, are the second and third books
  without live; see below.)
- No trust change: a skipped source cannot add a group, a leg or a price.

**What would reverse it.** A Socket.IO collector with captured frames, a strict
wire schema and fail-closed gaps, approved by the operator as its own row. It
would set `live_coverage=True` again and delete this entry.

## 2026-11-28 — Live Formula is not covered

Operator, 2026-11-28, when Formula.ba was onboarded: "for now just look into
their prematch football offers."

**Why.** Only Formula's football prematch offer was captured
(`docs/evidence/2026-11-28-formula-evlbet-capture/`). Its live offer has not
been looked at, and the page's push channel is Socket.IO
(`sports-sm-distribution-socket…/socket.io/?EIO=3`), so live is not assumed to
be readable over the same HTTP list.

**Official state.**

- `config/bookmakers.py` declares `live_coverage=False` for `formula`, and the
  registry has no live rows for it.
- A live scan skips the book with the same `live not covered (accepted
  limitation)` note as Mozzartbet; no request is sent.
- Live coverage is **8 of the 10 enabled books** (not Mozzartbet or Formula).
  (EVLBet, re-added the same day, made it 8 of 11; see below.)
- No trust change: a skipped source cannot add a group, a leg or a price.

**What would reverse it.** A captured live payload, registry live rows and the
adapter's live path, on an operator instruction; that sets
`live_coverage=True` and deletes this entry.

## 2026-11-28 — Live EVLBet is not covered

Operator, 2026-11-28: EVLBet is re-added as its own book, football prematch
only, the same scope as Formula.

**Why.** Only EVLBet's football prematch offer (SportsOfferApi v3) was
captured (`docs/evidence/2026-11-28-formula-evlbet-capture/`); its live offer
has not been looked at.

**Official state.**

- `config/bookmakers.py` declares `live_coverage=False` for `evlbet`, and the
  registry has no live rows for it.
- A live scan skips the book with the `live not covered (accepted
  limitation)` note; no request is sent.
- Live coverage is **8 of the 11 enabled books** (not Mozzartbet, Formula or
  EVLBet).
- No trust change: a skipped source cannot add a group, a leg or a price.

**What would reverse it.** A captured live payload, registry live rows and the
adapter's live path, on an operator instruction; that sets
`live_coverage=True` and deletes this entry.

## 2026-11-12 — MBet's football three-way handicap is not priced (SR10-8)

Operator: "SR10-8 do not add any new market types."

**Why.** MBet's football `ofb:hc` is a three-way handicap keyed by the home
line (`H1|<line>` / `HX|<line>` / `H2|<line>`); all 112 captured line groups
carried `HX`. Reading `H1`+`H2` as a two-way Asian line sums to 0.824–1.039 on
64 of 84 lines, so it invents an edge where the home side wins by exactly the
line. Pricing it correctly needs a `MarketType` for a three-way *line* market
(`1 -1` / `X -1` / `2 +1`) and a gate rule that never pairs it with a two-way
line — a new market type plus a change to what may pair with what. The operator
keeps the market set fixed. Evidence:
[`docs/evidence/2026-11-12-sr10-5-mbet-handicap.md`](evidence/2026-11-12-sr10-5-mbet-handicap.md).

**Official state.**

- No new `MarketType` was added; the market enum is unchanged.
- The family is not read at all: `hc` stays a known-and-unpriced prefix, so the
  mapping learner cannot re-propose it and the two-way misreading cannot return.
- The fixture's `unpriced_families` note and the hand-written `ofb:hc` note in
  `MARKET_MAPPING.md` say "declined", not "pending".
- The coverage stays lost by decision: 112 line groups over 18 football events on
  the 2026-11-12 capture.
- No trust change: dropping a market can only remove listings, never add a group,
  a leg or a price.

**What would reverse it.** An operator instruction to add a three-way line market
type, with the work in SR10-8 (line-embedded labels, the gate rule, registry
rows, the team-swap flip) and captured groups from the other books first.
