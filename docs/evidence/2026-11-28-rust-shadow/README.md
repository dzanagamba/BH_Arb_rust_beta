# Rust shadow evidence — 2026-11-28

One normal Python-authoritative prematch scan was run at a frozen clock
(`2026-11-28T10:14:28.292817`). Its post-scrape boundary, pre-scan state and
authoritative canonical output were captured. The Rust core then processed that
captured input offline; **no second scan and no bookmaker request was made for
the Rust side**.

## Commands

```bash
# One real scan, Python authoritative (the only bookmaker traffic)
.venv/bin/python scripts/capture_rust_shadow.py prematch \
  --rust "$PWD/target/release/bh-arb-rust" \
  --out /tmp/bh-arb-shadow-prematch

# Offline Rust replay and comparison
.venv/bin/python scripts/replay_shadow_diff.py /tmp/bh-arb-shadow-prematch
```

The second command wrote `replay-report.json` (committed here). The large
captured input and both canonical products stay outside git; the committed
synthetic scenarios and scripts reproduce the offline half on any checkout.

## Result

| Measure | Value |
|---|---:|
| Matches at the boundary | 10,174 |
| Groups | 1,707 |
| Surebets | 18 |
| Review queue (cap) | 2,000 |
| Learned ledger claims | 7,503 |
| Unexplained domain-output differences | **0** |
| Python whole scan (including scrape) | 87.095 s |
| Python scrape stage | 32.494 s |
| Python post-scrape to publish | 38.042 s |
| Python candidate tail | 16.381 s |
| Python post-scrape total | 54.423 s |
| Rust complete post-scrape replay | **47.039 s** |

The Rust core was 7.384 s (13.6 %) faster on this one frozen corpus, including
the review-candidate tail. That is a single measured scan, not a general speed
claim; correctness and the zero-difference result are the acceptance evidence.

## Defects found only by the real corpus

- `time::datetime_utc` passed microseconds where chrono expects nanoseconds,
  truncating every fractional timestamp. Fixed with a round-trip unit test.
- The gate's league-fingerprint resolver used Rust set lexicographic order
  instead of Python's proper-subset relation; 53 groups changed membership.
  Fixed with a regression test.
- RapidFuzz's equal-length reverse pass was missing from `partial_ratio`,
  changing an allowlisted alias verdict at the candidate cap boundary. Fixed
  with an exact-score regression test.
- Python's `json.dumps(str)` escapes non-ASCII in the manual SportPlus ticket
  script; the Rust script emitted literal UTF-8. Fixed with a string/number
  quoting helper and tests.
- An empty deep-link proof store is absent rather than an empty JSON object in
  the Python product; the capture boundary now omits it.

After these fixes all groups, evidence, ledger claims, listings, surebets,
stakes, destinations, diagnostics, candidate cards, persisted API-facing files
and state stores compare exactly. Only run labels and measured durations differ
between the two products.
