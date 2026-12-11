# Rust post-scrape core

BH_Arb's Python scrapers remain the I/O boundary. The Rust crate consumes the
normalized `Match` listings and performs the complete local post-scan pipeline:
mapping learning and evidence, normalization, candidate grouping, certainty and
link settlement, market identity, all guards, pricing and stake rounding,
closing-line capture, review diagnostics and canonical API/cache output.

Rust is the default engine when its binary is built; Python remains the
correctness oracle and the fallback, and `BH_ARB_ENGINE=python` pins it. No API
schema, frontend contract or runtime-state format changes.

## Build and test

```bash
cargo fmt --all
cargo clippy --all-targets -- -D warnings
cargo test --locked --all-targets
cargo build --release --locked --bin bh-arb-rust
```

The executable reads one versioned JSON envelope on stdin and writes the
canonical product on stdout:

```bash
target/release/bh-arb-rust --root "$PWD" < input.json > output.json
```

The input is read once into a byte buffer and parsed from that slice, and the
output is streamed through a buffered writer: no intermediate `String` or
`Value` of the whole envelope. `matches`, `surebets` and `groups` are the
domain product; `cache` and `history` are not sent (the server derives its
cache from those fields and writes its own history row). `bets` carries only
the bets the closing capture changed. `timings` holds per-phase milliseconds
and is run metadata, never domain output.

Phase clocks are explicit: `now` is the scan start, used for learning, closing
capture and the scan row. `integrity_now` and `pricing_now` are optional; when
present (differential harness, shadow replay) they are frozen inputs, and when
absent (production) the core reads the wall clock when each phase actually
runs. This matches Python, where the stale-price TTL is judged at
`integrity_now` and `engine.arbitrage` reads its own clock for the fetched-age
TTL and kickoff expiry. A long scrape therefore never makes old rows look
fresh.

`config/engine_capabilities.json` is the Rust-facing capability registry. Books,
price sources, sports, sport aliases, market families, outcome labels, lines and
settlement rules are data. The engine code implements generic semantics
(`fixed`, `total`, `handicap`, `cross_partition`); it does not branch on current
bookmaker or market names. A market's `repeated_labels: true` (Python's
`engine.arbitrage.REPEATED_LABEL_MARKETS`) lets one listing quote that type in
several markets with the same label; every other type quoting a label twice is
dropped for that listing. Existing per-book registries, mappings, deep-link
proofs and destination records remain inputs.

The `settings` envelope carries the process's measured price sources as
`measured_price_sources` (`{book: source}`, `config.settings.MEASURED_PRICE_SOURCES`),
used as sent. The parity scenarios may instead give `measured_twins` as book
pairs; both engines register those through the same merge
(`config.settings.register_price_source_twin` / `src/guards.rs`
`register_twin`).

## Differential oracle

The oracle calls the real `server.api.run_scan` with fake adapters, redirected
runtime state and a fixed clock. `scripts/post_scrape_oracle.py` pins
`BH_ARB_ENGINE=python` for its own process, because the server default is Rust
and an installed binary would otherwise make the comparison Rust against Rust.
The Rust core receives the same normalized
listings in bookmaker declaration order. Only scrape progress/cost and
wall-clock timings are ignored. `cache` and `history` are no longer on the
wire, and bets are compared as the set the scan changed.

```bash
.venv/bin/python scripts/differential_post_scrape.py
.venv/bin/python scripts/post_scrape_oracle.py \
  tests/fixtures/rust_parity/scenarios/replay-prematch.json /tmp/oracle.json
.venv/bin/python scripts/differential_post_scrape.py \
  tests/fixtures/rust_parity/scenarios/replay-prematch.json \
  --keep /tmp/bh-arb-diff
```

The committed scenarios under `tests/fixtures/rust_parity/scenarios/` cover:

- every declared bookmaker (eleven) and both replay corpora;
- football identity (the only sport priced since 2026-12-11);
- every admitted market family, line and settlement variant;
- route-pattern, exact-proof, explicit-no-route, missing and malformed link
  declarations;
- accepted, stale and quarantined ledger claims plus same-scan learning;
- frozen source timestamps, unchanged-price/peer movement, measured price-source
  twins (including a twin that joins a declared feed, in both envelope forms),
  feed-integrity quarantine/recovery and price-guard drops;
- one listing quoting the same outcome in two markets of one type;
- half-cent, quarter-line and whole-line-push stake rounding;
- closing-line updates, review-candidate remediation and known false-merge
  vetoes.

Regenerate the deterministic targeted fixtures with:

```bash
.venv/bin/python scripts/generate_rust_parity_scenarios.py
```

Measured offline result on 2026-11-28: **16/16 scenarios, zero unexplained
domain-output differences**. After the integration fixes the same day (closing
capture cutoff and pairing-trend continuity scenarios added):
**18/18 scenarios, zero differences** against `target/debug/bh-arb-rust`.
After the phase-clock scenario was added, **19/19 scenarios, zero differences**
in both debug and release. The late-clock scenario is the timing regression:
the same rows price at scan start and are refused when the integrity/pricing
clocks run two and three minutes later.

After the 2026-12-04 merge of `origin/main` (`3b142a9`) the committed corpus is
**19/19**. `all-football-markets` now also carries Formula, EVLBet and both
half-time total markets, so the capability registry's eleven books and
`second_half_ou` are exercised, and the merged Python oracle on the operator
capture replays with **0 differences**.

2026-12-06 (code review): three scenarios were added, so the corpus is
**22/22**, zero differences in debug and release (measured on Windows).
`duplicate-outcome-markets` pins a parity defect: Rust skipped the
"same outcome quoted twice in one listing" check for `asian_handicap` and the
half totals and priced a 2.26 % surebet the oracle refuses; the skip set is now
the registry's `repeated_labels` (Python's `REPEATED_LABEL_MARKETS`).
`measured-twin-merge` and `measured-price-source-map` pin the measured-twin
merge (a twin may only merge price sources, never split a declared feed) and
the server's `measured_price_sources` map form; with the pre-fix map both
engines priced a 1.75 % BTTS "surebet" between the two NSoft skins.

2026-12-11 (football-only purge): basketball and tennis were removed from
both engines — the capability registry now carries the football sport and
its thirteen markets only, `src/sports.rs` mirrors the football-only
`engine/sports.py`, and the non-football quote filters
(`consistent_book_quotes` / `plausible_book_quotes` and their Python twins,
which football pricing never used) are deleted on both sides. The
`multisport-settlements` scenario is gone, so the corpus is **21/21**,
zero differences in debug and release, and both false-merge replays still
exit 0 with `false_merges: 0`. Later the same day `guard-precision-c1-f6`
(C1/F6) and `price-changed-at-b1` (each leg's display-only
`price_changed_at`) were added: **23/23** on the release build (WSL).

