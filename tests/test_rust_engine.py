"""The existing server consumes the Rust core's output without schema drift."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from test_metrics import isolated_scan as _isolated_scan  # noqa: F401 - pytest fixture
from test_scan_identity import identity_scan  # noqa: F401 - shared isolated scan fixture

from models.schemas import Match
from server import api, rust_engine

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "tests" / "fixtures" / "rust_parity" / "scenarios" / "all-football-markets.json"
NOW = datetime(2030, 1, 1, 17, 0, 0)


@pytest.mark.usefixtures("identity_scan")
def test_run_scan_can_publish_rust_output_through_the_existing_api(monkeypatch):
    binary = _binary()
    monkeypatch.setenv("BH_ARB_ENGINE", "rust")
    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(binary))
    monkeypatch.setenv("BH_ARB_RUST_FALLBACK", "false")
    monkeypatch.setattr(api, "utcnow", lambda: NOW)

    scenario = json.loads(SCENARIO.read_text(encoding="utf-8"))
    matches = [Match.model_validate(row) for row in scenario["matches"]]
    books = sorted({match.bookmaker for match in matches})

    class FakeScraper:
        def __init__(self, book):
            self.book = book

        async def scrape(self, *, scan_time=None, sports_wanted=None):
            return [match.model_copy(deep=True) for match in matches if match.bookmaker == self.book]

    for book in books:
        monkeypatch.setitem(api.SCRAPERS, book, lambda book=book: FakeScraper(book))
    for book in api.BOOKMAKERS:
        api._bookmaker_enabled[book] = book in books

    asyncio.run(api.run_scan("prematch"))

    assert len(api.cached_matches) == len(matches)
    assert len(api.cached_match_groups_report) == 1
    # B4: both crossing double-chance partitions are served, not only the best.
    assert len(api.cached_surebets) == 2
    assert api.scan_status.total_matches == len(matches)
    assert api.scan_status.surebets_found == 2
    assert api.scan_status.stage_seconds["rust"] >= 0.0
    assert not api.pending_candidates

    results = asyncio.run(api.get_results("prematch"))
    assert results["total_matches"] == len(matches)
    assert results["match_groups"] == 1
    assert results["surebets_count"] == 2
    assert results["group_statuses"] == {"verified": 1}
    assert results["surebets"][0]["market_type"] == "double_chance"
    assert results["opportunity_metrics"]["actionable"] == 2


def test_binary_selection_honours_the_environment(monkeypatch):
    monkeypatch.setenv("BH_ARB_RUST_BINARY", "/tmp/example-bh-arb-rust")
    assert rust_engine.binary_path() == Path("/tmp/example-bh-arb-rust")


def test_the_default_binary_carries_cargos_windows_suffix(monkeypatch):
    """Cargo writes `bh-arb-rust.exe` on Windows; without the suffix the
    default engine was never found there and every scan fell back quietly."""
    monkeypatch.delenv("BH_ARB_RUST_BINARY", raising=False)
    expected = "bh-arb-rust.exe" if os.name == "nt" else "bh-arb-rust"
    assert rust_engine.binary_path() == ROOT / "target" / "release" / expected
    assert rust_engine.default_binary("debug") == ROOT / "target" / "debug" / expected


# ---------------------------------------------------------------------------
# Engine selection: Rust by default, Python pinned by name, quiet fallback
# ---------------------------------------------------------------------------


@pytest.fixture
def engine_scan(_isolated_scan):  # noqa: F811 - pytest requests the imported fixture by name
    """The metrics suite's scan harness (real `run_scan`, persisted writes off)."""
    return _isolated_scan


def test_the_engine_defaults_to_rust_and_python_can_be_pinned(monkeypatch):
    monkeypatch.delenv("BH_ARB_ENGINE", raising=False)
    assert rust_engine.mode() == "rust"
    assert not rust_engine.engine_selected()

    monkeypatch.setenv("BH_ARB_ENGINE", "python")
    assert rust_engine.mode() == "python"
    assert rust_engine.engine_selected()

    monkeypatch.setenv("BH_ARB_ENGINE", " RUST ")
    assert rust_engine.mode() == "rust"
    assert rust_engine.engine_selected()


