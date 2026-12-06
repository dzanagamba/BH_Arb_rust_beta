"""Thin Python boundary for the Rust post-scrape core.

Python still owns scraper I/O, the HTTP server and runtime-file writes.  This
module snapshots the normalized post-scrape input, invokes the Rust binary, and
applies its canonical domain output to the existing API state.  Rust is the
default engine when its binary is built; the Python pipeline remains the
correctness oracle and the fallback, and ``BH_ARB_ENGINE=python`` pins it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_orjson: Any
try:  # orjson parses the core's output ~40 % faster; stdlib json is the fallback.
    import orjson as _orjson
except ImportError:  # pragma: no cover - exercised only without the wheel
    _orjson = None


def _loads(data: bytes) -> Any:
    """Parse the core's stdout.

    serde_json writes strict JSON (no NaN, no integers past 64 bits), which is
    exactly what orjson accepts, so both parsers return the same values.
    """
    if _orjson is not None:
        return _orjson.loads(data)
    return json.loads(data)

REPO_ROOT = Path(__file__).resolve().parents[1]

# Rust runs when its binary exists; the Python pipeline is the oracle and the
# fallback. `BH_ARB_ENGINE` selects by name ("rust" or "python").
DEFAULT_ENGINE = "rust"

#: Cargo's file name for the core: Windows builds `bh-arb-rust.exe`, and a
#: suffix-less path is not a file there, so the default engine was never found.
BINARY_NAME = "bh-arb-rust.exe" if os.name == "nt" else "bh-arb-rust"


def default_binary(profile: str = "release") -> Path:
    """Where `cargo build` (``debug``) or `cargo build --release` puts the core."""
    return REPO_ROOT / "target" / profile / BINARY_NAME


def binary_path() -> Path:
    configured = os.getenv("BH_ARB_RUST_BINARY", "").strip()
    if configured:
        return Path(configured).expanduser()
    return default_binary("release")


def available() -> bool:
    return binary_path().is_file() and os.access(binary_path(), os.X_OK)


def mode() -> str:
    return os.getenv("BH_ARB_ENGINE", DEFAULT_ENGINE).strip().lower() or DEFAULT_ENGINE


def engine_selected() -> bool:
    """True when ``BH_ARB_ENGINE`` was set explicitly.

    Rust is the default engine, but a checkout without a built binary is
    normal (a fresh clone without cargo), so the scan only makes noise about a
    missing binary when the operator asked for Rust by name.
    """
    return bool(os.getenv("BH_ARB_ENGINE", "").strip())


def fallback_enabled() -> bool:
    return os.getenv("BH_ARB_RUST_FALLBACK", "true").strip().lower() not in {
        "0",
        "false",
        "no",
    }


def _matches_json(matches: list[Any]) -> bytes:
    """Serialise the listings once with Pydantic's own JSON writer.

    The server used to call ``model_dump`` per listing and then ``json.dumps``
    the whole envelope: two passes over the biggest part of the payload.
    """
    return _match_adapter().dump_json(matches)


_MATCH_ADAPTER: Any = None


def _match_adapter() -> Any:
    global _MATCH_ADAPTER
    if _MATCH_ADAPTER is None:
        from pydantic import TypeAdapter

        from models.schemas import Match

        _MATCH_ADAPTER = TypeAdapter(list[Match])
    return _MATCH_ADAPTER


@dataclass
class Prepared:
    """A Rust envelope whose match array is already serialised.

    ``payload`` holds every key except ``matches``; ``matches_json`` is the
    JSON array produced by Pydantic. Rendering splices the two so the listings
    are never materialised as Python dicts and never serialised twice.
    """

    payload: dict[str, Any]
    matches_json: bytes

    def render(self) -> bytes:
        head = json.dumps(
            self.payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        return head[:-1] + b',"matches":' + self.matches_json + b"}"


def build_payload(
    mode: str,
    matches: list[Any],
    *,
    now: datetime,
    status: Any,
    per_bookie: dict[str, int],
    not_observed: set[str],
    unmapped_before: tuple[dict[str, int], dict[str, int]],
    integrity_now: datetime | None = None,
    pricing_now: datetime | None = None,
    ledger_by_file: bool = False,
) -> Prepared:
    """Build the Rust envelope.

    With ``ledger_by_file`` the mapping ledger (the largest part of both the
    envelope and the product) never crosses the pipe: the core reads the file
    itself and writes the learned ledger to a temporary file that
    `_apply_ledger` renames into place. Without it the ledger is inlined, which
    keeps a captured envelope self-contained for the parity harnesses.
    """
    from config import settings
    from engine import market_registry, matcher
    from server import api
    from server.json_store import read_json

    enabled_books = [book for book in api.BOOKMAKERS if api._is_enabled(book)]
    # The payload is serialised in a worker thread. These stores are written
    # by other threads outside the post-scrape lock (/api/verify, the other
    # feed's history tail), so the envelope gets its own shallow copies.
    with api._DEEP_LINK_LOCK:
        deep_links = {
            str(store_mode): dict(entries)
            for store_mode, entries in api._deep_link_verifications.items()
            if isinstance(entries, dict)
        }
    state: dict[str, Any] = {
        "mapping_evidence": None
        if ledger_by_file
        else read_json(matcher.MAPPING_EVIDENCE_FILE),
        "deep_link_verifications": deep_links or None,
        "feed_integrity": api._feed_integrity,
        "stale_price_state": {
            "stores": api._stale_price_store,
            "evidence": api._stale_price_evidence,
            "checked_at": api._stale_price_checked_at,
        },
        "coverage_budget": {
            "last": api._coverage_budget,
            "history": api._coverage_history,
            "mapping": api._mapping_coverage,
            "trend": api._coverage_trend,
            "streaks": api._zero_result_streaks,
            "cardinality": api._cardinality,
            "cardinality_history": api._cardinality_history,
        },
        "opportunity_metrics": {
            "last": api._opportunity_by_mode,
            "lifetimes": api._crossing_lifetimes,
            "first_seen": api._first_seen,
            "history": api._opportunity_history,
        },
        "suppressed_candidates": {
            "decisions": api._suppressed_candidates,
            "premises": api._suppressed_premises,
        },
        # Memory-only in the server; without it every Rust scan would restart
        # the pairing trend at one point.
        "pairing_trend": {
            str(trend_mode): list(points)
            for trend_mode, points in api._pairing_trend.items()
        },
        "bets": api._bet_store_or_init().list_open_bets(),
    }
    # Keep the ledger key absent rather than JSON null when no file exists.
    if state["mapping_evidence"] is None:
        state.pop("mapping_evidence")
    payload: dict[str, Any] = {
        "schema": 1,
        "scenario": "server",
        "mode": mode,
        "now": now.isoformat(),
        "settings": {
            "auto_learn": api.AUTO_LEARN_MAPPINGS,
            "min_learn_matches": api.MIN_LEARN_MATCHES,
            "enabled_markets": sorted(api._enabled_markets()),
            "price_guard": api.PRICE_GUARD_ENABLED,
            "investment": api.DEFAULT_INVESTMENT,
            "dust_profit_percent": api.DUST_PROFIT_PERCENT,
            "odds_ttl_seconds": api.ODDS_TTL_SECONDS,
            "live_odds_ttl_seconds": api.LIVE_ODDS_TTL_SECONDS,
            "stale_unchanged_scans": api.STALE_PRICE_UNCHANGED_SCANS,
            "closing_capture_cutoff_minutes": api.CLOSING_CAPTURE_CUTOFF_MINUTES,
            "candidate_queue_max": api.CANDIDATE_QUEUE_MAX,
            # The effective book -> source map, used by the core as it is. It
            # used to go as `measured_twins` [book, source] pairs, which the
            # core reads as two *books*: a twin measured in an earlier scan
            # reached Rust as two unrelated sources.
            "measured_price_sources": dict(sorted(settings.MEASURED_PRICE_SOURCES.items())),
        },
        "state": state,
        "unmapped_markets_before": unmapped_before[0],
        "unmapped_in_family_before": unmapped_before[1],
        "unmapped_markets": dict(market_registry.unmapped_markets),
        "unmapped_in_family": dict(market_registry.unmapped_in_family),
        "scrape": {
            "bookmakers": enabled_books,
            "progress": dict(status.bookmaker_progress),
            "counts": dict(per_bookie),
            "errors": list(status.errors),
            "notes": list(status.notes),
            "not_observed": sorted(not_observed),
        },
    }
    # The differential/shadow harness injects frozen clocks; production omits
    # them and the core reads the wall clock when each phase actually runs.
    if integrity_now is not None:
        payload["integrity_now"] = integrity_now.isoformat()
    if pricing_now is not None:
        payload["pricing_now"] = pricing_now.isoformat()
    if ledger_by_file:
        payload["ledger_file"] = os.path.abspath(matcher.MAPPING_EVIDENCE_FILE)
    return Prepared(payload=payload, matches_json=_matches_json(matches))


def ledger_stamp() -> tuple[int, int, int] | None:
    """Identity of the mapping-ledger file as it is now; None when absent.

    `atomic_write_json` replaces the file, so any write changes the inode or
    the mtime. Taken *before* the snapshot is read, so a write that lands
    between the two is seen as a change (the safe direction).
    """
    from engine import matcher

    try:
        info = os.stat(matcher.MAPPING_EVIDENCE_FILE)
    except FileNotFoundError:
        return None
    return (info.st_ino, info.st_mtime_ns, info.st_size)


@dataclass
class Snapshot:
    """What the Rust run was based on, so apply only replaces what it read."""

    ledger_stamp: tuple[int, int, int] | None
    open_bets: dict[str, Any] = field(default_factory=dict)


def prepare(
    mode: str,
    matches: list[Any],
    *,
    now: datetime,
    status: Any,
    per_bookie: dict[str, int],
    not_observed: set[str],
    unmapped_before: tuple[dict[str, int], dict[str, int]],
    integrity_now: datetime | None = None,
    pricing_now: datetime | None = None,
) -> tuple[Prepared, Snapshot]:
    """Build the envelope and record the snapshot identity it was built from."""
    stamp = ledger_stamp()
    payload = build_payload(
        mode,
        matches,
        now=now,
        status=status,
        per_bookie=per_bookie,
        not_observed=not_observed,
        unmapped_before=unmapped_before,
        integrity_now=integrity_now,
        pricing_now=pricing_now,
        ledger_by_file=True,
    )
    bets = {
        str(bet.get("id")): bet
        for bet in payload.payload["state"].get("bets") or []
        if isinstance(bet, dict) and bet.get("id")
    }
    return payload, Snapshot(ledger_stamp=stamp, open_bets=bets)


@dataclass
class Product:
    """The typed parts of one Rust output the server consumes."""

    candidates: dict[str, Any]
    coverage_report: dict[str, Any]
    cardinality_report: dict[str, Any]
    mapping_report: dict[str, Any]
    price_dropped_count: int


def decode_output(mode: str, output: dict[str, Any]) -> Product:
    """Validate the output into the server's own types before anything is applied.

    The review queue is consumed as `CandidateReview` by `/api/candidates`,
    `/api/health`, the history row and the candidate trend, so it is validated
    here, inside the fallback boundary. A missing key raises: fail closed.
    """
    from models.schemas import CandidateReview

    candidates = {
        str(key): CandidateReview.model_validate(value)
        for key, value in (output["candidates"] or {}).items()
    }
    coverage = output["coverage_budget"]
    summary = output["opportunity_metrics"]["last"][mode]
    reports = (
        coverage["last"][mode],
        coverage["cardinality"][mode],
        coverage["mapping"][mode],
    )
    for report in reports:
        if not isinstance(report, dict):
            raise ValueError("Rust feed-diagnostic report is not an object")
    return Product(
        candidates=candidates,
        coverage_report=reports[0],
        cardinality_report=reports[1],
        mapping_report=reports[2],
        price_dropped_count=int(summary["price_guard_dropped"]),
    )


def _ledger_temp(ledger_file: str) -> str:
    """A temporary file next to the ledger for the core to write into.

    Same directory and the same prefix `atomic_write_json` uses, so the
    `os.replace` in `_apply_ledger` is a same-filesystem rename.
    """
    directory = os.path.dirname(ledger_file) or "."
    os.makedirs(directory, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix=".mapping_evidence.", suffix=".tmp", dir=directory)
    os.close(fd)
    return path


def _unlink_quietly(path: Any) -> None:
    if not isinstance(path, str) or not path:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:  # pragma: no cover - permissions/locking edge
        logger.warning("Could not remove Rust ledger temp file %s: %s", path, exc)


def discard_ledger_file(output: dict[str, Any] | None) -> None:
    """Remove a learned-ledger temp file that will not be applied."""
    if isinstance(output, dict):
        _unlink_quietly(output.get("ledger_file"))


def run_pipeline(payload: Prepared | dict[str, Any], *, timeout: float = 300.0) -> dict[str, Any]:
    binary = binary_path()
    ledger_out: str | None = None
    if isinstance(payload, Prepared):
        if payload.payload.get("ledger_file"):
            ledger_out = _ledger_temp(str(payload.payload["ledger_file"]))
            payload.payload["ledger_out"] = ledger_out
        try:
            data = payload.render()
        except BaseException:
            # The temp file already exists; nothing will ever write or apply it.
            _unlink_quietly(ledger_out)
            raise
        finally:
            payload.payload.pop("ledger_out", None)
    else:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        completed = subprocess.run(
            [str(binary), "--root", str(REPO_ROOT)],
            input=data,
            capture_output=True,
            cwd=REPO_ROOT,
            timeout=timeout,
            check=False,
        )
        del data
        if completed.returncode != 0:
            raise RuntimeError(
                "Rust post-scrape core exited "
                f"{completed.returncode}: {completed.stderr[-2000:].decode('utf-8', 'replace')}"
            )
        output = _loads(completed.stdout)
        if output.get("schema") != 1:
            raise RuntimeError("Rust post-scrape core returned an unsupported schema")
        if ledger_out is not None:
            # A binary built before the file handoff ignores `ledger_file` and
            # runs with no ledger at all; its product must never be applied.
            if output.get("ledger_source") != "file" or output.get("ledger") is not None:
                raise RuntimeError(
                    "Rust post-scrape core does not support the ledger file handoff; "
                    "rebuild it (cargo build --release --locked --bin bh-arb-rust)"
                )
            if output.get("ledger_file") not in (None, ledger_out):
                raise RuntimeError("Rust post-scrape core wrote the ledger to an unexpected path")
    except BaseException:
        _unlink_quietly(ledger_out)
        raise
    if ledger_out is not None and output.get("ledger_file") != ledger_out:
        # Learning did not run: the core wrote nothing and the temp is empty.
        _unlink_quietly(ledger_out)
    return output


async def run_pipeline_in_thread(payload: Prepared | dict[str, Any]) -> dict[str, Any]:
    """``run_pipeline`` in a worker thread that cleans up after a cancelled caller.

    Cancelling the awaiting scan (a server shutdown mid-scan) does not stop the
    worker: the core still finishes and writes a full learned ledger into its
    temp file next to the operator's ledger, which nothing would ever apply or
    remove. Whichever side finishes second discards it.
    """
    lock = threading.Lock()
    state: dict[str, Any] = {"abandoned": False, "output": None}

    def work() -> dict[str, Any]:
        output = run_pipeline(payload)
        with lock:
            if state["abandoned"]:
                discard_ledger_file(output)
            else:
                state["output"] = output
        return output

    try:
        return await asyncio.to_thread(work)
    except asyncio.CancelledError:
        with lock:
            state["abandoned"] = True
            finished = state["output"]
        discard_ledger_file(finished)
        raise


def capture_output(mode: str) -> dict[str, Any]:
    """Capture the authoritative Python product in the Rust output contract."""
    from engine import matcher
    from server import api
    from server.json_store import read_json
    from server.sqlite_store import connect_readonly

    state = api._state_for(mode)
    bets: list[Any] = []
    store = api._bet_store_or_init()
    with connect_readonly(store.path) as connection:
        rows = connection.execute(
            "SELECT payload FROM bets ORDER BY created_at ASC"
        ).fetchall()
        bets = [json.loads(row["payload"]) for row in rows]
    cache_file = api._LIVE_CACHE_FILE if mode == "live" else api._PREMATCH_CACHE_FILE
    return {
        "schema": 1,
        "scenario": "server",
        "mode": mode,
        "now": state.status.last_scan_time.isoformat() if state.status.last_scan_time else None,
        "matches": state.matches,
        "surebets": state.surebets,
        "groups": state.report,
        "candidates": {
            key: value.model_dump(mode="json")
            for key, value in api._candidates_for(mode).items()
        },
        "candidate_totals": api.candidate_totals.get(mode) or {},
        "status": state.status.model_dump(mode="json"),
        "learning": api.last_learning_report,
        "ledger": read_json(matcher.MAPPING_EVIDENCE_FILE),
        "feed_integrity": api._feed_integrity,
        "stale_price_state": {
            "stores": api._stale_price_store,
            "evidence": api._stale_price_evidence,
            "checked_at": api._stale_price_checked_at,
        },
        "coverage_budget": {
            "last": api._coverage_budget,
            "history": api._coverage_history,
            "mapping": api._mapping_coverage,
            "trend": api._coverage_trend,
            "streaks": api._zero_result_streaks,
            "cardinality": api._cardinality,
            "cardinality_history": api._cardinality_history,
        },
        "opportunity_metrics": {
            "last": api._opportunity_by_mode,
            "lifetimes": api._crossing_lifetimes,
            "first_seen": api._first_seen,
            "history": api._opportunity_history,
        },
        "history": api.scan_history,
        "pairing": api._pairing_summary,
        "pairing_trend": api._pairing_trend,
        "skin": api._skin_detection,
        "near_misses": api._near_misses_by_mode.get(mode) or [],
        "per_bookie": state.per_bookie,
        "cache": read_json(cache_file),
        "deep_link_verifications": read_json(api.DEEP_LINK_VERIFICATIONS_FILE),
        "bets": bets,
        "closing_capture": api._closing_capture.get(mode) or {},
    }


def _replace_list(target: list[Any], values: list[Any]) -> None:
    target[:] = values


def _mode_entry(container: dict[str, Any], mode: str) -> Any:
    return container[mode]


def apply_payload(
    mode: str,
    output: dict[str, Any],
    *,
    product: Product | None = None,
    snapshot: Snapshot | None = None,
) -> datetime:
    """Apply one Rust output for `mode` to the live server state.

    Only this mode's entries are replaced; the other mode's diagnostics, the
    shared opportunity history and the stores other writers touch are updated
    the way the Python pipeline updates them, never replaced from the
    snapshot. The caller serialises snapshot -> run -> apply across modes
    (`server.api._rust_post_scrape_lock`).
    """
    try:
        return _apply_payload(mode, output, product=product, snapshot=snapshot)
    finally:
        # A learned ledger that was not renamed into place (no learning
        # report, a racing writer, or an apply error) must not be left behind.
        discard_ledger_file(output)


def _apply_payload(
    mode: str,
    output: dict[str, Any],
    *,
    product: Product | None,
    snapshot: Snapshot | None,
) -> datetime:
    from server import api

    if product is None:
        product = decode_output(mode, output)
    if snapshot is None:
        snapshot = Snapshot(ledger_stamp=ledger_stamp())

    state = api._state_for(mode)
    _replace_list(state.surebets, output["surebets"])
    _replace_list(state.matches, output["matches"])
    _replace_list(state.report, output["groups"])
    state.per_bookie.clear()
    state.per_bookie.update(output["per_bookie"])

    status = output["status"]
    for name in (
        "total_matches",
        "surebets_found",
        "bookmakers_done",
        "bookmaker_progress",
        "errors",
        "notes",
    ):
        setattr(state.status, name, status[name])
    finished = datetime.fromisoformat(output["now"])
    state.status.last_scan_time = finished

    api._feed_integrity[mode] = _mode_entry(output["feed_integrity"], mode)
    stale = output["stale_price_state"]
    api._stale_price_store[mode] = _mode_entry(stale["stores"], mode)
    api._stale_price_evidence[mode] = _mode_entry(stale["evidence"], mode)
    api._stale_price_checked_at[mode] = _mode_entry(stale["checked_at"], mode)

    coverage = output["coverage_budget"]
    api._coverage_budget[mode] = _mode_entry(coverage["last"], mode)
    api._coverage_history[mode] = _mode_entry(coverage["history"], mode)
    api._mapping_coverage[mode] = _mode_entry(coverage["mapping"], mode)
    api._coverage_trend[mode] = _mode_entry(coverage["trend"], mode)
    api._zero_result_streaks[mode] = _mode_entry(coverage["streaks"], mode)
    api._cardinality[mode] = _mode_entry(coverage["cardinality"], mode)
    api._cardinality_history[mode] = _mode_entry(coverage["cardinality_history"], mode)

    opportunity = output["opportunity_metrics"]
    summary = _mode_entry(opportunity["last"], mode)
    api._opportunity_by_mode[mode] = summary
    api._crossing_lifetimes[mode] = _mode_entry(opportunity["lifetimes"], mode)
    api._first_seen[mode] = _mode_entry(opportunity["first_seen"], mode)
    # The history is shared by both modes: add this scan's summary the way
    # `_opportunity_stage` does instead of replacing the list from a snapshot.
    api._opportunity_history.insert(0, summary)
    del api._opportunity_history[api._OPPORTUNITY_HISTORY_MAX :]
    api._near_misses_by_mode[mode] = output["near_misses"]
    api._skin_detection[mode] = _mode_entry(output["skin"], mode)
    api._pairing_summary[mode] = _mode_entry(output["pairing"], mode)
    api._pairing_trend[mode] = list(_mode_entry(output["pairing_trend"], mode))

    queue = api._candidates_for(mode)
    queue.clear()
    queue.update(product.candidates)
    api.candidate_totals[mode] = output["candidate_totals"]
    api._closing_capture[mode] = output["closing_capture"]

    learning = output.get("learning") or {}
    if learning:
        # Learning ran (Python leaves the report untouched when it does not).
        api.last_learning_report = learning
        _apply_ledger(
            output.get("ledger"),
            snapshot,
            state.status,
            ledger_file=output.get("ledger_file"),
        )

    # Python owns the deep-link store: prune this mode's expired proofs from
    # the live store under its lock (a proof recorded during the run stays),
    # rather than writing the snapshot Rust was given back over it.
    api._apply_deep_link_verifications([], mode, now=finished)

    _apply_bets(output.get("bets") or [], snapshot)

    api._save_cache(mode)
    api._save_opportunity_metrics()
    api._save_feed_integrity()
    api._save_stale_price_state()
    api._save_coverage_budget()
    api._reset_health_cache()
    return finished


def _apply_ledger(
    ledger: Any, snapshot: Snapshot, status: Any, *, ledger_file: Any = None
) -> None:
    """Write the learned ledger only over the version Rust learned from.

    Another writer (the other feed's Python fallback, maintenance, an operator
    action) may have saved the ledger while the core ran. Overwriting that
    would revert it, so the write is skipped and the scan says so: this
    scan's learning is lost (it is re-learned next scan), never someone
    else's. Fail safe in the direction of fewer mappings.

    ``ledger_file`` is the core's fsynced temporary file (the file handoff);
    it replaces the ledger by rename under the same check, so the ledger is
    never parsed or re-encoded in Python.
    """
    from engine import matcher
    from engine.fileutil import replace_file
    from server.json_store import atomic_write_json

    by_file = isinstance(ledger_file, str) and bool(ledger_file)
    if not by_file and not isinstance(ledger, dict):
        return
    if ledger_stamp() != snapshot.ledger_stamp:
        message = (
            "Mapping ledger changed while the Rust core ran; "
            "this scan's learning was not saved"
        )
        logger.warning(message)
        status.notes.append(message)
        return
    try:
        if by_file:
            replace_file(ledger_file, matcher.MAPPING_EVIDENCE_FILE)
            return
        atomic_write_json(
            matcher.MAPPING_EVIDENCE_FILE,
            ledger,
            "mapping_evidence",
            indent=None,
        )
    except OSError as exc:
        # The rest of the product is already applied; raising here used to
        # fail the scan with half its result published. Lose this scan's
        # learning instead (re-learned next scan), as the branch above does.
        if by_file:
            _unlink_quietly(ledger_file)
        message = (
            f"Mapping ledger could not be written ({type(exc).__name__}); "
            "this scan's learning was not saved"
        )
        logger.warning("%s: %s", message, exc)
        status.notes.append(message)


def _apply_bets(proposed: list[Any], snapshot: Snapshot) -> None:
    """Write Rust's closing-line updates as compare-and-swap row updates.

    Rust returns only the bets it changed; a row is written only when the
    stored payload is still the one Rust read (an edit or a settle that raced
    the scan wins). Python stays the SQLite writer, and all rows commit in one
    transaction instead of opening a connection per bet.
    """
    from server import api
    from server.sqlite_store import connect

    if not proposed:
        return
    store_path = api._bet_store_or_init().path
    with connect(store_path) as connection:
        with connection:
            for payload in proposed:
                if not isinstance(payload, dict):
                    continue
                bet_id = str(payload.get("id") or "")
                if not bet_id:
                    continue
                original = snapshot.open_bets.get(bet_id)
                if original is None or original == payload:
                    continue
                row = connection.execute(
                    "SELECT payload FROM bets WHERE id=? AND status='open'", (bet_id,)
                ).fetchone()
                if row is None:
                    continue
                try:
                    current = json.loads(row["payload"])
                except (TypeError, ValueError):
                    continue
                if current != original:
                    continue
                connection.execute(
                    "UPDATE bets SET payload=? WHERE id=? AND status='open'",
                    (json.dumps(payload, sort_keys=True), bet_id),
                )