The one-scan shadow replay on the same date compared 10,174 real listings,
1,707 groups, 18 surebets, 7,503 ledger claims and a capped 2,000-card review
queue with **zero unexplained domain-output differences**. Evidence and the
reproduction commands are in
[`docs/evidence/2026-11-28-rust-shadow/README.md`](evidence/2026-11-28-rust-shadow/README.md).
The Rust core took 47.039 s for the complete post-scrape replay, including the
candidate tail; Python's post-scrape stages took 38.042 s to publish plus a
16.381 s tail (54.423 s total) on that scan. The measured gain was 7.384 s
(13.6 %) on this one corpus, not a general speed claim.

A second one-scan capture the same day (frozen clock
`2026-11-28T15:47:54.683660`; 6,926 listings over nine books, 1,197 verified
groups, 9 surebets, a capped 2,000-card queue over 3,047 candidates, 8,164
ledger claims) found two last-bit differences that no committed scenario
produced: both were `feed_integrity.<mode>.<book>.history[].missing_rate`, one
ULP apart. `serde_json`'s default float parser is not correctly rounded on
17-digit decimals — it read `0.11765997146306663` as the neighbouring `f64` —
so a persisted ratio carried through the snapshot came back changed. The
dependency now enables `float_roundtrip` (no new crate, `Cargo.lock`
unchanged); correct parsing costs 12.7 ms on the 72 MB envelope (398.5 →
411.2 ms parse, best of five). The offline replay of that capture then reports
**zero differences**, and the committed corpus stays 19/19.

Release medians on that real corpus (9 runs): `group` 9,288 ms, `learn`
2,953 ms, `stale` 1,487 ms, `candidates` 580 ms, `pairing` 321 ms, `pricing`
293 ms, `integrity` 284 ms, `serialize` 125 ms, `skin` 62 ms, total 15,502 ms,
wall 17,561 ms. Python's post-scrape stages on the same scan took 21,902 ms
(18,328 ms to publish plus a 3,575 ms candidate tail). The measured gain is
6,400 ms (29.2 %) phase for phase and 4,341 ms (19.8 %) including the Rust
process's startup and parse. On real data `group` dominates, not `candidates`:
it is 60 % of the core and 0.6 s above Python's own group stage, because a real
scan does far more fuzzy gate work than the synthetic corpus that spells teams
identically within an event. (Phase 3 below works exactly that phase: `group`
is 2,273 ms on the same capture after it.)

## Timing parity and phase-1 efficiency

`tests/fixtures/rust_parity/scenarios/late-phase-clocks-stale.json` pins the
timing contract: with every clock at the scan start the three-book 1X2 board
prices, and with `integrity_now = +2 min` / `pricing_now = +3 min` both Python
and Rust verify the group and refuse it as stale. `src/pipeline.rs` has the
same case as a unit test, and `tests/test_rust_engine.py` runs both engines on
the committed scenario.

The structural pass removed duplicated work without changing domain output:

- no `cache`/`history` on the wire; Rust returns only changed bets and Python
  applies them in one transaction;
- stdin is parsed with `from_reader` and stdout streamed with `to_writer`;
- `PipelineInput` is destructured and its `state` fields moved, not cloned;
- matches and surebets are serialised once and reused for the pairing audit
  and the output;
- `server/rust_engine.prepare` runs in the worker thread and writes the match
  array with Pydantic's `TypeAdapter(...).dump_json`.

Benchmark on the measured-price-source-twins capture (2000 review candidates,
153,972-byte input), debug build, median of 9 runs:

| phase | before (ms) | after (ms) |
|---|---:|---:|
| group | 1931.7 | 1870.6 |
| stale | 15.7 | 16.5 |
| integrity | 6.8 | 6.8 |
| pricing | 67.7 | 66.6 |
| candidates | 1486.2 | 1453.7 |
| total | 3609.6 | 3427.4 |
| wall | 3885.6 | 3621.2 |
| output bytes | 3,210,594 | 2,843,128 |

Output bytes fell 11.4 %. The per-phase medians move within run-to-run noise
on this corpus; the hot candidate walk, normalization memo and candidate
what-if clones are phase 2. Reproduce with:

```bash
.venv/bin/python scripts/differential_post_scrape.py \
  tests/fixtures/rust_parity/scenarios/measured-price-source-twins.json \
  --keep /tmp/bh-arb-bench
.venv/bin/python scripts/bench_rust_pipeline.py /tmp/bh-arb-bench --runs 9
```

## Phase-2 efficiency

Phase 2 re-measured on the release binary (what the operator runs) and worked
the phases the profile actually shows. No domain output changed: the
differential corpus stays 19/19 in debug and release, and both mapping replays
report `false_merges: 0`.

What changed, all inside the optional Rust core:

- **Shared gate inputs.** One `TeamNormalizer` and one `Deeplinks` per scan,
  shared by the matcher, its gate and the two review-candidate gates
  (`CertaintyGate::new_with_shared`). Loading the league mapping alone costs
  ~30 ms of regex cleaning, and a scan used to build four of them.
- **Normalizer memo.** `TeamNormalizer` memoizes `normalize_team` and
  `normalize_league` per scan (pure functions of the raw name). The allowlist
  builder also derives each name's canonical and reserve spelling once instead
  of once per entry.
- **Parallel candidate walk** (`src/candidates.rs`). Kickoff buckets are
  disjoint work: each bucket is split into position ranges (a range's pairs are
  `for i in start..end { for j in i+1.. }`), the heavy range first, and the
  ranges are spread over `std::thread::scope` workers (no rayon). Each worker
  carries its own throwaway what-if gate, similarity memo and dedup set.
  `found`/`actionable`/`closeable` are counted before any cap; the merged pairs
  go through the same global sort and cap, so a trim still keeps the global
  top-`cap`. Work assignment cannot change the output: `compare_found_pairs`
  ends in the candidate id. The serial path (fewer than 8,192 pairs, one core,
  or two listings of one book sharing event reference and teams) keeps Python's
  first-wins dedup exactly.
- **No per-pair match clones.** The what-if evaluation used to deep-clone both
  listings up to three times and copy the whole league-equivalence set per
  call. It now sets an extra-equivalence slot and a links-settled flag on the
  throwaway gate (`set_extra_equivalence`, `set_links_settled`); the real gate
  never has either set. Verdicts are identical, because a settled link is what
  `deep_link_verified = true` produced before.
- **Similarity memo.** Team-name ids are interned per scan and `token_set_ratio`
  is memoized per worker, so the same two spellings are scored once per book
  pair instead of once per pair of listings.
- **Parallel pricing** (`src/arbitrage.rs`). Verified groups are priced in
  chunks joined in group order; counters add up, boards concatenate and the
  existing stable profit sort and id dedup run after the merge.
