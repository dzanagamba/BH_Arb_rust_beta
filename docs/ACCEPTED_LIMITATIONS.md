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

## Retired: live coverage of Mozzartbet, Formula and EVLBet

The 2026-11-12 (SR8-1) and 2026-11-28 entries for books without live
coverage became moot when live (in-play) mode was removed from the whole app
(2026-12-06 refusal; code removed 2026-12-11, operator-approved F1). There is
no live scan, so no `live_coverage` declaration remains. The entries are in git
history (`git show 9502124:docs/ACCEPTED_LIMITATIONS.md`); the evidence stays in
`docs/evidence/2026-11-11-sr8-1-live.md`.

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
