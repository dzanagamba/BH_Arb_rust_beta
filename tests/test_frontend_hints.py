"""UX2-10: plain-language hints on the summary tiles and the jargon tabs.

The six summary tiles and the Diagnostics / Evidence tabs carry a `title`
equal to their `data-i18n-title`, so `applyLanguage` translates the hover text,
and the operator guide explains the strip in the same words.
"""

from __future__ import annotations

import json
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
CATALOG = (ROOT / "frontend/js/i18n.js").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs/OPERATOR_GUIDE.md").read_text(encoding="utf-8")


def _catalog() -> dict[str, str]:
    body = CATALOG.split("window.I18N =", 1)[1].strip().rstrip(";")
    catalog = json.loads(body)["bs"]
    assert isinstance(catalog, dict)
    return catalog


class _Collect(HTMLParser):
    """The `.kpi` tiles inside #surebets-panel and the two tab buttons."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.panel_depth: int | None = None
        self.tiles: list[dict[str, str | None]] = []
        self.tabs: dict[str, dict[str, str | None]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        void = tag in {"input", "img", "br", "meta", "link", "hr", "source"}
        if not void:
            self.depth += 1
        if attr.get("id") == "surebets-panel":
            self.panel_depth = self.depth
        classes = (attr.get("class") or "").split()
        if self.panel_depth is not None and "kpi" in classes:
            self.tiles.append(attr)
        if attr.get("id") in {"review-tab", "evidence-tab"}:
            self.tabs[str(attr["id"])] = attr

    def handle_endtag(self, tag: str) -> None:
        if self.panel_depth is not None and self.depth == self.panel_depth:
            self.panel_depth = None
        self.depth -= 1


def _collect() -> _Collect:
    parser = _Collect()
    parser.feed(HTML)
    return parser


def test_every_summary_tile_has_a_translated_hint() -> None:
    tiles = _collect().tiles
    assert len(tiles) == 6  # D9 added "Surebets last"
    for tile in tiles:
        assert tile.get("title"), tile
        assert tile.get("title") == tile.get("data-i18n-title"), tile


def test_the_two_jargon_tabs_have_a_hint() -> None:
    tabs = _collect().tabs
    assert set(tabs) == {"review-tab", "evidence-tab"}
    for tab in tabs.values():
        assert tab.get("data-i18n-title")
        assert tab.get("title") == tab.get("data-i18n-title")


def test_each_hint_has_a_bosnian_string() -> None:
    parsed = _collect()
    catalog = _catalog()
    hints = [str(el.get("data-i18n-title")) for el in [*parsed.tiles, *parsed.tabs.values()]]
    assert len(hints) == 8
    for hint in hints:
        assert catalog.get(hint), hint


def test_the_guide_explains_the_strip() -> None:
    assert "Crossing rate" in GUIDE
    for tile in _collect().tiles:
        assert str(tile.get("title")) in GUIDE
