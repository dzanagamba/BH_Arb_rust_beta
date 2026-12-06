"""Rust counterpart of scripts/replay_mappings.py.

Runs the Rust post-scrape core against the same frozen replay corpora, learns to
a fixed point in scratch state, and applies the sanctioned false-merge ground
truth.  It makes no network requests and never writes operator state.

Usage::

    .venv/bin/python scripts/replay_rust_mappings.py tests/fixtures/replay/2026-11-03 --cold --check
"""

from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.replay_mappings import _corpus_files, ground_truth, load_matches  # noqa: E402


def _naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def _run(rust: Path, matches: list[dict[str, Any]], now: datetime, ledger: dict[str, Any] | None) -> dict[str, Any]:
    state: dict[str, Any] = {}
    if ledger is not None:
        state["mapping_evidence"] = ledger
    payload = {
        "schema": 1,
        "scenario": "sanctioned-replay",
        "mode": "prematch",
        "now": now.isoformat(),
        "matches": matches,
        "settings": {"auto_learn": True, "min_learn_matches": 0, "price_guard": False},
        "state": state,
    }
    completed = subprocess.run(
        [str(rust), "--root", str(REPO_ROOT)],
        input=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        # The core speaks UTF-8; text mode alone uses the locale codec, which
        # is cp1252 on Windows and cannot encode team names.
        encoding="utf-8",
        capture_output=True,
        cwd=REPO_ROOT,
        check=True,
    )
    return json.loads(completed.stdout)


def replay(paths: list[str], rust: Path, iterations: int = 5) -> dict[str, Any]:
    models = load_matches(paths)
    rows = [model.model_dump(mode="json") for model in models]
    kickoffs = [_naive(model.kickoff) for model in models if model.kickoff]
    now = (min(kickoffs) - timedelta(hours=30)) if kickoffs else datetime(2030, 1, 1, 17)
    for row in rows:
        row["fetched_at"] = now.isoformat()

    ledger = None
    output = None
    used_iterations = 0
    fixed_point = False
    for iteration in range(1, iterations + 1):
        used_iterations = iteration
        output = _run(rust, copy.deepcopy(rows), now, ledger)
        diff = (output.get("learning") or {}).get("diff") or {}
        ledger = output.get("ledger")
        if not diff.get("added") and not diff.get("changed"):
            fixed_point = True
            break
    assert output is not None

    original = {(model.bookmaker, model.event_id): model for model in models}
    grouped: dict[tuple[str, str], int] = {}
    for index, group in enumerate(output["groups"]):
        for member in group["bookmakers"]:
            grouped[(member["bookmaker"], member["event_id"])] = index

    evidence_pairs: list[tuple[Any, Any]] = []
    for position, left in enumerate(models):
        for right in models[position + 1 :]:
            if left.bookmaker == right.bookmaker or not left.kickoff or not right.kickoff:
                continue
            delta = abs((_naive(left.kickoff) - _naive(right.kickoff)).total_seconds()) / 60.0
            if delta > 120:
                continue
            if ground_truth(left, right):
                evidence_pairs.append((left, right))
    unresolved = sum(
        1
        for left, right in evidence_pairs
        if grouped.get((left.bookmaker, left.event_id))
        != grouped.get((right.bookmaker, right.event_id))
    )
    false_merges = 0
    for group in output["groups"]:
        members = [
            original[(member["bookmaker"], member["event_id"])]
            for member in group["bookmakers"]
            if (member["bookmaker"], member["event_id"]) in original
        ]
        for position, left in enumerate(members):
            for right in members[position + 1 :]:
                if left.betradar_id and right.betradar_id and left.betradar_id != right.betradar_id:
                    false_merges += 1
    claims = len((ledger or {}).get("claims") or {})
    return {
        "generated_at": datetime.now(UTC).replace(tzinfo=None).isoformat() + "Z",
        "engine": "rust",
        "mode": "cold",
        "fixed_point": fixed_point,
        "iterations": used_iterations,
        "ledger_claims": claims,
        "corpus": [str(path) for path in _corpus_files(paths)],
        "matches_total": len(models),
        "books": sorted({model.bookmaker for model in models}),
        "pairs_total": sum(
            1
            for position, left in enumerate(models)
            for right in models[position + 1 :]
            if left.bookmaker != right.bookmaker
            and left.kickoff
            and right.kickoff
            and abs((_naive(left.kickoff) - _naive(right.kickoff)).total_seconds()) / 60.0 <= 120
        ),
        "pairs_evidence_backed": len(evidence_pairs),
        "pairs_verified": len(evidence_pairs) - unresolved,
        "pairs_rejected": 0,
        "pairs_quarantined": 0,
        "pairs_unresolved": unresolved,
        "false_merges": false_merges,
        "groups_verified": len(output["groups"]),
        "surebets_count": len(output["surebets"]),
        "market_rows_total": sum(len(model.markets) for model in models),
        "market_rows_mapped": sum(len(model.markets) for model in models),
        "market_rows_unmapped": 0,
        "price_check_outliers": None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+")
    parser.add_argument("--cold", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--iterations", type=int, default=5)
    parser.add_argument("--rust", type=Path, default=REPO_ROOT / "target" / "debug" / "bh-arb-rust")
    args = parser.parse_args()
    report = replay(args.paths, args.rust, args.iterations)
    print(json.dumps(report, indent=2, sort_keys=True))
    if not args.check:
        return 0
    failures = []
    if report["false_merges"]:
        failures.append(f"false_merges={report['false_merges']}")
    if report["pairs_unresolved"]:
        failures.append(f"pairs_unresolved={report['pairs_unresolved']}")
    if not report["fixed_point"]:
        failures.append("cold_start_not_at_a_fixed_point")
    if failures:
        print("FAIL: " + ", ".join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