- **Parallel row normalization** (`src/matcher.rs`). `normalize_matches`
  splits the per-row enrichment across scoped threads when a scan has at least
  256 rows; the alias side-suffix pass still runs once afterwards.

Release medians, 12-core machine, `std::thread::available_parallelism()` (so
cgroup limits apply), 9 runs per corpus (5 for the 15k-row corpus):

| corpus | phase | phase 1 (ms) | phase 2 (ms) |
|---|---|---:|---:|
| twins (203 listings) | group | 193.5 | 130.6 |
| | candidates | 165.4 | 58.4 |
| | pricing | 4.3 | 2.2 |
| | total | 373.9 | 202.9 |
| | wall | 405.8 | 236.9 |
| replay-prematch (79 listings) | group | 198.1 | 135.8 |
| | candidates | 61.4 | 4.2 |
| | pricing | 13.3 | 13.1 |
| | total | 295.7 | 175.2 |
| | wall | 314.1 | 193.3 |
| scaled replay (15,300 listings, 1,700 groups) | group | 3,237.0 | 1,662.4 |
| | candidates | 22,199.4 | 4,146.2 |
| | pricing | 2,527.0 | 912.1 |
| | stale | 2,769.1 | 2,872.3 |
| | total | 32,338.0 | 11,383.9 |
| | wall | 34,052.8 | 13,204.2 |

The 15,300-row corpus is synthetic: the tree has no ~10k-listing fixture, so
it is the committed replay-prematch board (nine bookmakers, the same markets)
repeated as 1,700 events of nine books each, with distinct real team names,
six leagues, and kickoffs spread 18 events per 30-minute bucket. Structure and
size match the 10,174-listing shadow capture (1,700 vs 1,707 groups), but the
books spell a team identically within an event, so it does less fuzzy gate work
than a real scan; treat it as a scale measurement, not a production claim. It
is not committed (it was assembled in `/tmp` from the replay fixture), and its
differential run (`--keep` on that scenario) is not a committed check. The two
committed corpora reproduce with:

```bash
.venv/bin/python scripts/differential_post_scrape.py \
  tests/fixtures/rust_parity/scenarios/measured-price-source-twins.json \
  --keep /tmp/bh-arb-bench
.venv/bin/python scripts/differential_post_scrape.py \
  tests/fixtures/rust_parity/scenarios/replay-prematch.json \
  --keep /tmp/bh-arb-replay
.venv/bin/python scripts/bench_rust_pipeline.py /tmp/bh-arb-bench --runs 9 \
  --rust target/release/bh-arb-rust
.venv/bin/python scripts/bench_rust_pipeline.py /tmp/bh-arb-replay --runs 9 \
  --rust target/release/bh-arb-rust
```

Phase 1's debug table and the phase-2 release table are not comparable row for
row; the release numbers are the operator-facing ones. The candidate walk is
still the largest single phase on the 15k corpus after phase 2 if the review
queue is capped at 2,000 cards, and `stale` (the stale-price guard) is the one
large phase phase 2 did not touch.

## Phase-3 efficiency: the grouping phase on a real corpus

The 15,300-listing synthetic corpus in phase 2 spells a team identically inside
an event, so it under-measured the fuzzy work a real scan does. On the frozen
real prematch capture (`/tmp/opencode/bh-arb-shadow`, 6,926 listings, 9/9 books,
1,197 verified groups, 3,047 candidates, 8,164 ledger claims) `group` was
9,288.3 ms — 60 % of the post-scrape core and *above* Python's own 8,674 ms
group stage. Phase 3 split that phase, then worked what the split showed.

Sub-phases are reported by the core under `group.*` in `timings` (run metadata;
the differential harness drops `timings`). Release medians, 9 runs, same
capture, before the change and after. The "before" column was measured with the
phase-splitting instrumentation plus three temporary inner timers (allowlist,
ledger, fuzzy score) that the after column no longer carries; the documented
uninstrumented `group` median on this capture is 9,288.3 ms, so the split
overhead was ~5 %:

| sub-phase | before (ms) | after (ms) |
|---|---:|---:|
| group (total) | 9,725.9 | 2,273.0 |
| `normalize` (row enrichment) | 98.3 | 113.7 |
| `order` (total sort) | 53.6 | 53.9 |
| `main` (incremental pass) | 5,340.7 | 1,099.5 |
| `candidate_index` | 73.1 | 70.0 |
| `score` (`calculate_confidence`) | 8,500.5 | 1,430.5 |
| — of which `similarity` | 7,945.2 | 1,079.7 |
| `gate` (all verdicts) | 421.8 | 197.7 |
| `repair` (lone groups) | 1,984.0 | 414.8 |
| `merge` (whole-group pass) | 1,952.0 | 429.3 |
| `report` (`get_match_report`) | 40.9 | 36.6 |
| wall (whole process) | 18,088.5 | 10,700.8 |
| total (pipeline) | 16,062.0 | 8,713.7 |

Work counters did not change where the algorithm did not: 447,272
`calculate_confidence` calls, 227,770 reaching the similarity section, 5,708
gate verdicts, 3,858 retained candidates, 2,695/2,695 Betradar-known groups
verified first. Similarity lookups fell 1,314,792 → 663,909 because of the
short circuit below. `group` is now 3.8× faster than Python's own group stage
(8,674 ms) instead of slightly slower, the post-scrape pipeline is 2.5× faster
than Python's 21.9 s post-scrape plus candidate tail, and the core's largest
phase is `learn` (~3.1 s), not grouping.

What changed, all inside the optional Rust core and with identical domain
output:

- **Interned similarity memo.** The per-pass memo was
  `BTreeMap<(String, String, String, String, String, String), f64>`: six
  allocations and up to six string comparisons per node on every one of ~1.3 M
  lookups. Names are now interned to `u32` once per pass and the memo is a
  `HashMap<[u32; 6], f64>`, so a hit is one fixed-size hash lookup.
- **Short-circuited similarity.** `calculate_confidence` read the second leg of
  a pair only inside `home >= ratio && away >= ratio`, but scored both legs
  first. A failing first leg now skips its partner. Same values, half the
  lookups on this corpus; memo side effects cannot change a score.
- **Borrowed reference tuples.** The scorer cloned six strings per group member
  per call into a `Vec` and compared them with `Vec::contains`; it now borrows
  the group's and the listing's fields.
- **Token memo.** `name_identity::similarity` folded both names (casefold,
  NFKD, punctuation regex, whitespace collapse) on every miss. The pass caches
  identity tokens per interned name and calls the new
  `similarity_from_tokens`; `similarity()` keeps its old signature for callers
  that do not cache.
