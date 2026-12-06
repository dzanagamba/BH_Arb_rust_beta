"""Run BH_Arb's authoritative Python post-scrape pipeline on a frozen scenario.

This is the oracle side of the Rust parity harness.  It deliberately calls the
real ``server.api.run_scan`` with corpus-backed fake adapters, so learning,
grouping, guards, pricing, publication and the candidate tail all run through
their production seams.  The engine is pinned to Python here (``BH_ARB_ENGINE``
is set for this process), because a scan otherwise defaults to Rust: the oracle
would then compare Rust with Rust.  Every runtime write is redirected to a
temporary directory; no bookmaker request is made and operator state is never
touched.

Scenario format (JSON)::

    {
      "schema": 1,
      "name": "replay-prematch",
      "mode": "prematch",
      "fixture": "tests/fixtures/replay/2026-11-04/prematch.json",
      "now": "2026-11-05T17:00:00",
      "matches": [...],                 # alternative to fixture
      "settings": {"auto_learn": false},
      "state": {...},
      "deeplinks": {...},               # optional in-memory declaration override
      "config_overrides": {...}         # reserved for targeted registry cases
    }

Usage::

    .venv/bin/python scripts/post_scrape_oracle.py SCENARIO OUTPUT.json
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_API_RUNTIME_FILES = {
    "_BOOKMAKER_STATE_FILE": "bookmaker_state.json",
    "_BOOK_BALANCES_FILE": "book_balances.json",
    "_SCHEDULE_FILE": "schedule_state.json",
    "_MARKET_STATE_FILE": "market_state.json",
    "SUPPRESSED_CANDIDATES_FILE": "suppressed_candidates.json",
    "_HISTORY_FILE": "scan_history.json",
    "_LINK_SWEEP_FILE": "link_sweeps.json",
    "_PREMATCH_CACHE_FILE": "last_scan.json",
    "_LIVE_CACHE_FILE": "last_live_scan.json",
    "_OPPORTUNITY_METRICS_FILE": "opportunity_metrics.json",
    "_FEED_INTEGRITY_FILE": "feed_integrity.json",
    "_COVERAGE_BUDGET_FILE": "coverage_budget.json",
    "_SCAN_COST_FILE": "scan_cost.json",
    "_STALE_PRICE_FILE": "stale_price_state.json",
    "DEEP_LINK_VERIFICATIONS_FILE": "deep_link_verifications.json",
    "DEEP_LINK_DECISIONS_FILE": "deep_link_decisions.json",
}


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _parse_now(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _load_rows(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    if "matches" in scenario:
        rows = scenario["matches"]
    else:
        fixture = scenario.get("fixture")
        if not fixture:
            raise SystemExit("scenario needs matches or fixture")
        payload = json.loads((REPO_ROOT / fixture).read_text(encoding="utf-8"))
        rows = payload.get("matches") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise SystemExit("scenario matches/fixture must contain a list")
    return rows


def _write_state(cache: Path, generated: Path, state: dict[str, Any]) -> None:
    mapping = {
        "deep_link_verifications": (cache, "deep_link_verifications.json"),
        "deep_link_decisions": (cache, "deep_link_decisions.json"),
        "feed_integrity": (cache, "feed_integrity.json"),
        "stale_price_state": (cache, "stale_price_state.json"),
        "coverage_budget": (cache, "coverage_budget.json"),
        "opportunity_metrics": (cache, "opportunity_metrics.json"),
        "scan_cost": (cache, "scan_cost.json"),
        "suppressed_candidates": (cache, "suppressed_candidates.json"),
        "scan_history": (cache, "scan_history.json"),
        "mapping_evidence": (generated, "mapping_evidence.json"),
    }
    for key, (directory, filename) in mapping.items():
        if key not in state:
            continue
        directory.mkdir(parents=True, exist_ok=True)
        (directory / filename).write_text(
            json.dumps(state[key], ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )


def _install_fixed_clock(
    now: datetime,
    integrity_now: datetime | None = None,
    pricing_now: datetime | None = None,
) -> None:
    """Freeze every phase clock the scan reads.

    `run_scan` reads the wall clock four times in order: scan start, the
    deep-link replay reference, the integrity/stale check, and the finished
    time.  Only the integrity call differs when a scenario injects a later
    clock; pricing has its own clock in `engine.arbitrage`.
    """
    from engine import arbitrage, mapping_evidence, mapping_learner, timeutil
    from server import api

    integrity_at = integrity_now or now
    pricing_at = pricing_now or now
    calls = {"count": 0}

    def api_clock() -> datetime:
        calls["count"] += 1
        return integrity_at if calls["count"] == 3 else now

    api.utcnow = api_clock  # type: ignore[assignment]
    arbitrage.utcnow = lambda: pricing_at  # type: ignore[assignment]
    mapping_learner.utcnow = lambda: now  # type: ignore[assignment]
    mapping_evidence.utcnow = lambda: now  # type: ignore[assignment]
    timeutil.utcnow = lambda: now  # type: ignore[assignment]


def _run(scenario: dict[str, Any], cache: Path, generated: Path) -> dict[str, Any]:
    # This is the oracle: it must exercise the Python engine, and not follow the
    # server default onto Rust. Otherwise an installed binary would turn the
    # differential into Rust against Rust (both sides silently identical).
    os.environ["BH_ARB_ENGINE"] = "python"
    # STORAGE_PATH must be set before the server stores are constructed.
    os.environ["STORAGE_PATH"] = str(cache / "bh_arb.sqlite3")

    from config import settings as config_settings
    from engine import arbitrage, deeplinks, mapping_evidence, market_registry, matcher, stale_price
    from models.schemas import Match
    from server import api

    mode = str(scenario.get("mode") or "prematch")
    if mode not in {"prematch", "live"}:
        raise SystemExit("mode must be prematch or live")
    now = _parse_now(str(scenario.get("now") or "2026-11-05T17:00:00"))
    clocks = scenario.get("clocks")
    clocks = clocks if isinstance(clocks, dict) else {}
    integrity_now = _parse_now(str(clocks["integrity_now"])) if clocks.get("integrity_now") else None
    pricing_now = _parse_now(str(clocks["pricing_now"])) if clocks.get("pricing_now") else None

    for attribute, filename in _API_RUNTIME_FILES.items():
        setattr(api, attribute, str(cache / filename))
    matcher.MAPPING_EVIDENCE_FILE = str(generated / "mapping_evidence.json")
    mapping_evidence.DEFAULT_PATH = generated / "mapping_evidence.json"

    raw_state = scenario.get("state")
    state: dict[str, Any] = raw_state if isinstance(raw_state, dict) else {}
    _write_state(cache, generated, state)

    api._load_opportunity_metrics()
    api._load_feed_integrity()
    api._load_stale_price_state()
    api._load_coverage_budget()
    api._load_scan_cost()
    api._deep_link_verifications = api._load_deep_link_verifications()
    api._deep_link_decisions = api._load_deep_link_decisions()
    api._suppressed_candidates = api._load_suppressed_candidates()
    api._suppressed_premises = api._load_suppressed_premises()
    if isinstance(state.get("scan_history"), list):
        api.scan_history = copy.deepcopy(state["scan_history"])
    if isinstance(state.get("pairing_trend"), dict):
        # Memory-only in the server; the Rust boundary sends it as state.
        for trend_mode, points in state["pairing_trend"].items():
            if isinstance(points, list):
                api._pairing_trend[str(trend_mode)] = copy.deepcopy(points)
    if isinstance(state.get("bets"), list):
        from server.bets import BetStore
        from server.sqlite_store import connect

        store = BetStore(str(cache / "bh_arb.sqlite3"))
        store.initialize()
        with connect(store.path) as connection:
            with connection:
                for payload in state["bets"]:
                    if not isinstance(payload, dict):
                        continue
                    bet_id = str(payload.get("id") or "")
                    if not bet_id:
                        continue
                    connection.execute(
                        "INSERT OR REPLACE INTO bets(id, created_at, status, profit, payload) VALUES (?, ?, ?, ?, ?)",
                        (
                            bet_id,
                            str(payload.get("created_at") or now.isoformat()),
                            str(payload.get("status") or "open"),
                            payload.get("profit"),
                            json.dumps(payload, ensure_ascii=False, sort_keys=True),
                        ),
                    )

    # Scrape-side mapping counters are part of the post-scrape input boundary.
    market_registry.unmapped_markets.clear()
    market_registry.unmapped_markets.update(
        {str(key): int(value) for key, value in (scenario.get("unmapped_markets") or {}).items()}
    )
    market_registry.unmapped_in_family.clear()
    market_registry.unmapped_in_family.update(
        {
            str(key): int(value)
            for key, value in (scenario.get("unmapped_in_family") or {}).items()
        }
    )

    if "deeplinks" in scenario:
        declarations = scenario["deeplinks"]
        if not isinstance(declarations, dict):
            raise SystemExit("scenario deeplinks must be an object")
        deeplinks._deeplink_cache = copy.deepcopy(declarations)
        deeplinks._deeplink_loaded_at = None
        deeplinks._deeplink_cache_signature = None
        deeplinks._deeplink_load_error = None

    raw_settings = scenario.get("settings")
    settings: dict[str, Any] = raw_settings if isinstance(raw_settings, dict) else {}
    if "auto_learn" in settings:
        api.AUTO_LEARN_MAPPINGS = bool(settings["auto_learn"])
    if "min_learn_matches" in settings:
        api.MIN_LEARN_MATCHES = int(settings["min_learn_matches"])
    if "enabled_markets" in settings:
        api.ENABLED_MARKETS = list(settings["enabled_markets"])
    if "price_guard" in settings:
        api.PRICE_GUARD_ENABLED = bool(settings["price_guard"])
    if "investment" in settings:
        api.DEFAULT_INVESTMENT = float(settings["investment"])
    if "dust_profit_percent" in settings:
        api.DUST_PROFIT_PERCENT = float(settings["dust_profit_percent"])
    if "stale_unchanged_scans" in settings:
        api.STALE_PRICE_UNCHANGED_SCANS = int(settings["stale_unchanged_scans"])
        stale_price.STALE_PRICE_UNCHANGED_SCANS = int(settings["stale_unchanged_scans"])
    if "odds_ttl_seconds" in settings:
        api.ODDS_TTL_SECONDS = int(settings["odds_ttl_seconds"])
        arbitrage.ODDS_TTL_SECONDS = int(settings["odds_ttl_seconds"])
    if "live_odds_ttl_seconds" in settings:
        api.LIVE_ODDS_TTL_SECONDS = int(settings["live_odds_ttl_seconds"])
        arbitrage.LIVE_ODDS_TTL_SECONDS = int(settings["live_odds_ttl_seconds"])
    if "closing_capture_cutoff_minutes" in settings:
        api.CLOSING_CAPTURE_CUTOFF_MINUTES = int(settings["closing_capture_cutoff_minutes"])
    if "candidate_queue_max" in settings:
        api.CANDIDATE_QUEUE_MAX = int(settings["candidate_queue_max"])
    if "measured_price_sources" in settings:
        # The server's form: the effective book -> source map, as it is.
        config_settings.MEASURED_PRICE_SOURCES.clear()
        config_settings.MEASURED_PRICE_SOURCES.update(
            {str(book): str(source) for book, source in settings["measured_price_sources"].items()}
        )
    elif "measured_twins" in settings:
        config_settings.MEASURED_PRICE_SOURCES.clear()
        for left, right in settings["measured_twins"]:
            config_settings.register_price_source_twin(str(left), str(right))

    rows = _load_rows(scenario)
    if settings.get("stamp_fetched_at"):
        rows = copy.deepcopy(rows)
        for row in rows:
            row["fetched_at"] = now.isoformat()
    matches = [Match.model_validate(row) for row in rows]
    books = sorted({match.bookmaker for match in matches})
    if isinstance(scenario.get("books"), list):
        books = [str(book) for book in scenario["books"]]

    class CorpusScraper:
        def __init__(self, book: str):
            self.book = book

        async def scrape(self, live=False, scan_time=None, sports_wanted=None):
            return [
                match.model_copy(deep=True)
                for match in matches
                if match.bookmaker == self.book
            ]

    for book in books:
        api.SCRAPERS[book] = lambda book=book: CorpusScraper(book)  # type: ignore[assignment]
    for book in api.BOOKMAKERS:
        api._bookmaker_enabled[book] = book in books

    _install_fixed_clock(now, integrity_now, pricing_now)
    asyncio.run(api.run_scan(mode, False))

    feed_state = api._state_for(mode)
    status = feed_state.status.model_dump(mode="json")
    # Monotonic timings and the transient scraping label are run metadata.
    status.pop("stage_seconds", None)
    status.pop("current_bookmaker", None)

    ledger_path = generated / "mapping_evidence.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else None

    def saved(filename: str) -> Any:
        path = cache / filename
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    bets: list[Any] = []
    if (cache / "bh_arb.sqlite3").exists():
        from server.sqlite_store import connect_readonly

        with connect_readonly(cache / "bh_arb.sqlite3") as connection:
            rows = connection.execute("SELECT payload FROM bets ORDER BY created_at ASC").fetchall()
            bets = [json.loads(row["payload"]) for row in rows]

    output = {
        "schema": 1,
        "scenario": scenario.get("name"),
        "mode": mode,
        "now": now.isoformat(),
        "matches": _jsonable(feed_state.matches),
        "surebets": _jsonable(feed_state.surebets),
        "groups": _jsonable(feed_state.report),
        "candidates": _jsonable(api._candidates_for(mode)),
        "candidate_totals": _jsonable(api.candidate_totals.get(mode) or {}),
        "status": status,
        "learning": _jsonable(api.last_learning_report),
        "ledger": ledger,
        "feed_integrity": _jsonable(api._feed_integrity),
        "stale_price_state": saved("stale_price_state.json"),
        "coverage_budget": saved("coverage_budget.json"),
        "opportunity_metrics": saved("opportunity_metrics.json"),
        "history": _jsonable(api.scan_history),
        "pairing": _jsonable(api._pairing_summary),
        "pairing_trend": _jsonable(api._pairing_trend),
        "skin": _jsonable(api._skin_detection),
        "near_misses": _jsonable(api._near_misses_by_mode.get(mode) or []),
        "per_bookie": _jsonable(feed_state.per_bookie),
        "cache": saved("last_live_scan.json" if mode == "live" else "last_scan.json"),
        "deep_link_verifications": saved("deep_link_verifications.json"),
        "bets": bets,
        "closing_capture": _jsonable(api._closing_capture.get(mode) or {}),
    }
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    if scenario.get("schema") != 1:
        raise SystemExit("unsupported scenario schema")
    with tempfile.TemporaryDirectory(prefix="bh-arb-oracle-") as temporary:
        root = Path(temporary)
        cache = root / "cache"
        generated = root / "config" / "generated"
        cache.mkdir()
        generated.mkdir(parents=True)
        output = _run(scenario, cache, generated)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
