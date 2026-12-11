# Book adapter contract

A new bookmaker is a scraper module plus a data adapter. It must not require a
hand-written edit to `config/team_mappings.json`, `config/league_mappings.json`
or `config/team_alias_allowlist.json`; its **market** rows are added to
`config/bookmaker_markets.json` from a captured payload (see "Markets" below).

## What an adapter emits

1. A `Match` skeleton: `bookmaker`, `sport` (a hard identity gate; the default
   is `football`), the book's own `home_team` / `away_team` spelling,
   `league`, `kickoff` (naive UTC), `event_id`, `url`, and
   any `betradar_id` the feed carries.
2. One `Market` per market the book publishes, with the book's own prices and
   the source ids its registry row names. A total's line is part of its
   market type and labels (`Market` has no line field), and `settlement` /
   `period` default to full time:

```python
Market(
    market_type=MarketType.OVER_UNDER_2_5,
    odds=[OddsValue(label="Over 2.5", value=1.95), OddsValue(label="Under 2.5", value=1.90)],
    source_id="456",
)
```

Keep the source ids in `config/bookmaker_markets.json` and read them through
`engine.market_registry.registered_spec()`, bound once with
`scrapers.common.spec_resolver("<book>")` (most adapters name it
`_registered_spec`; Mozzartbet calls `registered_spec()` directly, MaxBet reads
`specs_for()`, and MDShop and Admiralbet resolve through
`scrapers.common.parse_nsoft_bets`); do not hard-code an id in the adapter. A
non-JSON body raises `scrapers.common.not_json_error(book, what, exc)`.
`engine/market_consensus.py` checks a priced market against other books on the
same fixture.

## What the discovery pipeline does

* **Names** — the learner (`engine/mapping_learner.py`) proves team aliases and
  league equivalences from shared Betradar ids and exact shared fixtures, and
  writes them to `config/generated/mapping_evidence.json`. The gate reads only
  accepted, non-stale claims.
* **Markets** — a book's registry rows are written from a captured payload
  (`scripts/capture_market_fixtures.py` keeps the fixture and its metadata), so
  every priced id is backed by a real response rather than a guess;
  `engine.market_consensus.find_outliers()` drops a priced market whose
  de-vigged probabilities disagree with the median of at least two other books.
  A family the registry
  does not price is reported as unmapped, never guessed. (The label classifier
  `engine/market_discovery.py` and its `RawOffer` seam were retired in M11-4: no
  adapter produced a `RawOffer`, and every book was onboarded through registry
  rows and a capture.)
* **Absence** — a market the book never publishes is recorded as
  `market_absence` with the capture dates and payload hashes. Do not silently
  omit it.

## Optional: refresh one event for a verify (SR11-1)

`/api/verify` re-checks one bet. By default it calls the leg book's full
`scrape()`, which for a per-event book can cost a whole feed. An adapter whose
per-event **payload carries the event's identity** (`home`, `away`, `kickoff`,
`league`, published as a shape in `config/generated/wire_fingerprints.json`) may
also implement `scrapers.protocol.EventRefresher`:

```python
async def refresh_events(
    self, event_ids: list[str], *, scan_time: datetime
) -> list[Match]: ...
```

It must use only an endpoint its own `scrape()` already calls, with the same
headers, wire validation, `observe(...)` and parser; take identity from the
payload, never from the served cache; and raise `ScrapeError` on any request or
parse failure rather than return partial or cached odds. The surebet leg's
`event_id` (`SurebetStake.event_id`) is what the verify sends. A book without
the method — or an older cached surebet without the id — keeps the full scrape,
so adding one never changes another book's verify.

Ten books implement it. Betole uses one `matches/by-ids` request. Premier
Kladionica's delta rows carry odds only, so its `refresh_events` still reads
the full sync for identity and then asks a single delta chunk for the one id —
two requests instead of one per 150 events. Mozzartbet (SR11-3) walks the
`betOffer2` list only until every requested event is found, then reads the
catalog, the discovery probe and one `getBettingOdds` batch for those events.

The E7 books (2026-12-11, `docs/evidence/2026-12-11-event-recheck/`) split in
two. MaxBet's list endpoint carries a proven `matchId` filter, so its refresh
is one scoped request. MBet, WWIN, EVLBet, Formula, MDShop and Admiralbet
have no proven id filter — the obvious parameter names are silently ignored —
so their refresh walks the windows or pages their scrape already sends
(`offset` pages, `tfrom`/`tto` day windows, `DateFrom`/`DateTo` or
`dateFrom`/`dateTo` days, `filter[from]`/`filter[to]` days) and stops as soon
as the event is in hand, the Mozzartbet pattern. Their missing-event path is
stricter than Betole's: an event no window holds, or the parser cannot price,
raises `ScrapeError(PARSE_ERROR)` rather than returning an empty list. Either
way the verify reports the book missing and the verdict unknown — never
cached odds. SportPlus is the one book with no refresh: its scrape is already
a single request and no scoped read could be proven.

## Tests an adapter must add

1. A fixture test that runs the real parser over a captured payload and asserts
   the `Match` skeleton and at least one market the registry prices.
2. A registry/parser consistency test for every label set the book uses,
   including one set the registry leaves unmapped (it must be reported, not
   guessed).
3. A consensus test on a shared fixture with two other books, or an explicit
   `insufficient_evidence` result when the book is the only one offering the
   market.
4. A no-config-edit test: onboarding the book must not change the hand-written
   team and league mapping files.

## What is deliberately not automated

A feed that publishes no football, or a market whose settlement rule cannot be
proven from captures, is a blocker. Record the
evidence and the recheck date; do not fabricate a mapping to make coverage look
complete.
