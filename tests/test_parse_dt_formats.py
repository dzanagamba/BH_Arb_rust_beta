"""SR10-6: an unreadable clock is dropped, never read as UTC.

WHAT THESE TESTS PROVE
----------------------
``parse_dt`` used to salvage anything it could not read by cutting the string to
its first 19 characters and parsing that. The cut could remove a timezone:
``"2026-10-20 20:45:00 CEST"`` became 20:45 UTC (18:45 is correct) and
``"2026-10-20T20:45:00 Europe/Sarajevo"`` the same. Nothing downstream could see
it — the listing carried a confident, wrong kickoff.

The fix has two halves, and both are pinned here:

* **Nothing is truncated.** A value that cannot be read whole returns ``None``.
  The adapter keeps the listing with ``kickoff=None`` and the certainty gate
  refuses it with ``kickoff_missing`` (``tests/test_certainty.py``), so the row
  is dropped rather than priced on the wrong clock.
* **The captured formats still parse.** Every datetime string in the committed
  fixtures (market captures, replay corpora, the three HAR replays) is read by
  ``fromisoformat`` or ``DT_FORMATS`` — the survey below re-runs that check, so a
  future capture that needs a new format fails here instead of vanishing quietly.

The one normalisation kept is a fractional-second run longer than microseconds
(``.1234567``): the fraction carries no timezone, so trimming it is exact.

WHAT THESE TESTS DO NOT PROVE
-----------------------------
* That every real feed format is covered. Only the captured ones are; the
  warning names an unknown shape once so an operator can add it with evidence.
* That a dropped listing is visible in the scan report. It reaches the gate as
  ``kickoff_missing`` and the group is not priced; it is not a ``ScrapeError``,
  because the rest of the book was read.
"""

from __future__ import annotations

import gzip
import json
import logging
import re
from datetime import datetime
from pathlib import Path

import pytest

from scrapers.common import DT_FORMATS, parse_dt

FIXTURES = Path(__file__).parent / "fixtures"
HAR_DIR = FIXTURES / "har"

# A whole-string datetime, not a date embedded in prose.
CLOCK = re.compile(
    r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?(\.\d+)?"
    r"(Z|[+-]\d{2}:?\d{2}| [A-Za-z]{2,8})?$"
)


def _json_clocks(node) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        for value in node.values():
            found |= _json_clocks(value)
    elif isinstance(node, list):
        for value in node:
            found |= _json_clocks(value)
    elif isinstance(node, str):
        stripped = node.strip()
        if CLOCK.match(stripped):
            found.add(stripped)
    return found


def _all_captured_clocks() -> set[str]:
    clocks: set[str] = set()
    for path in sorted(FIXTURES.rglob("*.json")):
        clocks |= _json_clocks(json.loads(path.read_text(encoding="utf-8")))
    for path in sorted(HAR_DIR.glob("*.har.gz")):
        clocks |= _json_clocks(json.loads(gzip.decompress(path.read_bytes())))
    return clocks


def _parsed_without_truncation(value: str) -> bool:
    """True when the value is read by the shared helpers, not by a truncation."""
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        datetime.fromisoformat(candidate)
        return True
    except ValueError:
        pass
    return any(_strptime_ok(candidate, fmt) for fmt in DT_FORMATS)


def _strptime_ok(value: str, fmt: str) -> bool:
    try:
        datetime.strptime(value, fmt)
    except ValueError:
        return False
    return True


# ---------------------------------------------------------------------------
# the formats the captures really use
# ---------------------------------------------------------------------------

def test_every_captured_clock_is_read_without_truncating_it():
    clocks = _all_captured_clocks()

    assert len(clocks) >= 100, (
        f"only {len(clocks)} datetimes found; the fixture walk is not reading the "
        "captures, so this test would pass on an empty set"
    )
    unreadable = sorted(value for value in clocks if parse_dt(value) is None)
    assert not unreadable, f"captured clock(s) no longer parse: {unreadable[:5]}"
    rescued = sorted(value for value in clocks if not _parsed_without_truncation(value))
    assert not rescued, (
        "these captured clocks only parse after a truncation, which SR10-6 removed; "
        f"they need an explicit format instead: {rescued[:5]}"
    )


