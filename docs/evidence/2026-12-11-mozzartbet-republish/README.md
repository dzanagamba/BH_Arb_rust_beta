# 2026-12-11: Mozzartbet fixtures listed under two event ids (A5)

Why: the operator's cached prematch scan of 2026-12-11 05:23 UTC
(`cache/last_scan.json`) held 708 Mozzartbet listings, of which 99 fixtures
appeared twice: same teams, same kickoff, same league, two event ids. The
SR11-11 collapse only folded copies with identical odds, so both copies were
published and the matcher kept the lower id by sort order.

## What the cached scan shows (05:23 UTC)

- 99 pairs. In every pair one id is old (10172556 – 10179073) and one is new
  (10179156 – 10180554); the gap inside a pair is 1,383 – 7,096 (median 2,705).
- 0 of 99 pairs have identical prices. Examples: Villareal – Rayo Vallecano
  1X2 1.62 / 4.4 / 4.7 (old 10172616) against 1.65 / 4.3 / 4.6
  (new 10179515); Real Madrid – Osasuna 1X2 1 at 1.13 (old) vs 1.12 (new).
- League, URL and market set are the same within a pair (the earlier A5
  investigation). The cache does not keep `mainMatch` / `specialType`.

## What a later read shows

One read with the adapter's own requests (the 23 requests a scan sends,
no new URL), later the same day:

- 681 list rows, 681 distinct ids, 0 fixtures under two ids.
- Of the 99 cached pairs: the new id is still listed for 93, the old id for
  0 (the other 6 were no longer listed at all).
- Every row has `mainMatch: "YES"` and `specialType: 0`; `matchNumber` is
  unique per row.

## Conclusion and change

The book re-lists a fixture under a fresh, higher id and keeps the old copy
for a few hours before retiring it. The old copy's prices are the ones about
to disappear. `scrapers/mozzartbet.collapse_republished` now keeps the
highest event id of two main listings (`mainMatch == "YES"`,
`specialType == 0`) with the same teams, kickoff and competition id, whatever
their odds, and the scan note says how many older copies were left out. A
listing that is not a main listing, or lacks any of those fields, is never
collapsed. Raw payloads were not kept (the finding needs only the ids and
counts above).