- **Gate string caches.** `raw_team_key` and identity tokens are content-keyed
  memos on `CertaintyGate` (both are pure folds; a hit returns the exact same
  string). The ledger alias key is built from those cached folds instead of
  folding the names again, and the reviewed allowlist index is a
  `HashMap<(Arc<str>, Arc<str>), Vec<String>>` of sorted folded pairs instead of
  a `BTreeMap<BTreeSet<String>, …>`, so a membership test allocates nothing.
  The pair key has the same semantics: a pair whose two spellings fold alike
  cannot be in the index, exactly as the old set lookup could not match it.

Deliberately left out:

- **Parallel per-listing candidate scoring.** The incremental order is
  sequential and a listing's candidates average ~33, so a per-listing scoped
  thread would spend more on spawns than it saves; the matcher's `RefCell`
  memos would also need to become thread-safe. Not attempted without a probe.
- **`fancy_regex` → `regex` swaps.** Normalization is now ~1 % of the group
  phase, so the rewrite cannot pay for its behaviour risk.
- **Cross-pass confidence cache.** Group membership changes between the main,
  repair and merge passes, and the scorer reads member names, so a cache across
  passes would be unsound. The similarity memo already spans the passes.

Reproduce (no bookmaker traffic; the capture is the offline envelope from the
one real scan):

```bash
.venv/bin/python scripts/bench_rust_pipeline.py /tmp/opencode/bh-arb-shadow \
  --runs 9 --json-out /tmp/opencode/bench-after.json
.venv/bin/python scripts/replay_shadow_diff.py /tmp/opencode/bh-arb-shadow \
  --rust target/release/bh-arb-rust
```

`bench_rust_pipeline.py` now defaults to `target/release/bh-arb-rust` (and
refuses to run without a release binary unless `--rust` names one), prints the
binary it measured and the median child-CPU time next to the wall time, so a
number can no longer come from the debug build by accident.

Verification: differential corpus 19/19 in debug and release; shadow replay 0
differences; `replay_rust_mappings.py tests/fixtures/replay/2026-11-03 --cold
--check` exits 0 with `false_merges: 0`, `pairs_unresolved: 0`,
`groups_verified: 1`; three release runs on the capture produce byte-identical
JSON after removing `timings` (sha256 `0e4b226b…`); `cargo fmt --check`,
`cargo clippy --all-targets -- -D warnings` and `cargo test --locked
--all-targets` are green.

## Phase-4 efficiency: learning and the stale-price guard

After phase 3 the two largest phases on the frozen real prematch capture
(`/tmp/opencode/bh-arb-shadow`, 6,926 listings, 9 books, 256,765 kickoff-window
pairs, 17,237 claim writes, 104,777 frozen-price observations over a 50,000-row
previous store) were `learn` (3,201.3 ms) and `stale` (1,708.4 ms). Both were
split into sub-phases before anything changed; the split ships in `timings` as
`learn.*` and `stale.*` (run metadata, dropped by the differential harness and
by the determinism check).

Release medians. Whole phases and the core total are 9 runs each, before and
after. `score`, `claim` and `detail` are parts of the `pairs` clock (the visit
loop split by kind of work), so they sum to less than it. The sub-phase columns
use the same instrumentation on both sides; the
"before" side is the 5-run instrumented pass (the uninstrumented 9-run
baseline is in the same file and reads 3,201.3 / 1,708.4, i.e. the added
clocks cost under 1 %):

| phase / sub-phase | before (ms) | after (ms) |
|---|---:|---:|
| `learn` (total, 9 runs) | 3,201.3 | 1,452.3 |
| — `state` (ledger parse, feed diagnostics) | 106.4 | 106.6 |
| — `fn` (the learner) | 2,882.8 | 1,237.4 |
| — — `normalize` | 466.4 | 431.1 |
| — — `windows` (pair enumeration) | 15.9 | 18.2 |
| — — `prepare` | 37.7 | 40.3 |
| — — `pairs` (the visit loop) | 1,738.5 | 676.0 |
| — — — `score` (token-set stages) | 497.1 | 247.9 |
| — — — `claim` (accept/quarantine/reject) | 932.8 | 241.0 |
| — — — `detail` (observation evidence) | 77.8 | 85.8 |
| — — `league` (fingerprints) | 24.6 | 24.3 |
| — — `revoke` (contradiction revocation) | 534.7 | 9.4 |
| — — `ambiguous` (league names) | 70.6 | 38.7 |
| — — `diff` | 5.7 | 5.2 |
| — `post` (prune + summary) | 80.7 | 93.8 |
| `stale` (total, 9 runs) | 1,708.4 | 852.1 |
| — `previous` (read the stored rows) | 33.4 | 90.1 |
| — `observe` (walk every outcome) | 102.7 | 135.0 |
| — `moved` (peer movement) | 18.6 | 20.5 |
| — `apply` (verdicts, marks, evidence) | 589.3 | 122.9 |
| — `prune` (merge, retention, cap) | 505.7 | 391.8 |
| — `sync` (copy marks onto the response rows) | 184.2 | 13.9 |
| **core total** | **9,370.4** | **6,576.7** |
| wall (whole process) | 11,501.6 | 8,631.4 |

Counters that prove the algorithm did not change: 365,352 window pairs,
256,765 considered, 2,283 scored, 17,237 claim writes, 17,237 evidence items,
104,777 observations, 50,000 previous rows. `stale.rows_written` falls
104,777 → 50,000 because the cap's survivors are now the only rows built; that
is the work removed, not a different store (the replay compares every row).

A second 9-run pass of the final binary read 7,075.5 ms / 9,342.9 ms wall, so
treat ~7 % as this machine's run-to-run spread. Two phases nobody touched moved
up, `pairing` +90 ms and `serialize` +64 ms; their code and their input are
identical, which points at allocator/machine effects rather than their own
work. Even counting both against this pass, `stale` + `pairing` + `serialize`
fell 2,486 → 1,453 ms.

What changed, all inside the optional Rust core and with identical domain
output:

- **Claim writes stop copying the claim.** `accept_at`/`quarantine_at`/
  `reject_at`/`revoke_at` returned an owned `MappingClaim` (every stored
  evidence item, its detail map and all strings) to callers that only read
  `.status`. They now return `&MappingClaim`.
- **Incremental evidence markers.** `add_evidence` rebuilt the marker set of
  every evidence item on the claim (each marker is a canonical JSON string of
  the detail) on every write. `MappingLedger` keeps that set per claim, built
  on first use and cleared by `prune` (the only in-ledger edit of evidence).
