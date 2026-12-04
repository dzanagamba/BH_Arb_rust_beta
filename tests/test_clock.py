"""M10-7: one clock and one naive-UTC conversion for the whole runtime.

The engine, the scrapers and the server all hold naive-UTC wall clock. Every
module used to spell `datetime.now(UTC).replace(tzinfo=None)` out itself — 23
copies, none of which a test could freeze and each a place the shape could
drift from. `engine.timeutil.utcnow()` is that clock now, and this test fails
when a copy comes back.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from engine import timeutil
from server import timeutil as server_timeutil

SPELLING = "now(UTC).replace(tzinfo=None)"
ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {Path("engine/timeutil.py")}


def _offenders() -> list[str]:
    found: list[str] = []
    for folder in ("engine", "scrapers", "server"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            relative = path.relative_to(ROOT)
            if relative in ALLOWED:
                continue
            if SPELLING in path.read_text(encoding="utf-8"):
                found.append(relative.as_posix())
    return found


def test_no_module_writes_its_own_naive_utc_clock():
    assert _offenders() == []


def test_the_engine_clock_is_naive_utc():
    now = timeutil.utcnow()
    assert now.tzinfo is None
    assert abs((now.replace(tzinfo=UTC) - datetime.now(UTC)).total_seconds()) < 60


def test_aware_utc_reads_a_naive_clock_as_utc_and_none_as_now():
    """M10-19 item 7: the one expression the five NSoft scrapers copied."""
    naive = datetime(2026, 11, 20, 12, 0, 0)

    assert timeutil.aware_utc(naive) == naive.replace(tzinfo=UTC)

    aware = datetime(2026, 11, 20, 13, 0, 0, tzinfo=UTC)
    assert timeutil.aware_utc(aware) is aware

    fallback = timeutil.aware_utc(None)
    assert fallback.tzinfo is UTC
    assert abs((fallback - datetime.now(UTC)).total_seconds()) < 60


def test_the_server_clock_is_the_engine_clock():
    assert server_timeutil.utcnow is timeutil.utcnow
    assert server_timeutil.naive_utc is timeutil.naive_utc


@pytest.mark.parametrize("module", ["engine.arbitrage", "engine.parser_contracts", "scrapers.cost"])
def test_a_replaced_module_imports_the_shared_clock(module):
    imported = __import__(module, fromlist=["utcnow"])
    assert imported.utcnow is timeutil.utcnow
