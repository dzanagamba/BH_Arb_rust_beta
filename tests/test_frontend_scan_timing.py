"""UX1-8: the Scan-cost panel tells the truth about time.

M10-8 added `totals.elapsed_seconds` (the scan's real duration),
`totals.loop_lag_max_seconds` and `ScanStatus.stage_seconds`, because
`totals.wall_seconds` is the **sum** of concurrent book times ("205 s for a
scan whose slowest book took 66 s"). The dashboard printed that sum as "wall".
`stageLine` is lifted out of the shipped `app.js` and run in node; the summary
pins read the same source.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")
HTML = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _line(stages, lag=None, undefined: bool = False) -> str:
    stages_js = "undefined" if undefined else json.dumps(stages)
    script = "\n".join([
        f"const stages = {stages_js};",
        f"const lag = {json.dumps(lag)};",
        "function tr(text, params) {",
        "    if (!params) return text;",
        "    return String(text).replace(/\\{(\\w+)\\}/g, (m, key) => (key in params ? params[key] : m));",
        "}",
        _js_function(JS, "stageLine"),
        "process.stdout.write(JSON.stringify({ line: stageLine(stages, lag) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["line"]


def test_total_is_last():
    assert _line({"total": 80, "scrape": 66.3, "grouping": 5.3}) == (
        "scrape 66.3s · grouping 5.3s · total 80.0s"
    )


def test_no_stages_is_an_empty_line():
    assert _line({}) == ""
    assert _line(None, undefined=True) == ""


def test_loop_lag_is_appended_when_measured():
    measured = _line({"scrape": 1.0}, lag=0.42)
    assert measured.endswith("event-loop lag max 0.42s")
    assert "lag" not in _line({"scrape": 1.0}, lag=None)


def test_the_summary_shows_the_real_elapsed_time():
    summary = _js_function(JS, "renderScanCost")
    assert "totals.elapsed_seconds" in summary
    assert "{wall} wall" not in JS


def test_the_panel_has_the_stage_line():
    assert 'id="scan-stages"' in HTML
    assert "loadScanTiming(" in _js_function(JS, "loadHealth")