- **No quadratic revocation graph.** `revoke_contradictions_at` rebuilt
  components as `BTreeMap<name, BTreeSet<name>>`, cloning the whole member set
  per name — quadratic on the ~4,100-edge alias graph. It now interns nodes to
  edge indices and compares component ids; edges carry the confidence the
  weakest-edge choice needs instead of the whole claim. On this capture the
  pass finds no contradiction, as Python does, so the loop is one pass.
- **Per-name token sets.** `fuzzy::TokenSet` caches a spelling's sorted,
  deduplicated tokens; `token_set_ratio_of` runs the one sorted walk RapidFuzz
  runs, without the per-call `BTreeSet`/`join` allocations. The learner memoises
  the sets per name for the 4-way maximum and for orientation choice. The
  seam test pins prepared and one-shot results equal.
- **Header-only clones when learning.** `Match::without_markets()` copies a
  listing without its markets: the learner cloned all 50,314 markets and
  118,387 odds per pass only to clear them.
- **The stale store is handed over, not copied.** The pipeline takes the stored
  rows out of the state map and the guard builds its next store from them; a
  compact four-field view (`PreviousRow`) is all a later scan reads back.
- **Rows the cap drops are never built.** `merge_stale_store` decides the
  retained keys first (the cap order is unchanged: observed, new, last seen,
  stable) and materialises only those, keeping the store's insertion order.
  Store order is observable with `preserve_order`, so the merge walks previous
  rows then first-seen keys exactly as the insert loop did.
- **Indexed stale-flag sync.** `sync_stale_flags` looked every listing up in
  every group (quadratic); it now indexes listings by `(bookmaker, event id)`
  and keeps the same two-step choice (exact non-swapped row, else the first).

Deliberately left out:

- **Sharing the learner's `TeamNormalizer` with the matcher.** It would let the
  group phase hit the learner's memo (pure folds, so safe), but it needs a new
  matcher/learner constructor path, and the group phase is phase 3's subject.
  `learn.normalize` (431 ms) stays the largest learner sub-phase after the
  pair loop; 216 ms of it is `normalize_team`'s 186-candidate fuzzy fallback.
- **A disjoint-token fast path in the scorer.** Two spellings with no shared
  token can still score 90+ (`real madrid` / `realmadrid` = 95.5), so a
  prefilter is not sound at the unchanged floor.
- **Parallelising the learner.** The visit loop mutates one ledger in
  visitation order, and the ledger diff and revocation depend on that order.

End-to-end ceiling: scrape is unchanged at 18.6 s, so the committed core is
18.6 + 6.6 s ≈ 25.2 s (wall 18.6 + 8.6 ≈ 27.2 s) against Python's 18.6 + 21.9
s on the same scan. The phase pair this pass owns fell 4,909.7 → 2,304.4 ms
(53 %), which is 2,605 ms — 28 % — of the 9,370.4 ms baseline core.

## Phase-5 efficiency: allocation, build, I/O and the remaining hot loops

The canonical `/tmp/opencode/bh-arb-shadow` capture was lost to temporary-file
cleanup.  `scripts/build_rust_corpus.py` rebuilds a faithful offline envelope
from the operator's own cache without contacting a bookmaker: 6,367 listings
over nine books, 1,276 groups, 19,488 ledger claims and the capped 2,000-card
review queue (115,315,614-byte input, 124,641,837-byte output).  It reads
`cache/` and `config/generated/` read-only, never rescans, and the result is a
benchmark corpus, not a committed test fixture.  Every number below was
measured on that rebuilt corpus.  It is smaller than the lost 6,926-listing
capture, so its absolute "before" is lower than phase 4's; compare within this
table, not across captures.

Release medians, 9 runs plus one warmup, on the same 12-core machine, before
and after back to back under load average 1.9–2.4 (other processes on the
box).  The only anomalous pass was the first
baseline, taken while a cargo build was running: it read 17,049.5 ms wall /
9,636.2 ms core and is discarded.  The clean baseline (HEAD `59573a9`) read
7,983.8 / 4,527.1, which is the "before" column; the lowest wall in that pass
was 7,900.0 ms (1.1 % under its median), and the after pass's minimum was
3,803.1 ms (4.4 % under its median).

| phase | before (ms) | after (ms) |
|---|---:|---:|
| **wall (whole process)** | **7,983.8** | **3,977.6** |
| child CPU | 11,384.3 | 7,019.4 |
| **post-scrape core (`total`)** | **4,527.1** | **2,748.4** |
| core excluding the new clocks | 4,527.1 | 2,361.4 |
| `stdin.parse` (outside `total`) | not measured | 713.3 |
| stdout `wire` (outside `total`) | not measured | 233.3 |
| `ledger` output (`to_value_at`, newly timed) | not measured | 387.0 |
| `pairing_trend` (newly timed) | not measured | 0.004 |
| `learn` | 1,523.9 | 703.7 |
| — `learn.state` (ledger parse) | 411.8 | 77.1 |
| — `learn.normalize` | 354.3 | 79.7 |
| — `learn.pairs` | 496.0 | 377.0 |
| — `learn.claim` | 194.1 | 142.8 |
| — `learn.score` | 186.9 | 151.6 |
| — `learn.prepare` | 33.6 | 16.3 |
| `group` | 929.5 | 637.6 |
| — `group.similarity` | 260.5 | 140.6 |
| — `group.score` | 330.1 | 207.1 |
| `stale` | 737.9 | 328.0 |
| — `stale.observe` | 119.1 | 44.6 |
| — `stale.previous` | 79.4 | 40.6 |
| — `stale.apply` | 109.3 | 48.4 |
| — `stale.prune` | 329.6 | 157.7 |
| `pairing` | 341.5 | 25.6 |
| `candidates` | 301.1 | 241.6 |
| `pricing` | 264.3 | 190.1 |
| `integrity` | 207.0 | 128.4 |
| `serialize` | 165.6 | 80.0 |
| `skin` | 56.6 | 38.4 |

`total` falls 39.3 %, the comparable core (after `total` minus the two new
product-serialisation clocks) 47.8 %, wall 50.2 % and child CPU 38.3 %.  The
before build never timed `to_value_at`, so its `total` understates the work it
really did by the ledger output it never reported (387 ms on the after build,
and the before build was slower on every comparable step).  Work counters did
not move: 77,077
`calculate_confidence` calls, 48,905 reaching the similarity section, 4,717
gate verdicts, 282,785 window pairs, 225,890 considered, 11,436 claim writes and
101,154 stale observations on both sides.

Tier A (allocation, build and I/O):

- **mimalloc** as the release binary's global allocator.  The binary makes
  hundreds of thousands of small name/market allocations per scan; only the
  executable opts in, so the library and its tests keep the default allocator.
- **Thin LTO and one codegen unit** in `[profile.release]`.  `target-cpu=native`
  was not used (no measured gain; the build must stay portable).
