"""Time the whole Python <-> Rust handoff, inline ledger against file ledger.

``bench_rust_pipeline.py`` times the binary alone.  This script times what the
server pays around it, with the same steps ``server/rust_engine.py`` takes:

* ``inline`` (the old path): read and parse the ledger file in Python, encode
  it into the envelope, pipe it, parse the returned ledger with stdlib
  ``json`` and write it back with ``atomic_write_json``.
* ``file`` (the new path): the core reads the ledger file and writes the
  learned one to a temp file that Python renames into place; the rest of the
  product is parsed with ``orjson`` when it is installed.

The match array is pre-encoded once and spliced in on both paths, as
``Prepared.render`` does, so the Pydantic dump is not part of the comparison.
Runs alternate between the two paths.  Nothing outside a temporary directory is
written and no bookmaker is contacted.

Usage::

    .venv/bin/python scripts/build_synthetic_corpus.py --out /tmp/bh-arb-synth
    .venv/bin/python scripts/bench_handoff.py /tmp/bh-arb-synth/post-scrape-input.json
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from server import rust_engine  # noqa: E402
from server.json_store import atomic_write_json, read_json  # noqa: E402


def _dumps(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _run(binary: Path, data: bytes) -> tuple[bytes, float, float]:
    started = time.perf_counter()
    completed = subprocess.run(
        [str(binary), "--root", str(REPO)], input=data, capture_output=True, check=False
    )
    elapsed = time.perf_counter() - started
    if completed.returncode != 0:
        raise SystemExit(completed.stderr.decode("utf-8", "replace")[-2000:])
    wire = 0.0
    for line in completed.stderr.decode("utf-8", "replace").splitlines():
        if line.startswith("wire_ms="):
            wire = float(line.split("=", 1)[1]) / 1000.0
    return completed.stdout, elapsed, wire


def _core(t: dict[str, float], output: dict[str, Any]) -> None:
    timings = output["timings"]
    ms = lambda key: float(timings.get(key) or 0.0) / 1000.0  # noqa: E731
    t["rust.stdin_parse"] = ms("stdin.parse")
    t["rust.ledger_read"] = ms("ledger.read")  # outside `total`, like stdin.parse
    t["rust.ledger_write"] = ms("ledger.write")
    # The core's own work, with the ledger file write the file path moves
    # inside `total` taken back out, so the two paths compare like for like.
    t["rust.core"] = ms("total") - t["rust.ledger_write"]


def inline_once(binary: Path, head: dict[str, Any], matches: bytes, ledger: Path) -> dict[str, float]:
    t: dict[str, float] = {}
    started = time.perf_counter()
    state = dict(head["state"])
    state["mapping_evidence"] = read_json(str(ledger))
    t["py.read_ledger"] = time.perf_counter() - started
    mark = time.perf_counter()
    body = _dumps({**head, "state": state})
    data = body[:-1] + b',"matches":' + matches + b"}"
    t["py.encode"] = time.perf_counter() - mark
    stdout, t["subprocess"], t["rust.stdout_write"] = _run(binary, data)
    mark = time.perf_counter()
    output = json.loads(stdout)
    t["py.decode"] = time.perf_counter() - mark
    mark = time.perf_counter()
    if output.get("learning"):
        atomic_write_json(str(ledger), output["ledger"], "mapping_evidence", indent=None)
    t["py.write_ledger"] = time.perf_counter() - mark
    t["bytes_in"] = len(data)
    t["bytes_out"] = len(stdout)
    _core(t, output)
    t["total"] = time.perf_counter() - started
    return t


def file_once(binary: Path, head: dict[str, Any], matches: bytes, ledger: Path) -> dict[str, float]:
    t: dict[str, float] = {"py.read_ledger": 0.0}
    started = time.perf_counter()
    temp = rust_engine._ledger_temp(str(ledger))
    body = _dumps({**head, "ledger_file": str(ledger), "ledger_out": temp})
    data = body[:-1] + b',"matches":' + matches + b"}"
    t["py.encode"] = time.perf_counter() - started
    stdout, t["subprocess"], t["rust.stdout_write"] = _run(binary, data)
    mark = time.perf_counter()
    output = rust_engine._loads(stdout)
    t["py.decode"] = time.perf_counter() - mark
    mark = time.perf_counter()
    if output.get("learning") and output.get("ledger_file") == temp:
        os.replace(temp, ledger)
    else:
        rust_engine._unlink_quietly(temp)
    t["py.write_ledger"] = time.perf_counter() - mark
    t["bytes_in"] = len(data)
    t["bytes_out"] = len(stdout)
    _core(t, output)
    t["total"] = time.perf_counter() - started
    return t


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--rust", type=Path, default=rust_engine.default_binary("release"))
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args()

    envelope = json.loads(args.input.read_text(encoding="utf-8"))
    matches = _dumps(envelope.pop("matches"))
    ledger_value = (envelope.get("state") or {}).pop("mapping_evidence", None)
    if ledger_value is None:
        raise SystemExit("the corpus has no state.mapping_evidence to hand off")

    results: dict[str, list[dict[str, float]]] = {"inline": [], "file": []}
    with tempfile.TemporaryDirectory(prefix="bh-arb-handoff-") as tmp:
        ledgers = {name: Path(tmp) / name / "mapping_evidence.json" for name in results}
        for path in ledgers.values():
            path.parent.mkdir()
        for run in range(args.runs + 1):
            for name, step in (("inline", inline_once), ("file", file_once)):
                # Every run starts from the same ledger, as each scan would.
                ledgers[name].write_bytes(_dumps(ledger_value))
                timing = step(args.rust, envelope, matches, ledgers[name])
                if run:  # run 0 is the warmup
                    results[name].append(timing)

    keys = list(results["inline"][0])
    summary = {
        name: {key: statistics.median(run[key] for run in runs) for key in keys}
        for name, runs in results.items()
    }
    print(f"medians of {args.runs} runs (+1 warmup), binary {args.rust}")
    print(f"{'step':22s} {'inline':>12s} {'file':>12s}")
    for key in keys:
        a, b = summary["inline"][key], summary["file"][key]
        if key.startswith("bytes"):
            print(f"{key:22s} {a / 1e6:10.1f}MB {b / 1e6:10.1f}MB")
        else:
            print(f"{key:22s} {a * 1000:10.1f}ms {b * 1000:10.1f}ms")
    overhead = {name: s["total"] - s["rust.core"] for name, s in summary.items()}
    print(
        f"{'handoff overhead':22s} {overhead['inline'] * 1000:10.1f}ms "
        f"{overhead['file'] * 1000:10.1f}ms   (total minus rust.core)"
    )
    if args.json_out:
        args.json_out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
