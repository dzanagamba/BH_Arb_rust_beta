"""D9: how fast to act, and when the list goes historical.

The KPI strip shows how long surebet crossings last (`opportunity_metrics
.lifetime` p50/p90 from `/api/results`, with its sample count), a "prices
valid for m:ss" countdown to the freshness budget, and an estimate of the
server schedule's next scan when one is set. The pure helpers are lifted out
of the shipped `app.js` and run in node with a fixed clock.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
HTML = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on this machine")

NOW = 1_800_000_000_000  # a fixed clock, ms

_STUBS = f"""
const NOW = {NOW};
function tr(text, vars) {{
    return String(text).replace(/\\{{(\\w+)\\}}/g, (whole, name) => (vars && name in vars ? String(vars[name]) : whole));
}}
"""

_FUNCTIONS = (
    "parseKickoff",
    "freshnessAgeText",
    "lifetimeSummary",
    "pricesValidSeconds",
    "countdownText",
    "nextScheduledScanMs",
    "scanTimingText",
)


def _run(expression: str) -> Any:
    script = "\n".join([
        _STUBS,
        *(_js_function(JS, name) for name in _FUNCTIONS),
        f"process.stdout.write(JSON.stringify({{ value: {expression} }}));",
    ])
    result = subprocess.run(
        [str(NODE)], input=script, capture_output=True, text=True,
        encoding="utf-8", check=True, timeout=30,
    )
    return json.loads(result.stdout)["value"]


@needs_node
def test_lifetime_shows_median_p90_and_its_denominator():
    out = _run("""{
        full: lifetimeSummary({ samples: 12, alive: 3, p50_sec: 250, p90_sec: 1500, max_sec: 4000 }),
        noP90: lifetimeSummary({ samples: 1, p50_sec: 0, p90_sec: null }),
        empty: lifetimeSummary({ samples: 0, p50_sec: null, p90_sec: null }),
        nullMedian: lifetimeSummary({ samples: 4, p50_sec: null }),
        missing: lifetimeSummary(undefined),
    }""")
    assert out["full"] == {"value": "4m 10s", "sub": "median · p90 25m 0s · 12 tracked"}
    assert out["noP90"] == {"value": "0s", "sub": "median · p90 — · 1 tracked"}
    # A null percentile is "no data", never 0s.
    assert out["empty"] is None
    assert out["nullMedian"] is None
    assert out["missing"] is None


@needs_node
def test_prices_valid_counts_down_from_the_oldest_price():
    scan = NOW - 100_000
    oldest_book = NOW - 130_000
    out = _run(f"""{{
        scanOnly: pricesValidSeconds({{ stale: false, ttl_sec: 300, scan_time: new Date({scan}).toISOString() }}, NOW),
        olderBook: pricesValidSeconds({{
            stale: false, ttl_sec: 300, scan_time: new Date({scan}).toISOString(),
            per_book: {{ a: {{ oldest_fetched_at: new Date({oldest_book}).toISOString().replace('Z', '') }}, b: {{ oldest_fetched_at: null }} }},
        }}, NOW),
        expired: pricesValidSeconds({{ stale: false, ttl_sec: 60, scan_time: new Date({scan}).toISOString() }}, NOW),
        stale: pricesValidSeconds({{ stale: true, ttl_sec: 300, scan_time: new Date({scan}).toISOString() }}, NOW),
        noTtl: pricesValidSeconds({{ stale: false, ttl_sec: 0, scan_time: new Date({scan}).toISOString() }}, NOW),
        none: pricesValidSeconds(null, NOW),
        clock: [countdownText(170), countdownText(5), countdownText(0), countdownText(3725)],
    }}""")
    assert out["scanOnly"] == 200
    # A book fetched before the scan stamp shortens the countdown.
    assert out["olderBook"] == 170
    assert out["expired"] == 0
    assert out["stale"] is None
    assert out["noTtl"] is None
    assert out["none"] is None
    assert out["clock"] == ["2:50", "0:05", "0:00", "62:05"]


@needs_node
def test_next_scheduled_scan_is_last_scan_plus_interval_only_when_set():
    last = NOW - 4 * 60_000
    out = _run(f"""{{
        on: nextScheduledScanMs(new Date({last}).toISOString(), 15),
        off: nextScheduledScanMs(new Date({last}).toISOString(), 0),
        missing: nextScheduledScanMs(new Date({last}).toISOString(), undefined),
        neverScanned: nextScheduledScanMs(null, 15),
    }}""")
    assert out == {"on": last + 15 * 60_000, "off": None, "missing": None, "neverScanned": None}


@needs_node
def test_the_timing_line_reads_valid_historical_and_next_scan():
    out = _run("""{
        valid: scanTimingText(170, false, null, NOW),
        historical: scanTimingText(null, true, null, NOW),
        expired: scanTimingText(0, false, null, NOW),
        due: scanTimingText(170, false, NOW - 1000, NOW),
        idle: scanTimingText(null, false, null, NOW),
        next: scanTimingText(170, false, NOW + 600000, NOW),
    }""")
    assert out["valid"] == "prices valid for 2:50"
    assert out["historical"] == "prices historical"
    assert out["expired"] == "prices historical"
    assert out["due"] == "prices valid for 2:50 · next server scan due"
    assert out["idle"] == "upcoming matches"
    assert out["next"].startswith("prices valid for 2:50 · next server scan ~")


def test_the_kpis_are_wired_to_the_served_metrics_and_tick():
    kpis = _js_function(JS, "renderKpis")
    assert "lifetimeSummary(metrics.lifetime)" in kpis
    assert "renderScanTiming();" in kpis
    timing = _js_function(JS, "renderScanTiming")
    assert "healthSnapshot?.scheduler?.prematch_minutes" in timing
    assert "resultsSnapshot?.last_scan_time" in timing
    assert "currentFreshness()" in timing
    assert "renderScanTiming();" in _js_function(JS, "tickAges")
    for element in ('id="kpi-lifetime"', 'id="kpi-lifetime-sub"', 'id="kpi-mode-sub"'):
        assert element in HTML