- **One 1 MiB `BufWriter`** around the stdout write.  `StdoutLock` is
  line-buffered, so the 124 MB product used to cost a write syscall per line;
  the wire now costs 233 ms and reports its own clock on stderr.
- **One stdin read** into a `Vec` plus `serde_json::from_slice`, instead of
  `from_reader` filling small buffers.  The same `float_roundtrip` parser is
  used; the parse takes 713 ms and is reported as `stdin.parse`.
- **`refresh_pairing` audits the two values directly.**  It used to build
  `json!({"matches": …, "match_groups": …})`, deep-cloning every listing and
  group for an audit that only reads them.  `pairing_audit_parts` takes the two
  values and `refresh_pairing` calls it; the finish/error summary is shared
  with `refresh_pairing_from_cache`.  `pairing` fell 341.5 → 25.6 ms.
- **Stale observation timestamps are hoisted.**  `source_updated_at` and
  `fetched_at` were parsed inside the per-odd loop (101,154 parses instead of
  6,367 listing parses plus one market parse).  The first-non-empty-string
  fallback order (odd → market → listing) is unchanged, including "an
  unreadable chosen string stays `None` instead of falling through".
  `stale.observe` fell 119.1 → 44.6 ms.

Tier B (the remaining hot loops; each output-identical):

- **Parallel learner row normalisation.**  `normalize_matches` builds the
  header-only row vector, then runs `normalize_row` over `chunks_mut` in
  `std::thread::scope` (256-row threshold, the matcher's pattern).  Rows are
  independent, order is preserved and the shared `TeamNormalizer`'s memos are
  pure.  `learn.normalize` fell 354.3 → 79.7 ms.  On the parallel path
  `learn.fixture`, `learn.teams` and `learn.leagues` are **summed CPU across
  workers**, flagged by `learn.normalize_parallel: true`; they must not be
  added to the wall-clock `learn.normalize`.
- **`IdentityProfile` for the scorer** (`name_identity.rs`, `matcher.rs`).
  Each interned name now keeps its token list, joined string and character
  count, marker mask, sorted set, `fuzzy::TokenSet` and acronym.
  `similarity_profiles` reproduces `similarity_from_tokens` with merge walks and
  no per-call allocation.  A seam test pins the two equal over the marker,
  colour, initialism and empty-name cases.  `group.similarity` fell
  260.5 → 140.6 ms.
- **Owned ledger parse.**  `MappingLedger::from_owned_value` (and the claim and
  evidence variants) consumes `state.remove("mapping_evidence")`, moving
  strings, detail maps and claims instead of cloning them.  Every tolerant
  coercion (truthy/str/float/int, clamp, TTL) is unchanged, and the borrowed
  `from_value` remains for read-only callers and tests.  Only a scan that
  actually learns takes the owned path; an unlearned scan passes the original
  value through unchanged.  `learn.state` fell 411.8 → 77.1 ms.
- **`rustc-hash` on maps that are never iterated**: the similarity memo,
  interner and profile cache, the learner's token-set cache, the candidate
  id/memo/seen structures, the stale guard's previous/board/observed/latest
  maps, and `MappingLedger.claims` (an `IndexMap` with `FxBuildHasher`) plus
  its marker cache.  Every map whose iteration order reaches output keeps
  `BTreeMap`/`IndexMap` with its preserved insertion order.
- **No double fold in corroboration.**  `needs_corroboration` folds both names
  and then called `similarity`, which folded them again; it now calls
  `similarity_from_tokens`.  `learn.claim` fell 194.1 → 142.8 ms.
- **Prepared token-sort candidates for the team fuzzy fallback.**  The
  `token_sort_ratio(q, c) == ratio(sorted_join(q), sorted_join(c))` identity is
  now `fuzzy::token_sort_join` + `extract_one_token_sort_prepared`, with the
  ~186 mapping spellings prepared once in `TeamNormalizer::new` in mapping
  insertion order (first maximum still wins).
- **Opponent pairs reuse the prepared raw keys** instead of folding both names
  again per listing (`learn.prepare` 33.6 → 16.3 ms).

One parity fix came out of the new corpus: `feed_integrity.*.oldest_age_sec`
was 18 × 1e-8 off because Rust subtracted two f64 epochs while Python
subtracts two `datetime`s (exact to the microsecond).  The age is now rounded to
the microsecond before it is reported and compared with the TTL, which is
exactly the precision Python has; a unit test pins it.

New `timings` keys are `ledger`, `pairing_trend` and `stdin.parse` (the last is
outside `total`, because the CLI parses before the core starts).  `total` now
includes the ledger and trend serialisation.  Every existing key is unchanged,
and `scripts/bench_rust_pipeline.py` reads the wire clock from stderr as a
separate `wire` row.

Deliberately left out:

- **The optional direct ledger serializer** (a `Serialize` view over claims
  with `serde_json::RawValue`).  It is worth ~50–100 ms after LTO, but the
  ledger is the product the trust gate reads; the intermediate-`Value` path is
  already inside the measured `ledger` clock, and a byte-level rewrite is not
  worth that risk in this pass.
- **Sharing the learner's normalizer with the matcher** (phase 3's note) and a
  cross-pass confidence cache (unsound while group membership changes).

End-to-end: scrape is unchanged at 18.6 s, so the same scan goes from
18.6 + 4.5 ≈ 23.1 s to 18.6 + 2.7 ≈ 21.3 s on the core clock (wall
18.6 + 8.0 ≈ 26.6 s → 18.6 + 4.0 ≈ 22.6 s), against Python's
18.6 + 21.9 s.  Treat the absolute numbers as this machine's; the before/after
pair was measured back to back.

Verification on the rebuilt corpus: differential **19/19** against
`target/debug/bh-arb-rust` and `target/release/bh-arb-rust`; the Python oracle
was run on the corpus into a shadow directory and
`scripts/replay_shadow_diff.py` reports **`differences: 0`**; both mapping
replays report `false_merges: 0`; three release runs are byte-identical after
`timings` is removed (sha256 `ceb14177…`, 124,639,845 bytes); and the before
and after binaries differ only in the 18 fixed `oldest_age_sec` values.
`cargo fmt --check`, `cargo clippy --all-targets -- -D warnings` and
`cargo test --locked --all-targets` (301 library + 8 invariant tests) are green.

Reproduce:

```bash
.venv/bin/python scripts/build_rust_corpus.py --out /tmp/opencode/bh-arb-real
.venv/bin/python scripts/bench_rust_pipeline.py \
  /tmp/opencode/bh-arb-real/post-scrape-input.json --runs 9
.venv/bin/python scripts/post_scrape_oracle.py \
  /tmp/opencode/bh-arb-real/post-scrape-input.json \
  /tmp/opencode/bh-arb-shadow-real/python-output.json
cp /tmp/opencode/bh-arb-real/post-scrape-input.json /tmp/opencode/bh-arb-shadow-real/
.venv/bin/python scripts/replay_shadow_diff.py /tmp/opencode/bh-arb-shadow-real \
  --rust target/release/bh-arb-rust
```

