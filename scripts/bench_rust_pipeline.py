"""Replay one captured post-scrape input through the Rust core and time it.

The input is a real envelope produced by
``scripts/differential_post_scrape.py --keep`` (or ``capture_rust_shadow.py``).
Each run is a fresh process, exactly as the server invokes the binary.  The
script prints the median wall and child-CPU time, the median of every phase the
core reports in its ``timings`` field (including the ``group.*`` sub-phases),
plus the input and output byte sizes and the binary it measured.  No bookmaker
request is made and no runtime state is written.

The default binary is ``target/release/bh-arb-rust``; the script refuses to
fall back to the debug build, so a number is always a release number unless
``--rust`` names another binary and the output says so.

Usage::

    .venv/bin/python scripts/differential_post_scrape.py \
        tests/fixtures/rust_parity/scenarios/measured-price-source-twins.json \
        --keep /tmp/bh-arb-bench
    .venv/bin/python scripts/bench_rust_pipeline.py /tmp/bh-arb-bench --runs 9

When the argument is a directory, the largest ``*-input.json`` is used.
"""

from __future__ import annotations

import argparse
import json
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]


def _pick_input(path: Path) -> Path:
    if path.is_file():
        return path
    candidates = sorted(path.glob("*-input.json"))
    if not candidates:
        raise SystemExit(f"no *-input.json under {path}")
    return max(candidates, key=lambda item: item.stat().st_size)


def _median(values: list[float]) -> float:
    return statistics.median(values) if values else 0.0


def _resolve_binary(explicit: Path | None) -> Path:
    """The binary to benchmark, never a silent debug build.

    Without ``--rust`` the release build is the only default; when it is absent
    the caller must name one instead of measuring the unoptimised debug build.
    """
    if explicit is not None:
        if not explicit.is_file():
            raise SystemExit(f"--rust binary not found: {explicit}")
        return explicit
    release = REPO_ROOT / "target" / "release" / "bh-arb-rust"
    if release.is_file():
        return release
    raise SystemExit(
        "no release binary at target/release/bh-arb-rust; "
        "run `cargo build --release` or pass --rust PATH"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="captured envelope or a --keep directory")
    parser.add_argument(
        "--rust", type=Path, help="Rust binary (default: target/release/bh-arb-rust)"
    )
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args()
    if args.runs < 1:
        raise SystemExit("--runs must be at least 1")

    rust = _resolve_binary(args.rust)
    input_path = _pick_input(args.input)
    data = input_path.read_bytes()
    wall: list[float] = []
    cpu: list[float] = []
    wire: list[float] = []
    phases: dict[str, list[float]] = {}
    output_bytes = 0
    for index in range(args.warmup + args.runs):
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        started = time.perf_counter()
        completed = subprocess.run(
            [str(rust), "--root", str(REPO_ROOT)],
            input=data,
            capture_output=True,
            cwd=REPO_ROOT,
            check=False,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu_ms = (
            (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
        ) * 1000.0
        if completed.returncode != 0:
            sys.stderr.write(completed.stderr.decode("utf-8", "replace")[-2000:])
            raise SystemExit(f"rust core exited {completed.returncode}")
        if index < args.warmup:
            continue
        output_bytes = len(completed.stdout)
        output = json.loads(completed.stdout)
        wall.append(elapsed_ms)
        cpu.append(cpu_ms)
        # The final stdout write happens after the product exists, so the CLI
        # reports its clock on stderr rather than inside the product's timings.
        for line in reversed(completed.stderr.decode("utf-8", "replace").splitlines()):
            if line.startswith("wire_ms="):
                try:
                    wire.append(float(line.split("=", 1)[1]))
                except ValueError:
                    pass
                break
        for name, value in (output.get("timings") or {}).items():
            if isinstance(value, (int, float)):
                phases.setdefault(str(name), []).append(float(value))

    rows: list[tuple[str, float]] = [("wall", _median(wall)), ("cpu", _median(cpu))]
    if wire:
        rows.append(("wire", _median(wire)))
    rows.extend((name, _median(values)) for name, values in sorted(phases.items()))
    binary = str(rust.resolve())
    report: dict[str, Any] = {
        "binary": binary,
        "input": str(input_path.relative_to(REPO_ROOT) if input_path.is_relative_to(REPO_ROOT) else input_path),
        "runs": args.runs,
        "input_bytes": len(data),
        "output_bytes": output_bytes,
        "median_ms": {name: round(value, 3) for name, value in rows},
        "min_ms": {
            "wall": round(min(wall), 3),
            "cpu": round(min(cpu), 3),
        },
    }
    width = max(len(name) for name, _ in rows)
    print(f"binary {binary}")
    print(f"input  {report['input']}")
    print(f"runs   {args.runs} (+{args.warmup} warmup)")
    print(f"bytes  input={len(data):,}  output={output_bytes:,}")
    print(f"{'phase'.ljust(width)}  median_ms")
    for name, value in rows:
        print(f"{name.ljust(width)}  {value:10.3f}")
    print(f"min wall {report['min_ms']['wall']:.3f}  min cpu {report['min_ms']['cpu']:.3f}")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
