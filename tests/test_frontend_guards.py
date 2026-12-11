"""Reviewed dashboard defects: input, polling and request-order guards.

Each check lifts the shipped function out of ``frontend/js/app.js`` (or loads
``frontend/sw.js`` whole) and runs it in node against stubs, so the guard is
tested as the browser runs it:

* the arrow keys move the surebet list only from the list itself, and nothing
  moves it behind the open settings dialog;
* a slow ``/api/status`` read never overlaps the next poll, and an answer that
  arrives after polling stopped changes nothing;
* the service worker leaves other origins (Google Fonts) to the browser;
* "Re-check odds" runs one re-check at a time;
* the evidence search waits for typing to pause and paints only the newest page;
* stopping the server keeps the saved auto-rescan choice.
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
SW = (ROOT / "frontend/sw.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on this machine")


def _node(script: str):
    """Run ``script`` on stdin (no command-line length limit) and parse its JSON."""
    done = subprocess.run(
        [str(NODE), "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# --- the list keys ----------------------------------------------------------

_KEYDOWN_STUBS = """
let activeTab = 'surebets';
let filteredSurebets = [{ id: 'a' }, { id: 'b' }, { id: 'c' }];
let selectedSurebetId = 'a';
const drawer = { hidden: true };
const document = {
  getElementById: (id) => (id === 'settings-drawer' ? drawer : null),
  body: { classList: { contains: () => false } },
};
const calls = [];
function selectSurebet(id) { calls.push(id); selectedSurebetId = id; }
function focusSurebetGrid() {}
function toggleSettings() {}
function closeSlip() {}
// `inside` names the selectors the event target sits inside.
function press(key, inside, extra = {}) {
  const before = calls.length;
  const target = { closest: (selector) => (
    selector.split(',').map(part => part.trim()).some(part => inside.includes(part)) ? {} : null
  ) };
  const event = { key, target, altKey: false, ctrlKey: false, metaKey: false, prevented: false,
    preventDefault() { this.prevented = true; }, ...extra };
  handleGlobalKeydown(event);
  return { moved: calls.length > before, prevented: event.prevented };
}
"""


@needs_node
def test_the_arrow_keys_move_the_list_only_from_the_list():
    out = _node("\n".join([
        _KEYDOWN_STUBS,
        _js_function(JS, "handleGlobalKeydown"),
        "const grid = ['#results-grid', '[role=\"listbox\"]'];",
        "const out = {",
        "  gridDown: press('ArrowDown', grid),",
        "  slipButtonDown: press('ArrowDown', []),",
        "  linkUp: press('ArrowUp', []),",
        "  slipButtonJ: press('j', []),",
        "  inputJ: press('j', ['input']),",
        "  ctrlDown: press('ArrowDown', grid, { ctrlKey: true }),",
        "  dialogJ: press('j', ['[role=\"dialog\"]']),",
        "};",
        "drawer.hidden = false;",
        "out.drawerOpenDown = press('ArrowDown', grid);",
        "out.drawerOpenJ = press('j', []);",
        "process.stdout.write(JSON.stringify(out));",
    ]))

    assert out["gridDown"] == {"moved": True, "prevented": True}
    # Anywhere else the arrows scroll the page and never switch the open slip
    # (a switch re-checks that slip's odds at the books).
    assert out["slipButtonDown"] == {"moved": False, "prevented": False}
    assert out["linkUp"] == {"moved": False, "prevented": False}
    # j/k stay the documented page-wide shortcuts.
    assert out["slipButtonJ"]["moved"] is True
    assert out["inputJ"]["moved"] is False
    assert out["ctrlDown"]["moved"] is False
    assert out["dialogJ"]["moved"] is False
    assert out["drawerOpenDown"] == {"moved": False, "prevented": False}
    assert out["drawerOpenJ"]["moved"] is False


# --- the status poll ----------------------------------------------------------

_POLL_STUBS = """
let pollingInterval = 1;
let activeScanMode = 'prematch';
let currentMode = 'prematch';
let statusPollFailures = 0;
let statusPollInFlight = false;
const STATUS_POLL_MAX_FAILURES = 90;
const calls = { fetches: 0, progress: 0, complete: 0 };
const pending = [];
function apiFetch() { calls.fetches += 1; return new Promise(resolve => pending.push(resolve)); }
function answer(index, status) { pending[index]({ ok: true, json: async () => status }); }
function tr(text) { return text; }
function hideError() {}
function showError() {}
function setStatus() {}
function hideScanProgress() {}
function setScanButtonLabel() {}
const document = { getElementById: () => null };
function updateScanProgress() { calls.progress += 1; }
function stopPolling() { pollingInterval = null; }
async function onScanComplete() { calls.complete += 1; }
const tick = () => new Promise(resolve => setImmediate(resolve));
"""


@needs_node
def test_a_slow_status_read_is_never_overlapped():
    out = _node("\n".join([
        _POLL_STUBS,
        "async " + _js_function(JS, "pollStatus"),
        "(async () => {",
        "  const first = pollStatus();",
        "  await pollStatus();  // the next interval tick while the first is out",
        "  await pollStatus();",
        "  const overlapping = calls.fetches;",
        "  answer(0, { is_scanning: false });",
        "  await first;",
        "  process.stdout.write(JSON.stringify({ overlapping, ...calls, polling: pollingInterval }));",
        "})();",
    ]))

    assert out["overlapping"] == 1
    assert out["complete"] == 1
    assert out["polling"] is None


@needs_node
def test_an_answer_after_polling_stopped_changes_nothing():
    out = _node("\n".join([
        _POLL_STUBS,
        "async " + _js_function(JS, "pollStatus"),
        "(async () => {",
        "  const first = pollStatus();",
        "  stopPolling();  // the scan finished on another path, or the server stopped",
        "  answer(0, { is_scanning: false });",
        "  await first;",
        "  pollingInterval = 1;",
        "  const second = pollStatus();  // the flag was released",
        "  await tick();",
        "  stopPolling();",
        "  pending[1]({ ok: false, status: 500, json: async () => ({}) });",
        "  await second;",
        "  process.stdout.write(JSON.stringify({ ...calls, failures: statusPollFailures }));",
        "})();",
    ]))

    assert out["fetches"] == 2
    assert out["complete"] == 0, "a late answer re-ran the scan completion"
    assert out["progress"] == 0, "a late answer set the status back to scanning"
    assert out["failures"] == 0, "a late failure counted after polling stopped"


# --- the service worker -------------------------------------------------------


@needs_node
def test_the_service_worker_leaves_other_origins_to_the_browser():
    out = _node("\n".join([
        "const listeners = {};",
        "const self = {",
        "  location: { origin: 'http://127.0.0.1:8000' },",
        "  addEventListener: (type, handler) => { listeners[type] = handler; },",
        "  skipWaiting() {}, clients: { claim() {} },",
        "};",
        # Shadows Node's real fetch: nothing here may reach the network.
        "const fetch = () => Promise.resolve({});",
        "const caches = { match: async () => null, open: async () => ({ addAll: async () => {} }), keys: async () => [] };",
        SW,
        "function handled(url, method = 'GET') {",
        "  let responded = false;",
        "  listeners.fetch({ request: { url, method, mode: 'no-cors' }, respondWith() { responded = true; } });",
        "  return responded;",
        "}",
        "process.stdout.write(JSON.stringify({",
        "  fontsCss: handled('https://fonts.googleapis.com/css2?family=Inter'),",
        "  fontFile: handled('https://fonts.gstatic.com/s/inter/v1/x.woff2'),",
        "  api: handled('http://127.0.0.1:8000/api/results?mode=prematch'),",
        "  post: handled('http://127.0.0.1:8000/x', 'POST'),",
        "  shell: handled('http://127.0.0.1:8000/js/app.js?v=abc'),",
        "}));",
    ]))

    assert out == {
        "fontsCss": False,
        "fontFile": False,
        "api": False,
        "post": False,
        "shell": True,
    }


# --- re-check odds ------------------------------------------------------------


@needs_node
def test_a_running_re_check_is_not_started_twice():
    out = _node("\n".join([
        "let allSurebets = [{ id: 's1' }];",
        "let selectedSurebetId = null;",
        "let currentMode = 'prematch';",
        "const verifyState = { s1: { state: 'checking', at: new Date() } };",
        "let fetches = 0;",
        "async function apiFetch() { fetches += 1; return { ok: true, json: async () => ({ still_profitable: true }) }; }",
        "function candidateActionHeaders() { return {}; }",
        "function refreshRowBadge() {}",
        "function renderSlip() {}",
        "function tr(text) { return text; }",
        # D8: the re-check keeps what it could not vouch for.
        _js_function(JS, "verifyIssues"),
        "async " + _js_function(JS, "verifySurebet"),
        "(async () => {",
        "  await verifySurebet('s1');",
        "  const whileChecking = fetches;",
        "  verifyState.s1 = { state: 'ok', at: new Date() };",
        "  await verifySurebet('s1');",
        "  process.stdout.write(JSON.stringify({ whileChecking, after: fetches, state: verifyState.s1.state }));",
        "})();",
    ]))

    assert out == {"whileChecking": 0, "after": 1, "state": "ok"}


def test_the_re_check_button_is_disabled_while_it_runs():
    button = next(line for line in JS.splitlines() if 'data-action="verify-surebet"' in line)
    assert "verifyState[sb.id]?.state === 'checking' ? ' disabled aria-disabled=\"true\"'" in button


# --- evidence search ----------------------------------------------------------


def test_the_evidence_search_waits_for_typing_to_pause():
    handler = _js_function(JS, "handleDataInput")
    branch = handler[handler.index("element.id === 'evidence-search'"):]
    branch = branch[: branch.index("} else if")]
    assert "clearTimeout(evidenceSearchTimer)" in branch
    assert "setTimeout(() => loadEvidence(true), EVIDENCE_SEARCH_DEBOUNCE_MS)" in branch
    assert "const EVIDENCE_SEARCH_DEBOUNCE_MS = 250;" in JS


@needs_node
def test_only_the_newest_evidence_page_paints():
    out = _node("\n".join([
        "let currentMode = 'prematch';",
        "let evidenceOffset = 0;",
        "let evidenceTotal = 0;",
        "let evidenceRequestSeq = 0;",
        "const EVIDENCE_PAGE_SIZE = 50;",
        "const search = { value: 'old' };",
        "const nodes = { 'evidence-list': { hidden: true, innerHTML: '' }, 'evidence-detail': { hidden: false },",
        "  'evidence-search': search };",
        "const document = { getElementById: (id) => nodes[id] || null };",
        "const pending = [];",
        "function apiFetch(url) { return new Promise(resolve => pending.push({ url, resolve })); }",
        "const painted = [];",
        "function renderEvidenceList(payload) { painted.push(payload.tag); }",
        "function setText() {}",
        "function tr(text) { return text; }",
        "function escapeHtml(value) { return String(value); }",
        "async " + _js_function(JS, "loadEvidence"),
        "(async () => {",
        "  const older = loadEvidence(true);",
        "  search.value = 'new';",
        "  const newer = loadEvidence(true);",
        "  const ok = (tag) => ({ ok: true, json: async () => ({ tag, total: 1, offset: 0 }) });",
        "  pending[1].resolve(ok('new'));",
        "  await newer;",
        "  pending[0].resolve(ok('old'));",
        "  await older;",
        "  process.stdout.write(JSON.stringify({ painted, urls: pending.map(p => p.url) }));",
        "})();",
    ]))

    assert out["painted"] == ["new"], "a late answer for an older search replaced the page"
    assert "search=old" in out["urls"][0] and "search=new" in out["urls"][1]


def test_the_review_queue_paints_only_its_newest_answer():
    load = _js_function(JS, "loadCandidates")
    assert "const token = ++candidatesRequestSeq;" in load
    assert load.count("token !== candidatesRequestSeq") == 2


# --- stopping the server ------------------------------------------------------


@needs_node
def test_stopping_the_server_keeps_the_saved_auto_rescan():
    out = _node("\n".join([
        "const saved = {};",
        "const localStorage = { setItem: (key, value) => { saved[key] = value; } };",
        "const window = { confirm: () => true };",
        "let autoRescanTimer = setInterval(() => {}, 60000);",
        "let diagnosticsTimer = null;",
        "const nodes = { 'shutdown-btn': { disabled: false }, 'stopped-screen': { hidden: true } };",
        "const document = { getElementById: (id) => nodes[id] || null };",
        "async function apiFetch() { return { ok: true, json: async () => ({}) }; }",
        "function candidateActionHeaders() { return {}; }",
        "function stopPolling() {}",
        "function toggleSettings() {}",
        "function showError() {}",
        "function tr(text) { return text; }",
        _js_function(JS, "clearAutoRescanTimer"),
        "async " + _js_function(JS, "shutdownServer"),
        "shutdownServer().then(() => process.stdout.write(JSON.stringify({",
        "  saved, timer: autoRescanTimer, stopped: !nodes['stopped-screen'].hidden })));",
    ]))

    assert out == {"saved": {}, "timer": None, "stopped": True}
