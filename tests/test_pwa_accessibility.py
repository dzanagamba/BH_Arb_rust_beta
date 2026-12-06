"""P3-4: installable shell, static-only cache, language toggle and a11y hooks."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from test_frontend_reach import _js_function

HTML = Path("frontend/index.html").read_text(encoding="utf-8")
JS = Path("frontend/js/app.js").read_text(encoding="utf-8")
SW = Path("frontend/sw.js").read_text(encoding="utf-8")
MANIFEST = json.loads(Path("frontend/manifest.webmanifest").read_text(encoding="utf-8"))
CSS = Path("frontend/css/style.css").read_text(encoding="utf-8")


def test_manifest_makes_the_app_installable():
    assert MANIFEST["name"]
    assert MANIFEST["start_url"] == "/"
    assert MANIFEST["display"] == "standalone"
    assert 'rel="manifest"' in HTML
    assert 'name="theme-color"' in HTML
    icons = {icon["sizes"]: icon for icon in MANIFEST["icons"]}
    assert set(icons) == {"192x192", "512x512"}
    assert all(icon["type"] == "image/png" for icon in icons.values())
    assert any(icon.get("purpose") == "maskable" for icon in icons.values())


def test_pwa_icons_are_real_pngs_at_the_declared_sizes():
    import struct

    for icon in MANIFEST["icons"]:
        path = Path("frontend") / icon["src"].lstrip("/")
        data = path.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", path
        width, height = struct.unpack(">II", data[16:24])
        assert f"{width}x{height}" == icon["sizes"], path


def test_the_server_serves_the_pwa_icons():
    from fastapi.testclient import TestClient

    from server.app import app

    client = TestClient(app)
    for icon in MANIFEST["icons"]:
        response = client.get(icon["src"])
        assert response.status_code == 200, icon["src"]
        assert response.headers["content-type"] == "image/png"


def test_the_service_worker_never_caches_api_or_odds():
    assert "startsWith('/api/')" in SW
    assert "/api" not in " ".join(
        line for line in SW.splitlines() if "SHELL" in line or "addAll" in line
    )
    assert "network only" in SW.lower()


def test_offline_shell_does_not_become_a_stale_odds_layer():
    assert "fetch(event.request)" in SW
    assert "/api/" in SW
    assert "stale" in SW.lower()


def test_index_html_is_not_cached_and_only_navigations_fall_back_to_the_shell():
    """A 404 in the install list aborted the whole install.

    The server serves the document at `/` only, so `/index.html` cannot be part
    of the shell. The cached HTML may answer a navigation; a missing script,
    stylesheet or font must fail as itself instead of becoming HTML.
    """
    shell = next(line for line in SW.splitlines() if line.startswith("const SHELL"))
    assert "'/index.html'" not in shell and '"/index.html"' not in shell
    assert "caches.match('/index.html')" not in SW
    assert "caches.match('/')" in SW
    assert "event.request.mode === 'navigate'" in SW
    assert "Response.error()" in SW
    assert "caches.match(event.request, { ignoreSearch: true })" in SW

    # The shell must hold the exact URLs the document requests, including the
    # `?v=` suffix; a bare URL would miss every versioned asset.
    for match in re.finditer(r'(?:href|src)="(/(?:css|js)/[^"]+)"', HTML):
        assert match.group(1) in shell, match.group(1)


def test_main_regions_have_labels_and_live_regions():
    assert 'class="skip-link"' in HTML
    assert 'id="main"' in HTML
    assert 'aria-live="polite"' in HTML
    assert 'role="status"' in HTML
    assert ".skip-link:focus" in CSS


def test_the_language_toggle_persists_and_covers_main_labels():
    i18n = Path("frontend/js/i18n.js").read_text(encoding="utf-8")
    assert 'id="filter-language"' in HTML
    assert 'data-i18n="Surebets"' in HTML
    assert 'data-i18n="Scan now"' in HTML
    assert "window.I18N = {" in i18n
    assert '"Scan now": "Skeniraj sada"' in i18n
    assert "localStorage.setItem('language'" in JS
    assert "function applyLanguage" in JS
    assert "function tr(" in JS


def test_browser_alerts_are_permission_gated_and_send_a_confirmation():
    assert 'data-action="enable-notifications"' in HTML
    assert "Notification.requestPermission" in JS
    assert "enableNotifications" in JS
    # The button used to stop at the permission prompt. It now proves the grant
    # with a real notification, through the worker or the page constructor.
    assert "showNotification" in JS
    assert "new Notification" in JS


def test_the_service_worker_is_registered_without_a_bundler():
    assert "navigator.serviceWorker.register('/sw.js')" in JS
    assert Path("frontend/sw.js").exists()


def test_the_server_serves_the_manifest_and_service_worker():
    """The files existed but were not routed, so the browser got a 404."""
    from fastapi.testclient import TestClient

    from server.app import ASSET_VERSION, app

    client = TestClient(app)
    manifest = client.get("/manifest.webmanifest")
    worker = client.get("/sw.js")

    assert manifest.status_code == 200
    assert manifest.json()["name"] == MANIFEST["name"]
    assert worker.status_code == 200
    # UX1-12: the server fills the asset-version token.
    assert worker.text == SW.replace("__ASSET_V__", ASSET_VERSION)
    assert worker.headers["service-worker-allowed"] == "/"


# ─── M9-11: listbox, dialog and one live-region role ───────────────────────
# Three leftovers: a `role="listbox"` grid whose selection never reached a
# screen reader, a settings drawer that was not a modal dialog, and a banner
# that was both `role="alert"` and `aria-live="polite"`.

NODE = shutil.which("node")
_needs_node = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _grid_markup() -> list[str]:
    return [
        line for line in HTML.splitlines()
        if 'role="listbox"' in line
    ]


def test_both_surebet_grids_are_focusable_listboxes():
    grids = _grid_markup()

    assert len(grids) == 2, grids
    for line in grids:
        assert 'tabindex="0"' in line, line
        assert "aria-label=" in line, line


def test_the_listbox_announces_its_active_option():
    assert "function surebetRowId(" in JS
    assert "row.id = surebetRowId(sb.id);" in JS
    assert "grid.setAttribute('aria-activedescendant', row.id)" in JS
    assert "grid.removeAttribute('aria-activedescendant')" in JS
    assert "row.setAttribute('aria-selected', String(on))" in JS
    # Only the grid that owns the row may claim it.
    assert "grid.contains(row)" in JS


def test_jk_and_the_arrow_keys_move_the_active_row_and_the_focus():
    assert "event.key === 'ArrowDown'" in JS
    assert "event.key === 'ArrowUp'" in JS
    assert "focusSurebetGrid(filteredSurebets[next].id)" in JS
    assert "grid.focus()" in JS
    assert "event.preventDefault()" in JS


def test_the_settings_drawer_is_a_modal_dialog_with_a_focus_trap():
    line = next(
        line for line in HTML.splitlines() if 'id="settings-drawer"' in line
    )
    assert 'role="dialog"' in line
    assert 'aria-modal="true"' in line
    assert 'aria-labelledby="settings-title"' in line
    # The label must exist, or the dialog is unnamed.
    assert 'id="settings-title"' in HTML

    assert "function trapDrawerFocus(" in JS
    assert "settingsDrawer.addEventListener('keydown'" in JS
    assert "drawerFocusables(" in JS


def test_the_freshness_banner_is_one_live_region_role():
    line = next(
        line for line in HTML.splitlines() if 'id="freshness-banner"' in line
    )
    assert 'role="status"' in line
    assert 'role="alert"' not in line
    assert 'aria-live' not in line, "role=status already implies polite"


@_needs_node
def test_the_active_descendant_follows_the_selection():
    script = _js_function(JS, "surebetRowId") + "\n"
    script += _js_function(JS, "selectedRow") + "\n"
    script += _js_function(JS, "markSelectedRow") + "\n"
    script += """
