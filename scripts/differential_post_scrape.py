"""Differential parity harness for the Python and Rust post-scrape pipelines.

The Python side is always the authoritative oracle.  Each scenario is run in a
fresh process with redirected runtime state and a fixed clock; the Rust core
receives the identical normalized listings and state snapshot.  Only documented
run metadata (scrape progress/cost and monotonic timings) is ignored.

Usage::

    .venv/bin/python scripts/differential_post_scrape.py
    .venv/bin/python scripts/differential_post_scrape.py SCENARIO.json --rust target/debug/bh-arb-rust
"""

from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
ORACLE = REPO_ROOT / "scripts" / "post_scrape_oracle.py"
DEFAULT_SCENARIOS = REPO_ROOT / "tests" / "fixtures" / "rust_parity" / "scenarios"


def _load_rows(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    if "matches" in scenario:
        rows = scenario["matches"]
    else:
        payload = json.loads((REPO_ROOT / scenario["fixture"]).read_text(encoding="utf-8"))
        rows = payload.get("matches") if isinstance(payload, dict) else payload
    rows = copy.deepcopy(rows)
    settings = scenario.get("settings") or {}
    if settings.get("stamp_fetched_at"):
        now = str(scenario.get("now") or "2026-11-05T17:00:00")
        parsed = datetime.fromisoformat(now.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(UTC).replace(tzinfo=None)
        for row in rows:
            row["fetched_at"] = parsed.isoformat()
    # run_scan flattens adapter results in declaration order, not scenario or
    # adapter-completion order.  The Rust core starts at that exact boundary.
    capabilities = json.loads((REPO_ROOT / "config" / "engine_capabilities.json").read_text(encoding="utf-8"))
    ranks = {book: int(entry["rank"]) for book, entry in capabilities["books"].items()}
    rows.sort(key=lambda row: ranks.get(str(row.get("bookmaker") or ""), len(ranks)))
    return rows


def _rust_input(scenario: dict[str, Any]) -> dict[str, Any]:
    now = scenario.get("now") or "2026-11-05T17:00:00"
    clocks = scenario.get("clocks")
    clocks = clocks if isinstance(clocks, dict) else {}
    return {
        "schema": 1,
        "scenario": scenario.get("name"),
        "mode": scenario.get("mode") or "prematch",
        "now": now,
        # Frozen phase clocks keep the differential deterministic.  Production
        # omits them and the core takes the wall clock at each phase.
        "integrity_now": clocks.get("integrity_now") or now,
        "pricing_now": clocks.get("pricing_now") or now,
        "matches": _load_rows(scenario),
        "settings": scenario.get("settings") or {},
        "state": scenario.get("state") or {},
        "unmapped_markets": scenario.get("unmapped_markets") or {},
        "unmapped_in_family": scenario.get("unmapped_in_family") or {},
        "deeplinks": scenario.get("deeplinks"),
        "config_overrides": scenario.get("config_overrides") or {},
    }


def _changed_bets(output: dict[str, Any], original_bets: Any) -> list[dict[str, Any]]:
    """The bets a scan actually changed, derived from the pre-scan payload.

    Rust returns only changed bets now; the Python oracle still returns the
    whole store.  Filtering the oracle's rows by the input snapshot compares
    the same domain fact on both sides.
    """
    original = {
        str(bet.get("id")): bet
        for bet in (original_bets or [])
        if isinstance(bet, dict) and bet.get("id")
    }
    return [
        bet
        for bet in (output.get("bets") or [])
        if isinstance(bet, dict) and original.get(str(bet.get("id"))) != bet
    ]


def _normalise(value: Any, path: tuple[str, ...] = ()) -> Any:
    if isinstance(value, dict):
        result = {key: _normalise(item, (*path, key)) for key, item in value.items()}
        if path == ():
            # Per-phase wall-clock timings are run metadata, outside the domain
            # contract.  `cache` and `history` were duplicated products: the
            # server derives its cache from matches/surebets/groups and writes
            # its own history row, so they are no longer on the wire.
            for key in ("timings", "cache", "history"):
                result.pop(key, None)
        # Scrape completion order and wall timings are outside the post-scrape
        # boundary.  Everything else remains part of the parity contract.
        if path == ("status",):
            for key in ("bookmakers_done", "bookmaker_progress", "stage_seconds", "current_bookmaker"):
                result.pop(key, None)
        if path == ("history",):
            for key in ("duration_seconds", "cache_bytes", "scan_id", "rss_bytes"):
                result.pop(key, None)
        result.pop("per_bookie", None) if not path else None
        # D5: ``consensus_odds`` is stamped by the server after pricing, for
        # both engines alike (``server.api``); the raw core carries null and
        # the oracle's ``run_scan`` carries the stamped value. Like
        # ``first_seen_at`` it is display-only and outside this boundary.
        result.pop("consensus_odds", None)
        return result
    if isinstance(value, list):
        return [_normalise(item, path) for item in value]
    return value


def _diff(left: Any, right: Any, path: str = "$", out: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    if out is None:
        out = []
    if len(out) >= 100:
        return out
    if type(left) is not type(right):
        # JSON has one number type; Python's parser distinguishes int/float,
        # which is not a domain difference for this contract.
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            if float(left) != float(right):
                out.append({"path": path, "python": left, "rust": right})
            return out
        out.append({"path": path, "python": left, "rust": right})
        return out
    if isinstance(left, dict):
        for key in sorted(set(left) | set(right)):
            if key not in left:
                out.append({"path": f"{path}.{key}", "python": None, "rust": right[key]})
            elif key not in right:
                out.append({"path": f"{path}.{key}", "python": left[key], "rust": None})
            else:
                _diff(left[key], right[key], f"{path}.{key}", out)
        return out
    if isinstance(left, list):
        if len(left) != len(right):
            out.append({"path": f"{path}.length", "python": len(left), "rust": len(right)})
        for index, (a, b) in enumerate(zip(left, right, strict=False)):
            _diff(a, b, f"{path}[{index}]", out)
        return out
    if left != right:
        out.append({"path": path, "python": left, "rust": right})
    return out


def _run_oracle(scenario_path: Path, output: Path) -> None:
    subprocess.run(
        [sys.executable, str(ORACLE), str(scenario_path), str(output)],
        cwd=REPO_ROOT,
        check=True,
    )


def _run_rust(rust: Path, payload: dict[str, Any], output: Path) -> None:
    with output.open("w", encoding="utf-8") as handle:
        subprocess.run(
            [str(rust), "--root", str(REPO_ROOT)],
            input=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            # The core reads UTF-8; text mode alone uses the locale codec,
            # which is cp1252 on Windows and cannot encode team names.
            encoding="utf-8",
            stdout=handle,
            cwd=REPO_ROOT,
            check=True,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenarios", nargs="*", type=Path)
    parser.add_argument("--rust", type=Path, default=REPO_ROOT / "target" / "debug" / "bh-arb-rust")
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--keep", type=Path, help="keep oracle/rust envelopes and outputs here")
    args = parser.parse_args()
    scenarios = args.scenarios or sorted(DEFAULT_SCENARIOS.glob("*.json"))
    if not scenarios:
        raise SystemExit(f"no scenarios found under {DEFAULT_SCENARIOS}")

    failures = 0
    with tempfile.TemporaryDirectory(prefix="bh-arb-diff-") as temporary:
        root = Path(temporary)
        for index, scenario_path in enumerate(scenarios):
            scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
            name = str(scenario.get("name") or scenario_path.stem)
            oracle_path = root / f"{index}-python.json"
            _run_oracle(scenario_path, oracle_path)
            python_output = json.loads(oracle_path.read_text(encoding="utf-8"))
            if args.oracle_only:
                print(f"ORACLE {name}: groups={len(python_output['groups'])} surebets={len(python_output['surebets'])}")
                continue
            rust_path = root / f"{index}-rust.json"
            _run_rust(args.rust, _rust_input(scenario), rust_path)
            rust_output = json.loads(rust_path.read_text(encoding="utf-8"))
            python_compare = copy.deepcopy(python_output)
            python_compare["bets"] = _changed_bets(
                python_output, (scenario.get("state") or {}).get("bets")
            )
            differences = _diff(_normalise(python_compare), _normalise(rust_output))
            if differences:
                failures += 1
                print(f"FAIL {name}: {len(differences)} difference(s)")
                print(json.dumps(differences[:20], ensure_ascii=False, indent=2))
            else:
                print(
                    f"PASS {name}: groups={len(python_output['groups'])} "
                    f"surebets={len(python_output['surebets'])} candidates={len(python_output['candidates'])}"
                )
            if args.keep:
                args.keep.mkdir(parents=True, exist_ok=True)
                (args.keep / f"{index}-python.json").write_text(json.dumps(python_output, ensure_ascii=False, indent=2, sort_keys=True))
                (args.keep / f"{index}-rust.json").write_text(json.dumps(rust_output, ensure_ascii=False, indent=2, sort_keys=True))
                (args.keep / f"{index}-input.json").write_text(json.dumps(_rust_input(scenario), ensure_ascii=False, indent=2, sort_keys=True))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
