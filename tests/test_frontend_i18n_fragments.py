"""UX1-10: the last hand-written English fragments go through `tr()`.

`tests/test_i18n_coverage.py` proves every `tr('…')` key has a Bosnian entry,
so it cannot see English that never calls `tr()` at all. Three such fragments
lived in `app.js` (2026-11-16): the health age ("12s ago"), the verify banner's
" (now 3.42%)" and the leg-pill tooltip ("mbet: 1 at 2.10"). These pins read
the shipped source; data (book names, picks, odds) still arrives from the
payload and is never translated.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/app.js").read_text(encoding="utf-8")


def test_no_hand_written_age_fragment():
    assert "s ago`" not in JS


def test_no_hand_written_now_fragment():
    assert "(now ${" not in JS


def test_no_hand_written_pill_tooltip():
    assert " at ${s.odds" not in JS


def test_the_age_reuses_the_existing_keys():
    # `formatAgo` owns the "… ago" wording; the health line reuses it instead
    # of a second copy of the same sentence.
    assert JS.count("tr('{count}s ago'") == 1
    assert JS.count("tr('{count}m ago'") == 1
    assert "formatAgo(" in JS[JS.index("const fmtAge"):JS.index("const fmtPer")]


def test_the_new_fragments_are_translated():
    assert "tr(' (now {profit}%)'" in JS
    assert "tr('{book}: {pick} at {odds}'" in JS