def test_the_suite_is_pinned_to_the_python_engine():
    """conftest.py pins Python: the suite must not drift onto the new default.

    The differential oracle and the shadow capture compare Python against Rust;
    a Rust-default suite would silently compare Rust with Rust.
    """
    assert rust_engine.mode() == "python"


def test_missing_binary_falls_back_quietly_when_the_engine_was_not_chosen(
    engine_scan, monkeypatch, caplog, tmp_path
):
    """A fresh clone without cargo scans on Python without a note or a warning."""
    monkeypatch.delenv("BH_ARB_ENGINE", raising=False)
    monkeypatch.delenv("BH_ARB_RUST_FALLBACK", raising=False)
    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(tmp_path / "no-such-binary"))

    with caplog.at_level(logging.INFO):
        asyncio.run(api.run_scan("prematch"))

    assert not api.scan_status.errors
    assert not [note for note in api.scan_status.notes if "Rust" in note]
    assert "rust" not in (api.scan_status.stage_seconds or {})
    fallback = [r for r in caplog.records if "core is unavailable at" in r.getMessage()]
    assert len(fallback) == 1
    assert fallback[0].levelno == logging.INFO
    assert not [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and "Rust" in r.getMessage()
    ]


def test_explicit_rust_without_a_binary_notes_the_fallback(
    engine_scan, monkeypatch, caplog, tmp_path
):
    monkeypatch.setenv("BH_ARB_ENGINE", "rust")
    monkeypatch.delenv("BH_ARB_RUST_FALLBACK", raising=False)
    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(tmp_path / "no-such-binary"))

    with caplog.at_level(logging.INFO):
        asyncio.run(api.run_scan("prematch"))

    assert not api.scan_status.errors
    assert any(
        "Rust engine selected but its binary is unavailable; using Python fallback"
        in note
        for note in api.scan_status.notes
    )
    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "Rust engine selected" in r.getMessage()
    ]
    assert len(warnings) == 1


def test_a_missing_binary_fails_closed_when_fallback_is_off(
    engine_scan, monkeypatch, tmp_path
):
    """BH_ARB_RUST_FALLBACK=false means no silent Python, chosen or default."""
    for engine in ("rust", None):
        monkeypatch.setenv("BH_ARB_RUST_FALLBACK", "false")
        monkeypatch.setenv("BH_ARB_RUST_BINARY", str(tmp_path / "no-such-binary"))
        if engine is None:
            monkeypatch.delenv("BH_ARB_ENGINE", raising=False)
        else:
            monkeypatch.setenv("BH_ARB_ENGINE", engine)
        api.scan_status.errors.clear()
        api.scan_status.notes.clear()

        asyncio.run(api.run_scan("prematch"))

        assert any(
            "Rust engine" in error and "unavailable" in error
            for error in api.scan_status.errors
        ), engine


def test_the_differential_oracle_is_pinned_to_the_python_engine(tmp_path):
    """The oracle cannot follow the server default onto Rust.

    The subprocess is told to run Rust with a missing binary and no fallback: a
    scan that honoured it would fail, so a clean output proves the oracle pinned
    Python itself.
    """
    scenario = tmp_path / "scenario.json"
    scenario.write_text(
        json.dumps(
            {
                "schema": 1,
                "name": "oracle-pin",
                "mode": "prematch",
                "fixture": "tests/fixtures/replay/2026-11-04/prematch.json",
                "now": "2026-11-05T17:00:00",
                "settings": {"auto_learn": False, "stamp_fetched_at": True},
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "oracle.json"
    env = dict(os.environ)
    env.update(
        {
            "BH_ARB_ENGINE": "rust",
            "BH_ARB_RUST_FALLBACK": "false",
            "BH_ARB_RUST_BINARY": str(tmp_path / "no-such-binary"),
        }
    )

    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "post_scrape_oracle.py"),
            str(scenario),
            str(output),
        ],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
    )

    result = json.loads(output.read_text(encoding="utf-8"))
    assert [error for error in result["status"]["errors"] if "Rust engine" in error] == []
    assert result["matches"], "the oracle scan must publish the Python rows"


# ---------------------------------------------------------------------------
# Rust-mode scans with a non-empty review queue, state continuity, accounting
# ---------------------------------------------------------------------------

SCENARIOS = ROOT / "tests" / "fixtures" / "rust_parity" / "scenarios"


