"""M10-9: the output-identity harness for splitting `run_scan`.

`run_scan` is ~715 lines; splitting it into named stages must change nothing an
operator can see. This test runs the real `run_scan` over fixed fake adapters and
hashes what it produced — every surebet's market, profit and legs (label, book,
odds, stake), every group's identity, and the counts. Wall-clock fields (`id`,
`found_at`, fetch times, `scan_time`) are left out on purpose: they are the only
things allowed to differ between two runs.

If a refactor changes the hash, it changed behaviour: undo that step.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path

import pytest
from test_metrics import isolated_scan as _isolated_scan  # noqa: F401 - pytest fixture

from models.schemas import Market, MarketType, Match, OddsValue
from server import api

# Recorded 2026-11-16 on the tree *before* the split (M10-9 step 2).
BASELINE = "160aaed2b379a5e1"
# A second corpus: the committed 2026-11-03 replay scan, which carries real book
# spellings, three sports and a ledger-backed group. Two corpora make the guard
# resist a synthetic-only refactor.
REPLAY = Path(__file__).resolve().parents[1] / "tests/fixtures/replay/2026-11-03/scan.json"
REPLAY_BASELINE = "4ee3292f47cfa56a"


@pytest.fixture
def identity_scan(monkeypatch, tmp_path):
    """Keep one scan's writes inside this test, with the **real** matcher.

    `tests/conftest.py`'s isolation fixture is deliberately not used here: it
    replaces `MatchMatcher` with a no-group fake, which makes this harness
    measure an empty scan. Only the writers are stubbed, so the payload this
    test hashes is the one the real pipeline builds.
    """
    saved = {
        "surebets": list(api.cached_surebets),
        "matches": list(api.cached_matches),
        "report": list(api.cached_match_groups_report),
        "per_bookie": dict(api.cached_per_bookie),
        "candidates": dict(api.pending_candidates),
        "status": api.scan_status.model_dump(),
        "enabled": dict(api._bookmaker_enabled),
    }
    for name in (
        "_save_cache",
        "_save_opportunity_metrics",
        "_save_feed_integrity",
        "_save_stale_price_state",
        "_save_coverage_budget",
        "_append_history",
    ):
        monkeypatch.setattr(api, name, lambda *a, **k: None)
    monkeypatch.setattr(api, "AUTO_LEARN_MAPPINGS", False)
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "bh_arb.sqlite3"))
    api.cached_surebets.clear()
    api.cached_matches.clear()
    api.cached_match_groups_report.clear()
    api.cached_per_bookie.clear()
    api.pending_candidates.clear()
    yield
    api.cached_surebets[:] = saved["surebets"]
    api.cached_matches[:] = saved["matches"]
    api.cached_match_groups_report[:] = saved["report"]
    api.cached_per_bookie.clear()
    api.cached_per_bookie.update(saved["per_bookie"])
    api.pending_candidates.clear()
    api.pending_candidates.update(saved["candidates"])
    api.scan_status = api.ScanStatus(**saved["status"])
    api._bookmaker_enabled.clear()
    api._bookmaker_enabled.update(saved["enabled"])


def _match(book: str, one: float, x: float, two: float) -> Match:
    return Match(
        bookmaker=book,
        home_team="Sarajevo",
        away_team="Zeljeznicar",
        league="BiH - Premier Liga",
        kickoff=datetime(2030, 5, 1, 18, 0),
        event_id=f"{book}-1",
        markets=[
            Market(
                market_type=MarketType.MATCH_RESULT,
                odds=[OddsValue(label="1", value=one), OddsValue(label="X", value=x),
                      OddsValue(label="2", value=two)],
            )
        ],
    )


def _identity() -> str:
    surebets = []
    for surebet in api.cached_surebets:
        surebets.append(
            (
                surebet["market_type"],
                round(float(surebet["profit_percent"]), 2),
                sorted(
                    (stake["outcome_label"], stake["bookmaker"], float(stake["odds"]),
                     round(float(stake["stake"]), 2))
                    for stake in surebet["stakes"]
                ),
            )
        )
    groups = sorted(
        (
            row.get("canonical_home"),
            row.get("canonical_away"),
            row.get("status"),
            tuple(
                sorted(
                    str(item.get("bookmaker") if isinstance(item, dict) else item)
                    for item in (row.get("bookmakers") or [])
                )
            ),
        )
        for row in api.cached_match_groups_report
    )
    payload = {
        "surebets": sorted(surebets),
        "groups": groups,
        "matches": len(api.cached_matches),
        "surebet_count": len(api.cached_surebets),
        "status_surebets": api.scan_status.surebets_found,
        "status_matches": api.scan_status.total_matches,
    }
    raw = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _replay_matches():
    payload = json.loads(REPLAY.read_text(encoding="utf-8"))
    return [Match.model_validate(row) for row in payload["matches"]]


@pytest.mark.usefixtures("identity_scan")
def test_the_scan_output_identity_is_unchanged(monkeypatch):
    class FakeScraper:
        def __init__(self, book):
            self.book = book

        async def scrape(self, live=False, scan_time=None, sports_wanted=None):
            prices = {
                "mdshop": (2.10, 3.30, 3.40),
                "mbet": (2.05, 3.40, 3.60),
                "betole": (2.20, 3.10, 3.20),
            }[self.book]
            return [_match(self.book, *prices)]

    for book in ("mdshop", "mbet", "betole"):
        monkeypatch.setitem(api.SCRAPERS, book, lambda b=book: FakeScraper(b))
    for book in api.BOOKMAKERS:
        api._bookmaker_enabled[book] = book in ("mdshop", "mbet", "betole")

    asyncio.run(api.run_scan("prematch"))

    assert _identity() == BASELINE


@pytest.mark.usefixtures("identity_scan")
def test_the_replay_corpus_identity_is_unchanged(monkeypatch):
    """The committed replay scan: real spellings, three sports, one ledger group."""
    corpus = _replay_matches()

    class Replay:
        def __init__(self, book):
            self.book = book

        async def scrape(self, live=False, scan_time=None, sports_wanted=None):
            return [m.model_copy(deep=True) for m in corpus if m.bookmaker == self.book]

    books = sorted({m.bookmaker for m in corpus})
    for book in books:
        monkeypatch.setitem(api.SCRAPERS, book, lambda b=book: Replay(b))
    for book in api.BOOKMAKERS:
        api._bookmaker_enabled[book] = book in books

    asyncio.run(api.run_scan("prematch"))

    assert _identity() == REPLAY_BASELINE