def test_a_captured_epoch_timestamp_still_parses():
    # Mozzartbet and Betole send epoch milliseconds; one 10-digit fixture value
    # is epoch seconds. Both shapes are in the captures.
    assert parse_dt(1_752_000_000_000) == parse_dt(1_752_000_000)
    assert parse_dt(1_752_000_000) is not None


@pytest.mark.parametrize(
    "value",
    [
        "2026-08-15T18:00:00",          # mbet utc_scheduled
        "2026-08-15T18:00:00.000",      # NSoft dateTime
        "2026-08-15T18:00:00Z",         # explicit UTC
        "2026-08-15T18:00:00+02:00",    # explicit offset
        "2026-08-15 18:00:00",          # space separator
    ],
)
def test_each_captured_format_parses(value: str):
    assert parse_dt(value) is not None


# ---------------------------------------------------------------------------
# the fail-closed half
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "value, wrong_utc",
    [
        ("2026-10-20 20:45:00 CEST", "20:45"),
        ("2026-10-20T20:45:00 Europe/Sarajevo", "20:45"),
        ("2026-10-20 20:45:00 GMT+2", "20:45"),
        ("2026-10-20 20:45:00 (UTC+02:00)", "20:45"),
    ],
)
def test_an_unknown_zone_is_dropped_not_read_as_utc(value: str, wrong_utc: str):
    """The old fallback returned ``wrong_utc`` as UTC; the row is dropped now."""
    assert parse_dt(value) is None


def test_a_known_offset_is_still_converted_not_dropped():
    assert parse_dt("2026-10-20T20:45:00+02:00") == datetime(2026, 10, 20, 18, 45)
    assert parse_dt("2026-10-20T20:45:00Z") == datetime(2026, 10, 20, 20, 45)
    assert parse_dt("2026-10-20T20:45:00+02") == datetime(2026, 10, 20, 18, 45)


def test_extra_fractional_digits_are_trimmed_without_losing_the_offset():
    """.NET sends seven digits; trimming them keeps the value exact."""
    assert parse_dt("2026-08-20T18:00:00.1234567") == datetime(
        2026, 8, 20, 18, 0, 0, 123456
    )
    assert parse_dt("2026-08-20T18:00:00.1234567Z") == datetime(
        2026, 8, 20, 18, 0, 0, 123456
    )
    assert parse_dt("2026-08-20T18:00:00.1234567+02:00") == datetime(
        2026, 8, 20, 16, 0, 0, 123456
    )


def test_an_unreadable_clock_warns_once_per_shape(caplog, monkeypatch):
    """A broken feed must not flood the log with one line per event."""
    from scrapers import common

    monkeypatch.setattr(common, "_UNPARSED_SHAPES", set())
    caplog.set_level(logging.WARNING, logger="scrapers.common")

    assert parse_dt("2026-10-20 20:45:00 CEST") is None
    assert parse_dt("2026-10-21 18:30:00 CEST") is None

    assert len(caplog.records) == 1
    assert "unreadable kickoff" in caplog.records[0].getMessage()
    assert "9999-99-99 99:99:99 CEST" in caplog.records[0].getMessage()


def test_a_dropped_kickoff_leaves_the_listing_unpriced():
    """The adapter keeps the event; the gate refuses it as `kickoff_missing`."""
    from scrapers.mbet import MBetScraper

    event = {
        "id": "e:fb:bad-clock:1",
        "id_sport": "fb",
        "utc_scheduled": "2026-10-20 20:45:00 CEST",
        "competitors": [{"name": "Home FC"}, {"name": "Away FC"}],
        "odds": {
            "ofb:fs:1": {"value": 2.1, "market_status": "ACTIVE", "oddtype_status": 1},
            "ofb:fs:X": {"value": 3.3, "market_status": "ACTIVE", "oddtype_status": 1},
            "ofb:fs:2": {"value": 3.2, "market_status": "ACTIVE", "oddtype_status": 1},
        },
    }

    match = MBetScraper()._parse_event(event, set(), live=False)

    assert match is not None
    assert match.kickoff is None
    assert match.markets  # the odds survive; only the clock is refused
