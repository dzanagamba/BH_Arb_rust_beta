"""P1-1: the dashboard's bounded evidence drill-down is present and wired."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.js_helpers import js_function as _js_function

REPO_ROOT = Path(__file__).resolve().parent.parent
HTML = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
JS = (REPO_ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
CSS = (REPO_ROOT / "frontend" / "css" / "style.css").read_text(encoding="utf-8")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def test_evidence_tab_and_panel_are_in_the_dashboard():
    assert 'id="evidence-tab"' in HTML
    assert 'data-tab="evidence"' in HTML
    assert 'data-tab-panel="evidence"' in HTML
    assert 'id="evidence-list"' in HTML
    assert 'id="evidence-detail"' in HTML


def test_evidence_list_uses_the_bounded_endpoints():
    assert "/api/groups?" in JS
    assert "/api/groups/${encodeURIComponent(groupId)}" in JS
    assert "EVIDENCE_PAGE_SIZE" in JS
    assert "data-action=\"evidence-open\"" in JS
    assert "data-action=\"evidence-close\"" in JS
    assert "evidence-prev" in JS and "evidence-next" in JS


def test_evidence_filter_changes_reload_the_first_page():
    assert "element.id === 'evidence-search'" in JS
    assert "element.id === 'evidence-status'" in JS
    assert "loadEvidence(true)" in JS


def test_evidence_layout_wraps_on_narrow_screens():
    assert ".evidence-head { display: flex" in CSS
    assert "flex-wrap: wrap" in CSS
    assert ".evidence-row" in CSS


# --- M12-4: every book's last-scan prices for one verified match ---

def _odds_payload() -> dict:
    return {
        "group_id": 7,
        "canonical_match": "Sarajevo – Zeljeznicar",
        "kickoff": "2030-01-01T18:00:00",
        "boards": [
            {
                "market_type": "1x2",
                "period": "full_time",
                "settlement": "full_time",
                "labels": ["1", "X", "2"],
                "rows": [
                    {
                        "bookmaker": "mbet",
                        "prices": {
                            "1": {"value": 1.9, "stale": False},
                            "X": {"value": 3.5, "stale": False},
                            "2": {"value": 4.0, "stale": False},
                        },
                    },
                    {
                        # A hostile book name must not survive as markup.
                        "bookmaker": "Mozzart<b>",
                        "prices": {
                            "1": {"value": 2.1, "stale": True},
                            "X": {"value": 3.2, "stale": False},
                            "2": {"value": 3.4, "stale": False},
                        },
                    },
                ],
                "best": {
                    "1": {"value": 1.9, "books": ["mbet"]},
                    "X": {"value": 3.5, "books": ["mbet"]},
                    "2": {"value": 4.0, "books": ["mbet"]},
                },
            },
            {
                "market_type": "first_half_1x2",
                "period": "first_half",
                "settlement": "full_time",
                "labels": ["1", "X", "2"],
                "rows": [
                    {
                        "bookmaker": "mozzartbet",
                        "prices": {
                            "1": {"value": 9.0, "stale": False},
                            "X": {"value": 9.0, "stale": False},
                            "2": {"value": 9.0, "stale": False},
                        },
                        "priced": False,
                    },
                    {
                        "bookmaker": "wwin",
                        "prices": {
                            "1": {"value": 1.95, "stale": False},
                            "X": {"value": 3.4, "stale": False},
                            "2": {"value": 2.1, "stale": False},
                        },
                    },
                ],
                "best": {
                    "1": {"value": 1.95, "books": ["wwin"]},
                    "X": {"value": 3.4, "books": ["wwin"]},
                    "2": {"value": 2.1, "books": ["wwin"]},
                },
            },
        ],
        "skipped_books": [{"bookmaker": "betole", "reason": "orientation_unknown"}],
    }


def _odds_html(payload: dict) -> str:
    """Render one odds payload through the shipped `oddsTableHtml`."""
    script = "\n".join([
        f"const payload = {json.dumps(payload)};",
        "function tr(text, params) {",
        "    if (!params) return text;",
        "    return String(text).replace(/\\{(\\w+)\\}/g, (m, key) => (key in params ? params[key] : m));",
        "}",
        _js_function(JS, "escapeHtml"),
        "function marketLabel(market) { return market; }",
        "function bookName(id) { return id; }",
        _js_function(JS, "oddsTableHtml"),
        "process.stdout.write(JSON.stringify({ html: oddsTableHtml(payload) }));",
    ])
    result = subprocess.run(
        [str(NODE), "-e", script],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=30
    )
    return json.loads(result.stdout)["html"]


def test_odds_table_html_marks_the_best_cell():
    html = _odds_html(_odds_payload())

    assert "Prices as read by the last scan." in html
    assert "1.90" in html, "numbers are printed with toFixed(2)"
    # mbet's 1.90 is the best "1": the stale 2.10 must not wear the mark.
    assert 'class="mono odds-best">1.90' in html
    assert 'class="mono odds-stale" title="frozen price">2.10' in html
    # The first-half board is a separate table headed by its market id.
    assert "first_half_1x2" in html
    # The skipped book is named with its reason.
    assert "betole: not shown (orientation_unknown)" in html


def test_odds_table_html_escapes_a_hostile_book_name():
    html = _odds_html(_odds_payload())

    assert "Mozzart&lt;b&gt;" in html
    assert "<b>" not in html


def test_odds_table_html_flags_a_not_priced_row():
    html = _odds_html(_odds_payload())

    assert 'odds-unpriced' in html
    assert "not priced this scan" in html
    # A quarantined book's 9.00 is never the best cell.
    assert 'odds-best">9.00' not in html


def test_the_detail_has_a_container_and_the_loader_is_gated():
    assert 'id="evidence-odds"' in JS, "renderEvidenceDetail must append the container"
    loader = _js_function(JS, "loadEvidenceDetail")
    assert "group.status === 'verified'" in loader
    assert "loadGroupOdds(groupId)" in loader
    odds_loader = _js_function(JS, "loadGroupOdds")
    assert "/odds?mode=" in odds_loader
    assert "apiFetch(" in odds_loader
    assert "oddsTableHtml(payload)" in odds_loader


def test_the_odds_cells_have_their_css():
    assert ".odds-best" in CSS
    assert ".odds-stale" in CSS
    assert ".odds-unpriced" in CSS