def _binary() -> Path:
    binary = rust_engine.default_binary("debug")
    if not binary.exists():
        pytest.skip("build target/debug/bh-arb-rust before the Rust integration test")
    return binary


def _rows(name: str) -> list[Match]:
    scenario = json.loads((SCENARIOS / f"{name}.json").read_text(encoding="utf-8"))
    return [Match.model_validate(row) for row in scenario["matches"]]


def _counter(name: str, **labels: str) -> float:
    from server.observability import metrics

    counters, _gauges = metrics.snapshot()
    key = tuple(sorted(labels.items()))
    return float((counters.get(name) or {}).get(key, 0.0))


def _gauge(name: str, **labels: str) -> float | None:
    from server.observability import metrics

    _counters, gauges = metrics.snapshot()
    key = tuple(sorted(labels.items()))
    return (gauges.get(name) or {}).get(key)


@pytest.fixture
def rust_scan(monkeypatch):
    """A Rust-mode server with fake adapters and private in-memory state.

    `tests/conftest.py` redirects every runtime file; this fixture also gives
    the scan-level module state (queues, history, feed caches, opportunity
    metrics) private copies, so the scans here cannot leak into other tests.
    Nothing is stubbed on the publish or history path: the point is to run the
    real consumers of the Rust output.
    """
    monkeypatch.setenv("BH_ARB_ENGINE", "rust")
    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(_binary()))
    monkeypatch.setenv("BH_ARB_RUST_FALLBACK", "false")
    monkeypatch.setattr(api, "AUTO_LEARN_MAPPINGS", False)
    for name, value in {
        "scan_history": [],
        "pending_candidates": {},
        "_opportunity_by_mode": {},
        "_opportunity_history": [],
        "_near_misses_by_mode": {},
        "_crossing_lifetimes": {"prematch": {}},
        "_first_seen": {"prematch": {}},
        "_feed_integrity": {"prematch": {}},
        "_skin_detection": {"prematch": {}},
        "_deep_link_verifications": {},
        "last_learning_report": {},
    }.items():
        monkeypatch.setattr(api, name, value)
    saved_enabled = dict(api._bookmaker_enabled)
    saved: dict[str, Any] = {}
    for mode in ("prematch",):
        state = api._state_for(mode)
        saved[mode] = (
            list(state.surebets),
            list(state.matches),
            list(state.report),
            dict(state.per_bookie),
            state.status.model_copy(deep=True),
        )
        state.surebets.clear()
        state.matches.clear()
        state.report.clear()
        state.per_bookie.clear()

    def install(feeds: dict[str, list[Match]]) -> None:
        books = sorted({match.bookmaker for rows in feeds.values() for match in rows})

        class FakeScraper:
            def __init__(self, book: str):
                self.book = book

            async def scrape(self, *, scan_time=None, sports_wanted=None):
                rows = feeds.get("prematch") or []
                return [match.model_copy(deep=True) for match in rows if match.bookmaker == self.book]

        for book in books:
            monkeypatch.setitem(api.SCRAPERS, book, lambda book=book: FakeScraper(book))
        for book in api.BOOKMAKERS:
            api._bookmaker_enabled[book] = book in books

    yield install

    api._bookmaker_enabled.clear()
    api._bookmaker_enabled.update(saved_enabled)
    for mode in ("prematch",):
        state = api._state_for(mode)
        surebets, matches, report, per_bookie, status = saved[mode]
        state.surebets[:] = surebets
        state.matches[:] = matches
        state.report[:] = report
        state.per_bookie.clear()
        state.per_bookie.update(per_bookie)
        for name in type(status).model_fields:
            setattr(state.status, name, getattr(status, name))