const CSS = { escape: value => value };
const rows = ['a', 'b'].map(id => ({
    dataset: { id },
    id: surebetRowId(id),
    classList: { toggle() {} },
    attrs: {},
    setAttribute(name, value) { this.attrs[name] = value; },
}));
const grids = [
    { attrs: {}, owns: rows[0], setAttribute(n, v) { this.attrs[n] = v; },
      removeAttribute(n) { delete this.attrs[n]; }, contains(row) { return row === this.owns; } },
    { attrs: {}, owns: null, setAttribute(n, v) { this.attrs[n] = v; },
      removeAttribute(n) { delete this.attrs[n]; }, contains(row) { return row === this.owns; } },
];
const document = {
    querySelectorAll(selector) { return selector === '.sb-row' ? rows : grids; },
    querySelector(selector) {
        const id = selector.slice(selector.indexOf('"') + 1, selector.lastIndexOf('"'));
        return rows.find(row => row.dataset.id === id) || null;
    },
};
let selectedSurebetId = 'a';
markSelectedRow();
const first = { active: grids[0].attrs['aria-activedescendant'] || null, other: grids[1].attrs['aria-activedescendant'] || null };
selectedSurebetId = 'b';
markSelectedRow();
const second = { active: grids[0].attrs['aria-activedescendant'] || null, other: grids[1].attrs['aria-activedescendant'] || null };
selectedSurebetId = null;
markSelectedRow();
const cleared = { first: grids[0].attrs['aria-activedescendant'] || null, second: grids[1].attrs['aria-activedescendant'] || null };
console.log(JSON.stringify({ first, second, cleared }));
"""
    result = subprocess.run(
        [NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", check=True
    )
    payload = json.loads(result.stdout)

    assert payload["first"] == {"active": "sb-row-a", "other": None}
    # Row b is not owned by either stub grid, so no grid claims it.
    assert payload["second"] == {"active": None, "other": None}
    assert payload["cleared"] == {"first": None, "second": None}


@_needs_node
def test_tab_cycles_inside_the_open_drawer():
    focusable = next(
        line for line in JS.splitlines() if line.startswith("const DRAWER_FOCUSABLE")
    )
    script = focusable + "\n"
    script += _js_function(JS, "drawerFocusables") + "\n"
    script += _js_function(JS, "trapDrawerFocus") + "\n"
    script += """
