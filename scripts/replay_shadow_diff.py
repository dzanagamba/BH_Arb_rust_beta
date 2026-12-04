"""Re-run the Rust side of a saved shadow scan without contacting a bookmaker.

The Python-authoritative product and captured post-scrape input from
``scripts/capture_rust_shadow.py`` are reused verbatim. This is how a reviewer
reproduces shadow parity evidence after a code change without a second scan.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.differential_post_scrape import _changed_bets, _diff, _normalise  # noqa: E402
from server import rust_engine  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--rust", type=Path, default=ROOT / "target" / "release" / "bh-arb-rust")
    args = parser.parse_args()
    os.environ["BH_ARB_RUST_BINARY"] = str(args.rust)
    payload = json.loads((args.directory / "post-scrape-input.json").read_text(encoding="utf-8"))
    # The capture predates the empty-proof-store normalization; an empty store
    # is equivalent to no file and never changes a gate verdict.
    if not payload.get("state", {}).get("deep_link_verifications"):
        payload.get("state", {}).pop("deep_link_verifications", None)
    python_output = json.loads((args.directory / "python-output.json").read_text(encoding="utf-8"))
    python_output["bets"] = _changed_bets(
        python_output, (payload.get("state") or {}).get("bets")
    )
    # Scenario labels are run metadata, not domain output.
    python_output["scenario"] = payload.get("scenario")
    started = time.perf_counter()
    rust_output = rust_engine.run_pipeline(payload)
    seconds = time.perf_counter() - started
    (args.directory / "rust-output-replay.json").write_text(
        json.dumps(rust_output, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    differences = _diff(_normalise(python_output), _normalise(rust_output))
    report = {
        "schema": 1,
        "replayed_without_bookmaker_traffic": True,
        "rust_seconds": round(seconds, 3),
        "differences": len(differences),
        "examples": differences[:100],
    }
    path = args.directory / "replay-report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 1 if differences else 0


if __name__ == "__main__":
    raise SystemExit(main())
