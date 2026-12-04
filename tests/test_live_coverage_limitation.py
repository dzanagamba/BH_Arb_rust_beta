"""SR8-1: live Mozzartbet is an accepted limitation, not a per-scan failure.

Operator (2026-11-12): accept a written limitation — "live Mozzartbet is not
covered" — and make that official. The declaration carries it
(``live_coverage=False``), ``run_scan`` skips the book in a live scan with a
note, and ``docs/ACCEPTED_LIMITATIONS.md`` records the date and the reason.

WHAT THESE TESTS PROVE
----------------------
* A live scan constructs no adapter for a book that declares no live coverage,
  so the requests the old probe spent on an HTTP feed that cannot answer are
  gone and the book is not reported as a failure.
* The same book is still scraped in prematch, so the declaration is scoped to
  the mode.
* The skip is recorded as ``skipped`` carrying the limitation as its note.

WHAT THEY DO NOT PROVE
----------------------
That Mozzartbet's live desk is unreachable — that is the dated capture in
``docs/evidence/2026-11-11-sr8-1-live.md``, not a test.

Negative control: with the ``live_coverage`` check removed from ``run_scan``,
the first test fails on ``assert calls == []`` (the adapter is constructed) and
the live status reports ``Mozzartbet: returned no matches`` again.
"""

from __future__ import annotations

import asyncio
import copy

import pytest
from test_metrics import isolated_scan as _isolated_scan  # noqa: F401 - pytest fixture

from server import api

calls: list[object] = []


class RecordingScraper:
    """Record construction and the `live` flag, then return no rows."""

    def __init__(self) -> None:
        calls.append("constructed")

    async def scrape(self, live=False, scan_time=None, sports_wanted=None):
        calls.append(live)
        return []


@pytest.fixture(autouse=True)
def _clear_calls():
    calls.clear()
    yield
    calls.clear()


@pytest.fixture(autouse=True)
def _restore_live_state():
    """A live scan here must not leak rows or counters into other modules.

    `isolated_scan` snapshots the prematch feed only; these scans populate the
    live caches, the live status block, the scan-cost store and the live
    integrity/mapping counters.
    """
    snapshot = {
        "status": api.live_status.model_dump(),
        "matches": list(api.cached_live_matches),
        "surebets": list(api.cached_live_surebets),
        "report": list(api.cached_live_match_groups_report),
        "per_bookie": dict(api.cached_live_per_bookie),
        "scan_cost": copy.deepcopy(api._scan_cost),
        "scan_cost_history": list(api._scan_cost_history),
        "integrity": copy.deepcopy(api._feed_integrity.get("live") or {}),
        "coverage": copy.deepcopy(api._mapping_coverage.get("live") or {}),
        "trend": copy.deepcopy(api._coverage_trend.get("live") or []),
    }
    yield
    for key, value in snapshot["status"].items():
        setattr(api.live_status, key, value)
    api.cached_live_matches[:] = snapshot["matches"]
    api.cached_live_surebets[:] = snapshot["surebets"]
    api.cached_live_match_groups_report[:] = snapshot["report"]
    api.cached_live_per_bookie.clear()
    api.cached_live_per_bookie.update(snapshot["per_bookie"])
    api._scan_cost.clear()
    api._scan_cost.update(snapshot["scan_cost"])
    api._scan_cost_history[:] = snapshot["scan_cost_history"]
    api._feed_integrity["live"] = snapshot["integrity"]
    api._mapping_coverage["live"] = snapshot["coverage"]
    api._coverage_trend["live"] = snapshot["trend"]


@pytest.fixture
def mozzartbet_scraper(monkeypatch):
    api._bookmaker_enabled["mozzartbet"] = True
    monkeypatch.setitem(api.SCRAPERS, "mozzartbet", RecordingScraper)


@pytest.mark.usefixtures("_isolated_scan", "mozzartbet_scraper")
def test_a_live_scan_skips_a_book_without_live_coverage():
    asyncio.run(api.run_scan("live"))

    assert calls == [], "the adapter must not be constructed for a skipped book"
    record = api._scan_cost["live"]["books"]["mozzartbet"]
    assert record["kind"] == "skipped"
    assert record["outcome"] == "skipped"
    assert "live not covered" in record["note"]
    assert any(
        note.startswith("Mozzartbet: live not covered") for note in api.live_status.notes
    ), api.live_status.notes
    assert not any("Mozzartbet" in error for error in api.live_status.errors), (
        api.live_status.errors
    )


@pytest.mark.usefixtures("_isolated_scan", "mozzartbet_scraper")
def test_the_same_book_is_still_scraped_in_prematch():
    asyncio.run(api.run_scan("prematch"))

    assert calls == ["constructed", False]
    record = api._scan_cost["prematch"]["books"]["mozzartbet"]
    assert record["kind"] == "empty"
    assert "live not covered" not in record["note"]
