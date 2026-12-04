"""Rebuild a real post-scrape envelope offline from a restored operator cache.

This is the benchmark corpus builder, not a test fixture and not a scan.  It
reads one operator cache directory **read-only** — the last scan, the mapping
evidence ledger and the persisted guard/diagnostics state — and writes a single
`post-scrape-input.json` envelope: the exact input the Rust core consumes
(benchmark it with ``scripts/bench_rust_pipeline.py``).  It never contacts a
bookmaker, never calls ``run_scan``, and never writes to the cache.

The match rows are the listings that scan cached, with the post-scrape
enrichment fields blanked back to the scrape boundary; the state files are the
operator's own.  It stands in for the missing ``/tmp/opencode/bh-arb-shadow``
capture.

Usage::

    .venv/bin/python scripts/build_rust_corpus.py --out /tmp/opencode/bh-arb-real
    .venv/bin/python scripts/bench_rust_pipeline.py \
        /tmp/opencode/bh-arb-real/post-scrape-input.json --runs 9
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_CACHE_ROOT = Path("/home/nedim/BH_Arb")


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_optional(path: Path):
    return read(path) if path.is_file() else None


def build(cache_root: Path, repo: Path = REPO) -> dict:
    scan = read(cache_root / "cache/last_scan.json")
    matches = scan["matches"]
    # The scrape boundary carries no pipeline enrichment.
    for row in matches:
        for key in (
            "home_team_normalized",
            "away_team_normalized",
            "league_normalized",
            "country_normalized",
        ):
            row[key] = ""
        row["category_tags"] = []
        for market in row.get("markets") or []:
            market["stale_price"] = False
            market["stale_reason"] = ""
            for odd in market.get("odds") or []:
                odd["stale_price"] = False
                odd["stale_reason"] = ""

    caps = read(repo / "config/engine_capabilities.json")
    thresholds = caps["thresholds"]
    per_bookie = scan.get("per_bookie") or {}
    now = scan["scan_time"]

    ledger = read(cache_root / "config/generated/mapping_evidence.json")
    deep = read_optional(cache_root / "cache/deep_link_verifications.json")
    state = {
        "mapping_evidence": ledger,
        "deep_link_verifications": deep or None,
        "feed_integrity": read(cache_root / "cache/feed_integrity.json"),
        "stale_price_state": read(cache_root / "cache/stale_price_state.json"),
        "coverage_budget": read(cache_root / "cache/coverage_budget.json"),
        "opportunity_metrics": read(cache_root / "cache/opportunity_metrics.json"),
        "suppressed_candidates": {"decisions": {}, "premises": {}},
        "pairing_trend": {},
        "bets": [],
    }
    return {
        "schema": 1,
        "scenario": "real-offline-reconstruction",
        "mode": scan.get("mode") or "prematch",
        "now": now,
        "integrity_now": now,
        "pricing_now": now,
        "settings": {
            "auto_learn": thresholds["auto_learn_mappings"],
            "min_learn_matches": thresholds["min_learn_matches"],
            "enabled_markets": sorted(caps["markets"].keys()),
            "price_guard": True,
            "investment": thresholds["default_investment"],
            "dust_profit_percent": thresholds["dust_profit_percent"],
            "odds_ttl_seconds": thresholds["odds_ttl_seconds"],
            "live_odds_ttl_seconds": thresholds["live_odds_ttl_seconds"],
            "stale_unchanged_scans": thresholds["stale_unchanged_scans"],
            "closing_capture_cutoff_minutes": 0,
            "candidate_queue_max": 2000,
            "measured_twins": [],
        },
        "state": state,
        "unmapped_markets_before": {},
        "unmapped_in_family_before": {},
        "unmapped_markets": {},
        "unmapped_in_family": {},
        "scrape": {
            "bookmakers": sorted(per_bookie),
            "progress": {},
            "counts": per_bookie,
            "errors": [],
            "notes": [],
            "not_observed": [],
        },
        "matches": matches,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="output directory; writes post-scrape-input.json there",
    )
    parser.add_argument(
        "--cache-root",
        type=Path,
        default=DEFAULT_CACHE_ROOT,
        help="operator checkout holding cache/ and config/generated/ (read-only)",
    )
    args = parser.parse_args()
    payload = build(args.cache_root)
    args.out.mkdir(parents=True, exist_ok=True)
    output = args.out / "post-scrape-input.json"
    output.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    matches = payload["matches"]
    print(
        output,
        output.stat().st_size,
        "matches",
        len(matches),
        "books",
        len(payload["scrape"]["bookmakers"]),
        "now",
        payload["now"],
    )
    print("ledger claims", len(payload["state"]["mapping_evidence"].get("claims") or {}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