def test_rust_scan_with_a_review_queue_serves_candidates_health_history_and_trend(
    rust_scan, monkeypatch
):
    from fastapi.testclient import TestClient

    from models.schemas import CandidateReview
    from server.app import app

    clock = {"now": NOW}
    monkeypatch.setattr(api, "utcnow", lambda: clock["now"])
    rust_scan({"prematch": _rows("review-candidate-diagnostics")})
    completed_before = _counter("bh_scans_completed_total", mode="prematch")

    asyncio.run(api.run_scan("prematch"))

    assert not api.scan_status.errors
    queue = api.pending_candidates
    assert queue, "the scenario must queue review candidates"
    assert all(isinstance(candidate, CandidateReview) for candidate in queue.values())

    client = TestClient(app)
    candidates = client.get("/api/candidates", params={"mode": "prematch"})
    assert candidates.status_code == 200, candidates.text
    body = candidates.json()
    assert body["total"] == len(queue)
    assert len(body["candidates"]) == len(queue)
    health = client.get("/api/health")
    assert health.status_code == 200, health.text

    # The history row and the candidate trend point are written by the tail.
    row = api.scan_history[0]
    assert row["mode"] == "prematch"
    assert row["candidate_retained"] == len(queue)
    assert row["candidate_queue"] == int(api.candidate_totals["prematch"].get("found") or len(queue))
    trend = api._candidate_blocker_trend["prematch"]
    assert len(trend) == 1
    assert trend[0]["retained"] == len(queue)

    # Shared publish accounting: same counters and stage line as Python.
    assert _counter("bh_scans_completed_total", mode="prematch") == completed_before + 1
    assert _gauge("bh_scan_duration_seconds", mode="prematch") is not None
    assert _gauge("bh_coverage_flags", mode="prematch") is not None
    stages = api.scan_status.stage_seconds
    for stage in ("scrape", "rust", "apply", "total", "candidates"):
        assert stage in stages, stages

    # A second scan appends to the in-memory trends instead of restarting them.
    assert len(api._pairing_trend["prematch"]) == 1
    clock["now"] = NOW.replace(minute=5)
    asyncio.run(api.run_scan("prematch"))
    assert len(api._pairing_trend["prematch"]) == 2
    assert len(api._candidate_blocker_trend["prematch"]) == 2
    assert len(api.scan_history) == 2
    assert len(api._opportunity_history) == 2
    assert len(api._coverage_trend["prematch"]) == 2
    assert _counter("bh_scans_completed_total", mode="prematch") == completed_before + 2


def test_concurrent_rust_scans_serialise_and_keep_earlier_state(rust_scan, monkeypatch):
    from models.schemas import CandidateReview

    monkeypatch.setattr(api, "utcnow", lambda: NOW)
    # Two same-feed scans contend on the feed's tail lock, which binds that
    # asyncio.Lock to this test's event loop; a private dict keeps it from
    # leaking into a later test's loop.
    monkeypatch.setattr(api, "_scan_tail_locks", {})
    rust_scan({"prematch": _rows("review-candidate-diagnostics")})
    # State another scan wrote earlier must survive both applies.
    sentinel = {"scan_time": "2030-01-01T16:00:00", "flag_count": 0}
    api._coverage_trend["prematch"].append(dict(sentinel))

    running = {"now": 0, "max": 0}
    original = rust_engine.run_pipeline

    def tracked(payload, **kwargs):
        running["now"] += 1
        running["max"] = max(running["max"], running["now"])
        try:
            return original(payload, **kwargs)
        finally:
            running["now"] -= 1

    monkeypatch.setattr(rust_engine, "run_pipeline", tracked)

    async def both() -> None:
        await asyncio.gather(api.run_scan("prematch"), api.run_scan("prematch"))

    asyncio.run(both())

    assert running["max"] == 1, "the Rust post-scrape section must be serialised"
    # SportPlus has no prematch rows in these fixtures; that scrape-side error
    # is expected. Nothing may fail in the core, the apply or the tail.
    assert [e for e in api.scan_status.errors if "returned no matches" not in e] == []
    assert api.scan_status.last_scan_time == NOW
    assert api.pending_candidates
    assert all(isinstance(candidate, CandidateReview) for candidate in api.pending_candidates.values())
    assert api._coverage_trend["prematch"][0] == sentinel
    assert len(api._coverage_trend["prematch"]) == 3
    # Both scans finish at the same frozen clock, so the second pairing point
    # replaces the first (`_push_trend_point`) instead of counting it twice.
    assert len(api._pairing_trend["prematch"]) == 1
    assert api._feed_integrity["prematch"]
    assert api._opportunity_by_mode["prematch"]["mode"] == "prematch"
    assert [row["mode"] for row in api.scan_history] == ["prematch", "prematch"]
    assert set(api._feed_integrity) == {"prematch"}