## Native response decoder (`parsers/`)

A second, separate crate builds `bh_arb_parse`, a Python extension the
adapters call on the scrape side. For one response body it decodes the JSON,
runs the accept side of the book's strict wire schema, computes the structural
drift shape and counts unknown keys; the decode, check and shape run without
the GIL. It covers MBet's `events_cached` pages and Mozzartbet's `betOffer2`
pages and `getBettingOdds` batches. It changes no request: it reads the same
bytes after the same fetch.

Python stays the oracle. The extension answers either exactly what the Python
path would return or `None`, and on `None` the adapter runs its Python path
unchanged, which produces any error. It declines (and Python decides) a
payload it rejects or cannot read exactly: a schema it does not accept, a
non-ASCII object key, a repeated key, a float of zero, an integer wider than
64 bits, anything that is not UTF-8 JSON. `scrapers/native.py` is the seam;
`BH_ARB_PARSER=python` pins the Python path, and without the built extension
nothing changes.

```bash
pip install ./parsers                       # builds with maturin (Rust 1.85+)
python -m pytest -o addopts="" tests/test_native_parse.py
cd parsers && cargo clippy --release -- -D warnings && cargo fmt --check
```

`tests/test_native_parse.py` (skipped without the extension) pins the two
paths: field lists against the pydantic models, the adapter's odds-entry
reads against the decoder's projection, the shape and decode against Python
on fixtures and on generated JSON (hypothesis), floats bit for bit, every
single-value mutation of the captured payloads (the decoder never accepts
what Python rejects, and its unknown-key counts match), the same `Match`
objects from both paths, and the same drift baseline file.

Measured offline on 2026-12-06 (this cloud host, best of five):

| Response | Python decode | Native decode |
| --- | ---: | ---: |
| MBet page, 10.4 MB, 100 events | 251 ms | 77 ms |
| Mozzartbet odds batch, 1.2 MB, 50 events | 32 ms | 12 ms |

The MBet parse after decoding (35 ms a page) is unchanged. Mozzartbet's
scrape time is its sequential request chain, not parsing: about 0.4 s of its
30 s comes back. The per-request timing in the scan cost report
(`docs/SCAN_COST.md`, `timing`) measures the real effect on the next scan.


## Handoff cost: the ledger moves by file

The server's Rust scan pays for more than the core.  Python encodes the
envelope, pipes it, parses the product and writes the ledger back, and on a
large ledger that costs more than the core itself.  `scripts/bench_handoff.py`
times those steps the way `server/rust_engine.py` takes them.  No operator
cache is committed, so `scripts/build_synthetic_corpus.py` builds the corpus
from the committed replay fixture: 80 disjoint slates (6,320 listings) run
through 16 scans with state fed back, ending at a 92 MB envelope with 16,002
ledger claims.  The real corpus above had 115 MB and 19,488 claims.

The mapping ledger was about 64 % of the envelope (59 MB) and 53 % of the
product (62 MB).  It crossed the boundary four times per scan: Python parsed
the file, encoded it into the envelope, parsed it back from the product and
wrote it again.

What changed:

