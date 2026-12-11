# Dated sport/market admissibility audit (N3-2)

Admissibility is evidence-first. The rule was fixed before the expansion and is
not tunable:

> A sport is admissible only when at least three of the enabled books publish at
> least three comparable full-match families **under the same settlement**. A
> market family is enabled only after its own dated evidence.

N3-2 makes that one-off measurement repeatable. It does not change the rule, a
parser, the registry, `ENABLED_SPORTS` or `ENABLED_MARKETS`. A changed feed is a
prompt for a human re-measurement and a new evidence row, never an automatic
admission.

## Report

`engine/admissibility.py` builds a stable, offline report from the shipped dated
evidence:

| Source | What it proves |
|---|---|
| `docs/evidence/2026-11-04-football-lines.json` | Measured cross-book coverage for the 0.5/4.5/5.5 goal lines. |
| `docs/evidence/2026-11-04-prematch-scan.json` | Dated football scan used as the evidence row for the remaining enabled football markets. |
| `config/bookmaker_markets.json` | Registry declarations per book for each enabled football market. |

Every enabled sport and market entry carries `evidence.path`,
`evidence.observed_at` and `evidence.available`. The report also records:

* per-book `families` counts and `settlements`;
* `qualifying_books` and the `admissible`/`admitted` status;
* `missing_families` (a canonical family absent from all measured books);
* per-market `declared_books` (prematch/live) and measured `price_sources`.

`first_half_ou` and `second_half_ou` are parsed outside the registry, so their
`declared_books` lists are empty. Their evidence row is the dated prematch
scan, and their `note` names the 2026-11-28 capture
(`docs/evidence/2026-11-28-half-totals/`, lines 0.5/1.5/2.5).

The report is a measurement record. The code still decides what is enabled.

## Baseline and change detection

The dated snapshot is
`docs/evidence/2026-12-11-admissibility-baseline-football-only.json` (football
is the only sport priced since 2026-12-11; the earlier multi-sport baseline
`2026-11-28-admissibility-baseline-half-totals.json` stays in
`docs/evidence/` untouched as the dated record of that measurement).
`detect_changes` compares a fresh report with it:

**Failures** (exit 1)

* an admitted sport or market is no longer admitted;
* a previously measured family disappears for a book, or a qualifying book
  drops below three comparable families;
* a sport family's or an enabled market's settlement changes;
* a measured price source for an admitted line disappears;
* the shipped baseline or the current report uses a different rule
  (`min_books != 3`, `min_families != 3`, `same_settlement != true`,
  `auto_admit != false`), or the baseline has a different `schema_version`;
* an enabled sport or market has no available dated evidence row.

**Warnings** (exit 0, visible in the report)

* a new family, book, price source, sport or market appears without evidence;
* a book stops declaring an admitted market in the registry
  (`declared_book_family_disappeared`).

A warning never changes an `admitted` flag. A new family remains unpriced until
a human updates the parser, the evidence and the registry, and the code change
is reviewed.

## Commands

```bash
# Offline report (default: print JSON)
python scripts/audit_admissibility.py

# CI / local gate: exit 1 on a disappeared admitted family or a changed rule
python scripts/audit_admissibility.py --check

# Write the report to a dated artifact
python scripts/audit_admissibility.py --out docs/evidence/2026-11-05-admissibility-report.json

# After a reviewed re-measurement, record a new baseline (never enables anything)
python scripts/audit_admissibility.py --write-baseline \
  --baseline docs/evidence/2026-11-XX-admissibility-baseline.json
```

`/api/health.admissibility_audit` exposes the same check as a bounded block:
status, failure/warning counts, per-sport admission flags and per-market
evidence paths. It never contains the full per-book report.

## Scheduled re-measurement

CI (started by hand) runs `--check`, so a code or registry change
that loses an admitted family fails before it reaches a deployment. The live
network probe that used to feed this audit (`scripts/measure_sports.py`) was
deleted with the non-football sports on 2026-12-11; a fresh football
measurement is a dated scan/registry capture under `docs/evidence/`, reviewed
by a human before `--write-baseline` records a new baseline. A timer must
never run `--write-baseline` unattended. The same rule applies to a new
market: the audit only shows the gap.

## Non-football sports removed (2026-12-11)

Basketball and tennis were removed by operator decision: the scanner prices
football only, the non-football parsers, market families and probe are gone,
and the report carries the single football sport row. Ice hockey was never
enabled (the dated measurement reached only two books at three families) and
is likewise absent. Re-adding a sport would be a new admission under the rule
above, with fresh dated evidence — never a threshold change.