const first = { id: 'first', focus() { focused.push('first'); } };
const middle = { id: 'middle', focus() { focused.push('middle'); } };
const last = { id: 'last', focus() { focused.push('last'); } };
const focused = [];
const drawer = { querySelectorAll: () => [first, middle, last] };
const document = { activeElement: last };
let prevented = 0;
function event(shift) { return { key: 'Tab', shiftKey: shift, preventDefault() { prevented += 1; } }; }

trapDrawerFocus(event(false), drawer);         // at the last element, Tab wraps
const afterForward = focused.slice();
trapDrawerFocus(event(true), drawer);          // activeElement is still 'last'
document.activeElement = first;
trapDrawerFocus(event(true), drawer);          // at the first element, Shift+Tab wraps
const afterBackward = focused.slice();
const middleEvent = event(false);
document.activeElement = middle;
trapDrawerFocus(middleEvent, drawer);          // in the middle: untouched
trapDrawerFocus({ key: 'j', preventDefault() { prevented += 1; } }, drawer);
console.log(JSON.stringify({ afterForward, afterBackward, prevented,
    middleUntouched: middleEvent.prevented === undefined }));
"""
    result = subprocess.run(
        [NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", check=True
    )
    payload = json.loads(result.stdout)

    # Tab on the last element wraps to the first.
    assert payload["afterForward"] == ["first"]
    # Shift+Tab from the last element is a normal step, then from the first it
    # wraps to the last.
    assert payload["afterBackward"] == ["first", "last"]
    # A Tab in the middle of the drawer and a non-Tab key are not intercepted.
    assert payload["prevented"] == 2
