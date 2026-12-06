"""Time each CPU step an adapter runs on a response body, per book.

The steps are the ones every ``_decode_*`` helper runs before the parser:
decode the body, fingerprint it (``engine.structural_drift.observe``) and
validate it against its strict wire schema (``scrapers.wire_schemas``). The
payloads are the dated captures in ``tests/fixtures/`` repeated to roughly the
size of a real response (``--scale`` multiplies the row counts), serialised to
bytes once. No bookmaker request is made and no runtime state is written.

Columns, all best-of-``--runs`` milliseconds:

* ``stdlib``: ``json.loads`` (what ``response.json()`` did).
* ``loads_json``: ``scrapers.common.loads_json`` (what the adapters run now).
* ``orjson``: for reference only, when installed; it is not used because it
  turns an integer wider than 64 bits into a float.
* ``observe`` and ``validate``: the fingerprint and the schema check.
* ``validate_json``: ``model_validate_json`` on the raw bytes, where the
  validator is one pydantic model (it decodes *and* validates, but the parser
  still needs the decoded dicts, so it would add to ``loads_json``, not
  replace it).

Usage::

    .venv/bin/python scripts/bench_wire_decode.py [--runs 20] [--scale 1.0]
"""

from __future__ import annotations

import argparse
import copy
import importlib
import json
import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.structural_drift import observe  # noqa: E402
from scrapers import wire_schemas as W  # noqa: E402
from scrapers.common import loads_json  # noqa: E402

MARKETS = REPO_ROOT / "tests" / "fixtures" / "markets"
WIRE = REPO_ROOT / "tests" / "fixtures" / "wire"


def _bets(name: str) -> Any:
    return json.loads((MARKETS / name).read_text(encoding="utf-8"))["bets"]


def _repeat(rows: list[Any], count: int) -> list[Any]:
    return [copy.deepcopy(rows[i % len(rows)]) for i in range(max(1, count))]


def _cases(scale: float) -> list[tuple[str, Any, Callable[[Any], Any], Any]]:
    """(label, payload, validator, pydantic model or None) per book."""
    n = lambda count: int(count * scale)  # noqa: E731
    nsoft_event = {
        "id": 6917979, "name": "Home FC - Away FC", "dateTime": "2030-01-01T18:00:00",
        "sportId": 1, "competitionName": "Test League", "regionName": "Test Region",
        "isInOffer": True, "bets": _bets("mdshop_prematch.json"),
    }
    mbet_event = {
        "id": "e:fb:test:0000", "id_sport": "fb",
        "competitors": [{"name": "Home FC"}, {"name": "Away FC"}],
        "utc_scheduled": "2030-01-01T18:00:00Z", "tournament": {"name": "Test League"},
        "odds": _bets("mbet_prematch.json"),
    }
    maxbet_match = {
        "id": 985993, "eventType": "Match", "antepost": False, "sportId": 1, "status": 1,
        "name": "Home FC v Away FC", "startDate": "2030-01-01T18:00:00",
        "leagueName": "Test League", "categoryName": "",
        "odds": _bets("maxbet_prematch.json"), "externalIds": {},
    }
    sportplus_match = {
        "id": 3308085, "sportName": "NOGOMET", "sportId": 1,
        "competitors": "Home FC - Away FC", "matchDate": "2030-01-01T18:00:00",
        "leagueName": "Test League", "countryName": "", "betRadarId": None,
        "markets": _bets("sportplus_prematch.json"),
    }
    mozzart_rows = json.loads(
        (WIRE / "mozzart_ba_odds_batch.json").read_text(encoding="utf-8")
    )["payload"]
    return [
        ("mdshop events", {"events": _repeat([nsoft_event], n(600))},
         lambda p: W.validate_response(p, book="mdshop"), W.NSoftResponse),
        ("mbet page", {"events": _repeat([mbet_event], n(100))},
         W.validate_mbet_response, None),
        ("maxbet matches", _repeat([maxbet_match], n(400)),
         W.validate_maxbet_events, None),
        ("sportplus prematch", {"matches": _repeat([sportplus_match], n(500))},
         W.validate_sportplus_prematch, None),
        ("mozzart odds batch", _repeat(mozzart_rows, n(50)),
         W.validate_mozzart_ba_odds, None),
    ]


def _best_ms(step: Callable[[], Any], runs: int) -> float:
    best = float("inf")
    for _ in range(runs):
        start = time.perf_counter()
        step()
        best = min(best, time.perf_counter() - start)
    return best * 1000


def _row(
    label: str, raw: bytes, validate: Callable[[Any], Any], model: Any,
    orjson: Any, runs: int,
) -> list[float | None]:
    decoded = json.loads(raw)
    return [
        _best_ms(lambda: json.loads(raw), runs),
        _best_ms(lambda: loads_json(raw), runs),
        _best_ms(lambda: orjson.loads(raw), runs) if orjson else None,
        _best_ms(lambda: observe("bench", label, decoded), runs),
        _best_ms(lambda: validate(decoded), runs),
        _best_ms(lambda: model.model_validate_json(raw), runs) if model else None,
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--scale", type=float, default=1.0)
    args = parser.parse_args(argv)
    logging.disable(logging.CRITICAL)  # unknown-key log lines are not the point
    orjson: Any = None
    try:  # optional, reference column only; not a project dependency
        orjson = importlib.import_module("orjson")
    except ImportError:
        pass

    header = ("payload", "KB", "stdlib", "loads_json", "orjson", "observe",
              "validate", "validate_json")
    print("{:<20}{:>7}{:>9}{:>12}{:>9}{:>9}{:>10}{:>15}".format(*header))
    for label, payload, validate, model in _cases(args.scale):
        raw = json.dumps(payload).encode("utf-8")
        cells = _row(label, raw, validate, model, orjson, args.runs)
        text = ["-" if cell is None else f"{cell:.2f}" for cell in cells]
        print("{:<20}{:>7}{:>9}{:>12}{:>9}{:>9}{:>10}{:>15}".format(
            label, len(raw) // 1024, *text))
    return 0


if __name__ == "__main__":
    sys.exit(main())