def test_late_phase_clocks_refuse_the_same_stale_rows(tmp_path):
    """A row the scan start would price is refused by both engines later on."""
    from scripts import differential_post_scrape as differential

    binary = _binary()
    scenario = json.loads((SCENARIOS / "late-phase-clocks-stale.json").read_text(encoding="utf-8"))
    fresh = copy.deepcopy(scenario)
    fresh.pop("clocks", None)

    def oracle(name: str, data: dict[str, Any]) -> dict[str, Any]:
        path = tmp_path / f"{name}-scenario.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        output = tmp_path / f"{name}-oracle.json"
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "post_scrape_oracle.py"), str(path), str(output)],
            cwd=ROOT,
            check=True,
            capture_output=True,
        )
        return json.loads(output.read_text(encoding="utf-8"))

    def rust(data: dict[str, Any]) -> dict[str, Any]:
        completed = subprocess.run(
            [str(binary), "--root", str(ROOT)],
            input=json.dumps(differential._rust_input(data)),
            text=True,
            capture_output=True,
            check=True,
            cwd=ROOT,
        )
        return json.loads(completed.stdout)

    # With every clock at the scan start the board is a valid surebet.
    assert len(oracle("fresh", fresh)["surebets"]) == 1
    assert len(rust(fresh)["surebets"]) == 1

    def variant(integrity: str, pricing: str) -> dict[str, Any]:
        data = copy.deepcopy(fresh)
        data["clocks"] = {"integrity_now": integrity, "pricing_now": pricing}
        return data

    # Each phase clock on its own is enough to refuse the row.
    for name, data in (
        ("integrity", variant("2030-01-01T17:02:00", "2030-01-01T17:00:00")),
        ("pricing", variant("2030-01-01T17:00:00", "2030-01-01T17:03:00")),
    ):
        assert oracle(name, data)["surebets"] == [], name
        assert rust(data)["surebets"] == [], name

    # Integrity at +2 min and pricing at +3 min exceed the 60 s TTL: the
    # group still verifies, but neither side prices it.
    late_python = oracle("late", scenario)
    late_rust = rust(scenario)
    assert late_python["surebets"] == []
    assert late_rust["surebets"] == []
    assert late_python["groups"][0]["status"] == "verified"
    assert late_rust["groups"][0]["status"] == "verified"


def test_prepared_envelope_splices_the_pydantic_match_json():
    matches = _rows("all-football-markets")[:2]
    encoded = rust_engine._matches_json(matches)
    assert json.loads(encoded) == [match.model_dump(mode="json") for match in matches]
    prepared = rust_engine.Prepared(
        payload={"schema": 1, "mode": "prematch", "now": NOW.isoformat()},
        matches_json=encoded,
    )
    rendered = json.loads(prepared.render())
    assert rendered["matches"] == json.loads(encoded)
    assert rendered["now"] == NOW.isoformat()


def test_learned_ledger_is_not_written_over_a_newer_version(monkeypatch):
    from engine import matcher

    _binary()
    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(_binary()))
    ledger = Path(matcher.MAPPING_EVIDENCE_FILE)
    ledger.write_text('{"schema": 1, "claims": {}}', encoding="utf-8")
    snapshot = rust_engine.Snapshot(ledger_stamp=rust_engine.ledger_stamp())
    status = api.ScanStatus()
    # Another writer saves the ledger while the core runs.
    ledger.write_text('{"schema": 1, "claims": {}, "newer": true}', encoding="utf-8")
    rust_engine._apply_ledger({"schema": 1, "claims": {"x": {}}}, snapshot, status)
    assert json.loads(ledger.read_text(encoding="utf-8"))["newer"] is True
    assert any("learning was not saved" in note for note in status.notes)

    snapshot = rust_engine.Snapshot(ledger_stamp=rust_engine.ledger_stamp())
    rust_engine._apply_ledger({"schema": 1, "claims": {"x": {}}}, snapshot, status)
    assert json.loads(ledger.read_text(encoding="utf-8")) == {"schema": 1, "claims": {"x": {}}}


