"""Build a large synthetic post-scrape envelope for handoff benchmarks.

``scripts/build_rust_corpus.py`` needs a restored operator cache.  This script
needs nothing but the committed replay fixture: it clones
``tests/fixtures/replay/2026-11-04/prematch.json`` into ``--copies`` disjoint
slates (every team name gets a per-copy prefix word and every kickoff a
per-copy shift, so copies never pair with each other), jitters the prices,
rotates ``--rotate`` slates out per scan so the ledger keeps learning, and
runs the Rust core ``--scans`` times, feeding each output's state back in as
the next scan's snapshot.  The persisted state (mapping ledger, stale-price
store, diagnostics, opportunity history) therefore grows the way it does in a
running server, and the final envelope has the shape and roughly the size of a
real one.

It is a benchmark corpus for the Python <-> Rust handoff, not a parity fixture
and not a scan: no bookmaker is contacted and no runtime state is written.

Usage::

    .venv/bin/python scripts/build_synthetic_corpus.py --out /tmp/bh-arb-synth
    .venv/bin/python scripts/bench_handoff.py /tmp/bh-arb-synth/post-scrape-input.json
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "tests/fixtures/replay/2026-11-04/prematch.json"

_SYLLABLES = ["ka", "lo", "mir", "zen", "tor", "vas", "qui", "bra", "del", "nok", "sa", "rum"]


def _word(index: int) -> str:
    rng = random.Random(index)
    return "".join(rng.choice(_SYLLABLES) for _ in range(3)).capitalize() + str(index)


def build_matches(copies: int, scan: int, rotate: int = 0) -> list[dict[str, Any]]:
    base = json.loads(FIXTURE.read_text(encoding="utf-8"))["matches"]
    rng = random.Random(1000 + scan)
    rows: list[dict[str, Any]] = []
    for k in range(scan * rotate, scan * rotate + copies):
        prefix = _word(k)
        shift = timedelta(hours=2 * (k % copies))
        for row in base:
            clone = copy.deepcopy(row)
            for key in ("home_team", "away_team"):
                clone[key] = f"{prefix} {clone[key]}"
            for key in ("home_team_normalized", "away_team_normalized"):
                clone[key] = ""
            if clone.get("kickoff"):
                clone["kickoff"] = (
                    datetime.fromisoformat(clone["kickoff"]) + shift
                ).isoformat()
            for key in ("event_id", "match_code"):
                if clone.get(key):
                    clone[key] = f"{clone[key]}{k:04d}"
            for market in clone.get("markets") or []:
                for odd in market.get("odds") or []:
                    if isinstance(odd.get("value"), (int, float)) and rng.random() < 0.3:
                        odd["value"] = round(max(1.01, odd["value"] * rng.uniform(0.97, 1.03)), 2)
            rows.append(clone)
    return rows


def envelope(matches: list[dict[str, Any]], state: dict[str, Any], now: str) -> dict[str, Any]:
    caps = json.loads((REPO / "config/engine_capabilities.json").read_text(encoding="utf-8"))
    thresholds = caps["thresholds"]
    books = sorted({row["bookmaker"] for row in matches})
    counts: dict[str, int] = {}
    for row in matches:
        counts[row["bookmaker"]] = counts.get(row["bookmaker"], 0) + 1
    return {
        "schema": 1,
        "scenario": "synthetic-handoff-corpus",
        "mode": "prematch",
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
            "bookmakers": books,
            "progress": {},
            "counts": counts,
            "errors": [],
            "notes": [],
            "not_observed": [],
        },
        "matches": matches,
    }


def next_state(output: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    state = {
        "feed_integrity": output["feed_integrity"],
        "stale_price_state": output["stale_price_state"],
        "coverage_budget": output["coverage_budget"],
        "opportunity_metrics": output["opportunity_metrics"],
        "suppressed_candidates": {"decisions": {}, "premises": {}},
        "pairing_trend": output.get("pairing_trend") or {},
        "bets": [],
        "deep_link_verifications": None,
    }
    ledger = output.get("ledger") or previous.get("mapping_evidence")
    if ledger:
        state["mapping_evidence"] = ledger
    return state


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--copies", type=int, default=80)
    parser.add_argument("--scans", type=int, default=12)
    parser.add_argument(
        "--rotate",
        type=int,
        default=40,
        help="slates replaced per scan; new team names grow the mapping ledger",
    )
    parser.add_argument("--rust", type=Path, default=REPO / "target/release/bh-arb-rust")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    start = datetime.fromisoformat("2026-11-04T19:41:00")
    state: dict[str, Any] = {}
    payload: dict[str, Any] = {}
    for scan in range(args.scans):
        now = (start + timedelta(minutes=5 * scan)).isoformat()
        payload = envelope(build_matches(args.copies, scan, args.rotate), state, now)
        if scan == args.scans - 1:
            break
        completed = subprocess.run(
            [str(args.rust), "--root", str(REPO)],
            input=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(),
            capture_output=True,
            check=True,
        )
        output = json.loads(completed.stdout)
        state = next_state(output, state)
        print(f"scan {scan}: groups={len(output['groups'])} surebets={len(output['surebets'])}")

    target = args.out / "post-scrape-input.json"
    target.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    claims = len((payload["state"].get("mapping_evidence") or {}).get("claims") or {})
    print(target, target.stat().st_size, "matches", len(payload["matches"]), "claims", claims)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