- **Ledger by file.** `prepare` now sends `ledger_file` (the ledger's path)
  instead of `state.mapping_evidence`, and `run_pipeline` adds `ledger_out`,
  a temporary file next to the ledger.  The core reads the file (a missing
  file means no ledger, as `read_json` treats it).  When learning runs, the
  core writes the learned ledger to `ledger_out` and fsyncs it.
  `_apply_ledger` renames that file into place with `os.replace`, under the
  unchanged compare-and-swap on the ledger's stamp.  If another writer saved
  the ledger in the meantime, the rename is skipped and the scan notes it, as
  before.  Python never parses or encodes the ledger.  An unused temp file is
  removed on every path: no learning, a lost race, a core failure, a decode
  failure or an apply error.
- **Fail closed on the new inputs.** A ledger file the strict parser refuses
  (for example `NaN`, which Python's `json` accepts) fails the core, and the
  scan takes the Python fallback; the core never learns over an empty ledger.
  A binary built before this change ignores `ledger_file` and would run with
  no ledger.  It returns no `ledger_source: "file"`, so `run_pipeline` refuses
  its product and says to rebuild the binary.
- **`orjson` parses the product.** serde_json writes strict JSON (no NaN, no
  integers past 64 bits), so `orjson.loads` returns the same values as
  `json.loads`, about 40 % faster on the remaining 55 MB.  Encoding stays on
  stdlib `json`: `orjson.dumps` would turn a NaN setting into `null` where
  today it fails the core, and the encode is small once the ledger is gone.
- **The inline contract is unchanged.** `build_payload` still inlines the
  ledger by default, so the shadow capture and every parity harness keep a
  self-contained envelope.  The two new output keys (`ledger_file`,
  `ledger_source`) appear only when the input named a `ledger_file`.
  New `timings` keys: `ledger.read` (outside `total`, like `stdin.parse`) and
  `ledger.write`.

Medians of 9 runs plus a warmup, alternating paths, on a 4-core cloud VM.
`inline` is the old path and `file` the new one, with the same binary:

| step | inline (ms) | file (ms) |
|---|---:|---:|
| Python reads the ledger | 948.6 | 0.0 |
| Python encodes the envelope (match JSON pre-encoded on both paths) | 738.0 | 111.5 |
| subprocess (spawn, Rust parse, core, write) | 4,773.6 | 4,432.5 |
| — Rust stdin parse | 869.4 | 244.9 |
| — Rust ledger file read | — | 458.1 |
| — Rust stdout write | 402.5 | 166.0 |
| — Rust ledger file write | — | 284.2 |
| — core (`total` minus `ledger.write`) | 2,971.0 | 2,994.1 |
| Python parses the product | 1,576.0 | 439.9 |
| Python writes the ledger | 620.0 | 27.2 |
| **total** | **8,623.2** | **4,969.2** |
| envelope / product size | 92.2 / 117.7 MB | 33.4 / 55.1 MB |

The handoff plus core falls by 3.65 s (42 %); the handoff alone (total
minus the core) falls from 5.65 s to 1.98 s.  An earlier pass on the same
corpus read 7,916.7 → 4,724.9 ms.  On the Rust side the ledger costs the same
whether it comes from stdin or a file; all of the saving is Python work that
no longer happens.

Options measured and not taken:

- **MessagePack.** On the product without the ledger, `msgpack.unpackb`
  (329 ms) is no faster than `orjson.loads` (330 ms).  Python object creation
  dominates, not the parser.  Changing the wire format would cost a second
  serde path and the readable envelope the harnesses diff, for no gain.
- **A persistent worker process.** Spawning the binary costs 2.7 ms and its
  config load 2 ms on this VM (more on Windows, still milliseconds) against a
  multi-second run.  A worker that also kept state between scans
  would have to prove its cache matches the files and stores other writers
  change, which is the race `_apply_ledger` guards against today.
- **A PyO3 module.** It would save the pipe copy (a few hundred ms at most),
  but the product still has to become Python objects.  It would also add a
  maturin build to every operator install, including Windows, and an
  in-process crash would take the server down instead of falling back to
  Python.

Next steps worth measuring: the product's `matches` array (29 MB) becomes
Python dicts only to be served and cached as JSON again, so keeping it as raw
JSON bytes would remove most of the remaining parse.  The core's `ledger`
phase (≈450 ms) builds an intermediate `Value` that a direct serializer could
skip, the option phase 5 left out.

Reproduce:

```bash
cargo build --release --locked --bin bh-arb-rust
.venv/bin/python scripts/build_synthetic_corpus.py --out /tmp/bh-arb-synth --copies 80 --scans 16
.venv/bin/python scripts/bench_handoff.py /tmp/bh-arb-synth/post-scrape-input.json --runs 9
```

## False-merge replay

Python remains the sanctioned oracle. The Rust counterpart applies the same
machine-checkable ground truth after learning to a fixed point:

```bash
.venv/bin/python scripts/replay_mappings.py \
  tests/fixtures/replay/2026-11-03 --cold --check
.venv/bin/python scripts/replay_rust_mappings.py \
  tests/fixtures/replay/2026-11-03 --cold --check
```

Both report `false_merges: 0`, `pairs_unresolved: 0` and
`groups_verified: 1` on the committed corpus. `tests/rust_invariants.rs` proves
the verified-only pricing, sport, settlement, bookmaker, price-source,
missing-declaration and unchanged-threshold invariants.

## Server integration

Python owns all file and SQLite writes. `server/rust_engine.py` snapshots the
post-scrape input, invokes the binary and applies its canonical output to the
existing API state. The one file the core touches is a temporary ledger file
Python names and then renames into place (see "Handoff cost" above). The
core reads the mapping ledger from its file itself.

```bash
cargo build --release --locked --bin bh-arb-rust   # then just ./start.sh
BH_ARB_ENGINE=python ./start.sh                    # pin the Python engine
```

- With `BH_ARB_ENGINE` unset (the default) a scan runs the Rust core when
  `target/release/bh-arb-rust` (`bh-arb-rust.exe` on Windows; or
  `BH_ARB_RUST_BINARY`) exists. Before 2026-12-06 the default path had no
  `.exe`, so on Windows the core was never found and every scan quietly ran
  Python. When it does
  not, the scan uses the Python pipeline and logs one info line
  (`Rust post-scrape core is unavailable at …; using the Python pipeline`): no
  scan note and no error, so a fresh clone without cargo scans as before.
- `BH_ARB_ENGINE=rust` written out by name keeps the loud behaviour: a missing
  binary becomes the scan note
  `Rust engine selected but its binary is unavailable; using Python fallback`
  and a warning log, and with `BH_ARB_RUST_FALLBACK=false` the scan fails.
- `BH_ARB_ENGINE=python` pins the authoritative Python pipeline. Every parity
  harness does this itself: `scripts/post_scrape_oracle.py` and
  `scripts/capture_rust_shadow.py` set it for their own process, so neither can
  turn into Rust against Rust, and `tests/conftest.py` pins it for the suite.
- `BH_ARB_RUST_FALLBACK=true` (default) falls back only when the Rust core fails
  **before** any output is applied. A failure while applying output fails the
  scan; it never falls through over half-mutated state.
- `BH_ARB_RUST_FALLBACK=false` makes a Rust-core failure fail closed, and a
  missing binary fail the scan even when the engine was not chosen explicitly.
- The output is decoded into the server's own types (the review queue into
  `CandidateReview`, the feed-diagnostic reports, the price-guard drop count)
  inside the fallback boundary, before anything is applied.
- Prematch and live scans scrape concurrently, but the snapshot → Rust run →
  apply section is serialised across modes (`_rust_post_scrape_lock` in
  `server/api.py`). A snapshot is therefore never older than the last applied
  Rust output, and scraping is not slowed.
- Apply is per mode: only this feed's entries of the shared diagnostic maps
  are replaced; the shared opportunity history gets this scan's summary
  prepended, as in Python; the in-memory pairing trend is sent with the
  snapshot and extended, not restarted.
- Stores other writers touch are never overwritten from the snapshot: the
  mapping ledger is written only when learning ran **and** the file is
  unchanged since the snapshot (otherwise the scan notes that its learning was
  not saved); expired deep-link proofs are pruned from the live store under its
  lock; closing-line bet updates are compare-and-swap against the payload Rust
  read.
- The server sends `CLOSING_CAPTURE_CUTOFF_MINUTES` and `CANDIDATE_QUEUE_MAX`
  with the other env-backed settings; `tests/test_engine_capabilities.py` pins
  every threshold and price source in `config/engine_capabilities.json` to the
  Python constant it copies.
- Publish accounting is shared with the Python path (`_scan_metrics_stage`,
  `_feed_diagnostics_accounting`, `_publish_stage`): the same Prometheus
  series, the scan-complete `drops` field and a stage line of `scrape …
  rust_wait · rust · apply · total` (plus `candidates` from the tail).
- `tests/test_rust_engine.py` runs seeded Rust-mode scans through `run_scan`:
  `/api/results`, a non-empty review queue through `/api/candidates` and
  `/api/health`, the history row and candidate-trend point, trend continuity
  across two scans, and a concurrent prematch + live pair.

## One-scan shadow evidence

The shadow command performs exactly one normal Python-authoritative scan
(pinned with `BH_ARB_ENGINE=python`, like the oracle), captures
the real post-scrape boundary, and runs Rust offline over that captured input.
The capture is a hook the script installs on that one scan; the server's scan
path has no capture switch.
It freezes the clock for both sides and makes no second bookmaker request.

```bash
.venv/bin/python scripts/capture_rust_shadow.py prematch \
  --rust "$PWD/target/release/bh-arb-rust" \
  --out /tmp/bh-arb-shadow
```

The output directory contains the captured input, both canonical products and a
`report.json` with the difference count and measured durations. The authoritative
path is not switched by this command. Re-run only the Rust side after a code
change, with no bookmaker traffic:

```bash
.venv/bin/python scripts/replay_shadow_diff.py /tmp/bh-arb-shadow \
  --rust "$PWD/target/release/bh-arb-rust"
```
