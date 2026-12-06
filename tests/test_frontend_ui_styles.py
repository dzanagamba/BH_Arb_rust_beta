"""UX1-11: interface styles switchable in Settings.

A style is CSS only: `data-ui` on <html>, saved in localStorage, applied before
first paint. The style names live in four places (the pre-paint script, the
app, the stylesheet and the Settings tiles); these tests keep them equal and
run the shipped switch in Node.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.js_helpers import js_function as _js_function

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
SKINS = (ROOT / "frontend" / "css" / "skins.css").read_text(encoding="utf-8")
SW = (ROOT / "frontend" / "sw.js").read_text(encoding="utf-8")

STYLES = ["classic", "compact", "terminal", "sportsbook", "cards", "contrast"]
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def test_the_app_lists_the_styles():
    declared = re.search(r"const UI_STYLES = \[([^\]]*)\]", JS)
    assert declared
    assert re.findall(r"'([a-z]+)'", declared.group(1)) == STYLES


def test_the_pre_paint_script_knows_every_non_default_style():
    line = next(row for row in HTML.splitlines() if "localStorage.getItem('ui')" in row)
    assert re.findall(r"'([a-z]+)'", line.split("[", 1)[1].split("]", 1)[0]) == STYLES[1:]
    # It runs in the nonce'd inline script, before any stylesheet is requested.
    assert HTML.index("localStorage.getItem('ui')") < HTML.index('rel="stylesheet"')


def test_settings_offers_one_tile_per_style_and_a_theme_select():
    tiles = re.findall(r'data-action="set-ui-style" data-ui-style="([a-z]+)"', HTML)
    assert tiles == STYLES
    assert set(re.findall(r'data-swatch="([a-z]+)"', HTML)) == set(STYLES)
    assert 'id="filter-theme"' in HTML
    for value in ("system", "light", "dark"):
        assert f'<option value="{value}"' in HTML.split('id="filter-theme"', 1)[1]


def test_the_stylesheet_styles_exactly_the_non_default_styles():
    assert set(re.findall(r'\[data-ui="([a-z]+)"\]', SKINS)) == set(STYLES[1:])
    assert set(re.findall(r'\[data-swatch="([a-z]+)"\]', SKINS)) == set(STYLES)


@pytest.mark.parametrize("style", ["terminal", "sportsbook", "cards", "contrast"])
def test_a_style_with_its_own_palette_follows_the_theme_setting(style: str):
    """Dark by default, light by system preference, light when pinned."""
    assert f':root[data-ui="{style}"] {{' in SKINS
    assert f':root[data-ui="{style}"]:not([data-theme="dark"]) {{' in SKINS
    assert f':root[data-ui="{style}"][data-theme="light"] {{' in SKINS


def test_the_offline_shell_caches_the_style_sheet_the_page_asks_for():
    href = re.search(r'href="(/css/skins\.css\?v=__ASSET_V__)"', HTML)
    assert href and f"'{href.group(1)}'" in SW


@needs_node
def test_switching_sets_the_attribute_saves_it_and_marks_the_tile():
    assert NODE
    script = "\n".join(
        [
            "const store = {};",
            "const localStorage = { setItem: (k, v) => { store[k] = v; } };",
            "const tiles = ['classic', 'cards'].map(name => ({ dataset: { uiStyle: name },"
            " attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } }));",
            "const document = { documentElement: { dataset: {} }, querySelectorAll: () => tiles };",
            "const UI_STYLES = " + json.dumps(STYLES) + ";",
            *(_js_function(JS, name) for name in ("currentUiStyle", "setUiStyle", "updateUiStyleButtons")),
            "const out = [];",
            "out.push([setUiStyle('cards'), document.documentElement.dataset.ui, store.ui,"
            " tiles.map(t => t.attrs['aria-pressed'])]);",
            "out.push([setUiStyle('classic'), 'ui' in document.documentElement.dataset, store.ui,"
            " tiles.map(t => t.attrs['aria-pressed'])]);",
            "out.push([setUiStyle('<script>'), 'ui' in document.documentElement.dataset, store.ui]);",
            "process.stdout.write(JSON.stringify(out));",
        ]
    )
    done = subprocess.run(
        [NODE, "-e", script],
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=False
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [
        ["cards", "cards", "cards", ["false", "true"]],
        ["classic", False, "classic", ["true", "false"]],
        ["classic", False, "classic"],
    ]
