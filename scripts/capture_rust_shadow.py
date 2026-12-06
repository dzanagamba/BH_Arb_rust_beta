"""One real-scan shadow comparison with no extra bookmaker traffic.

Python remains authoritative and performs exactly one normal ``run_scan``.  A
hook installed by this script (not by the server) captures the normalized
post-scrape input and pre-scan state at the real boundary; the Rust core then
processes that captured input offline.  Both sides
use the same frozen clock so every trust/state comparison is deterministic.

Usage::

    .venv/bin/python scripts/capture_rust_shadow.py prematch --out /tmp/bh-arb-shadow
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.differential_post_scrape import _changed_bets, _diff, _normalise  # noqa: E402
from server import api, rust_engine  # noqa: E402


def _freeze_clock(now: datetime) -> None:
    from engine import arbitrage, mapping_evidence, mapping_learner, timeutil

    api.utcnow = lambda: now  # type: ignore[assignment]
    arbitrage.utcnow = lambda: now  # type: ignore[assignment]
    mapping_learner.utcnow = lambda: now  # type: ignore[assignment]
    mapping_evidence.utcnow = lambda: now  # type: ignore[assignment]
    timeutil.utcnow = lambda: now  # type: ignore[assignment]


def _install_capture_hook(input_path: Path) -> None:
    """Write the Rust envelope at the post-scrape boundary of this one scan.

    `_scan_guard_notes` is the last scrape-side step before the post-scrape
    pipeline, and `_unmapped_snapshot` is the scan's own unmapped-counter
    baseline; wrapping both seams keeps the capture out of the server's scan
    path entirely.
    """
    baseline: dict[str, Any] = {}
    snapshot = api._unmapped_snapshot
    guard_notes = api._scan_guard_notes

    def capturing_snapshot() -> tuple[dict[str, int], dict[str, int]]:
        result = snapshot()
        baseline["unmapped"] = (dict(result[0]), dict(result[1]))
        return result

    def capturing_guard_notes(state: Any, all_matches: list[Any], per_bookie: dict[str, int]) -> None:
        guard_notes(state, all_matches, per_bookie)
        frozen = api.utcnow()
        prepared = rust_engine.build_payload(
            state.mode,
            all_matches,
            now=state.scan_started_at,
            status=state.status,
            per_bookie=state.per_bookie,
            not_observed=api._setup_only_failures(state),
            unmapped_before=baseline["unmapped"],
            integrity_now=frozen,
            pricing_now=frozen,
        )
        input_path.parent.mkdir(parents=True, exist_ok=True)
        input_path.write_bytes(prepared.render())

    api._unmapped_snapshot = capturing_snapshot  # type: ignore[assignment]
    api._scan_guard_notes = capturing_guard_notes  # type: ignore[assignment]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    # Live (in-play) matches were removed (2026-12); this calls run_scan
    # directly, past the server's refusal, so it refuses live itself.
    parser.add_argument("mode", choices=["prematch"])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rust", type=Path, default=rust_engine.default_binary("release"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    input_path = args.out / "post-scrape-input.json"
    python_path = args.out / "python-output.json"
    rust_path = args.out / "rust-output.json"
    report_path = args.out / "report.json"

    # The shadow's authoritative side is Python by definition: the server
    # default is Rust now, so pin the engine instead of relying on it.
    os.environ["BH_ARB_ENGINE"] = "python"
    os.environ["BH_ARB_RUST_BINARY"] = str(args.rust)
    _install_capture_hook(input_path)

    # Restore the operator's normal state before freezing the shadow clock.
    from server.app import _restore_state

    _restore_state()
    now = datetime.now(UTC).replace(tzinfo=None)
    _freeze_clock(now)

    started = time.perf_counter()
    asyncio.run(api.run_scan(args.mode, scheduled=False))
    python_seconds = time.perf_counter() - started
    python_output = rust_engine.capture_output(args.mode)
    python_path.write_text(
        json.dumps(python_output, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if not input_path.exists():
        raise SystemExit("scan did not reach the post-scrape capture boundary")

    payload = json.loads(input_path.read_text(encoding="utf-8"))
    python_output["bets"] = _changed_bets(
        python_output, (payload.get("state") or {}).get("bets")
    )
    started = time.perf_counter()
    rust_output = rust_engine.run_pipeline(payload)
    rust_seconds = time.perf_counter() - started
    rust_path.write_text(
        json.dumps(rust_output, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    differences = _diff(_normalise(python_output), _normalise(rust_output))
    report: dict[str, Any] = {
        "schema": 1,
        "mode": args.mode,
        "fixed_now": now.isoformat(),
        "python_authoritative": True,
        "extra_bookmaker_scans": 0,
        "python_seconds": round(python_seconds, 3),
        "rust_seconds": round(rust_seconds, 3),
        "matches": len(python_output["matches"]),
        "groups": len(python_output["groups"]),
        "surebets": len(python_output["surebets"]),
        "candidates": len(python_output["candidates"]),
        "differences": len(differences),
        "examples": differences[:100],
        "status_errors": python_output["status"].get("errors") or [],
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 1 if differences else 0


if __name__ == "__main__":
    raise SystemExit(main())
