# 2026-12-11: MaxBet full-time goal totals

Why this was captured: the operator's cached prematch scan held only 35 MaxBet
`over_under_2_5` rows for 705 MaxBet matches, while the half totals (62/82)
arrived for most events and other books had about 700.

**Operator approval (2026-12-11):** exactly one `GET /sportsbook/rest/v2/odd_types`
and one prematch `matches` call with the full-time total-goals odd type it
turned up added to the adapter's request, with the adapter's headers. No
other new requests were sent.

## Requests sent

1. `GET https://sportsbook.maxbet.ba/sportsbook/rest/v2/odd_types` → 200
   (3,869 odd types). `odd_types.json.gz` holds the whole entries for 17,
   501, 62, 82, 1324, 2371 and 3798.
2. `GET …/rest/v2/matches?sportId=1&ot=1&ot=10&ot=27&ot=17&ot=501&ot=62&ot=82&ln=cnr`
   → 200. `matches_ot501.json.gz` holds the coverage counts and four sample
   events (17 and 501; 17 only; 501 only; neither), trimmed to their 17/501
   blocks.

Before the approval, one read of the adapter's own unchanged request
(`ot=1,10,27,17,62,82`) was taken to measure the gap. It is not kept; its
counts are below.

## Findings

- **17 "Total" is the only full-time football over/under in the catalogue.**
  It maps to Betradar 18 and `F|TOTAL_GOALS` (outcomes 17001/17002, specifier
  `total`). The other total-goals types are team totals (18/19), halves
  (62/82), extra time (1059), Asian totals (1519/1520), period/quarter types
  of other sports (413, 2374), and the "without OT" totals of other sports
  (1324 `WP|`/`BS|`, 2371 `H|`/`IH|`).
- **The feed sends 17 for few events.** 38 of 740 events, in 252 blocks
  (lines 0.5 to 6.5): Italy Serie C groups, the Bosnia & Herzegovina top
  league, two women's leagues. The adapter already requests it and parses
  every open pair at a registered line.
- **501 "Ukupno golova-Rasponi" / "Multigolovi"** (Betradar 548,
  `F|TOTAL_GOALS_SPREAD`) is in 49 events. Its outcomes are overlapping
  ranges (`ug 1-2`, `ug 1-3`, … `ug 7+`, `bez golova`), with no `0-2`/`3+`
  complement. It is not an over/under and is not provably the same market as
  17, so it is **not mapped**.
- 3798 "Ukupno golova 90'" has no feed mapping and no outcome names in the
  catalogue; it was not requested.

Conclusion: MaxBet's short full-time totals come from the feed, not from the
parser. No mapping was added.

## Counts (parser unchanged)

| Read | Events | Matches | `over_under_2_5` |
|---|---|---|---|
| adapter request (`ot=1,10,27,17,62,82`) | 740 | 718 | 35 |
| probe (`ot` + 501) | 740 | 718 | 35 |

## Side finding: `updateDate`

Outcomes carry `updateDate` as a millisecond epoch string
(`"1796972749000"`) next to `providerTimestamp`
(`"2026-12-11T07:05:41.000+0000"`). `parse_dt` could not read the epoch
string. It returned `None` and logged "Dropping a listing: unreadable
kickoff", but no listing was dropped. `scrapers/maxbet.py` now leaves an
all-digit `updateDate` as `None` without that call.

Reading these times would arm the stale-price `source_timestamp_stale` rule
for MaxBet, so that is left to the operator.