def test_closing_updates_never_overwrite_a_bet_edited_during_the_run():
    store = api._bet_store_or_init()
    from server.sqlite_store import connect

    original = {"id": "b1", "status": "open", "created_at": "2030-01-01T16:00:00", "legs": [{"odds": 2.0}]}
    edited = {**original, "legs": [{"odds": 2.1}]}
    proposed = {**original, "legs": [{"odds": 2.0, "closing_odds": 1.9}]}
    with connect(store.path) as connection:
        with connection:
            connection.execute(
                "INSERT INTO bets(id, created_at, status, profit, payload) VALUES (?, ?, ?, ?, ?)",
                ("b1", original["created_at"], "open", None, json.dumps(edited, sort_keys=True)),
            )
    # Rust read `original`; the operator saved `edited` meanwhile: edit wins.
    rust_engine._apply_bets([proposed], rust_engine.Snapshot(None, {"b1": original}))
    assert store.list_open_bets() == [edited]

    # A proposal based on the stored version is written.
    rust_engine._apply_bets(
        [{**edited, "legs": [{"odds": 2.1, "closing_odds": 1.9}]}],
        rust_engine.Snapshot(None, {"b1": edited}),
    )
    assert store.list_open_bets()[0]["legs"][0]["closing_odds"] == 1.9


def test_shadow_capture_hook_lives_in_the_tooling_and_feeds_the_core(rust_scan, monkeypatch, tmp_path):
    """The post-scrape capture is installed by the shadow script, not the scan path."""
    from scripts import capture_rust_shadow

    assert "BH_ARB_CAPTURE_POST_SCRAPE" not in Path(api.__file__).read_text(encoding="utf-8")
    monkeypatch.setenv("BH_ARB_ENGINE", "python")
    monkeypatch.setattr(api, "utcnow", lambda: NOW)
    # The hook rebinds these two seams; monkeypatch restores them afterwards.
    monkeypatch.setattr(api, "_unmapped_snapshot", api._unmapped_snapshot)
    monkeypatch.setattr(api, "_scan_guard_notes", api._scan_guard_notes)
    rust_scan({"prematch": _rows("review-candidate-diagnostics")})
    target = tmp_path / "post-scrape-input.json"
    capture_rust_shadow._install_capture_hook(target)

    asyncio.run(api.run_scan("prematch"))

    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["mode"] == "prematch"
    assert len(payload["matches"]) == len(_rows("review-candidate-diagnostics"))
    output = rust_engine.run_pipeline({**payload, "now": NOW.isoformat()})
    assert len(output["candidates"]) == len(api.pending_candidates)


# ---------------------------------------------------------------------------
# Ledger file handoff: the ledger never crosses the pipe
# ---------------------------------------------------------------------------


def _learning_envelope() -> dict[str, Any]:
    from scripts.differential_post_scrape import _rust_input

    scenario = json.loads((SCENARIOS / "certified-learning.json").read_text(encoding="utf-8"))
    return _rust_input(scenario)


def _by_file(envelope: dict[str, Any], ledger: Path) -> rust_engine.Prepared:
    head = {key: value for key, value in envelope.items() if key != "matches"}
    head["state"] = {
        key: value
        for key, value in (head.get("state") or {}).items()
        if key != "mapping_evidence"
    }
    head["ledger_file"] = str(ledger)
    return rust_engine.Prepared(
        payload=head,
        matches_json=json.dumps(envelope["matches"]).encode("utf-8"),
    )


def _ledger_temps(ledger: Path) -> list[Path]:
    return sorted(ledger.parent.glob(".mapping_evidence.*.tmp"))


def _without(output: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in output.items() if key not in {"timings", *keys}}


def test_ledger_file_handoff_matches_the_inline_ledger(monkeypatch):
    from engine import matcher

    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(_binary()))
    envelope = _learning_envelope()
    # Seed a non-empty ledger from one learning run, as a running server has.
    seeded = rust_engine.run_pipeline(copy.deepcopy(envelope))["ledger"]
    assert seeded and seeded.get("claims")
    ledger = Path(matcher.MAPPING_EVIDENCE_FILE)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps(seeded), encoding="utf-8")

    inline = copy.deepcopy(envelope)
    inline["state"] = {**(inline.get("state") or {}), "mapping_evidence": seeded}
    expected = rust_engine.run_pipeline(inline)

    snapshot = rust_engine.Snapshot(ledger_stamp=rust_engine.ledger_stamp())
    output = rust_engine.run_pipeline(_by_file(envelope, ledger))
    assert output["ledger"] is None
    written = Path(output["ledger_file"])
    assert written.parent == ledger.parent and written.is_file()
    assert json.loads(written.read_text(encoding="utf-8")) == expected["ledger"]
    # Everything else in the product is identical to the inline run.
    assert output["ledger_source"] == "file" and "ledger_source" not in expected
    assert _without(output, "ledger", "ledger_file", "ledger_source") == _without(
        expected, "ledger"
    )

    status = api.ScanStatus()
    rust_engine._apply_ledger(None, snapshot, status, ledger_file=output["ledger_file"])
    assert json.loads(ledger.read_text(encoding="utf-8")) == expected["ledger"]
    assert _ledger_temps(ledger) == []
    assert status.notes == []


def test_ledger_file_is_discarded_when_another_writer_won(monkeypatch):
    from engine import matcher

    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(_binary()))
    ledger = Path(matcher.MAPPING_EVIDENCE_FILE)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text('{"schema": 1, "claims": {}}', encoding="utf-8")
    snapshot = rust_engine.Snapshot(ledger_stamp=rust_engine.ledger_stamp())
    output = rust_engine.run_pipeline(_by_file(_learning_envelope(), ledger))
    assert Path(output["ledger_file"]).is_file()

    ledger.write_text('{"schema": 1, "claims": {}, "newer": true}', encoding="utf-8")
    status = api.ScanStatus()
    rust_engine._apply_ledger(None, snapshot, status, ledger_file=output["ledger_file"])
    assert json.loads(ledger.read_text(encoding="utf-8"))["newer"] is True
    assert any("learning was not saved" in note for note in status.notes)
    rust_engine.discard_ledger_file(output)
    assert _ledger_temps(ledger) == []


def test_ledger_file_handoff_without_learning_leaves_no_file(monkeypatch):
    from engine import matcher

    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(_binary()))
    ledger = Path(matcher.MAPPING_EVIDENCE_FILE)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text('{"schema": 1, "claims": {}}', encoding="utf-8")
    envelope = _learning_envelope()
    envelope["settings"] = {**envelope["settings"], "auto_learn": False}
    output = rust_engine.run_pipeline(_by_file(envelope, ledger))
    # The inline contract echoes the input ledger; the file handoff echoes nothing.
    assert output["ledger"] is None
    assert "ledger_file" not in output
    assert _ledger_temps(ledger) == []


def test_ledger_file_handoff_treats_a_missing_file_as_no_ledger(monkeypatch):
    from engine import matcher

    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(_binary()))
    ledger = Path(matcher.MAPPING_EVIDENCE_FILE)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.unlink(missing_ok=True)
    envelope = _learning_envelope()
    expected = rust_engine.run_pipeline(copy.deepcopy(envelope))
    output = rust_engine.run_pipeline(_by_file(envelope, ledger))
    assert json.loads(Path(output["ledger_file"]).read_text(encoding="utf-8")) == expected["ledger"]
    assert _without(output, "ledger", "ledger_file", "ledger_source") == _without(
        expected, "ledger"
    )
    rust_engine.discard_ledger_file(output)


def test_malformed_ledger_file_fails_the_core_and_cleans_up(monkeypatch):
    from engine import matcher

    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(_binary()))
    ledger = Path(matcher.MAPPING_EVIDENCE_FILE)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    # Python's json accepts NaN; the strict core refuses it, so the scan must
    # fall back to Python rather than learn over an empty ledger.
    ledger.write_text('{"schema": 1, "claims": {}, "x": NaN}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="parse ledger"):
        rust_engine.run_pipeline(_by_file(_learning_envelope(), ledger))
    assert _ledger_temps(ledger) == []
    assert "NaN" in ledger.read_text(encoding="utf-8")


def test_learning_rust_scan_writes_the_ledger_and_leaves_no_temp(rust_scan, monkeypatch):
    from engine import matcher

    monkeypatch.setattr(api, "utcnow", lambda: NOW)
    monkeypatch.setattr(api, "AUTO_LEARN_MAPPINGS", True)
    monkeypatch.setattr(api, "MIN_LEARN_MATCHES", 0)
    ledger = Path(matcher.MAPPING_EVIDENCE_FILE)
    ledger.unlink(missing_ok=True)
    rust_scan({"prematch": _rows("all-football-markets")})

    asyncio.run(api.run_scan("prematch"))

    assert api.last_learning_report
    assert isinstance(json.loads(ledger.read_text(encoding="utf-8")), dict)
    assert _ledger_temps(ledger) == []
    assert "Rust engine" not in " ".join(api.scan_status.errors)


def test_a_ledger_that_cannot_be_replaced_loses_only_this_scans_learning(monkeypatch):
    """The rest of the product is already applied when the ledger is written;
    a failed rename must not fail the scan halfway, nor leave the temp file."""
    from engine import fileutil, matcher

    ledger = Path(matcher.MAPPING_EVIDENCE_FILE)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text('{"schema": 1, "claims": {}}', encoding="utf-8")
    snapshot = rust_engine.Snapshot(ledger_stamp=rust_engine.ledger_stamp())
    learned = rust_engine._ledger_temp(str(ledger))

    def held(source, target):
        raise PermissionError(13, "held by another process")

    monkeypatch.setattr(fileutil, "replace_file", held)
    status = api.ScanStatus()
    rust_engine._apply_ledger(None, snapshot, status, ledger_file=learned)

    assert any("learning was not saved" in note for note in status.notes)
    assert _ledger_temps(ledger) == []
    assert json.loads(ledger.read_text(encoding="utf-8")) == {"schema": 1, "claims": {}}


def test_a_render_failure_leaves_no_ledger_temp(monkeypatch, tmp_path):
    """The temp file is created before the envelope is rendered."""
    ledger = tmp_path / "generated" / "mapping_evidence.json"
    ledger.parent.mkdir(parents=True)
    ledger.write_text('{"schema": 1, "claims": {}}', encoding="utf-8")

    def broken_render(self):
        raise RuntimeError("render failed")

    monkeypatch.setattr(rust_engine.Prepared, "render", broken_render)
    with pytest.raises(RuntimeError, match="render failed"):
        rust_engine.run_pipeline(_by_file(_learning_envelope(), ledger))
    assert _ledger_temps(ledger) == []


def test_a_cancelled_scan_leaves_no_ledger_temp_behind(monkeypatch, tmp_path):
    """Cancelling the awaiting scan does not stop the worker; when the core
    finishes later, its learned-ledger temp file is discarded, not left in
    config/generated/ for the operator to clean up."""
    import threading

    ledger = tmp_path / "generated" / "mapping_evidence.json"
    ledger.parent.mkdir(parents=True)
    started = threading.Event()
    release = threading.Event()

    def slow_core(payload):
        temp = rust_engine._ledger_temp(str(ledger))
        started.set()
        release.wait(10)
        return {"schema": 1, "ledger_file": temp}

    monkeypatch.setattr(rust_engine, "run_pipeline", slow_core)

    async def scenario():
        task = asyncio.create_task(rust_engine.run_pipeline_in_thread({}))
        while not started.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(_ledger_temps(ledger)) == 1, "the worker is still running"
        release.set()

    # asyncio.run joins the default executor on exit, so the worker has
    # finished (and cleaned up) when it returns.
    asyncio.run(scenario())
    assert _ledger_temps(ledger) == []


def test_a_binary_without_the_ledger_file_handoff_is_refused(monkeypatch, tmp_path):
    """A stale binary ignores `ledger_file` and would run with no ledger."""
    from engine import matcher

    monkeypatch.setenv("BH_ARB_RUST_BINARY", str(tmp_path / "stale-bh-arb-rust"))
    ledger = Path(matcher.MAPPING_EVIDENCE_FILE)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text('{"schema": 1, "claims": {}}', encoding="utf-8")
    stale_product = {"schema": 1, "learning": {"pairs": 1}, "ledger": {"schema": 1, "claims": {}}}

    def stale_binary(*args, **kwargs):
        return subprocess.CompletedProcess(args, 0, json.dumps(stale_product).encode(), b"")

    monkeypatch.setattr(rust_engine.subprocess, "run", stale_binary)
    with pytest.raises(RuntimeError, match="does not support the ledger file handoff"):
        rust_engine.run_pipeline(_by_file(_learning_envelope(), ledger))
    assert _ledger_temps(ledger) == []
    assert json.loads(ledger.read_text(encoding="utf-8")) == {"schema": 1, "claims": {}}
