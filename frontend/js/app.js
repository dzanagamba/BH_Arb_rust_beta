/**
 * Surebet BiH — dashboard
 *
 * Two jobs, in this order:
 *  1. Show which surebets the last scan found (left list).
 *  2. Help place one (right bet slip): re-check the odds first, then give each
 *     leg in the order to place it, with a stake you can actually type, the
 *     bookmaker page to open, and how that bookmaker spells the match. When a
 *     leg is placed at different odds, the remaining stakes are re-planned.
 *
 * The "why is there no surebet" diagnostic and the review queue are kept from
 * the previous dashboard; their contracts are pinned by tests/test_frontend_*.py.
 */

'use strict';

// ─── State ────────────────────────────────────────────────────────────────────
// The only feed the dashboard reads. Live (in-play) matches were removed
// (2026-12-06), so every /api call asks for the prematch (upcoming) feed.
const currentMode = 'prematch';
let activeTab = 'surebets';         // 'surebets' | 'review' | 'history' | 'bets' | 'evidence'
let candidateApiKey = (() => { try { return sessionStorage.getItem('apiKey') || ''; } catch (e) { return ''; } })();
let candidateApiKeyDeclined = false; // a cancelled prompt stops background re-asks
let allSurebets = [];               // full list from the server
let filteredSurebets = [];          // after client-side filtering
let selectedSurebetId = null;       // the surebet open in the bet slip
let resultsRequestSeq = 0;          // guards /api/results against a late payload
let evidenceRequestSeq = 0;         // guards /api/groups the same way
let candidatesRequestSeq = 0;       // guards /api/candidates the same way
let evidenceSearchTimer = null;     // debounces the evidence search box
const EVIDENCE_SEARCH_DEBOUNCE_MS = 250;
let allowAutoSelect = true;         // false during a pure repaint (language change)
let statusPollFailures = 0;         // consecutive failed /api/status reads
// A scan can block the event loop for over a minute. Warn early, but keep
// polling long enough to recover and load the finished scan.
const STATUS_POLL_MAX_FAILURES = 90;
let statusMessage = { text: '', render: null }; // live status line, language-aware
let pollingInterval = null;
// UX2-7: open logged bets by match-and-market key → when the newest was logged.
let loggedBets = {};
// M12-5: balances are numbers the operator types in per book. The scanner
// never reads an account and no program path (Log bet, settle) changes one.
let bookBalances = {};
// The open stake per book from the logged bets, for the slip's free-balance
// warning and the exposure table's Free column.
let openStakeByBook = {};
// UX2-8: surebets the viewer put aside, by id → expiry in ms (prefs).
let hiddenSurebets = {};
// UX2-3: books whose surebets the viewer chose not to see. A view choice only:
// the books are still scanned.
let hiddenBooks = new Set();
let activeBookmakers = new Set(['mozzartbet', 'mdshop', 'admiralbet', 'betole', 'mbet', 'sportplus', 'premier_kladionica', 'wwin', 'maxbet', 'formula', 'evlbet']);
let bookmakersConfig = {};
let globalInvestment = 100;
let stakeRounding = '1';            // 'exact' | '1' | '5' — whole KM by default
let soundMuted = true;
let audioContext = null;
let autoRescanTimer = null;
let desiredAutoRescanMinutes = 0;     // E5: the browser-tab choice, kept while the server schedule supersedes it
let knownSurebetSignatures = new Set();
// UX2-5: a new surebet at or above this profit chimes and notifies (prefs).
let alertThreshold = 3;
let healthSnapshot = null;          // last /api/health payload, kept for the no-surebet diagnostic
let language = (() => { try { return localStorage.getItem('language') || 'en'; } catch (e) { return 'en'; } })();

// N2-5: the Bosnian copy lives in frontend/js/i18n.js. Keys are the English
// source strings (gettext-style), so `tr()` can fall back to the key when the
// UI is running in English. Only UI chrome is translated; bookmaker, team and
// league strings always come from the feed as data.
const I18N = (typeof window !== 'undefined' && window.I18N) ? window.I18N : { bs: {} };

function tr(text, vars) {
    const dictionary = I18N.bs || {};
    const template = language === 'bs' && Object.prototype.hasOwnProperty.call(dictionary, text)
        ? dictionary[text]
        : text;
    if (!vars) return template;
    return String(template).replace(/\{(\w+)\}/g, (whole, name) => (
        Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : whole
    ));
}

function translateElement(element) {
    const key = element.dataset.i18n;
    if (key) {
        if (element.dataset.i18nHtml === 'true') element.innerHTML = tr(key);
        else element.textContent = tr(key);
    }
    for (const attribute of ['aria-label', 'title', 'placeholder']) {
        const keyAttribute = `i18n${attribute.split('-').map(part => part[0].toUpperCase() + part.slice(1)).join('')}`;
        const attributeKey = element.dataset[keyAttribute];
        if (attributeKey) element.setAttribute(attribute, tr(attributeKey));
    }
}

function applyLanguage() {
    document.documentElement.lang = language;
    document
        .querySelectorAll('[data-i18n], [data-i18n-aria-label], [data-i18n-title], [data-i18n-placeholder]')
        .forEach(translateElement);
    applyStatusText();
    const select = document.getElementById('filter-language');
    if (select) select.value = language;
    refreshLocalizedViews();
}

// Every generated string is rendered from `tr()`, so a language change has to
// repaint the views that are already on screen. Network-backed views reload;
// the local ones re-render from the snapshots they already hold.
function refreshLocalizedViews() {
    if (typeof updateThemeButton === 'function') updateThemeButton();
    // Repaint through the same path a filter change uses, so the list, the KPI
    // counts and filteredSurebets cannot disagree. A repaint must not count as
    // a user selection: nothing may auto-open a slip or launch a re-check.
    if (typeof applyFilters === 'function' && typeof resultsSnapshot !== 'undefined' && resultsSnapshot) {
        const previousAutoSelect = allowAutoSelect;
        allowAutoSelect = false;
        try { applyFilters(); } finally { allowAutoSelect = previousAutoSelect; }
    }
    if (typeof renderSlip === 'function') renderSlip();
    if (typeof renderFreshnessBanner === 'function') renderFreshnessBanner();
    if (typeof renderAlertPrompt === 'function') renderAlertPrompt();
    if (typeof renderFeedIntegrity === 'function') renderFeedIntegrity();
    if (typeof refreshNoSurebetState === 'function') refreshNoSurebetState();
    if (typeof loadCandidates === 'function') loadCandidates();
    if (typeof activeTab !== 'undefined' && activeTab === 'history' && typeof loadHistory === 'function') loadHistory();
    if (typeof activeTab !== 'undefined' && activeTab === 'evidence' && typeof loadEvidence === 'function') loadEvidence();
    if (typeof activeTab !== 'undefined' && activeTab === 'bets' && typeof loadBets === 'function') loadBets();
    if (typeof renderNearMisses === 'function') renderNearMisses();
    if (typeof loadHealth === 'function') loadHealth();
}

function setLanguage(value) {
    language = value === 'bs' ? 'bs' : 'en';
    try { localStorage.setItem('language', language); } catch (e) { /* ignore */ }
    applyLanguage();
}

async function enableNotifications() {
    if (!('Notification' in window)) {
        showToast(tr('This browser does not support notifications.'));
        return;
    }
    const permission = await Notification.requestPermission();
    if (permission !== 'granted') {
        showToast(tr('Browser alerts were not enabled.'));
        return;
    }
    showToast(tr('Browser alerts enabled.'));
    // Prove the grant works instead of only recording it: the service worker
    // shows the notification where mobile requires one, the page constructor
    // covers a browser without a ready worker.
    try {
        const registration = navigator.serviceWorker ? await navigator.serviceWorker.ready : null;
        if (registration) {
            await registration.showNotification(tr('Browser alerts enabled.'), {
                icon: '/icons/icon-192.png',
                badge: '/icons/icon-192.png',
                tag: 'bh-arb-alerts-enabled',
            });
        } else {
            new Notification(tr('Browser alerts enabled.'), { icon: '/icons/icon-192.png' });
        }
    } catch (error) {
        // The toast already confirmed the permission; a refused display is not fatal.
        console.warn('Notification display failed:', error);
    }
}

// D3: the alert threshold in percent. 'min' follows the list's Min profit
// filter, so an alert fires for exactly the surebets the list keeps by profit.
// An empty or unreadable filter counts as 0, as it does in applyFilters.
function effectiveAlertThreshold(setting, minProfitInput) {
    if (setting === 'min') {
        const value = parseFloat(minProfitInput);
        return Number.isFinite(value) && value >= 0 ? value : 0;
    }
    const value = Number(setting);
    return Number.isFinite(value) ? value : 3;
}

// D3: ask once, in the page, whether to turn the chime and browser alerts on.
// The browser needs a click to start audio and (on some) to ask for the
// notification permission, so the prompt is a button, never an automatic ask.
const ALERT_PROMPT_KEY = 'alertPromptSeen.v1';

function shouldPromptAlerts(seen, muted, permission) {
    if (seen) return false;
    return Boolean(muted) || permission === 'default';
}

function notificationPermission() {
    return typeof Notification !== 'undefined' ? Notification.permission : 'unsupported';
}

function renderAlertPrompt() {
    const box = document.getElementById('alert-prompt');
    if (!box) return;
    let seen = true; // no storage: never nag on every load
    try { seen = localStorage.getItem(ALERT_PROMPT_KEY) === '1'; } catch (e) { /* storage is optional */ }
    const show = shouldPromptAlerts(seen, soundMuted, notificationPermission());
    box.hidden = !show;
    if (!show) { box.innerHTML = ''; return; }
    box.innerHTML = `<span>${escapeHtml(tr('Get a chime and a browser notification when a new surebet appears? The threshold is "Alert me from" in Settings.'))}</span>
        <button type="button" class="btn btn-primary btn-small" data-action="alert-prompt-accept">${escapeHtml(tr('Turn on alerts'))}</button>
        <button type="button" class="link-btn" data-action="alert-prompt-dismiss">${escapeHtml(tr('Not now'))}</button>`;
}

function closeAlertPrompt() {
    try { localStorage.setItem(ALERT_PROMPT_KEY, '1'); } catch (e) { /* storage is optional */ }
    renderAlertPrompt();
}

async function acceptAlertPrompt() {
    if (soundMuted) toggleSound();
    // An AudioContext made inside the click may play later without one.
    try {
        if (!audioContext) audioContext = new (window.AudioContext || window.webkitAudioContext)();
    } catch (e) { /* the chime is optional */ }
    closeAlertPrompt();
    if (notificationPermission() === 'default') await enableNotifications();
}

// D3: a notification opens its surebet through `#sb=<id>` (sw.js builds the
// same shape). Only the id characters the server uses are accepted.
function surebetHash(id) {
    return `/#sb=${encodeURIComponent(String(id))}`;
}

function surebetIdFromHash(value) {
    const match = /^\/?#sb=([A-Za-z0-9_-]{1,80})$/.exec(String(value || ''));
    return match ? match[1] : null;
}

function openSurebetFromHash(value) {
    const id = surebetIdFromHash(value);
    if (!id) return false;
    // Consume the hash so a reload or a later scan does not re-open it.
    if (surebetIdFromHash(window.location.hash)) {
        history.replaceState(null, '', window.location.pathname + window.location.search);
    }
    if (activeTab !== 'surebets') switchTab('surebets');
    if (!allSurebets.some(sb => sb.id === id)) {
        showToast(tr('That surebet is no longer listed.'));
        return false;
    }
    if (!filteredSurebets.some(sb => sb.id === id)) {
        showToast(tr('That surebet is hidden by your filters.'));
        return false;
    }
    selectSurebet(id);
    return true;
}

// P3-4: installable shell only. Odds and /api responses are never cached.
if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => { /* installability is optional */ });
    // D3: the worker asks an open dashboard to show a clicked notification's surebet.
    navigator.serviceWorker.addEventListener('message', event => {
        const data = event.data || {};
        if (data.type === 'open-surebet') openSurebetFromHash(data.url);
    });
}
let resultsSnapshot = null;         // last /api/results payload, same reason
let freshnessSnapshot = null;       // P0-4: scan age, TTL and per-book freshness
let freshnessBannerSignature = null; // avoids rebuilding the banner's button every tick
let noSurebetReasons = null;        // the diagnostic copy table, fetched once at start-up
let evidenceOffset = 0;             // group-evidence page offset
let evidenceTotal = 0;
const EVIDENCE_PAGE_SIZE = 50;
const verifyState = {};             // surebet id -> {state, at, data}
const linkCheckState = {};          // surebet id -> {state, at, data}: on-demand leg-link check (SR9-3)
const slipState = {};               // surebet id -> {investment, placed: {label: {odds, stake}}}
const sweepState = { running: false };

// UX1-5: the slip survives a reload. Only a slip with a placed leg (or one the
// operator touched) is stored, entries expire after 48 hours, and a verify
// verdict is never part of it: a re-check is a freshness claim and must not
// outlive the page.
let slipKickoffPhase = null;   // UX1-6: the phase renderSlip last showed

const SLIP_STATE_KEY = 'slipState.v1';
const SLIP_STATE_TTL_MS = 48 * 3600 * 1000;

function serializeSlipState(state, nowMs) {
    const out = {};
    for (const [id, entry] of Object.entries(state || {})) {
        const placed = (entry && entry.placed) || {};
        if (!Object.keys(placed).length && !(entry && entry.touched === true)) continue;
        const savedAt = Number(entry && entry.savedAt);
        out[id] = {
            investment: entry ? entry.investment : undefined,
            placed,
            touched: !!(entry && entry.touched === true),
            savedAt: Number.isFinite(savedAt) ? savedAt : nowMs,
        };
    }
    return JSON.stringify(out);
}

function parseSlipState(text, nowMs) {
    let data;
    try {
        data = JSON.parse(text);
    } catch (e) {
        return {};
    }
    if (!data || typeof data !== 'object' || Array.isArray(data)) return {};
    const out = {};
    for (const [id, entry] of Object.entries(data)) {
        if (!entry || typeof entry !== 'object') continue;
        const savedAt = Number(entry.savedAt);
        if (!Number.isFinite(savedAt) || nowMs - savedAt > SLIP_STATE_TTL_MS) continue;
        const investment = Number(entry.investment);
        if (!Number.isFinite(investment) || investment <= 0) continue;
        const placed = {};
        for (const [label, leg] of Object.entries(entry.placed || {})) {
            const odds = Number(leg && leg.odds);
            const stake = Number(leg && leg.stake);
            if (!Number.isFinite(odds) || odds <= 1) continue;
            if (!Number.isFinite(stake) || stake <= 0) continue;
            placed[label] = { odds, stake };
        }
        out[id] = { investment, placed, touched: entry.touched === true, savedAt };
    }
    return out;
}

// UX2-1: the operator's own view settings. Only known keys, only valid values.
const PREFS_KEY = 'prefs';
const PREF_SORTS = ['profit', 'kickoff', 'league', 'newest'];
const PREF_WINDOWS = [0, 24, 48, 168];
// D3: 'min' follows the list's Min profit filter (effectiveAlertThreshold).
const PREF_ALERT_THRESHOLDS = [0.5, 1, 2, 3, 5, 'min'];

function serializePrefs(prefs) {
    const out = {};
    ['investment', 'minProfit', 'sort', 'market', 'window', 'hiddenBooks', 'alertThreshold', 'hidden'].forEach(key => {
        if (prefs && prefs[key] !== undefined && prefs[key] !== null) out[key] = prefs[key];
    });
    return JSON.stringify(out);
}

function parsePrefs(text) {
    let raw;
    try { raw = JSON.parse(text); } catch (e) { return {}; }
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
    const out = {};
    const investment = Number(raw.investment);
    if (Number.isFinite(investment) && investment >= 1 && investment <= 100000) out.investment = investment;
    const minProfit = Number(raw.minProfit);
    if (raw.minProfit !== undefined && raw.minProfit !== null && raw.minProfit !== ''
        && Number.isFinite(minProfit) && minProfit >= 0 && minProfit <= 50) out.minProfit = minProfit;
    if (PREF_SORTS.includes(raw.sort)) out.sort = raw.sort;
    if (typeof raw.market === 'string' && /^[a-z0-9_]{0,40}$/.test(raw.market)) out.market = raw.market;
    if (raw.window !== null && raw.window !== '' && PREF_WINDOWS.includes(Number(raw.window))) out.window = Number(raw.window);
    if (Array.isArray(raw.hiddenBooks)) {
        out.hiddenBooks = raw.hiddenBooks
            .filter(book => typeof book === 'string' && /^[a-z0-9_]{1,40}$/.test(book))
            .slice(0, 20);
    }
    if (raw.alertThreshold === 'min') out.alertThreshold = 'min';
    else if (raw.alertThreshold !== null && raw.alertThreshold !== ''
        && PREF_ALERT_THRESHOLDS.includes(Number(raw.alertThreshold))) out.alertThreshold = Number(raw.alertThreshold);
    if (raw.hidden && typeof raw.hidden === 'object' && !Array.isArray(raw.hidden)) {
        const hidden = {};
        Object.entries(raw.hidden)
            .filter(([id, until]) => /^[a-f0-9]{6,40}(-\d{1,3})?$/.test(id) && typeof until === 'number' && Number.isFinite(until))
            .slice(0, 200)
            .forEach(([id, until]) => { hidden[id] = until; });
        out.hidden = hidden;
    }
    return out;
}

function currentPrefs() {
    const value = id => { const el = document.getElementById(id); return el ? el.value : undefined; };
    const investment = parseFloat(value('filter-investment'));
    const minProfit = parseFloat(value('filter-profit'));
    const windowHours = Number(value('filter-window'));
    return {
        investment: Number.isFinite(investment) ? investment : undefined,
        minProfit: Number.isFinite(minProfit) ? minProfit : undefined,
        sort: value('filter-sort'),
        market: value('filter-market'),
        window: Number.isFinite(windowHours) ? windowHours : undefined,
        hiddenBooks: [...hiddenBooks].sort(),
        alertThreshold,
        hidden: hiddenSurebets,
    };
}

function savePrefs() {
    try {
        localStorage.setItem(PREFS_KEY, serializePrefs(currentPrefs()));
    } catch (e) { /* storage is optional */ }
}

function applySavedPrefs() {
    let prefs = {};
    try {
        prefs = parsePrefs(localStorage.getItem(PREFS_KEY));
    } catch (e) { return; /* storage is optional */ }
    const set = (id, value) => { const el = document.getElementById(id); if (el) el.value = String(value); };
    if (prefs.investment !== undefined) {
        set('filter-investment', prefs.investment);
        globalInvestment = prefs.investment;
    }
    if (prefs.minProfit !== undefined) set('filter-profit', prefs.minProfit);
    if (prefs.sort !== undefined) set('filter-sort', prefs.sort);
    if (prefs.market !== undefined) set('filter-market', prefs.market);
    if (prefs.window !== undefined) set('filter-window', prefs.window);
    if (prefs.hiddenBooks !== undefined) hiddenBooks = new Set(prefs.hiddenBooks);
    if (prefs.hidden !== undefined) hiddenSurebets = pruneHidden(prefs.hidden, Date.now());
    if (prefs.alertThreshold !== undefined) {
        alertThreshold = prefs.alertThreshold;
        set('alert-threshold', prefs.alertThreshold);
    }
}

function saveSlipState() {
    try {
        localStorage.setItem(SLIP_STATE_KEY, serializeSlipState(slipState, Date.now()));
    } catch (e) { /* storage is optional */ }
}

function restoreSlipState() {
    try {
        Object.assign(slipState, parseSlipState(localStorage.getItem(SLIP_STATE_KEY), Date.now()));
    } catch (e) { /* storage is optional */ }
}

// How long a re-check counts as fresh enough to place on.
const VERIFY_FRESH_SECONDS = 120;

// Reviewer-facing wording for deterministic gate codes. Keep the raw code in
// the rendered title attribute so diagnostics remain available to operators.
const REASON_LABELS = Object.freeze({
    league_mismatch: 'Different league',
    kickoff_delta: 'Kickoff too far apart',
    link_unverified: 'Link not verified',
    team_unresolved: 'Teams do not match',
    category_mismatch: 'Different match category',
    betradar_mismatch: 'Different Betradar match id',
    leg_mismatch: 'Different doubleheader leg',
    kickoff_missing: 'Kickoff time missing',
    orientation_unresolved: 'Home/away order unclear',
    no_event_link: 'No event link',
    sport_mismatch: 'Different sport',
});

// N2-3: what a proposal would close. These are labels for review work, not
// trust states: no value here changes a gate verdict.
const REMEDIATION_LABELS = Object.freeze({
    alias: 'Closeable by team alias',
    league: 'Closeable by league mapping',
    'alias+league': 'Needs alias + league mapping',
    none: 'No mapping clears it',
    system_link: 'Machine link check pending',
});

// P0-6: why a zero-surebet scan has no result. The denominator is the point:
// "no crossing" and "all crossings guarded" are different operational facts.
const ZERO_RESULT_LABELS = Object.freeze({
    actionable: 'actionable',
    no_crossing: 'no board crossed',
    crossing_below_floor: 'crossed below floor',
    crossing_guarded: 'all crossings guarded',
    stale_data: 'stale feed',
    expired_data: 'only expired fixtures',
    unverified_data: 'no verified groups',
    no_priced_boards: 'no boards priced',
});

// P0-7: plain-language versions of the deterministic integrity reasons.
const FEED_REASON_LABELS = Object.freeze({
    parse_error: 'parse error',
    empty_feed: 'returned no data',
    skipped_backoff: 'skipped by back-off',
    stale_prices: 'stale prices',
    own_margin_below_one: 'own margin below 1.0',
    outlier_rate: 'outlier rate',
    missing_markets: 'missing markets',
    recovering: 'recovering',
    cardinality_drop: 'football listings dropped',
    not_observed: 'not read this scan (browser did not start)',
});

const BOOKMAKER_COLORS = {
    mozzartbet: '#FF6B00',
    mdshop:     '#22c55e',
    admiralbet: '#3b82f6',
    betole:     '#ef4444',
    mbet:       '#E91E63',
    sportplus:  '#FF5722',
    premier_kladionica: '#16A34A',
    wwin:       '#EF4444',
    maxbet:     '#0F766E',
    formula:    '#7C3AED',
    evlbet:     '#0EA5E9',
};

const MARKET_LABELS = {
    '1x2':            '1X2',
    'over_under_0_5': 'O/U 0.5',
    'over_under_1_5': 'O/U 1.5',
    'over_under_2_5': 'O/U 2.5',
    'over_under_3_5': 'O/U 3.5',
    'over_under_4_5': 'O/U 4.5',
    'over_under_5_5': 'O/U 5.5',
    'btts':           'BTTS',
    'double_chance':  '1X2 + DC',
    'first_half_1x2': '1H 1X2',
    'first_half_ou':  '1H O/U',
    'second_half_ou': '2H O/U',
    'asian_handicap': 'Asian Hcp',
};

// Every label table is keyed by English source text; `tr()` resolves it to the
// active language. Keeping the tables English makes them readable and makes the
// catalog coverage test exact.
function reasonLabel(code) {
    return tr(REASON_LABELS[code] || code);
}

function feedReasonLabel(reason) {
    return tr(FEED_REASON_LABELS[reason] || reason);
}

function marketLabel(market) {
    return tr(MARKET_LABELS[market] || market);
}

// A group's gate status as the evidence tab shows it. Literal tr() calls, so the
// catalog coverage test sees every word; an unexpected code stays as sent.
function groupStatusLabel(status) {
    if (status === 'verified') return tr('verified');
    if (status === 'suggested') return tr('suggested');
    if (status === 'rejected') return tr('rejected');
    return status ? String(status) : tr('unknown');
}

// What each outcome label means, in words a bettor types into a ticket.
// Football settles every priced market on full time (or the named half), so
// there is no settlement badge to show.
function outcomeDescription(label, marketType) {
    const half = marketType && marketType.startsWith('first_half') ? ' (1st half)' : '';
    const words = {
        '1': 'Home win', 'X': 'Draw', '2': 'Away win',
        '1X': 'Home or draw', 'X2': 'Draw or away', '12': 'Home or away',
        'GG': 'Both teams score', 'NG': 'Not both teams score',
    };
    if (words[label]) return tr(words[label]) + tr(half);
    const line = /^([12])\s+([+-]?\d+(?:\.\d+)?)$/.exec(label);
    if (line) {
        const side = line[1] === '1' ? 'Home' : 'Away';
        return `${tr(side)} ${line[2]}${tr(half)}`;
    }
    const unit = 'goals';
    const over = /^Over (.+)$/.exec(label);
    if (over) return tr('Over {line} {unit}{half}', { line: over[1], unit: tr(unit), half: tr(half) });
    const under = /^Under (.+)$/.exec(label);
    if (under) return tr('Under {line} {unit}{half}', { line: under[1], unit: tr(unit), half: tr(half) });
    return label + tr(half);
}

// ─── Init ─────────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', async () => {
    restorePreferences();
    restoreSlipState();
    applyLanguage();
    updateThemeButton();
    updateUiStyleButtons();
    initInteractionHandlers();
    await loadConfig();
    applySavedPrefs();
    initBookmakerChips();
    // The diagnostic copy table is static and local, so it is read once, before
    // the first render. A panel must never be painted from a table that has not
    // arrived, and must never fall back to a sentence that names the wrong cause.
    await loadNoSurebetReasons();
    await loadResults(true);
    // D3: a notification opened in a new window lands on `/#sb=<id>`.
    openSurebetFromHash(window.location.hash);
    window.addEventListener('hashchange', () => openSurebetFromHash(window.location.hash));
    renderAlertPrompt();
    refreshLoggedBets();
    // M12-5: the typed-in balances, for the exposure table and the slip.
    await loadBalances();
    const tabs = document.querySelector('.results-tabs');
    if (tabs) tabs.addEventListener('keydown', handleTabKeydown);
    document.addEventListener('keydown', handleGlobalKeydown);
    // M9-11: the settings drawer is a modal dialog, so Tab must cycle inside it.
    const settingsDrawer = document.getElementById('settings-drawer');
    if (settingsDrawer) {
        settingsDrawer.addEventListener('keydown', event => trapDrawerFocus(event, settingsDrawer));
    }
    // Health and the scan sync share one 30-second cadence; the review queue
    // rides it only while its tab is open (F8).
    refreshDiagnostics();
    diagnosticsTimer = setInterval(refreshDiagnostics, 30000);
    document.addEventListener('visibilitychange', handleVisibilityChange);
    // Ages on screen ("re-checked 12s ago") tick once a second.
    setInterval(tickAges, 1000);
});

// ─── Static interaction handlers ──────────────────────────────────────────────
// The shipped HTML and generated rows carry data attributes, never inline `on*`
// handlers. Keeping the behavior here lets the CSP drop `script-src
// 'unsafe-inline'` and keeps every value out of a JavaScript-string context.
function initInteractionHandlers() {
    document.addEventListener('click', handleDataAction);
    document.addEventListener('input', handleDataInput);
    document.addEventListener('change', handleDataChange);
}

function handleDataAction(event) {
    const element = event.target && event.target.closest
        ? event.target.closest('[data-action]')
        : null;
    if (!element) return;
    switch (element.dataset.action) {
        case 'reset-filters': resetFilters(); break;
        case 'cycle-theme': cycleTheme(); break;
        case 'set-ui-style': setUiStyle(element.dataset.uiStyle); break;
        case 'toggle-settings': toggleSettings(element.dataset.open !== 'false'); break;
        case 'scan-now': scanNow(); break;
        case 'lift-recovery': liftRecovery(element.dataset.book, element.dataset.name || element.dataset.book); break;
        case 'hide-error': hideError(); break;
        case 'switch-tab': switchTab(element.dataset.tab); break;
        case 'shutdown-server': shutdownServer(); break;
        case 'send-test-alert': sendTestAlert(); break;
        case 'sweep-links': sweepLinks(); break;
        case 'log-bet': logBet(element.dataset.slipId); break;
        case 'fit-limits': fitSlipToLimits(element.dataset.slipId); break;
        case 'settle-bet': settleBet(element.dataset.betId, element); break;
        case 'cancel-bet': changeBetState(element.dataset.betId, 'cancel'); break;
        case 'reopen-bet': changeBetState(element.dataset.betId, 'reopen'); break;
        case 'enable-notifications': enableNotifications(); break;
        case 'alert-prompt-accept': acceptAlertPrompt(); break;
        case 'alert-prompt-dismiss': closeAlertPrompt(); break;
        case 'bets-export': event.preventDefault(); exportBetsCsv(); break;
        case 'open-report': event.preventDefault(); openProtectedReport(element.dataset.reportUrl || '/api/debug/report'); break;
        case 'set-market-filter': setMarketFilter(element.dataset.market); break;
        case 'toggle-book-filter': toggleBookFilter(element.dataset.book); break;
        case 'hide-surebet': hideSurebet(element.dataset.slipId); break;
        case 'copy-text': copyText(element.dataset.copy, element.dataset.copyMessage); break;
        case 'close-slip': closeSlip(); break;
        case 'set-slip-investment': setSlipInvestment(element.dataset.slipId, element.dataset.amount); break;
        case 'mark-placed': markPlaced(element.dataset.slipId, element.dataset.outcomeLabel, element); break;
        case 'fill-ticket': fillTicket(element.dataset.slipId, element.dataset.outcomeLabel); break;
        case 'bookmarklet-hint': event.preventDefault(); showToast(tr('Drag this link to your bookmarks bar; clicking it here does nothing.')); break;
        case 'unmark-placed': unmarkPlaced(element.dataset.slipId, element.dataset.outcomeLabel); break;
        case 'verify-surebet': verifySurebet(element.dataset.slipId); break;
        case 'check-links': checkSurebetLinks(element.dataset.slipId); break;
        case 'copy-surebet': copySurebetDetails(element.dataset.slipId); break;
        case 'evidence-prev': setEvidenceOffset(evidenceOffset - EVIDENCE_PAGE_SIZE); break;
        case 'evidence-next': setEvidenceOffset(evidenceOffset + EVIDENCE_PAGE_SIZE); break;
        case 'evidence-open': loadEvidenceDetail(element.dataset.groupId); break;
        case 'evidence-close': showEvidenceList(); break;
    }
}

function handleDataInput(event) {
    const element = event.target;
    if (!element || !element.matches) return;
    if (element.id === 'filter-search' || element.id === 'filter-profit') {
        applyFilters();
        if (element.id === 'filter-profit') savePrefs();
    } else if (element.id === 'evidence-search') {
        // One read when the typing pauses, not one per keystroke.
        clearTimeout(evidenceSearchTimer);
        evidenceSearchTimer = setTimeout(() => loadEvidence(true), EVIDENCE_SEARCH_DEBOUNCE_MS);
    } else if (element.id === 'filter-language') {
        setLanguage(element.value);
    } else if (element.id === 'filter-investment') {
        recalculateAll(element.value);
        savePrefs();
    } else if (element.matches('[data-slip-investment-input]')) {
        setSlipInvestment(element.dataset.slipId, element.value);
    }
}

function handleDataChange(event) {
    const element = event.target;
    if (!element || !element.matches) return;
    if (element.id === 'filter-sort' || element.id === 'filter-window') {
        applyFilters();
        savePrefs();
    } else if (element.id === 'evidence-status') {
        loadEvidence(true);
    } else if (element.id === 'bets-window') {
        loadBets();
    } else if (element.id === 'server-schedule-select') {
        // M12-6: the server's own schedule; the change is the save.
        saveServerSchedule(element.value);
    } else if (element.matches('[data-balance-input]')) {
        // M12-5: a balance is typed, never auto-filled; the change is the save.
        saveBookBalance(element.dataset.balanceBook, element.value);
    } else if (element.id === 'filter-theme') {
        setTheme(element.value);
    } else if (element.id === 'filter-rounding') {
        setStakeRounding(element.value);
    } else if (element.id === 'filter-autorescan') {
        setAutoRescan(parseInt(element.value, 10));
    } else if (element.id === 'alert-threshold') {
        const value = element.value === 'min' ? 'min' : Number(element.value);
        if (PREF_ALERT_THRESHOLDS.includes(value)) alertThreshold = value;
        savePrefs();
    } else if (element.id === 'sound-toggle') {
        toggleSound();
    } else if (element.matches('.exp-check input[type="checkbox"]')) {
        toggleExperimentalMarket(element);
    }
}

function restorePreferences() {
    let savedRescan = 0;
    try {
        stakeRounding = localStorage.getItem('stakeRounding') || '1';
        soundMuted = localStorage.getItem('soundMuted') !== '0';
        savedRescan = parseInt(localStorage.getItem('autoRescanMinutes') || '0', 10);
    } catch (e) { /* localStorage unavailable */ }
    const roundingEl = document.getElementById('filter-rounding');
    if (roundingEl) roundingEl.value = stakeRounding;
    const sound = document.getElementById('sound-toggle');
    if (sound) sound.checked = !soundMuted;
    const rescanEl = document.getElementById('filter-autorescan');
    const rescanMinutes = [0, 2, 5, 10].includes(savedRescan) ? savedRescan : 0;
    if (rescanEl) rescanEl.value = String(rescanMinutes);
    if (rescanMinutes > 0) setAutoRescan(rescanMinutes);
}

async function loadConfig() {
    try {
        const res = await apiFetch('/api/config');
        const data = await res.json();
        bookmakersConfig = data.bookmakers || {};
        setText('app-version', data.version ? tr('Version {version}', { version: data.version }) : '');
        const sweepBook = document.getElementById('sweep-book');
        if (sweepBook) {
            sweepBook.innerHTML = Object.entries(bookmakersConfig)
                .filter(([, book]) => book.enabled)
                .map(([id, book]) => `<option value="${escapeHtml(id)}">${escapeHtml(book.name || id)}</option>`)
                .join('');
        }
        const minInput = document.getElementById('filter-profit');
        if (data.min_profit_percent && minInput) minInput.value = data.min_profit_percent;
        const investInput = document.getElementById('filter-investment');
        if (data.default_investment) {
            globalInvestment = data.default_investment;
            if (investInput) investInput.value = data.default_investment;
        }
        if (data.experimental_markets) {
            // Show only the toggles the server offers: a box for a market it
            // does not list would 404. With none listed the section stays hidden.
            let offered = 0;
            document.querySelectorAll('.exp-check').forEach(label => {
                const market = label.dataset.market;
                const box = label.querySelector('input[type="checkbox"]');
                const listed = market in data.experimental_markets;
                label.hidden = !listed;
                if (listed) offered += 1;
                if (box && listed) {
                    box.checked = !!data.experimental_markets[market];
                }
            });
            const section = document.getElementById('experimental-section');
            if (section) section.hidden = offered === 0;
        }
    } catch (e) {
        console.warn('Config load failed:', e);
    }
}

// ─── Navigation ───────────────────────────────────────────────────────────────
function switchTab(tab) {
    const target = ['review', 'history', 'evidence', 'bets'].includes(tab) ? tab : 'surebets';
    activeTab = target;
    document.querySelectorAll('.results-tabs [role="tab"]').forEach(button => {
        const isActive = button.dataset.tab === target;
        button.classList.toggle('active', isActive);
        button.setAttribute('aria-selected', String(isActive));
        button.tabIndex = isActive ? 0 : -1;
    });
    document.querySelectorAll('[data-tab-panel]').forEach(panel => {
        const isActive = panel.dataset.tabPanel === target;
        panel.hidden = !isActive;
        panel.setAttribute('aria-hidden', String(!isActive));
    });
    if (target === 'review') loadCandidates();
    if (target === 'history') loadHistory();
    if (target === 'evidence') loadEvidence(true);
    if (target === 'bets') loadBets();
}

function handleTabKeydown(event) {
    const tab = event.target.closest('[role="tab"]');
    if (!tab) return;
    const tabs = [...document.querySelectorAll('.results-tabs [role="tab"]')];
    const currentIndex = tabs.indexOf(tab);
    if (currentIndex < 0) return;
    let nextIndex = null;
    if (event.key === 'ArrowRight') nextIndex = (currentIndex + 1) % tabs.length;
    else if (event.key === 'ArrowLeft') nextIndex = (currentIndex - 1 + tabs.length) % tabs.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = tabs.length - 1;
    if (nextIndex !== null) {
        event.preventDefault();
        tabs[nextIndex].focus();
        switchTab(tabs[nextIndex].dataset.tab);
    }
}

// j/k move through the list, Escape closes the settings drawer or the slip.
function handleGlobalKeydown(event) {
    if (event.key === 'Escape') {
        const drawer = document.getElementById('settings-drawer');
        if (drawer && !drawer.hidden) toggleSettings(false);
        else if (document.body.classList.contains('slip-open')) closeSlip();
        return;
    }
    // Nothing moves the list behind an open dialog: switching rows there would
    // steal its focus and re-check the odds of a slip nobody is looking at.
    const drawer = document.getElementById('settings-drawer');
    if (drawer && !drawer.hidden) return;
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target;
    const typing = target.closest('input, select, textarea, [contenteditable="true"]');
    if (typing || target.closest('[role="dialog"]')) return;
    if (activeTab !== 'surebets' || !filteredSurebets.length) return;
    // j/k are the documented shortcuts; the arrow keys are what a screen-reader
    // user expects of a listbox, so both move the same active row (M9-11).
    const forward = event.key === 'j' || event.key === 'ArrowDown';
    const backward = event.key === 'k' || event.key === 'ArrowUp';
    if (!forward && !backward) return;
    // Arrows only from the list itself: anywhere else (a slip button, a link)
    // they scroll the page as usual and must not switch the open slip.
    const arrow = event.key === 'ArrowDown' || event.key === 'ArrowUp';
    if (arrow && !target.closest('#results-grid')) return;
    event.preventDefault();
    const index = filteredSurebets.findIndex(sb => sb.id === selectedSurebetId);
    const step = forward ? 1 : -1;
    const next = Math.min(filteredSurebets.length - 1, Math.max(0, index + step));
    selectSurebet(filteredSurebets[next].id);
    focusSurebetGrid(filteredSurebets[next].id);
}

// System → light → dark. The choice is applied before first paint by an inline
// script in index.html; here it is only changed and saved.
const THEMES = ['system', 'light', 'dark'];

function currentTheme() {
    const pinned = document.documentElement.dataset.theme;
    return pinned === 'light' || pinned === 'dark' ? pinned : 'system';
}

function setTheme(value) {
    const next = THEMES.includes(value) ? value : 'system';
    if (next === 'system') delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = next;
    try { localStorage.setItem('theme', next); } catch (e) { /* ignore */ }
    updateThemeButton();
    return next;
}

function cycleTheme() {
    const next = setTheme(THEMES[(THEMES.indexOf(currentTheme()) + 1) % THEMES.length]);
    showToast(tr('Theme: {theme}', { theme: tr(next) }));
}

function updateThemeButton() {
    const button = document.getElementById('theme-btn');
    if (button) button.title = tr('Theme: {theme} (click to change)', { theme: tr(currentTheme()) });
    const select = document.getElementById('filter-theme');
    if (select) select.value = currentTheme();
}

// UX1-11: interface styles. A style is CSS only (frontend/css/skins.css keyed on
// `data-ui`); "classic" is the absence of the attribute. The inline script in
// index.html applies the saved style before first paint and must list the same
// names.
const UI_STYLES = ['classic', 'compact', 'terminal', 'sportsbook', 'cards', 'contrast'];

function currentUiStyle() {
    const pinned = document.documentElement.dataset.ui;
    return UI_STYLES.includes(pinned) ? pinned : 'classic';
}

function setUiStyle(value) {
    const next = UI_STYLES.includes(value) ? value : 'classic';
    if (next === 'classic') delete document.documentElement.dataset.ui;
    else document.documentElement.dataset.ui = next;
    try { localStorage.setItem('ui', next); } catch (e) { /* ignore */ }
    updateUiStyleButtons();
    return next;
}

function updateUiStyleButtons() {
    const active = currentUiStyle();
    document.querySelectorAll('[data-ui-style]').forEach(button => {
        button.setAttribute('aria-pressed', button.dataset.uiStyle === active ? 'true' : 'false');
    });
}

// Everything inside the drawer that can hold focus, in DOM order.
const DRAWER_FOCUSABLE = 'a[href], button:not([disabled]), select:not([disabled]), input:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function drawerFocusables(drawer) {
    if (!drawer || typeof drawer.querySelectorAll !== 'function') return [];
    return Array.from(drawer.querySelectorAll(DRAWER_FOCUSABLE))
        .filter(element => !element.disabled && !element.hidden);
}

// Keeps Tab and Shift+Tab inside an open modal dialog (M9-11). Escape and the
// backdrop already close it; this is the missing half of the dialog pattern.
function trapDrawerFocus(event, drawer) {
    if (!event || event.key !== 'Tab') return;
    const items = drawerFocusables(drawer);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
    }
}

function toggleSettings(open) {
    const drawer = document.getElementById('settings-drawer');
    const backdrop = document.getElementById('settings-backdrop');
    const button = document.getElementById('settings-btn');
    if (!drawer || !backdrop) return;
    const wasOpen = !drawer.hidden;
    drawer.hidden = !open;
    backdrop.hidden = !open;
    if (button) button.setAttribute('aria-expanded', String(open));
    if (open) {
        loadHealth();
        loadBookmarklet();
        // Move focus into the drawer so a keyboard user lands on a control
        // instead of staying behind the backdrop.
        if (!wasOpen) {
            const first = drawerFocusables(drawer)[0];
            if (first) first.focus();
        }
    } else if (wasOpen && button) {
        // Close/Escape/backdrop all return focus to the control that opened it.
        button.focus();
    }
}

// ─── Bookmakers & markets (settings) ─────────────────────────────────────────
function initBookmakerChips() {
    const container = document.getElementById('bookie-chips');
    const wall = document.getElementById('empty-state-bookies');
    const bookieList = Object.keys(bookmakersConfig).length > 0
        ? Object.entries(bookmakersConfig)
        : Object.entries(BOOKMAKER_COLORS).map(([k]) => [k, { name: capitalize(k), color: BOOKMAKER_COLORS[k], enabled: true }]);

    activeBookmakers = new Set();
    bookieList.forEach(([id, cfg]) => { if (cfg.enabled !== false) activeBookmakers.add(id); });

    if (container) {
        container.innerHTML = '';
        bookieList.forEach(([id, cfg]) => {
            const chip = document.createElement('button');
            chip.type = 'button';
            chip.className = 'chip' + (cfg.enabled !== false ? ' active' : '');
            chip.style.setProperty('--chip-color', cfg.color || BOOKMAKER_COLORS[id] || '#888');
            chip.textContent = cfg.name || capitalize(id);
            chip.dataset.book = id;
            chip.dataset.riskProfile = cfg.risk_profile || 'unknown';
            chip.title = `${riskProfileLabel(cfg.risk_profile)} — ${cfg.limit_risk || tr("check the book's limit policy")}`;
            chip.setAttribute('aria-pressed', String(cfg.enabled !== false));
            chip.addEventListener('click', () => toggleBookmakerAPI(chip, id));
            container.appendChild(chip);
        });
    }
    if (wall) {
        wall.innerHTML = '';
        bookieList
            .filter(([, cfg]) => cfg.enabled !== false)
            .forEach(([id, cfg]) => {
                const tag = document.createElement('span');
                tag.className = 'book-tag';
                // CSSOM assignment, not a style attribute: CSP style-src does
                // not block it and the value is never parsed as HTML.
                tag.style.setProperty('--color', cfg.color || BOOKMAKER_COLORS[id] || '#888');
                tag.textContent = cfg.name || capitalize(id);
                wall.appendChild(tag);
            });
    }
}

async function toggleBookmakerAPI(chip, id) {
    try {
        const res = await apiFetch(`/api/config/toggle/${encodeURIComponent(id)}`, { method: 'POST', headers: candidateActionHeaders() });
        const data = await res.json();
        if (data.status === 'ok') {
            chip.classList.toggle('active', data.enabled);
            chip.setAttribute('aria-pressed', String(data.enabled));
            if (data.enabled) activeBookmakers.add(id); else activeBookmakers.delete(id);
            if (bookmakersConfig[id]) bookmakersConfig[id].enabled = data.enabled;
            applyFilters();
        }
    } catch (e) {
        console.warn('Toggle failed:', e);
    }
}

async function toggleExperimentalMarket(box) {
    try {
        const res = await apiFetch(`/api/config/toggle_market/${encodeURIComponent(box.value)}`, { method: 'POST', headers: candidateActionHeaders() });
        const data = await res.json();
        if (data.status === 'ok') {
            box.checked = data.enabled;
            showToast(tr(data.enabled ? 'Enabled — applies on the next scan' : 'Disabled — applies on the next scan'));
        } else {
            box.checked = !box.checked;
        }
    } catch (e) {
        box.checked = !box.checked;
    }
}

function setStakeRounding(mode) {
    stakeRounding = mode;
    try { localStorage.setItem('stakeRounding', mode); } catch (e) { /* ignore */ }
    renderSlip();
}

function recalculateAll(investment) {
    const value = parseFloat(investment);
    if (!value || value <= 0) return;
    globalInvestment = value;
    // A slip the user has not touched follows the default.
    Object.values(slipState).forEach(state => { if (!state.touched) state.investment = value; });
    // Rows and the summary quote earnings on the default stake, so they redraw too.
    applyFilters();
}

// ─── Scan ─────────────────────────────────────────────────────────────────────
async function scanNow() {
    const btn = document.getElementById('scan-btn');
    if (btn.disabled) return;
    try {
        const res = await apiFetch(`/api/scan?mode=${currentMode}`, { method: 'POST', headers: candidateActionHeaders() });
        const data = await res.json().catch(() => ({}));
        if (res.status === 429) {
            showError(data.detail || tr('Too many scans — wait a moment.'));
            return;
        }
        if (!res.ok) {
            showError(data.detail || tr('Could not start the scan: {error}', { error: `HTTP ${res.status}` }));
            return;
        }
        if (data.status === 'maintenance') {
            // A 200 "maintenance" is not a started scan: never show progress or
            // a completion message for work that did not begin.
            showError(tr('The scanner is in maintenance. Try again when it is available.'));
            return;
        }
        if (data.status === 'already_scanning') {
            btn.disabled = true;
            setScanButtonLabel('Scanning…');
            showScanProgress();
            setStatus('scanning', scanModeText(), scanModeText);
            startPolling();
            return;
        }
        btn.disabled = true;
        setScanButtonLabel('Scanning…');
        showScanProgress();
        setStatus('scanning', scanModeText(), scanModeText);
        startPolling();
    } catch (e) {
        showError(tr('Could not start the scan: {error}', { error: e.message }));
    }
}

// Replace only the label inside the scan button. Writing `btn.textContent`
// destroyed the `data-i18n` span, so a later language switch could not find it.
function setScanButtonLabel(key) {
    const btn = document.getElementById('scan-btn');
    if (!btn) return;
    const span = btn.querySelector('span[data-i18n]') || btn.querySelector('span');
    const text = tr(key);
    if (span) {
        span.dataset.i18n = key;
        span.textContent = text;
    } else {
        btn.textContent = text;
    }
}

function scanModeText() {
    return tr('Scanning {mode} matches…', { mode: tr('upcoming') });
}

let diagnosticsTimer = null;

function startPolling() {
    if (pollingInterval) return;
    statusPollFailures = 0;
    pollingInterval = setInterval(pollStatus, 2000);
}

function stopPolling() {
    if (pollingInterval) {
        clearInterval(pollingInterval);
        pollingInterval = null;
    }
}

// Stops the running countdown without touching the saved choice, so stopping
// the server does not switch auto-rescan off for the next start.
function clearAutoRescanTimer() {
    if (autoRescanTimer) {
        clearInterval(autoRescanTimer);
        autoRescanTimer = null;
    }
}

// E5: whether the server's own schedule is on, from the health payload's
// `scheduler.prematch_minutes` (0 or missing = off). Pure, so the node test
// drives it without a DOM.
function serverScheduleOn(scheduler) {
    return (Number(scheduler && scheduler.prematch_minutes) || 0) > 0;
}

function setAutoRescan(minutes) {
    const value = [0, 2, 5, 10].includes(Number(minutes)) ? Number(minutes) : 0;
    try { localStorage.setItem('autoRescanMinutes', String(value)); } catch (e) { /* ignore */ }
    desiredAutoRescanMinutes = value;
    // A fresh choice restarts the countdown at once; the health poll's
    // re-apply below never resets a running one.
    clearAutoRescanTimer();
    applyAutoRescanTimer();
}

// E5: one scheduler. While the server schedule is on, the browser-tab timer
// does not run (every open tab scanning on its own is pure duplicate work);
// the saved choice is kept and revives when the server schedule goes off.
// Re-applied on every health read, so a schedule change in either settings
// select takes effect without a reload.
function applyAutoRescanTimer() {
    const countdownEl = document.getElementById('autorescan-countdown');
    if (!desiredAutoRescanMinutes) {
        clearAutoRescanTimer();
        if (countdownEl) countdownEl.hidden = true;
        return;
    }
    if (serverScheduleOn(healthSnapshot && healthSnapshot.scheduler)) {
        clearAutoRescanTimer();
        if (countdownEl) {
            countdownEl.hidden = false;
            countdownEl.textContent = serverScheduleText(healthSnapshot.scheduler);
        }
        return;
    }
    if (!autoRescanTimer) startAutoRescanTimer(desiredAutoRescanMinutes);
}

function startAutoRescanTimer(value) {
    clearAutoRescanTimer();
    const countdownEl = document.getElementById('autorescan-countdown');
    let remaining = value * 60;
    autoRescanTimer = setInterval(() => {
        remaining -= 1;
        if (countdownEl) {
            countdownEl.hidden = false;
            const m = Math.floor(remaining / 60);
            const s = (remaining % 60).toString().padStart(2, '0');
            countdownEl.textContent = tr('next scan {minutes}:{seconds}', { minutes: m, seconds: s });
        }
        if (remaining <= 0) {
            remaining = value * 60;
            scanNow();
        }
    }, 1000);
}

// setInterval keeps firing while a slow /api/status read is still out, so one
// read at a time: overlapping answers re-ran the completion (a second toast,
// banner and results reload) or set the status back to "scanning".
let statusPollInFlight = false;

async function pollStatus() {
    if (statusPollInFlight) return;
    statusPollInFlight = true;
    try {
        const res = await apiFetch(`/api/status?mode=${currentMode}`);
        if (!res.ok) throw new Error(tr('request failed ({status})', { status: res.status }));
        const status = await res.json();
        // Polling stopped while this read was out (the scan completed, the
        // server was stopped): a late answer must change nothing.
        if (!pollingInterval) return;
        const recovered = statusPollFailures > 0;
        statusPollFailures = 0;
        if (recovered) hideError();
        updateScanProgress(status);
        if (!status.is_scanning) {
            stopPolling();
            await onScanComplete(status);
        }
    } catch (e) {
        if (!pollingInterval) return;
        statusPollFailures += 1;
        console.warn('Status poll failed:', e);
        // Warn once, but keep polling: the scan may be running behind a long
        // synchronous stage, and dropping the poll would hide its result.
        if (statusPollFailures === 5) {
            showError(tr('Could not read the server status.'));
        }
        // A genuinely dead endpoint must not leave a spinner up for ever, and
        // must not look like a completed scan.
        if (statusPollFailures >= STATUS_POLL_MAX_FAILURES) {
            statusPollFailures = 0;
            stopPolling();
            hideScanProgress();
            const btn = document.getElementById('scan-btn');
            if (btn) {
                btn.disabled = false;
                setScanButtonLabel('Scan now');
            }
            showError(tr('Could not read the server status.'));
            setStatus('done', tr('Could not read the server status.'), () => tr('Could not read the server status.'));
        }
    } finally {
        statusPollInFlight = false;
    }
}

function updateScanProgress(status) {
    const subEl = document.getElementById('scan-progress-sub');
    const doneEl = document.getElementById('scan-bookies-done');
    const barEl = document.getElementById('scan-bar');
    if (subEl) subEl.textContent = status.current_bookmaker || tr('Processing…');
    const statusText = () => status.current_bookmaker || tr('Scanning…');
    setStatus('scanning', statusText(), statusText);
    if (doneEl) {
        const progress = status.bookmaker_progress || {};
        doneEl.innerHTML = Object.entries(progress).map(([id, state]) => {
            if (state === 'skipped') return '';
            const name = escapeHtml(bookmakersConfig[id]?.name || capitalize(id));
            return `<span class="scan-bookie scan-bookie-${escapeHtml(state)}">${name}</span>`;
        }).join('');
    }
    const total = Object.values(bookmakersConfig).filter(c => c.enabled !== false).length || 4;
    const done = (status.bookmakers_done || []).length;
    if (barEl) barEl.style.setProperty('--scan-progress', String(Math.min(92, (done / total) * 85 + 5)));
}

// UX2-6: split the scan's error strings into the books that could not be
// read and everything else. Only the first line of an error is ever shown.
function scanProblemSummary(errors, bookNames) {
    const names = (bookNames || []).filter(Boolean);
    const books = [];
    const others = [];
    (errors || []).forEach(error => {
        const line = String(error || '').split('\n')[0].trim();
        if (!line) return;
        const name = names.find(candidate => line.startsWith(`${candidate}: `));
        if (name) {
            if (!books.includes(name)) books.push(name);
        } else {
            others.push(line.length > 140 ? `${line.slice(0, 140)}…` : line);
        }
    });
    return { books, others };
}

function scanProblemText(summary, totalBooks) {
    const parts = [];
    if (summary.books.length) {
        parts.push(tr('{count} of {total} books could not be read: {names}. Diagnostics → Book health shows why.',
            { count: summary.books.length, total: totalBooks, names: summary.books.join(', ') }));
    }
    if (summary.others.length) {
        parts.push(tr('Scan finished with problems: {items}', { items: summary.others.slice(0, 2).join('; ') }));
    }
    return parts.join(' ');
}

async function onScanComplete(status) {
    const barEl = document.getElementById('scan-bar');
    if (barEl) barEl.style.setProperty('--scan-progress', '100');
    hideScanProgress();
    const btn = document.getElementById('scan-btn');
    btn.disabled = false;
    setScanButtonLabel('Scan now');
    if (status.errors && status.errors.length > 0) {
        const names = Object.values(bookmakersConfig).map(book => book.name);
        const problems = scanProblemText(scanProblemSummary(status.errors, names), activeBookmakers.size);
        if (problems) showError(problems);
    }
    // Not failures: what the scan did to protect the operator (a price-guard
    // drop, a wide odds-age spread). Shown as information so the error banner
    // stays a statement about bookmakers (M8-3).
    const notes = Array.isArray(status.notes) ? status.notes : [];
    if (notes.length > 0) {
        showToast(notes.slice(0, 2).join('; '));
    }
    const completeText = () => (status.surebets_found > 0
        ? tr(status.surebets_found === 1 ? '{count} surebet found' : '{count} surebets found', { count: status.surebets_found })
        : tr('Scan complete — no surebets'));
    setStatus('done', completeText(), completeText);
    await loadResults();
    loadCandidates();
}

// ─── Results ──────────────────────────────────────────────────────────────────
// M10-1: a surebet id is a pure function of the bet, so a rescan returns the
// same id with new prices. Keep the slip state (the legs the operator already
// placed must survive), but drop a verify verdict or a link check recorded
// against the older prices or a different set of books.
function surebetLegsKey(sb) {
    return JSON.stringify((sb && sb.stakes ? sb.stakes : []).map(
        stake => [stake.bookmaker, stake.outcome_label, stake.odds],
    ));
}

function clearStaleChecks(previous, current) {
    if (!Array.isArray(previous) || !previous.length) return;
    const before = new Map(previous.map(sb => [sb.id, surebetLegsKey(sb)]));
    for (const sb of current || []) {
        const old = before.get(sb.id);
        if (old === undefined || old === surebetLegsKey(sb)) continue;
        delete verifyState[sb.id];
        delete linkCheckState[sb.id];
    }
}

async function loadResults(silent = false) {
    const token = ++resultsRequestSeq;
    try {
        const res = await apiFetch(`/api/results?mode=${currentMode}`);
        if (!res.ok) throw new Error(tr('request failed ({status})', { status: res.status }));
        const data = await res.json();
        // An older request answering late must never commit over a newer one,
        // and a payload for any other feed is not this list.
        if (token !== resultsRequestSeq) return;
        if (data.mode && data.mode !== currentMode) return;
        const previousSurebets = allSurebets;
        allSurebets = data.surebets || [];
        clearStaleChecks(previousSurebets, allSurebets);
        // `match_groups` is the count of groups the certainty gate accepted.
        resultsSnapshot = data;
        freshnessSnapshot = data.freshness || null;
        renderFreshnessBanner();
        renderFeedIntegrity();

        setText('stat-matches', data.total_matches != null ? data.total_matches.toLocaleString() : '—');
        setText('stat-groups', data.match_groups != null ? Number(data.match_groups).toLocaleString() : '—');
        setText('stat-time', data.last_scan_time ? formatAgo(parseKickoff(data.last_scan_time)) : tr('never'));

        if (selectedSurebetId && !allSurebets.some(sb => sb.id === selectedSurebetId)) {
            selectedSurebetId = null;
        }
        applyFilters();

        // Chime and notify for NEW surebets at the operator's threshold only —
        // never on page load, never twice for the same surebet across rescans.
        const signatures = new Set(allSurebets.map(surebetSignature));
        const threshold = effectiveAlertThreshold(alertThreshold, document.getElementById('filter-profit')?.value);
        const fresh = silent ? [] : newAlertableSurebets(allSurebets, knownSurebetSignatures, threshold);
        if (fresh.length) {
            playAlertSound();
            notifyNewSurebets(fresh);
        }
        knownSurebetSignatures = signatures;
    } catch (e) {
        if (token !== resultsRequestSeq) return;
        console.error('Failed to load results:', e);
        // Keep whatever list was already on screen, but make the failure visible
        // instead of letting a 401/500 look like a scan with no surebets.
        showError(tr('Failed to load results: {error}', { error: e.message }));
    }
}

// P0-4: staleness is a live state, not a value frozen at load time. Recompute
// the age from the scan timestamp each tick so a page left open crosses its TTL
// visibly instead of continuing to look current.
function currentFreshness() {
    if (!freshnessSnapshot) return null;
    const scan = freshnessSnapshot.scan_time ? parseKickoff(freshnessSnapshot.scan_time) : null;
    const age = scan ? Math.max(0, (Date.now() - scan.getTime()) / 1000) : null;
    const ttl = Number(freshnessSnapshot.ttl_sec) || 0;
    const stale = Boolean(freshnessSnapshot.stale) || age == null || (ttl > 0 && age > ttl);
    return { ...freshnessSnapshot, age_sec: age, stale };
}

function staleFeed() {
    return Boolean(currentFreshness()?.stale);
}

function freshnessAgeText(seconds) {
    if (seconds == null) return tr('unknown age');
    if (seconds < 60) return tr('{count}s', { count: Math.round(seconds) });
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return tr('{minutes}m {seconds}s', { minutes, seconds: Math.round(seconds % 60) });
    const hours = Math.floor(minutes / 60);
    return tr('{hours}h {minutes}m', { hours, minutes: minutes % 60 });
}

function renderFreshnessBanner() {
    const banner = document.getElementById('freshness-banner');
    if (!banner) return;
    const fresh = currentFreshness();
    const stale = Boolean(fresh?.stale);
    document.body.classList.toggle('feed-stale', stale);
    const signature = [
        stale,
        fresh?.mode,
        fresh?.state,
        fresh?.ttl_sec,
        fresh?.age_sec == null ? null : Math.floor(fresh.age_sec / 10),
        (fresh?.stale_books || []).join(','),
        allSurebets.length === 0,
    ].join('|');
    if (signature === freshnessBannerSignature) return;
    freshnessBannerSignature = signature;
    banner.hidden = !stale;
    if (!stale) { banner.innerHTML = ''; return; }

    const mode = tr('prematch');
    const ttl = fresh.ttl_sec;
    const books = (fresh.stale_books || []).map(b => bookName(b));
    const booksText = books.length
        ? tr(' Stale book(s): {books}.', { books: books.map(escapeHtml).join(', ') })
        : '';
    // Before the first scan with nothing listed there is no price to warn about,
    // and the empty state already offers the scan. A calm notice, not an alarm;
    // as soon as any row is on screen the full stale warning returns.
    const quiet = fresh.state === 'never_scanned' && allSurebets.length === 0;
    banner.classList.toggle('freshness-banner-quiet', quiet);
    if (quiet) {
        banner.innerHTML = `<strong>${escapeHtml(tr('No completed {mode} scan.', { mode }))}</strong> ${escapeHtml(tr('Nothing on this screen is a current price.'))}`;
        return;
    }
    let message;
    if (fresh.state === 'never_scanned') {
        message = `<strong>${escapeHtml(tr('No completed {mode} scan.', { mode }))}</strong> ${escapeHtml(tr('Nothing on this screen is a current price.'))}`;
    } else if (fresh.state === 'book_older_than_ttl') {
        message = `<strong>${escapeHtml(tr('Historical {mode} data.', { mode }))}</strong> ${escapeHtml(tr('At least one book is older than the {ttl}s freshness budget.', { ttl }))}${booksText}`;
    } else {
        message = `<strong>${escapeHtml(tr('Historical {mode} data.', { mode }))}</strong> ${escapeHtml(tr('The last scan is {age} old; the budget is {ttl}s.', { age: freshnessAgeText(fresh.age_sec), ttl }))}${booksText}`;
    }
    banner.innerHTML = `${message} ${escapeHtml(tr('These odds are not current — re-check a slip or run a new scan.'))}
        <button type="button" class="btn btn-primary btn-small" data-action="scan-now">${escapeHtml(tr('Scan now'))}</button>`;
}

// P0-7: only unhealthy books are shown here. A healthy feed needs no badge,
// and a quarantined one must say which book is out and why it is not priced.
function renderFeedIntegrity() {
    const strip = document.getElementById('feed-integrity');
    if (!strip) return;
    const payload = resultsSnapshot?.feed_integrity || {};
    const books = Object.values(payload.books || {});
    const unhealthy = books.filter(book => book.state && book.state !== 'healthy');
    const frozen = Number(payload.stale_prices?.count || 0);
    strip.hidden = unhealthy.length === 0 && frozen === 0;
    markQuarantinedChips();
    if (!unhealthy.length && frozen === 0) { strip.innerHTML = ''; return; }
    const recoveryScans = Number(payload.recovery_scans || 3);
    // SR12-10: quarantined books first, so the books that are out of pricing
    // are the first thing the strip says.
    unhealthy.sort((a, b) => (a.state === 'quarantined' ? 0 : 1) - (b.state === 'quarantined' ? 0 : 1));
    const badges = unhealthy.map(book => {
        const state = book.state === 'quarantined' ? 'quarantined' : 'degraded';
        const reasons = (book.reasons || []).map(reason => feedReasonLabel(reason));
        const reasonText = reasons.join(', ') || book.reason || tr('unhealthy');
        const label = book.name || bookName(book.bookmaker);
        const recovering = state === 'quarantined' && (book.reasons || [])[0] === 'recovering';
        const streak = recovering
            ? ` (${Number(book.consecutive_healthy_scans || 0)}/${recoveryScans})`
            : '';
        const lift = recovering
            ? ` <button type="button" class="feed-lift-btn" data-action="lift-recovery" data-book="${escapeHtml(book.bookmaker)}" data-name="${escapeHtml(label)}">${escapeHtml(tr('Lift recovery'))}</button>`
            : '';
        return `<span class="feed-integrity-badge" data-state="${escapeHtml(state)}" title="${escapeHtml(book.reason || reasonText)}">`
            + (state === 'quarantined' ? '<span class="feed-out-mark" aria-hidden="true">⛔</span> ' : '')
            + `<b>${escapeHtml(label)}</b> ${escapeHtml(tr(state))} — ${escapeHtml(reasonText)}${streak}`
            + (state === 'quarantined' ? ` · <strong>${escapeHtml(tr('not priced'))}</strong>` : '')
            + lift
            + '</span>';
    }).join('');
    // N0-2: a frozen price is refused, not quarantined; say so without
    // pretending the whole book is out.
    const frozenBadge = frozen
        ? `<span class="feed-integrity-badge" data-state="degraded" title="${escapeHtml(tr('A price unchanged while peers moved, or older than the book update budget, is refused for this scan.'))}">`
            + `<b>${escapeHtml(tr('price frozen'))}</b> ${frozen} ${escapeHtml(tr(frozen === 1 ? 'row refused' : 'rows refused'))}`
            + '</span>'
        : '';
    const outCount = unhealthy.filter(book => book.state === 'quarantined').length;
    strip.dataset.quarantined = String(outCount);
    const title = outCount
        ? tr('Feed integrity — {count} not priced', { count: outCount })
        : tr('Feed integrity');
    strip.innerHTML = `<span class="feed-integrity-title">${escapeHtml(title)}</span>${badges}${frozenBadge}`;
}

// SR12-10: the Settings bookmaker chips carry the same "quarantined" mark.
function markQuarantinedChips() {
    const books = resultsSnapshot?.feed_integrity?.books || {};
    document.querySelectorAll('#bookie-chips .chip[data-book]').forEach(chip => {
        const out = books[chip.dataset.book]?.state === 'quarantined';
        chip.classList.toggle('quarantined', out);
        chip.dataset.quarantinedLabel = out ? tr('Quarantined') : '';
    });
}

// SR12-10: end a recovering book's three-scan streak by hand. The server
// refuses a book with a current fault; the change applies from the next scan.
async function liftRecovery(book, name) {
    if (!window.confirm(tr('Lift the recovery for {book}? It is priced again from the next scan; a fault in that scan quarantines it again.', { book: name }))) return;
    try {
        const res = await apiFetch(`/api/feed-integrity/${encodeURIComponent(currentMode)}/${encodeURIComponent(book)}/lift`, { method: 'POST', headers: candidateActionHeaders() });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || tr('HTTP {status}', { status: res.status }));
        const books = resultsSnapshot?.feed_integrity?.books;
        if (books && data.entry) books[book] = data.entry;
        renderFeedIntegrity();
        showToast(tr('Recovery lifted for {book}; it is priced from the next scan.', { book: name }));
    } catch (e) {
        showError(tr('Could not lift the recovery: {error}', { error: e.message }));
    }
}

// UX2-5: surebets at or above the threshold that the page has not seen yet.
function newAlertableSurebets(surebets, known, threshold) {
    return (surebets || [])
        .filter(sb => sb.profit_percent >= threshold && !known.has(surebetSignature(sb)))
        .sort((a, b) => b.profit_percent - a.profit_percent);
}

// UX2-5: what one notification says. Plain text only; the browser shows it as is.
function surebetAlertText(sb) {
    const teams = `${formatTeamName(sb.home_team)} – ${formatTeamName(sb.away_team)}`;
    const books = [...new Set((sb.stakes || []).map(s => bookName(s.bookmaker)))].join(', ');
    return {
        title: tr('{profit}% · {teams}', { profit: sb.profit_percent.toFixed(2), teams }),
        body: tr('{market} · {books}', { market: marketLabel(sb.market_type), books }),
        tag: `bh-arb-${sb.id}`,
    };
}

// UX2-5: at most three notifications per result load, best first. Only once
// the operator granted the permission through "Enable browser alerts"; this
// never asks for it.
async function notifyNewSurebets(list) {
    if (!('Notification' in window) || Notification.permission !== 'granted') return;
    try {
        const registration = navigator.serviceWorker ? await navigator.serviceWorker.ready : null;
        for (const sb of list.slice(0, 3)) {
            const { title, body, tag } = surebetAlertText(sb);
            // D3: the click opens this surebet (sw.js reads `data.url`).
            const url = surebetHash(sb.id);
            if (registration) {
                await registration.showNotification(title, {
                    body,
                    tag,
                    data: { url },
                    icon: '/icons/icon-192.png',
                    badge: '/icons/icon-192.png',
                });
            } else {
                const notice = new Notification(title, { body, tag, icon: '/icons/icon-192.png' });
                notice.addEventListener('click', () => {
                    window.focus();
                    notice.close();
                    openSurebetFromHash(url);
                });
            }
        }
    } catch (error) {
        // The chime already played; a refused display is not fatal.
        console.warn('Notification display failed:', error);
    }
}

function surebetSignature(sb) {
    const stakes = sb.stakes
        .map(s => `${s.bookmaker}:${s.outcome_label}:${s.odds}`)
        .sort()
        .join('|');
    return `${sb.home_team}|${sb.away_team}|${sb.market_type}|${stakes}`;
}

function footballSurebets() {
    return allSurebets.filter(sb => (sb.sport || 'football') === 'football');
}

function applyFilters() {
    const marketFilter = document.getElementById('filter-market').value;
    const profitInput = document.getElementById('filter-profit').value;
    const minProfit = profitInput !== '' ? parseFloat(profitInput) : 0;
    const searchTerm = document.getElementById('filter-search').value.trim().toLowerCase();
    const sortMode = document.getElementById('filter-sort').value;
    const windowHours = Number(document.getElementById('filter-window').value);
    const nowMs = Date.now();

    filteredSurebets = allSurebets.filter(sb => {
        // Football is the only sport priced; anything else in a cached
        // payload is not shown.
        if ((sb.sport || 'football') !== 'football') return false;
        if (marketFilter && sb.market_type !== marketFilter) return false;
        if (sb.profit_percent < minProfit) return false;
        if (!withinKickoffWindow(sb.kickoff ? parseKickoff(sb.kickoff).getTime() : NaN, nowMs, windowHours)) return false;
        // Every leg's bookmaker has to be one you have turned on.
        if (!sb.stakes.every(s => activeBookmakers.has(s.bookmaker))) return false;
        if (usesHiddenBook(sb, hiddenBooks)) return false;
        if (hiddenSurebets[sb.id]) return false;
        if (searchTerm) {
            const listed = Object.values(sb.listings || {}).map(l => `${l.home} ${l.away} ${l.league}`).join(' ');
            const haystack = `${sb.home_team} ${sb.away_team} ${sb.league || ''} ${listed}`.toLowerCase();
            if (!haystack.includes(searchTerm)) return false;
        }
        return true;
    });

    filteredSurebets.sort((a, b) => {
        if (sortMode === 'kickoff') {
            const ta = a.kickoff ? parseKickoff(a.kickoff).getTime() : Number.MAX_SAFE_INTEGER;
            const tb = b.kickoff ? parseKickoff(b.kickoff).getTime() : Number.MAX_SAFE_INTEGER;
            return ta - tb;
        }
        if (sortMode === 'newest') {
            // M12-1: first seen, newest first; a surebet with no recorded first
            // time (an old cache) goes last, ties broken by profit.
            const firstSeenMs = sb => {
                const parsed = sb.first_seen_at ? parseKickoff(sb.first_seen_at) : null;
                return parsed ? parsed.getTime() : Number.NEGATIVE_INFINITY;
            };
            return firstSeenMs(b) - firstSeenMs(a) || b.profit_percent - a.profit_percent;
        }
        if (sortMode === 'league') return (a.league || '').localeCompare(b.league || '');
        return b.profit_percent - a.profit_percent;
    });

    renderSurebets(filteredSurebets);
    renderHiddenNote(hiddenByFilters(footballSurebets().length, filteredSurebets.length), filteredSurebets.length);
}

// UX2-2: how many football surebets the operator's filters leave out (SR9-4:
// a filter never hides silently).
function hiddenByFilters(total, shown) {
    return Math.max(0, total - shown);
}

// When every row is hidden the no-results panel already says why, so the line
// shows only while something is still listed.
function renderHiddenNote(hidden, shown) {
    const note = document.getElementById('filter-hidden-note');
    if (!note) return;
    if (hidden > 0 && shown > 0) {
        note.innerHTML = `${escapeHtml(tr('{count} more hidden by your filters', { count: hidden }))} · `
            + `<button type="button" class="link-btn" data-action="reset-filters">${escapeHtml(tr('Show all'))}</button>`;
        note.hidden = false;
    } else {
        note.textContent = '';
        note.hidden = true;
    }
}

function resetFilters() {
    document.getElementById('filter-market').value = '';
    document.getElementById('filter-profit').value = '0';
    document.getElementById('filter-search').value = '';
    document.getElementById('filter-sort').value = 'profit';
    document.getElementById('filter-window').value = '0';
    hiddenBooks.clear();
    hiddenSurebets = {};
    applyFilters();
    savePrefs();
}

// One chip per market the scan found, with its count; the active one is kept
// even when it has none, so a filter can always be switched off.
function renderMarketChips() {
    const wrap = document.getElementById('market-chips');
    const active = document.getElementById('filter-market').value;
    if (!wrap) return;
    const pool = footballSurebets();
    const counts = {};
    pool.forEach(sb => { counts[sb.market_type] = (counts[sb.market_type] || 0) + 1; });
    const markets = Object.keys(MARKET_LABELS).filter(m => counts[m] || m === active);
    wrap.hidden = pool.length === 0;
    wrap.innerHTML = [['', tr('All'), pool.length], ...markets.map(m => [m, marketLabel(m), counts[m] || 0])]
        .map(([value, label, count]) => `<button type="button" class="mchip${value === active ? ' active' : ''}" aria-pressed="${value === active}" data-action="set-market-filter" data-market="${escapeHtml(value)}">${escapeHtml(label)} <b>${count}</b></button>`)
        .join('');
}

// UX2-3: how many of these surebets have a leg at each book.
function bookChipCounts(surebets) {
    const counts = {};
    (surebets || []).forEach(sb => {
        new Set((sb.stakes || []).map(s => s.bookmaker)).forEach(book => {
            counts[book] = (counts[book] || 0) + 1;
        });
    });
    return counts;
}

// UX2-3: does this surebet need a book the operator chose not to see?
function usesHiddenBook(sb, hidden) {
    return (sb.stakes || []).some(s => hidden.has(s.bookmaker));
}

// UX2-8: until when a surebet stays hidden — a day past kickoff, or a week
// when the kickoff is unknown.
function hiddenUntil(kickoffMs, nowMs) {
    return Number.isFinite(kickoffMs) ? kickoffMs + 86400000 : nowMs + 7 * 86400000;
}

// UX2-8: drop the entries whose time has passed.
function pruneHidden(hidden, nowMs) {
    const out = {};
    Object.entries(hidden || {}).forEach(([id, until]) => {
        if (Number(until) > nowMs) out[id] = Number(until);
    });
    return out;
}

// UX2-8: put this one surebet aside (its id only; another market on the same
// match stays). Never while a leg is placed: that bet is in progress.
function hideSurebet(id) {
    const sb = allSurebets.find(s => s.id === id);
    if (!sb) return;
    if (Object.keys(slipFor(sb).placed || {}).length > 0) {
        showToast(tr('Undo the placed legs first — a bet in progress cannot be hidden.'));
        return;
    }
    const kickoff = sb.kickoff ? parseKickoff(sb.kickoff) : null;
    hiddenSurebets[id] = hiddenUntil(kickoff ? kickoff.getTime() : NaN, Date.now());
    savePrefs();
    closeSlip();
    applyFilters();
    showToast(tr('Hidden. "Show all" under the list brings it back.'));
}

// One chip per book a football surebet needs, plus every hidden book, so a
// hidden book can always be shown again. A hidden chip keeps its pool count:
// the operator sees what the choice costs.
function renderBookChips() {
    const wrap = document.getElementById('book-chips');
    if (!wrap) return;
    const pool = footballSurebets();
    const counts = bookChipCounts(pool);
    const ids = [...new Set([...Object.keys(counts), ...hiddenBooks])]
        .sort((a, b) => bookName(a).localeCompare(bookName(b)));
    wrap.hidden = pool.length === 0 && hiddenBooks.size === 0;
    wrap.innerHTML = ids.map(id => {
        const shown = !hiddenBooks.has(id);
        const title = tr(shown ? 'Click to hide surebets that need {book}' : 'Click to show surebets that need {book}', { book: bookName(id) });
        return `<button type="button" class="mchip${shown ? ' active' : ''}" aria-pressed="${shown}" data-action="toggle-book-filter" data-book="${escapeHtml(id)}" title="${escapeHtml(title)}">${escapeHtml(bookName(id))} <b>${counts[id] || 0}</b></button>`;
    }).join('');
}

// A view choice only: never calls the server, so the book is still scanned.
function toggleBookFilter(id) {
    if (!id) return;
    if (hiddenBooks.has(id)) hiddenBooks.delete(id);
    else hiddenBooks.add(id);
    applyFilters();
    savePrefs();
}

function setMarketFilter(market) {
    document.getElementById('filter-market').value = market;
    applyFilters();
    savePrefs();
}

function renderKpis(surebets) {
    const pool = footballSurebets();
    const best = surebets.reduce((top, sb) => (!top || sb.profit_percent > top.profit_percent ? sb : top), null);
    const hero = document.querySelector('.kpi-hero');
    if (hero) hero.toggleAttribute('data-empty', !best);
    setText('kpi-best', best ? `${best.profit_percent.toFixed(2)}%` : '—');
    setText('kpi-best-sub', best
        ? tr('+{profit} KM on {stake} KM · {team}', { profit: money(globalInvestment * best.profit_percent / 100), stake: globalInvestment, team: formatTeamName(best.home_team) })
        : tr('no surebet yet'));
    setText('kpi-count', surebets.length);
    setText('kpi-count-sub', pool.length > surebets.length
        ? tr('of {found} found · {filtered} filtered out', { found: pool.length, filtered: pool.length - surebets.length })
        : tr('above your minimum'));

    const metrics = resultsSnapshot?.opportunity_metrics || {};
    const boards = Number(metrics.boards) || 0;
    const crossingRate = Number(metrics.crossing_rate_percent);
    setText('kpi-crossing', boards > 0 && Number.isFinite(crossingRate)
        ? `${crossingRate.toFixed(2)}%`
        : '—');
    setText('kpi-crossing-sub', boards > 0
        ? tr('{crossed} of {boards} boards · {actionable} actionable', { crossed: Number(metrics.crossed) || 0, boards, actionable: Number(metrics.actionable) || 0 })
        : tr(ZERO_RESULT_LABELS[metrics.zero_result_reason] || 'no boards priced'));
    const lifetime = lifetimeSummary(metrics.lifetime);
    setText('kpi-lifetime', lifetime ? lifetime.value : '—');
    setText('kpi-lifetime-sub', lifetime ? lifetime.sub : tr('no lifetime yet'));
    renderScanTiming();
}

// D9: how long price crossings stay open (P0-6's bounded lifetime store,
// served as `opportunity_metrics.lifetime`). Measured between scans, so a
// crossing seen by one scan only counts 0s; never shown without its sample count.
function lifetimeSummary(lifetime) {
    const samples = Number(lifetime && lifetime.samples) || 0;
    if (!samples || lifetime.p50_sec == null || !Number.isFinite(Number(lifetime.p50_sec))) return null;
    const p90 = lifetime.p90_sec == null ? NaN : Number(lifetime.p90_sec);
    return {
        value: freshnessAgeText(Number(lifetime.p50_sec)),
        sub: tr('median · p90 {p90} · {samples} tracked', {
            p90: Number.isFinite(p90) ? freshnessAgeText(p90) : '—',
            samples,
        }),
    };
}

// D9: seconds until the oldest price behind this list crosses the freshness
// budget (the TTL that turns the list historical). The oldest of the scan time
// and every book's oldest fetch counts, so the countdown never outlives a book.
// null = no current price to count down.
function pricesValidSeconds(freshness, nowMs) {
    if (!freshness || freshness.stale) return null;
    const ttl = Number(freshness.ttl_sec) || 0;
    if (ttl <= 0) return null;
    const stamps = [freshness.scan_time, ...Object.values(freshness.per_book || {}).map(book => book && book.oldest_fetched_at)]
        .filter(Boolean)
        .map(parseKickoff)
        .filter(Boolean)
        .map(dt => dt.getTime());
    if (!stamps.length) return null;
    return Math.max(0, Math.floor(ttl - (nowMs - Math.min(...stamps)) / 1000));
}

function countdownText(seconds) {
    const whole = Math.max(0, Math.floor(seconds));
    return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
}

// D9: an estimate of the server schedule's next scan: the last scan plus the
// interval. A manual scan does not move the server's timer and a far slate can
// stretch the wait, so the page says "~" and the KPI title says why.
function nextScheduledScanMs(lastScanIso, minutes) {
    const every = Number(minutes) || 0;
    const last = lastScanIso ? parseKickoff(lastScanIso) : null;
    if (every <= 0 || !last) return null;
    return last.getTime() + every * 60000;
}

function scanTimingText(validSeconds, stale, nextScanMs, nowMs) {
    const parts = [];
    if (validSeconds != null && validSeconds > 0) parts.push(tr('prices valid for {time}', { time: countdownText(validSeconds) }));
    else if (stale || validSeconds === 0) parts.push(tr('prices historical'));
    if (nextScanMs != null) {
        parts.push(nextScanMs > nowMs
            ? tr('next server scan ~{time}', { time: new Date(nextScanMs).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) })
            : tr('next server scan due'));
    }
    return parts.length ? parts.join(' · ') : tr('upcoming matches');
}

// Ticks once a second (tickAges), so the countdown moves on its own.
function renderScanTiming() {
    const nowMs = Date.now();
    const fresh = resultsSnapshot ? currentFreshness() : null;
    const next = nextScheduledScanMs(resultsSnapshot?.last_scan_time, healthSnapshot?.scheduler?.prematch_minutes);
    setText('kpi-mode-sub', scanTimingText(pricesValidSeconds(fresh, nowMs), Boolean(fresh?.stale), next, nowMs));
}

// D6: display-only grouping of the surebet list by match. The identity is the
// payload's own `event_key` (N0-4: a Betradar id, or canonical teams + league
// + kickoff minute); an old payload without one falls back to the served
// teams + kickoff, and a surebet with neither never merges with anything.
function surebetMatchKey(sb) {
    if (!sb) return '';
    const eventKey = String(sb.event_key || '').trim();
    if (eventKey) return `event:${eventKey}`;
    const kickoff = String(sb.kickoff || '').trim();
    if (!kickoff || !sb.home_team || !sb.away_team) return `id:${String(sb.id || '')}`;
    const norm = value => String(value || '').trim().toLowerCase();
    return `teams:${norm(sb.sport || 'football')}|${norm(sb.home_team)}|${norm(sb.away_team)}|${kickoff}`;
}

// D6: cluster the already filtered+sorted rows by match. Stable by first
// appearance: a group's slot is where its first row was in the active sort,
// rows keep that sort inside the group, and every surebet appears exactly
// once — grouping hides and reorders nothing beyond keeping a match's rows
// together. Pure: the input list and its objects are not mutated.
function groupSurebetsByMatch(surebets) {
    const groups = [];
    const byKey = new Map();
    (Array.isArray(surebets) ? surebets : []).forEach((sb, index) => {
        const key = surebetMatchKey(sb);
        const lookup = key && !key.startsWith('id:') ? key : `none:${index}`;
        let group = byKey.get(lookup);
        if (!group) {
            group = { key, items: [] };
            byKey.set(lookup, group);
            groups.push(group);
        }
        group.items.push(sb);
    });
    return groups;
}

// D6: one mispricing used by several surebets of the same match (the same
// book, pick, line and price on both sides of a 1X2 / double-chance pair).
// Scoped to the match: the same price on another match is a coincidence, not
// the same leg. The market is deliberately not part of the key — sharing
// across markets is the point. Pure, like groupSurebetsByMatch.
function sharedLegIndex(surebets) {
    const byLeg = new Map();
    (Array.isArray(surebets) ? surebets : []).forEach((sb, index) => {
        const matchKey = surebetMatchKey(sb);
        const scope = matchKey && !matchKey.startsWith('id:') ? matchKey : `none:${index}`;
        (sb.stakes || []).forEach(stake => {
            const legKey = [scope, stake.bookmaker, stake.outcome_label,
                stake.line || '', stake.settlement || '', stake.period || '', stake.odds].join('|');
            let entry = byLeg.get(legKey);
            if (!entry) {
                entry = {
                    key: legKey, matchKey, bookmaker: stake.bookmaker,
                    outcome_label: stake.outcome_label, odds: stake.odds, ids: [],
                };
                byLeg.set(legKey, entry);
            }
            if (!entry.ids.includes(sb.id)) entry.ids.push(sb.id);
        });
    });
    return [...byLeg.values()].filter(entry => entry.ids.length > 1);
}

// D6: the header above a match's rows: the match, how many surebets stand on
// it, and each shared leg with the ways it can be used ("same leg SportPlus 2
// @ 2.30: 1X2 5.21% or DC 4.05%"). Display only.
function buildSurebetGroupHeader(group, sharedLegs) {
    const first = group.items[0];
    const header = document.createElement('div');
    header.className = 'sb-group-header';
    header.setAttribute('role', 'group');
    const kickoff = parseKickoff(first.kickoff);
    const when = kickoff ? formatKickoff(kickoff) : '';
    const sharedHtml = (sharedLegs || [])
        .filter(entry => entry.matchKey === group.key)
        .map(entry => {
            const ways = entry.ids
                .map(id => group.items.find(item => item.id === id))
                .filter(Boolean)
                .map(sb => `${marketLabel(sb.market_type)} ${Number(sb.profit_percent).toFixed(2)}%`)
                .join(` ${tr('or')} `);
            const text = tr('same leg {book} {pick} @ {odds}: {ways}', {
                book: escapeHtml(bookName(entry.bookmaker)),
                pick: escapeHtml(entry.outcome_label),
                odds: Number(entry.odds).toFixed(2),
                ways: escapeHtml(ways),
            });
            return `<span class="sb-group-shared">${text}</span>`;
        }).join('');
    header.innerHTML = `<span class="sb-group-teams">${escapeHtml(formatTeamName(first.home_team))} – ${escapeHtml(formatTeamName(first.away_team))}</span>`
        + (when ? `<span class="sb-group-when">${escapeHtml(when)}</span>` : '')
        + `<span class="sb-group-count">${escapeHtml(tr('{count} surebets on this match', { count: group.items.length }))}</span>`
        + sharedHtml;
    return header;
}

function renderSurebets(surebets) {
    const grid = document.getElementById('results-grid');
    setText('surebets-count', surebets.length);
    renderKpis(surebets);
    renderMarketChips();
    renderBookChips();
    grid.innerHTML = '';
    const hint = document.getElementById('list-hint');
    if (hint) hint.hidden = surebets.length < 2;

    // Anything the list cannot show is handed to the diagnostic, which decides
    // which panel is up and what it says. It is never told "show the empty
    // state" — only "there is nothing to show".
    if (allSurebets.length === 0 || surebets.length === 0) {
        grid.hidden = true;
        renderNearMisses();
        renderNoSurebetState();
        if (selectedSurebetId || document.body.classList.contains('slip-open')) closeSlip();
        else renderSlip();
        return;
    }
    grid.hidden = false;
    document.getElementById('empty-state').hidden = true;
    document.getElementById('no-results').hidden = true;

    // D6: cluster by match under a header where a match has several surebets.
    // Presentation only: every surebet is appended exactly once below.
    const shared = sharedLegIndex(surebets);
    groupSurebetsByMatch(surebets).forEach(group => {
        if (group.items.length > 1) grid.appendChild(buildSurebetGroupHeader(group, shared));
        group.items.forEach(sb => grid.appendChild(buildSurebetRow(sb)));
    });
    const selectionVisible = selectedSurebetId && surebets.some(sb => sb.id === selectedSurebetId);
    if (!selectionVisible) {
        // The selected row was filtered out or replaced by a new scan. Close the
        // slip: on a phone `slip-open` hides the list behind a dead placeholder.
        if (selectedSurebetId || document.body.classList.contains('slip-open')) closeSlip();
        // Open the best one straight away on a wide screen; on a phone the list
        // comes first and a tap opens the slip. A pure repaint (language change)
        // never counts as opening a slip.
        if (allowAutoSelect && window.matchMedia('(min-width: 900px)').matches) selectSurebet(surebets[0].id);
        else renderSlip();
    } else {
        markSelectedRow();
        renderSlip();
    }
    renderNearMisses();
}

// M10-14: the boards that just missed (M10-12). Display-only and inert: no
// link, no button, no slip, and never counted as a surebet.
function nearMissRowHtml(row) {
    const home = escapeHtml(formatTeamName(row.home_team));
    const away = escapeHtml(formatTeamName(row.away_team));
    const line = row.line ? ` ${escapeHtml(row.line)}` : '';
    const market = `${escapeHtml(marketLabel(row.market_type))}${line}`;
    const kickoff = parseKickoff(row.kickoff);
    const when = kickoff ? ` · ${escapeHtml(formatKickoff(kickoff))}` : '';
    const books = escapeHtml((row.bookmakers || []).map(bookName).join(', '));
    const percent = ((Number(row.margin) - 1) * 100).toFixed(2);
    return `<li>${home} – ${away} · ${market}${when} · ${books} · ${escapeHtml(tr('{percent}% short', { percent }))}</li>`;
}

function renderNearMisses() {
    const box = document.getElementById('near-misses');
    const list = document.getElementById('near-misses-list');
    const summary = document.getElementById('near-misses-summary');
    if (!box || !list || !summary) return;
    const rows = resultsSnapshot?.near_misses || [];
    if (!rows.length) {
        box.hidden = true;
        box.open = false;
        summary.textContent = '';
        list.innerHTML = '';
        return;
    }
    box.hidden = false;
    summary.textContent = tr('{count} near misses (not surebets)', { count: rows.length });
    list.innerHTML = rows.map(nearMissRowHtml).join('');
}

// SR9-4: which legs can actually reach the fixture from their link. A leg
// reaches it only with a ticket-filled or match-page destination that carries a
// URL; search/competition fallbacks do not, and a missing destination is not a
// claim. This is display only — it never changes what is priced or shown.
function legReachesMatch(leg) {
    const destination = leg && leg.destination;
    if (!destination || !destination.url) return false;
    return destination.kind === 'ticket_filled' || destination.kind === 'match_page';
}

// D8: when this leg's price was read, as { ms, source }. A re-check that read
// the same book's price for this pick dates it from when the re-check was
// sent (the earliest it can be from); otherwise it is the scan's
// `fetched_at`. No timestamp → null: the age is unknown, never assumed fresh.
function legPriceReadAt(leg, check) {
    const drift = check && (check.state === 'ok' || check.state === 'gone') && check.data && check.data.drift
        ? check.data.drift[leg.outcome_label]
        : null;
    const sentAt = check && check.sentAt instanceof Date ? check.sentAt.getTime() : NaN;
    if (drift && drift.new_odds != null && drift.new_bookmaker === leg.bookmaker && Number.isFinite(sentAt)) {
        return { ms: sentAt, source: 'recheck' };
    }
    const parsed = leg && leg.fetched_at ? parseKickoff(leg.fetched_at) : null;
    return parsed ? { ms: parsed.getTime(), source: 'scan' } : null;
}

// D8: the oldest scan read time among the legs; any leg without one makes the
// card's age unknown rather than younger than it is.
function oldestLegReadMs(stakes) {
    const times = (stakes || []).map(stake => legPriceReadAt(stake, null));
    if (!times.length || times.some(read => !read)) return null;
    return Math.min(...times.map(read => read.ms));
}

// D8: the leg's price age in the slip; older than the freshness budget is marked.
function legAgeHtml(read, ttlSec, nowMs) {
    if (!read) return `<span class="leg-age leg-age-old">${escapeHtml(tr('read time unknown'))}</span>`;
    const ttl = Number(ttlSec) || 0;
    const old = ttl > 0 && (nowMs - read.ms) / 1000 > ttl;
    const ago = `<span data-ago="${read.ms}">${formatAgo(new Date(read.ms))}</span>`;
    const text = read.source === 'recheck' ? 'read {ago} (re-check)' : 'read {ago} (scan)';
    return `<span class="leg-age${old ? ' leg-age-old' : ''}" title="${escapeHtml(new Date(read.ms).toLocaleString())}">${trWithMarkup(text, { ago })}</span>`;
}

// B1: when the book itself last changed this leg's price (MaxBet's
// `updateDate`). Information only: a prematch price can stand unchanged for
// hours and still be on offer, so it is never marked old or refused.
function legChangedHtml(leg) {
    const parsed = leg && leg.price_changed_at ? parseKickoff(leg.price_changed_at) : null;
    if (!parsed) return '';
    const ms = parsed.getTime();
    const ago = `<span data-ago="${ms}">${formatAgo(parsed)}</span>`;
    return `<span class="leg-age leg-changed" title="${escapeHtml(parsed.toLocaleString())}">${trWithMarkup('price last changed {ago}', { ago })}</span>`;
}

// D5: warn when a leg's price stands far above the other books' de-vigged
// consensus — the shape of a book error the book may void. Display only:
// 1.5x the consensus fair odds is far beyond ordinary book-to-book spread
// (a few percent on the same outcome) yet catches gross errors such as the
// 4.10 against a ≈2.30 market that prompted this. A low price never warns.
function legConsensusHtml(leg) {
    const consensus = leg && Number(leg.consensus_odds) > 0 ? Number(leg.consensus_odds) : null;
    const odds = leg && Number(leg.odds) > 0 ? Number(leg.odds) : null;
    if (!consensus || !odds || odds < 1.5 * consensus) return '';
    return ` <span class="leg-drift leg-drift-bad">${escapeHtml(tr('market ≈ {odds}: likely error', { odds: consensus.toFixed(2) }))}</span>`;
}

function reachSummary(sb) {
    const stakes = sb && Array.isArray(sb.stakes) ? sb.stakes : [];
    const opened = stakes.filter(legReachesMatch).length;
    return { opened, legs: stakes.length, all: stakes.length > 0 && opened === stakes.length };
}

function buildSurebetRow(sb) {
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'sb-row';
    row.dataset.id = sb.id;
    // An option needs an id so the listbox can name it in aria-activedescendant.
    row.id = surebetRowId(sb.id);
    row.setAttribute('role', 'option');
    row.setAttribute('aria-selected', 'false');
    row.dataset.tier = profitTier(sb.profit_percent);
    const kickoff = parseKickoff(sb.kickoff);
    const when = kickoff ? formatKickoff(kickoff) : '';
    // UX1-6: the window to place all legs is closing, and a kickoff that has
    // already passed makes a prematch price closed or a live one.
    const minutesAway = kickoff ? (kickoff.getTime() - Date.now()) / 60000 : null;
    const phase = kickoffPhase(kickoff ? kickoff.getTime() : NaN, Date.now());
    const whenClass = phase === 'started' ? ' started'
        : (phase === 'closing' || phase === 'soon') ? ' soon' : '';
    const whenText = phase === 'started' ? tr('started')
        : whenClass === ' soon' ? tr('in {minutes} min', { minutes: Math.max(1, Math.round(minutesAway)) })
            : when;
    const seen = firstSeenInfo(sb.first_seen_at, sb.found_at);
    const legs = placementOrder(sb.stakes).map(s => {
        const reaches = legReachesMatch(s);
        const read = legPriceReadAt(s, null);
        const readText = read ? tr('read {ago} (scan)', { ago: formatAgo(new Date(read.ms)) }) : tr('read time unknown');
        const pillTitle = `${tr('{book}: {pick} at {odds}', { book: bookName(s.bookmaker), pick: outcomeDescription(s.outcome_label, sb.market_type), odds: s.odds.toFixed(2) })} · ${readText}${reaches ? '' : ` — ${tr('no per-match link')}`}`;
        return `
        <span class="leg-pill${reaches ? '' : ' leg-pill-generic'}" data-reach="${reaches ? 'yes' : 'no'}" title="${escapeHtml(pillTitle)}">
            <span class="book-dot" data-book-color="${escapeHtml(s.bookmaker)}">${escapeHtml(bookShort(s.bookmaker))}</span>
            <span class="leg-pick">${escapeHtml(s.outcome_label)}</span>
            <span class="leg-odds">${s.odds.toFixed(2)}</span>
        </span>`;
    }).join('');
    const reach = reachSummary(sb);
    const check = verifyState[sb.id];
    // D8: a partial re-check wears the "unconfirmed" colour, never the clean one.
    const badgeState = check && check.state === 'ok' && verifyIsPartial(check) ? 'unknown' : check?.state;
    const badge = check ? `<span class="row-check row-check-${escapeHtml(badgeState)}">${escapeHtml(verifyShortLabel(check))}</span>` : '';
    // D8: the oldest leg price on the card, ticking like every other age.
    const oldestRead = oldestLegReadMs(sb.stakes);
    const oddsAge = oldestRead == null
        ? `<span class="row-odds-age row-odds-age-unknown">${escapeHtml(tr('odds age unknown'))}</span>`
        : `<span class="row-odds-age" title="${escapeHtml(tr('When the oldest leg price was read by the scan'))}">${trWithMarkup('odds {ago}', { ago: `<span data-ago="${oldestRead}">${formatAgo(new Date(oldestRead))}</span>` })}</span>`;
    // What the default stake would earn at the scanned, unrounded prices.
    const earns = globalInvestment * sb.profit_percent / 100;
    row.innerHTML = `
        <span class="row-profit"><b>${sb.profit_percent.toFixed(2)}%</b><small>+${money(earns)} KM</small></span>
        <span class="row-main">
            <span class="row-teams">${escapeHtml(formatTeamName(sb.home_team))} – ${escapeHtml(formatTeamName(sb.away_team))}</span>
            <span class="row-meta"><span class="mkt">${escapeHtml(marketLabel(sb.market_type))}</span>${loggedBets[betMarketKey(sb)] ? `<span class="row-logged">${escapeHtml(tr('logged'))}</span>` : ''}<span class="row-when${whenClass}">${escapeHtml(whenText)}</span>${oddsAge}${seen ? `<span class="row-seen${seen.isNew ? ' row-seen-new' : ''}">${escapeHtml(seen.isNew ? tr('new') : tr('seen for {age}', { age: freshnessAgeText(seen.seconds) }))}</span>` : ''}<span class="row-league">${escapeHtml(leagueLabel(sb.league, sb.listings, placementOrder(sb.stakes).map(s => s.bookmaker)))}</span><span class="row-reach${reach.all ? ' row-reach-all' : ''}">${escapeHtml(tr('Match links: {opened}/{legs}', { opened: reach.opened, legs: reach.legs }))}</span></span>
        </span>
        <span class="row-legs">${legs}</span>${badge}
    `;
    applyDynamicStyles(row);
    row.addEventListener('click', () => selectSurebet(sb.id));
    return row;
}

function profitTier(profit) {
    if (profit >= 3) return 'high';
    if (profit >= 1.5) return 'mid';
    if (profit >= 0.5) return 'low';
    return 'dust';
}

// M9-11: a listbox announces its selection through aria-activedescendant, which
// needs a stable id per option. The row id is derived from the surebet id, so a
// re-render keeps the same target.
function surebetRowId(id) {
    return `sb-row-${String(id).replace(/[^A-Za-z0-9_-]/g, '_')}`;
}

function selectedRow() {
    if (!selectedSurebetId) return null;
    return document.querySelector(`.sb-row[data-id="${CSS.escape(selectedSurebetId)}"]`);
}

function markSelectedRow() {
    document.querySelectorAll('.sb-row').forEach(row => {
        const on = row.dataset.id === selectedSurebetId;
        row.classList.toggle('selected', on);
        row.setAttribute('aria-selected', String(on));
    });
    // Only the listbox that owns the row may claim it as its active descendant;
    // a stale reference on the other grid would announce a row it does not hold.
    const row = selectedRow();
    document.querySelectorAll('[role="listbox"]').forEach(grid => {
        if (row && typeof grid.contains === 'function' && grid.contains(row) && row.id) {
            grid.setAttribute('aria-activedescendant', row.id);
        } else {
            grid.removeAttribute('aria-activedescendant');
        }
    });
}

// A listbox is the element that holds focus while the active descendant moves
// with j/k, so the keyboard user never loses the reading position.
function focusSurebetGrid(id) {
    const row = document.querySelector(`.sb-row[data-id="${CSS.escape(id)}"]`);
    const grid = row && typeof row.closest === 'function' ? row.closest('[role="listbox"]') : null;
    if (grid && typeof grid.focus === 'function') grid.focus();
    return grid;
}

function selectSurebet(id) {
    selectedSurebetId = id;
    markSelectedRow();
    document.body.classList.add('slip-open');
    renderSlip();
    const check = verifyState[id];
    // Odds are re-checked whenever a slip is opened and the last check is not fresh.
    if (!check || (check.state !== 'checking' && !verifyIsFresh(check))) verifySurebet(id);
    const row = document.querySelector(`.sb-row[data-id="${CSS.escape(id)}"]`);
    if (row) row.scrollIntoView({ block: 'nearest' });
}

function closeSlip() {
    document.body.classList.remove('slip-open');
    selectedSurebetId = null;
    markSelectedRow();
    renderSlip();
}

// ─── Bet slip ─────────────────────────────────────────────────────────────────
// Mirrors engine/pricing_invariant.round_stake, which is Python's round(): the
// exact binary value goes to the nearest step and a true tie (exactly halfway)
// to the even neighbour. Math.round sends every tie up and `v * 100` rounds
// before it does, so 100.25 KM at 2.00/2.00 split 50.13 here and 50.12 in
// /api/recalculate. Self-contained: the tests lift this function alone.
function roundStake(value) {
    const halfEven = (x) => {
        const floor = Math.floor(x);
        const rest = x - floor; // exact for every finite double
        if (rest !== 0.5) return rest < 0.5 ? floor : floor + 1;
        return floor % 2 === 0 ? floor : floor + 1;
    };
    if (stakeRounding === '1') return halfEven(value);
    if (stakeRounding === '5') return halfEven(value / 5) * 5;
    // round(value, 2). toFixed rounds the exact binary value to the cent but
    // sends a tie up; a tie is a value whose eighths are odd (k + ½ cent),
    // and only those need the even cent.
    const eighths = value * 8;
    if (Number.isInteger(eighths) && eighths % 2 !== 0) return halfEven(value * 100) / 100;
    return Number(value.toFixed(2));
}

/**
 * The rounded split with the best guaranteed return (M9-4). Mirrors
 * engine/pricing_invariant.rounded_stakes so the slip and /api/recalculate
 * agree: every leg is tried at the grid point just below and just above its
 * exact share, and the combination with the highest worst-case profit percent
 * wins (tie: total closest to the investment, then the smaller total). Rounding
 * each leg on its own could turn a thin arbitrage into a sure loss.
 */
function roundedSplit(odds, investment) {
    const margin = odds.reduce((sum, o) => sum + 1 / o, 0);
    if (!odds.length || !(margin > 0)) return [];
    const exact = odds.map(o => investment * (1 / o) / margin);
    const step = stakeRounding === '5' ? 5 : stakeRounding === '1' ? 1 : 0;
    if (!step) return exact.map(v => roundStake(v));
    if (odds.length > 12) return exact.map(v => Math.max(step, roundStake(v)));
    const choices = exact.map(v => {
        const low = Math.max(step, Math.floor(v / step) * step);
        const high = Math.max(step, Math.ceil(v / step) * step);
        return low === high ? [low] : [low, high];
    });
    let best = null;
    let bestSplit = [];
    const walk = (index, split) => {
        if (index === choices.length) {
            const total = split.reduce((sum, v) => sum + v, 0);
            const worst = Math.min(...split.map((v, i) => v * odds[i]));
            const key = [worst / total - 1, -Math.abs(total - investment), -total];
            const better = !best || key[0] > best[0]
                || (key[0] === best[0] && (key[1] > best[1] || (key[1] === best[1] && key[2] > best[2])));
            if (better) { best = key; bestSplit = [...split]; }
            return;
        }
        for (const value of choices[index]) walk(index + 1, [...split, value]);
    };
    walk(0, []);
    return bestSplit;
}

/**
 * Money returned for every possible result, including pushes and quarter-line
 * half results (M9-7). Mirrors engine/pricing_invariant.outcome_returns: a
 * whole line can push (both stakes refunded), a quarter line can half-win or
 * half-lose, and a half line always settles as a full win or loss.
 */
function outcomeReturns(marketType, stakes, line) {
    const rows = (stakes || []).map(s => ({
        label: String(s.outcome_label || ''),
        stake: Number(s.stake != null ? s.stake : s.plannedStake || 0),
        odds: Number(s.odds != null ? s.odds : s.takenOdds || 0),
    })).filter(r => r.odds > 0 && r.stake >= 0);
    if (!rows.length) return [0];
    const fallback = Math.min(...rows.map(r => r.stake * r.odds));
    const type = String(marketType || '');
    const outTypes = new Set([
        'over_under_0_5', 'over_under_1_5', 'over_under_2_5', 'over_under_3_5',
        'over_under_4_5', 'over_under_5_5', 'first_half_ou', 'second_half_ou',
    ]);
    const handicapTypes = new Set(['asian_handicap']);
    const isOut = outTypes.has(type);
    const isHandicap = handicapTypes.has(type);
    if (!isOut && !isHandicap) return [fallback];
    // Like Python's _as_float: an empty, missing or non-finite line is no line
    // (Number('') and Number(null) are 0, which priced a phantom 0 line; M10-18).
    const lineNumber = value => {
        const text = value == null ? '' : String(value).trim();
        const number = text === '' ? NaN : Number(text);
        return Number.isFinite(number) ? number : NaN;
    };
    const canonical = lineNumber(line);
    const settled = (stake, odds, adjusted) => {
        const quarter = Math.round(adjusted * 4);
        if (quarter >= 2) return stake * odds;
        if (quarter === 1) return (stake * odds) / 2 + stake / 2;
        if (quarter === 0) return stake;
        if (quarter === -1) return stake / 2;
        return 0;
    };
    if (isOut) {
        const legs = rows.map(r => {
            const low = r.label.trim().toLowerCase();
            let side;
            let legLine;
            if (low.startsWith('over')) { side = 'over'; legLine = lineNumber(r.label.slice(4)); }
            else if (low.startsWith('under')) { side = 'under'; legLine = lineNumber(r.label.slice(5)); }
            else return null;
            if (!Number.isFinite(legLine)) legLine = Number.isFinite(canonical) ? canonical : NaN;
            if (!Number.isFinite(legLine)) return null;
            return { side, line: legLine, stake: r.stake, odds: r.odds };
        });
        if (legs.some(leg => leg === null)) return [fallback];
        const lines = legs.map(leg => leg.line);
        const low = Math.max(0, Math.floor(Math.min(...lines)) - 2);
        const high = Math.ceil(Math.max(...lines)) + 2;
        const returns = [];
        for (let total = low; total <= high; total += 1) {
            let sum = 0;
            for (const leg of legs) {
                const adjusted = leg.side === 'over' ? total - leg.line : leg.line - total;
                sum += settled(leg.stake, leg.odds, adjusted);
            }
            returns.push(sum);
        }
        return returns;
    }
    const legs = rows.map(r => {
        const parts = r.label.trim().split(/\s+/);
        // A bare "1"/"2" takes the canonical home line, as in Python.
        if (parts.length === 1 && (parts[0] === '1' || parts[0] === '2') && Number.isFinite(canonical)) {
            return { idx: parts[0], line: parts[0] === '1' ? canonical : -canonical, stake: r.stake, odds: r.odds };
        }
        if (parts.length !== 2 || (parts[0] !== '1' && parts[0] !== '2')) return null;
        const legLine = lineNumber(parts[1]);
        if (!Number.isFinite(legLine)) return null;
        return { idx: parts[0], line: legLine, stake: r.stake, odds: r.odds };
    });
    if (legs.some(leg => leg === null)) return [fallback];
    const lines = legs.map(leg => leg.line);
    const low = Math.floor(Math.min(...lines)) - 2;
    const high = Math.ceil(Math.max(...lines)) + 2;
    const returns = [];
    for (let margin = low; margin <= high; margin += 1) {
        let sum = 0;
        for (const leg of legs) {
            const adjusted = (leg.idx === '1' ? margin : -margin) + leg.line;
            sum += settled(leg.stake, leg.odds, adjusted);
        }
        returns.push(sum);
    }
    return returns;
}

function stakeFormat(value) {
    return roundStake(value).toFixed(stakeRounding === 'exact' ? 2 : 0);
}

function money(value) {
    return (Math.round(value * 100) / 100).toFixed(2);
}

// The served odds are the only source of truth for the margin. These helpers
// let the slip check the payload's number instead of trusting a second
// calculation silently.
function servedMargin(sb) {
    const stakes = sb && Array.isArray(sb.stakes) ? sb.stakes : [];
    return stakes.reduce((sum, stake) => sum + 1 / Number(stake.odds), 0);
}

function servedProfitPercent(sb) {
    const margin = servedMargin(sb);
    return margin > 0 ? (1 / margin - 1) * 100 : 0;
}

// The order to place legs in: highest odds first. The long price is the one a
// bookmaker is quickest to move or limit, so it is the one to secure while the
// short, stable legs can still be adjusted around it.
function placementOrder(stakes) {
    return [...stakes].sort((a, b) => b.odds - a.odds);
}

/**
 * Stakes for every leg, as typed amounts.
 *
 * With nothing placed, stakes split `investment` so every outcome returns the
 * same, then are rounded. Once a leg is placed (at the odds actually taken and
 * the stake actually typed), the remaining legs are re-planned to return at
 * least what that leg returns, so a moved price is absorbed by the legs still
 * to place instead of silently breaking the arbitrage.
 */
// M10-13: the largest whole-KM total (<= investment) whose rounded split keeps
// every leg at or under its advisory limit. limits[i] <= 0 or NaN means "no
// limit". Returns null when no total of at least 1 KM per leg fits. It only
// ever lowers the total: an arbitrage split pays the same on every leg, so a
// capped leg is exactly "use a smaller total".
function fitInvestmentToLimits(odds, limits, investment) {
    const margin = odds.reduce((sum, o) => sum + 1 / o, 0);
    if (!odds.length || !(margin > 0)) return null;
    let total = investment;
    odds.forEach((o, i) => {
        const limit = Number(limits[i]);
        if (limit > 0) total = Math.min(total, limit * o * margin);
    });
    total = Math.floor(total);
    for (let tries = 0; tries < 50 && total >= odds.length; tries += 1, total -= 1) {
        const split = roundedSplit(odds, total);
        const fits = split.every((stake, i) => !(Number(limits[i]) > 0) || stake <= Number(limits[i]));
        if (fits) return total;
    }
    return null;
}

function fitSlipToLimits(id) {
    const sb = allSurebets.find(s => s.id === id);
    if (!sb) return;
    const state = slipFor(sb);
    if (Object.keys(state.placed).length) return;  // the total is fixed once a leg is placed
    const legs = placementOrder(currentStakes(sb, verifyState[sb.id]));
    const total = fitInvestmentToLimits(
        legs.map(leg => leg.odds),
        legs.map(leg => effectiveLegLimit(leg.bookmaker, bookmakersConfig, bookBalances, openStakeByBook)),
        state.investment,
    );
    if (total === null) {
        showToast(tr('No total stake fits these limits.'));
        return;
    }
    setSlipInvestment(id, total);
    showToast(tr('Total stake lowered to {total} KM to fit the advisory limits.', { total }));
}

// M12-5: the free amount at a book, or null when the operator does not track
// it. Pure, so the exposure table and the slip warning agree by construction.
function freeBalance(balance, openStake) {
    if (balance == null) return null;
    const amount = Number(balance);
    if (!Number.isFinite(amount)) return null;
    return amount - (Number(openStake) || 0);
}

// M12-5: the unplaced legs that need more than is free at a book the operator
// tracks. A book without a typed-in balance never warns (it is not a claim
// about the operator's money), and a placed leg is no longer planned.
function overBalanceLegs(legs, balances, openByBook) {
    return (Array.isArray(legs) ? legs : []).filter(leg => {
        if (leg.placed) return false;
        const balance = balances?.[leg.bookmaker];
        if (balance == null) return false;
        const free = freeBalance(balance, Number(openByBook?.[leg.bookmaker] || 0));
        return free != null && leg.plannedStake > free;
    });
}

// M12-5: what one leg may cost at a book — the smaller of the advisory limit
// and the free balance, when one is known. A non-positive free balance cannot
// be handed to fitInvestmentToLimits (there a non-positive limit means "no
// limit"), so it stays with the slip warning instead.
function effectiveLegLimit(book, config, balances, openByBook) {
    const limit = Number(config?.[book]?.max_stake);
    const free = freeBalance(balances?.[book], Number(openByBook?.[book] || 0));
    const caps = [];
    if (limit > 0) caps.push(limit);
    if (free != null && free > 0) caps.push(free);
    return caps.length ? Math.min(...caps) : undefined;
}

function planStakes(stakes, investment, placed, marketType) {
    const placedLegs = stakes.filter(s => placed[s.outcome_label]);
    let legs;
    if (!placedLegs.length) {
        const split = roundedSplit(stakes.map(s => s.odds), investment);
        legs = stakes.map((s, index) => ({
            ...s, plannedStake: split[index], takenOdds: s.odds, placed: false,
        }));
    } else {
        const target = Math.max(...placedLegs.map(s => placed[s.outcome_label].stake * placed[s.outcome_label].odds));
        legs = stakes.map(s => {
            const done = placed[s.outcome_label];
            if (done) return { ...s, plannedStake: done.stake, takenOdds: done.odds, placed: true };
            // Round up so the re-planned leg never returns less than the target.
            const raw = target / s.odds;
            const up = stakeRounding === '5' ? Math.ceil(raw / 5) * 5 : stakeRounding === '1' ? Math.ceil(raw) : Math.ceil(raw * 100) / 100;
            return { ...s, plannedStake: up, takenOdds: s.odds, placed: false };
        });
    }
    const total = legs.reduce((sum, leg) => sum + leg.plannedStake, 0);
    const returns = legs.map(leg => leg.plannedStake * leg.takenOdds);
    const noPushWorst = Math.min(...returns);
    const fallbackLine = legs.find(leg => leg.line != null && leg.line !== '')?.line;
    const settledReturns = outcomeReturns(
        marketType || (legs[0] && legs[0].market_type) || '',
        legs.map(leg => ({ ...leg, stake: leg.plannedStake, odds: leg.takenOdds })),
        fallbackLine,
    );
    const worst = Math.min(...settledReturns);
    return {
        legs, total, worst, noPushWorst,
        settlementShortfall: Math.max(0, noPushWorst - worst),
        profit: worst - total,
        profitPercent: total > 0 ? (worst / total - 1) * 100 : 0,
    };
}

// The legs at the prices the latest re-check saw. A leg whose price moved at
// the same bookmaker is planned at the new price; one that moved to another
// bookmaker or vanished keeps the scanned price and is flagged on the leg.
function currentStakes(sb, check) {
    const drift = check?.state === 'ok' || check?.state === 'gone' ? check.data?.drift || {} : {};
    return sb.stakes.map(stake => {
        const moved = drift[stake.outcome_label];
        if (moved && moved.changed && moved.new_odds != null && moved.new_bookmaker === stake.bookmaker) {
            // The scan's "price last changed" (B1) and consensus (D5) belong to the old price.
            return { ...stake, odds: Number(moved.new_odds), scannedOdds: stake.odds, price_changed_at: null, consensus_odds: null };
        }
        return stake;
    });
}

function slipFor(sb) {
    if (!slipState[sb.id]) slipState[sb.id] = { investment: globalInvestment, placed: {}, touched: false };
    return slipState[sb.id];
}

// The slip's plan: the legs at the latest re-checked prices, in the order to
// place them, staked on this slip's own total and the legs already placed.
// Rendering, marking, filling, logging and copying all read this one plan.
function slipPlan(sb) {
    const state = slipFor(sb);
    return planStakes(placementOrder(currentStakes(sb, verifyState[sb.id])), state.investment, state.placed, sb.market_type);
}

function setSlipStatus(text) {
    const status = document.getElementById('slip-status');
    if (status) status.textContent = text;
}

function renderSlip() {
    const pane = document.getElementById('slip');
    if (!pane) return;
    const sb = allSurebets.find(s => s.id === selectedSurebetId);
    if (!sb || !filteredSurebets.some(s => s.id === sb.id)) {
        pane.innerHTML = `
            <div class="slip-placeholder">
                <button type="button" class="link-btn slip-back" data-action="close-slip">← ${escapeHtml(tr('All surebets'))}</button>
                <h3>${escapeHtml(tr('Bet slip'))}</h3>
                <p>${escapeHtml(tr('Pick a surebet on the left. Its odds are re-checked first, then you get each leg in the order to place it, with the stake to type.'))}</p>
            </div>`;
        pane.dataset.slipId = '';
        slipKickoffPhase = null;
        setSlipStatus('');
        return;
    }
    const drafts = pane.dataset.slipId === String(sb.id) ? captureSlipDrafts(pane) : null;
    const state = slipFor(sb);
    const check = verifyState[sb.id];
    const plan = slipPlan(sb);
    const kickoff = parseKickoff(sb.kickoff);
    const seen = firstSeenInfo(sb.first_seen_at, sb.found_at);
    const exactProfit = sb.profit_percent;
    const noPushProfitPercent = plan.total > 0 ? (plan.noPushWorst / plan.total - 1) * 100 : 0;
    const roundingCost = exactProfit - noPushProfitPercent;
    const exactProfitAmount = plan.total * exactProfit / 100;
    const noPushProfit = plan.noPushWorst - plan.total;
    const roundingEffect = noPushProfit - exactProfitAmount;
    const settlementEffect = plan.profit - noPushProfit;
    const derivedMargin = servedMargin(sb);
    const reportedMargin = Number(sb.raw_margin ?? sb.total_margin);
    const marginMismatch = Number.isFinite(reportedMargin)
        && Math.abs(reportedMargin - derivedMargin) > 1e-6;
    const profitMismatch = Math.abs(servedProfitPercent(sb) - exactProfit) > 0.01;

    const warnings = [];
    const loggedAt = loggedBets[betMarketKey(sb)];
    if (loggedAt) {
        const loggedDate = parseKickoff(loggedAt);
        warnings.push(`<div class="slip-alert">${escapeHtml(tr('You logged a bet on this match and market on {date}. It is still open in the Bets tab.', { date: loggedDate ? loggedDate.toLocaleString() : loggedAt }))}</div>`);
    }
    if (staleFeed()) {
        warnings.push(`<div class="slip-alert slip-alert-bad">${escapeHtml(tr('These are historical scan prices, not a current opportunity. Copy is disabled; use Re-check odds to establish the current prices before placing.'))}</div>`);
    }
    // UX1-6: a kickoff that passed or is minutes away changes what placing means.
    const slipPhase = kickoffPhase(kickoff ? kickoff.getTime() : NaN, Date.now());
    if (slipPhase === 'started') {
        warnings.push(`<div class="slip-alert slip-alert-bad" data-kickoff-phase="started">${escapeHtml(tr('Kickoff has passed. A prematch price is closed or has changed — re-check before you place anything.'))}</div>`);
    } else if (slipPhase === 'closing') {
        const minutesToKickoff = Math.max(1, Math.round((kickoff.getTime() - Date.now()) / 60000));
        warnings.push(`<div class="slip-alert" data-kickoff-phase="closing">${escapeHtml(tr('Kickoff in {minutes} min. Place every leg now or skip this one.', { minutes: minutesToKickoff }))}</div>`);
    }
    if (marginMismatch || profitMismatch) {
        warnings.push(`<div class="slip-alert slip-alert-bad">${escapeHtml(tr('The served odds do not reproduce the payload margin. Do not use this slip; run a new scan.'))}</div>`);
    }
    if (plan.profit <= 0) {
        warnings.push(`<div class="slip-alert slip-alert-bad">${escapeHtml(tr('With these stakes the worst outcome loses {loss} KM.', { loss: money(-plan.profit) }))} ${escapeHtml(Object.keys(state.placed).length ? tr('A placed price moved — consider stopping or hedging rather than placing the rest.') : tr('Raise the total stake or round to exact amounts.'))}</div>`);
    } else if (!Object.keys(state.placed).length && roundingCost > exactProfit / 2) {
        warnings.push(`<div class="slip-alert">${escapeHtml(tr('Rounding eats more than half the edge ({left}% left of {exact}%). A larger total stake keeps more of it.', { left: plan.profitPercent.toFixed(2), exact: exactProfit.toFixed(2) }))}</div>`);
    }
    if (settlementEffect < -0.005) {
        warnings.push(`<div class="slip-alert">${escapeHtml(tr('A whole-line push or quarter-line half result lowers the worst case by {amount} KM.', { amount: money(-settlementEffect) }))}</div>`);
    }
    if (plan.legs.some(leg => !leg.placed && leg.plannedStake < 1)) {
        warnings.push(`<div class="slip-alert">${escapeHtml(tr('A stake is below 1 KM — most bookmakers will not take it.'))}</div>`);
    }
    const overLimit = plan.legs.filter(leg => {
        const limit = Number(bookmakersConfig?.[leg.bookmaker]?.max_stake);
        return !leg.placed && limit > 0 && leg.plannedStake > limit;
    });
    const softOverLimit = overLimit.filter(leg => bookRisk(leg.bookmaker).profile === 'soft');
    const otherOverLimit = overLimit.filter(leg => bookRisk(leg.bookmaker).profile !== 'soft');
    // M10-13: only offered while nothing is placed — a placed leg fixes the total.
    const fitButton = Object.keys(state.placed).length
        ? ''
        : ` <button type="button" class="btn btn-small btn-secondary" data-action="fit-limits" data-slip-id="${escapeHtml(sb.id)}">${escapeHtml(tr('Fit to book limits'))}</button>`;
    if (otherOverLimit.length) {
        const details = otherOverLimit.map(leg => `${bookName(leg.bookmaker)} ${stakeFormat(leg.plannedStake)}/${stakeFormat(bookmakersConfig[leg.bookmaker].max_stake)}`).join(', ');
        warnings.push(`<div class="slip-alert">${escapeHtml(tr('Above the advisory book limit: {details} KM. Split or reduce before placing.', { details }))}${fitButton}</div>`);
    }
    if (softOverLimit.length) {
        const details = softOverLimit.map(leg => `${bookName(leg.bookmaker)} ${stakeFormat(leg.plannedStake)}/${stakeFormat(bookmakersConfig[leg.bookmaker].max_stake)}`).join(', ');
        warnings.push(`<div class="slip-alert slip-alert-bad" data-risk-warning="soft-book-stake">${escapeHtml(tr('High stake at a soft book: {details} KM. Retail books often cut stakes or limit accounts after repeated arbing. Reduce or split the stake; this warning is advisory and nothing is placed automatically.', { details }))}${fitButton}</div>`);
    }
    // M12-5: within the book's limit and still more than the operator's money
    // there. Advisory, like the limit warnings: nothing is blocked, the book
    // with no typed-in balance never warns, and the same Fit button helps.
    const overBalance = overBalanceLegs(plan.legs, bookBalances, openStakeByBook);
    if (overBalance.length) {
        const details = overBalance.map(leg => {
            const free = freeBalance(bookBalances[leg.bookmaker], Number(openStakeByBook[leg.bookmaker] || 0));
            return `${bookName(leg.bookmaker)} ${stakeFormat(leg.plannedStake)}/${stakeFormat(free)}`;
        }).join(', ');
        warnings.push(`<div class="slip-alert">${escapeHtml(tr('More than your free balance: {details} KM. Top up, lower the total, or update the balance in the Bets tab.', { details }))}${fitButton}</div>`);
    }

    const listings = sb.listings || {};
    const legsHtml = plan.legs.map((leg, index) => {
        const name = bookName(leg.bookmaker);
        const risk = bookRisk(leg.bookmaker);
        const riskTitle = `${risk.typical} ${risk.limit}`.trim();
        const listing = listings[leg.bookmaker];
        const listedAs = listing ? `${listing.home} – ${listing.away}` : `${formatTeamName(sb.home_team)} – ${formatTeamName(sb.away_team)}`;
        // The destination is the only thing that may label a link. A fallback is
        // never presented as a filled ticket, and a plain match page is never
        // called a ticket.
        const dest = leg.destination || {};
        const destKind = dest.kind || '';
        const reaches = legReachesMatch(leg);
        const url = dest.url || '';
        const destLabel = dest.label || (url ? tr('Open {name}', { name }) : '');
        const searchText = dest.search_text || listedAs;
        const pickText = dest.selection || leg.selection || leg.outcome_label;
        const pickLine = dest.line || leg.line || '';
        const lineText = pickLine && !String(pickText).includes(pickLine) ? tr(' · line {line}', { line: pickLine }) : '';
        const copyLabel = tr(destKind === 'search' ? 'copy search' : destKind === 'competition' ? 'copy fixture' : 'copy name');
        const copyMessage = copyLabel === tr('copy search') ? tr('Search text copied') : tr('Match name copied');
        const copyButton = `<button type="button" class="link-btn" ${copyAttributes(searchText, copyMessage)}>${copyLabel}</button>`;
        const listedSpan = `<span class="leg-listed-as" title="${escapeHtml(tr('How {name} lists this match', { name }))}">${escapeHtml(listedAs)}</span>`;
        // SR9-4: when the leg has no per-match link, the copyable book spelling
        // is the most useful thing on the row, so it comes first.
        const listingOrder = reaches ? `${listedSpan}${copyButton}` : `${copyButton}${listedSpan}`;
        const stakeNote = destKind === 'ticket_filled' && !dest.ticket_stake_supported
            ? `<span class="leg-sub">${escapeHtml(tr('stake not prefilled'))}</span>` : '';
        const drift = check?.data?.drift?.[leg.outcome_label];
        let driftNote = '';
        if (leg.scannedOdds != null && !leg.placed) {
            driftNote = `<span class="leg-drift">${escapeHtml(tr('was {odds} at scan', { odds: leg.scannedOdds.toFixed(2) }))}</span>`;
        } else if (drift && drift.changed && !leg.placed) {
            driftNote = `<span class="leg-drift leg-drift-bad">${drift.new_odds != null ? escapeHtml(tr('best now {odds} at {book}', { odds: Number(drift.new_odds).toFixed(2), book: bookName(drift.new_bookmaker) })) : escapeHtml(tr('no longer offered'))}</span>`;
        }
        const stakeText = leg.plannedStake.toFixed(stakeRounding === 'exact' ? 2 : 0);
        const label = escapeHtml(leg.outcome_label);
        return `
        <li class="leg${leg.placed ? ' leg-placed' : ''}${reaches ? '' : ' leg-no-match'}" data-book-color="${escapeHtml(leg.bookmaker)}" data-label="${label}">
            <div class="leg-step">${index + 1}</div>
            <div class="leg-body">
                <div class="leg-head">
                    <span class="leg-book-wrap">
                        <span class="leg-book">${escapeHtml(name)}</span>
                        <span class="risk-badge" data-risk-profile="${escapeHtml(risk.profile)}" title="${escapeHtml(riskTitle)}">${escapeHtml(riskProfileLabel(risk.profile))}</span>
                    </span>
                    ${url ? `<a class="btn btn-small dest-link" data-dest-kind="${escapeHtml(destKind)}" href="${escapeHtml(safeUrl(url))}" target="_blank" rel="noopener" title="${escapeHtml(dest.proof_summary || destKind || '')}">${escapeHtml(destLabel)} ↗</a>` : ''}
                    ${destKind === 'search' && !url ? `<button type="button" class="btn btn-small btn-secondary" ${copyAttributes(searchText, tr('Search text copied'))}>${escapeHtml(tr('Copy search text'))}</button>` : ''}
                    ${dest.ticket_script ? `<button type="button" class="btn btn-small btn-secondary" title="${escapeHtml(tr('Paste this in the SportPlus page console; it only fills the slip'))}" ${copyAttributes(dest.ticket_script, tr('SportPlus prefill script copied — paste it into the SportPlus page console'))}>${escapeHtml(dest.ticket_script_label || tr('Copy prefill script'))}</button>` : ''}
                    ${fillButtonHtml(sb, leg)}
                </div>
                <div class="leg-listing">
                    ${listingOrder}
                    ${listing?.league ? `<span class="leg-league">${escapeHtml(listing.league)}</span>` : ''}
                    ${destKind ? `<span class="leg-league">${escapeHtml(destKind === 'ticket_filled' ? tr('ticket') : destKind === 'match_page' ? tr('match page') : destKind === 'search' ? tr('search page') : destKind === 'competition' ? tr('competition page') : destKind)}</span>` : ''}
                    ${reaches ? '' : `<span class="leg-no-match-tag">${escapeHtml(tr('no per-match link'))}</span>`}
                    <span class="leg-risk-note" title="${escapeHtml(risk.limit)}">${escapeHtml(risk.typical)}</span>
                </div>
                <div class="leg-bet">
                    <div><span class="leg-k">${escapeHtml(tr('Pick'))}</span><span class="leg-v">${escapeHtml(pickText)}${escapeHtml(lineText)}</span><span class="leg-sub">${escapeHtml(outcomeDescription(leg.outcome_label, sb.market_type))}</span>${stakeNote}</div>
                    <div><span class="leg-k">${escapeHtml(tr('Odds'))}</span><span class="leg-v mono">${leg.takenOdds.toFixed(2)}</span>${driftNote}${leg.placed ? '' : legAgeHtml(legPriceReadAt(leg, check), freshnessSnapshot?.ttl_sec, Date.now()) + legChangedHtml(leg) + legConsensusHtml(leg)}</div>
                    <div><span class="leg-k">${escapeHtml(tr('Stake'))}</span>
                        <button type="button" class="leg-v mono stake-copy" title="${escapeHtml(tr('Copy stake'))}" ${copyAttributes(stakeText, tr('Stake copied'))}>${stakeText} KM</button>
                    </div>
                    <div><span class="leg-k">${escapeHtml(tr('Returns'))}</span><span class="leg-v mono">${money(leg.plannedStake * leg.takenOdds)}</span></div>
                </div>
                <div class="leg-placed-row">
                    ${leg.placed
                        ? `<span class="placed-tag">${escapeHtml(tr('Placed at {odds} for {stake} KM', { odds: leg.takenOdds.toFixed(2), stake: stakeText }))}</span>
                           <button type="button" class="link-btn" data-action="unmark-placed" data-slip-id="${escapeHtml(sb.id)}" data-outcome-label="${escapeHtml(leg.outcome_label)}">${escapeHtml(tr('undo'))}</button>`
                        : `<label class="placed-odds">${escapeHtml(tr('Odds taken'))} <input class="input input-narrow mono" type="number" step="0.01" min="1.01" value="${leg.odds.toFixed(2)}" data-placed-odds data-outcome-label="${escapeHtml(leg.outcome_label)}"></label>
                           <label class="placed-odds">${escapeHtml(tr('Stake accepted'))} <input class="input input-narrow mono" type="number" step="1" min="0.01" value="${leg.plannedStake}" data-placed-stake data-outcome-label="${escapeHtml(leg.outcome_label)}"></label>
                           <button type="button" class="btn btn-secondary btn-small" data-action="mark-placed" data-slip-id="${escapeHtml(sb.id)}" data-outcome-label="${escapeHtml(leg.outcome_label)}">${escapeHtml(tr('Mark placed'))}</button>`}
                </div>
            </div>
        </li>`;
    }).join('');

    const evidence = (sb.evidence || []).map(line => `<li>${escapeHtml(line)}</li>`).join('');
    const placedCount = Object.keys(state.placed).length;
    const locked = placedCount ? ` disabled title="${escapeHtml(tr('Fixed once a leg is placed'))}"` : '';
    const presets = [50, 100, 200, 500].map(amount => `
        <button type="button" class="${Number(state.investment) === amount ? 'active' : ''}"${locked}
                data-action="set-slip-investment" data-slip-id="${escapeHtml(sb.id)}" data-amount="${amount}">${amount}</button>`).join('');

    pane.innerHTML = `
        <div class="slip-head">
            <button type="button" class="link-btn slip-back" data-action="close-slip">← ${escapeHtml(tr('All surebets'))}</button>
            <div class="slip-eyebrow">
                <span class="mkt">${escapeHtml(marketLabel(sb.market_type))}</span>
                <span>${escapeHtml(leagueLabel(sb.league, sb.listings, placementOrder(sb.stakes).map(s => s.bookmaker)))}</span>
            </div>
            <div class="slip-title">
                <h2>${escapeHtml(formatTeamName(sb.home_team))} – ${escapeHtml(formatTeamName(sb.away_team))}</h2>
                <p>${escapeHtml(kickoff ? formatKickoffLong(kickoff) : tr('Kickoff unknown'))}</p>
                ${seen && !seen.isNew ? `<p>${escapeHtml(tr('First seen {when}', { when: parseKickoff(sb.first_seen_at).toLocaleString() }))}</p>` : ''}
            </div>
        </div>

        <div class="slip-hero${plan.profit > 0 ? '' : ' is-loss'}">
            <div class="slip-profit" data-tier="${profitTier(plan.profitPercent)}" title="${escapeHtml(tr('Realized profit of the rounded stakes below'))}">
                <span class="mono">${plan.profitPercent.toFixed(2)}%</span>
                <small>${escapeHtml(tr('{profit}% at scan, exact stakes', { profit: exactProfit.toFixed(2) }))}</small>
            </div>
            <div class="slip-stake">
                <label class="inline-field"><span>${escapeHtml(tr('Total stake'))}</span>
                    <input class="input mono" type="number" min="1" step="10" value="${state.investment}"
                           data-slip-investment-input data-slip-id="${escapeHtml(sb.id)}"${locked}> KM</label>
                <div class="slip-presets" aria-label="${escapeHtml(tr('Quick stake'))}">${presets}</div>
            </div>
        </div>

        <div class="slip-totals">
            <span>${escapeHtml(tr('Staked'))} <b class="mono">${money(plan.total)}</b></span>
            <span>${escapeHtml(tr('Worst case'))} <b class="mono">${money(plan.worst)}</b></span>
            <span>${escapeHtml(tr('Exact profit'))} <b class="mono">${exactProfitAmount >= 0 ? '+' : ''}${money(exactProfitAmount)} KM</b></span>
            <span class="${plan.profit > 0 ? 'good' : 'bad'}">${escapeHtml(tr('Realized profit'))} <b class="mono">${plan.profit >= 0 ? '+' : ''}${money(plan.profit)} KM</b></span>
            <span class="${roundingEffect < 0 ? 'bad' : ''}">${escapeHtml(tr('Rounding effect'))} <b class="mono">${roundingEffect >= 0 ? '+' : '−'}${money(Math.abs(roundingEffect))} KM</b></span>
            ${Math.abs(settlementEffect) >= 0.005 ? `<span class="${settlementEffect < 0 ? 'bad' : ''}">${escapeHtml(tr('Push/half effect'))} <b class="mono">${settlementEffect >= 0 ? '+' : '−'}${money(Math.abs(settlementEffect))} KM</b></span>` : ''}
        </div>

        ${renderVerifyBanner(sb, check)}
        ${warnings.join('')}

        <div class="slip-progress">
            <span>${placedCount
                ? escapeHtml(tr('{placed} of {total} placed', { placed: placedCount, total: plan.legs.length }))
                : escapeHtml(tr('Place {total} bets, top to bottom', { total: plan.legs.length }))}</span>
            <span class="slip-progress-bar"><i data-progress="${(placedCount / plan.legs.length) * 100}"></i></span>
        </div>
        <ol class="legs">${legsHtml}</ol>
        ${renderLinkCheckPanel(sb)}

        <details class="slip-howto">
            <summary>${escapeHtml(tr('How to place this'))}</summary>
            <ol>
                <li>${escapeHtml(tr('Place the legs top to bottom. The first has the longest odds — the price most likely to move or be limited.'))}</li>
                <li>${escapeHtml(tr('On the bookmaker site, check the odds match before you confirm. If they dropped or the book accepted only part of the stake, type what you actually got into Odds taken and Stake accepted, then press Mark placed: the remaining stakes are re-planned to cover it.'))}</li>
                <li>${escapeHtml(tr('If a later leg is gone or the profit turns red, stop. Either hedge the placed leg at the best price available or accept the single bet — do not chase.'))}</li>
            </ol>
        </details>

        ${evidence ? `<div class="slip-evidence"><h3>${escapeHtml(tr('Why these are the same match'))}</h3><ul>${evidence}</ul></div>` : ''}

        <div class="slip-actions">
            <button type="button" class="btn btn-secondary" data-action="verify-surebet" data-slip-id="${escapeHtml(sb.id)}"${verifyState[sb.id]?.state === 'checking' ? ' disabled aria-disabled="true"' : ''}>${escapeHtml(tr('Re-check odds'))}</button>
            <button type="button" class="btn btn-secondary" data-action="check-links" data-slip-id="${escapeHtml(sb.id)}"${linkCheckState[sb.id]?.state === 'checking' ? ' disabled aria-disabled="true"' : ''}>${escapeHtml(linkCheckState[sb.id]?.state === 'checking' ? tr('Checking links…') : tr('Check links'))}</button>
            <button type="button" class="btn btn-secondary" data-action="log-bet" data-slip-id="${escapeHtml(sb.id)}">${escapeHtml(tr('Log bet'))}</button>
            <button type="button" class="btn btn-secondary" data-action="copy-surebet" data-slip-id="${escapeHtml(sb.id)}"${staleFeed() ? ' disabled aria-disabled="true" data-stale-blocked="true"' : ''}>${escapeHtml(tr('Copy slip'))}</button>
            <button type="button" class="btn btn-secondary" data-action="hide-surebet" data-slip-id="${escapeHtml(sb.id)}">${escapeHtml(tr('Hide'))}</button>
        </div>
    `;
    applyDynamicStyles(pane);
    pane.dataset.slipId = String(sb.id);
    restoreSlipDrafts(pane, drafts);
    // The slip pane is no longer one big live region; announce only the fixture
    // the operator just opened.
    setSlipStatus(`${formatTeamName(sb.home_team)} – ${formatTeamName(sb.away_team)}`);
    slipKickoffPhase = slipPhase;
}

// A slip re-render (feed TTL crossing, re-check expiry, kickoff phase, a bets
// refresh) must not wipe odds or a stake the operator typed but has not marked
// placed yet: those are exactly the values typed while placing a leg.
function captureSlipDrafts(pane) {
    const drafts = { values: {}, focus: null };
    pane.querySelectorAll('[data-placed-odds], [data-placed-stake]').forEach(input => {
        if (input.value === input.defaultValue) return;
        const kind = input.hasAttribute('data-placed-odds') ? 'odds' : 'stake';
        const label = input.dataset.outcomeLabel || '';
        drafts.values[label] = { ...(drafts.values[label] || {}), [kind]: input.value };
    });
    const active = document.activeElement;
    if (active && pane.contains(active) && active.dataset && active.dataset.outcomeLabel !== undefined) {
        drafts.focus = {
            label: active.dataset.outcomeLabel,
            kind: active.hasAttribute('data-placed-odds') ? 'odds' : 'stake',
        };
    }
    return drafts;
}

function restoreSlipDrafts(pane, drafts) {
    if (!drafts) return;
    pane.querySelectorAll('[data-placed-odds], [data-placed-stake]').forEach(input => {
        const kind = input.hasAttribute('data-placed-odds') ? 'odds' : 'stake';
        const label = input.dataset.outcomeLabel || '';
        const saved = drafts.values[label];
        if (saved && saved[kind] !== undefined) input.value = saved[kind];
        if (drafts.focus && drafts.focus.label === label && drafts.focus.kind === kind) input.focus();
    });
}

// Translate, escape the copy, then splice in trusted markup for the named
// placeholders. Escaping after `tr()` turned a live `<span data-ago>` into
// visible text.
function trWithMarkup(text, markup) {
    const names = Object.keys(markup);
    const tokens = {};
    names.forEach((name, i) => { tokens[name] = `\u0000${i}\u0000`; });
    let out = escapeHtml(tr(text, tokens));
    names.forEach((name, i) => { out = out.split(`\u0000${i}\u0000`).join(markup[name]); });
    return out;
}

function renderVerifyBanner(sb, check) {
    if (!check) return `<div class="verify-banner verify-idle">${escapeHtml(tr('Odds not re-checked yet.'))}</div>`;
    if (check.state === 'checking') {
        return `<div class="verify-banner verify-checking"><span class="spinner"></span> ${escapeHtml(tr('Re-checking the odds at each bookmaker…'))}</div>`;
    }
    const ago = `<span data-ago="${check.at.getTime()}">${formatAgo(check.at)}</span>`;
    const issues = verifyIssuesHtml(check.issues);
    if (check.state === 'ok') {
        const fresh = verifyIsFresh(check);
        // D8: a re-check that could not vouch for every leg is never shown as clean.
        const partial = verifyIsPartial(check);
        const floor = check.data.meets_min_profit === false ? tr(' — below your usual minimum') : '';
        return `<div class="verify-banner ${fresh && !partial ? 'verify-ok' : 'verify-stale'}">
            ${partial ? `<b>${escapeHtml(tr('Partial re-check — not every price was confirmed.'))}</b> ` : ''}${escapeHtml(fresh ? tr('Still a surebet') : tr('Was a surebet'))}: <b class="mono">${Number(check.data.current.profit_percent).toFixed(2)}%</b>${escapeHtml(floor)}, ${trWithMarkup('re-checked {ago}.', { ago })}
            ${fresh ? '' : escapeHtml(tr(' Re-check before placing.'))}${issues}</div>`;
    }
    if (check.state === 'gone') {
        const now = check.data?.current ? tr(' (now {profit}%)', { profit: Number(check.data.current.profit_percent).toFixed(2) }) : '';
        return `<div class="verify-banner verify-bad">${escapeHtml(tr('Gone{now}.', { now }))} ${escapeHtml(check.data?.message || tr('The prices moved.'))} ${trWithMarkup('Checked {ago}. Do not place.', { ago })}${issues}</div>`;
    }
    return `<div class="verify-banner verify-unknown">${escapeHtml(tr('Could not confirm: {reason}.', { reason: check.message || tr('unknown') }))} ${trWithMarkup('Checked {ago}. Check each price on the site before placing.', { ago })}${issues}</div>`;
}

// D8: what a re-check could not vouch for. `errors` are books that did not
// answer it; `stale_prices` are rows the frozen-price rule refused. A refused
// row on this bet's own book, market and pick makes the re-check partial; the
// match's other refused rows are only counted. Pure: the node test lifts it.
function verifyIssues(data, sb) {
    const errors = Array.isArray(data && data.errors) ? data.errors.map(String).filter(Boolean) : [];
    const rows = Array.isArray(data && data.stale_prices) ? data.stale_prices : [];
    const stakes = (sb && Array.isArray(sb.stakes)) ? sb.stakes : [];
    const stale = [];
    let otherStale = 0;
    for (const row of rows) {
        const leg = row && stakes.find(s => s.bookmaker === row.bookmaker && s.outcome_label === row.label);
        if (leg && row.market === sb.market_type) {
            stale.push({ bookmaker: row.bookmaker, label: row.label, price: row.price });
        } else {
            otherStale += 1;
        }
    }
    return { errors, stale, otherStale, partial: errors.length > 0 || stale.length > 0 };
}

function verifyIsPartial(check) {
    return Boolean(check && check.issues && check.issues.partial);
}

function verifyIssuesHtml(issues) {
    if (!issues) return '';
    const lines = [];
    issues.errors.forEach(error => {
        lines.push(`<li>${escapeHtml(tr('Not re-read: {error}', { error }))}</li>`);
    });
    issues.stale.forEach(row => {
        const price = Number(row.price);
        lines.push(`<li>${escapeHtml(tr('{book} {pick} at {price}: price frozen, refused', { book: bookName(row.bookmaker), pick: row.label, price: Number.isFinite(price) ? price.toFixed(2) : '—' }))}</li>`);
    });
    if (issues.otherStale) {
        lines.push(`<li class="verify-issue-minor">${escapeHtml(tr('{count} frozen price(s) elsewhere in this match refused (not this bet).', { count: issues.otherStale }))}</li>`);
    }
    return lines.length ? `<ul class="verify-issues">${lines.join('')}</ul>` : '';
}

function verifyShortLabel(check) {
    if (check.state === 'checking') return tr('checking');
    if (check.state === 'ok') {
        if (!verifyIsFresh(check)) return tr('stale');
        return verifyIsPartial(check) ? tr('partial') : tr('re-checked ✓');
    }
    if (check.state === 'gone') return tr('gone');
    return tr('unconfirmed');
}

function verifyIsFresh(check) {
    if (!check || check.state !== 'ok') return false;
    return (Date.now() - check.at.getTime()) / 1000 <= VERIFY_FRESH_SECONDS;
}

// SR9-3: the on-demand leg-link check, per leg and with its own timestamp. It
// is advisory: the note says so, because a green row here is not a gate proof.
function linkStatusLabel(leg) {
    if (leg.status === 'ok') {
        return leg.kind === 'ticket_filled' ? tr('Ticket has the pick') : tr('Opens the match');
    }
    if (leg.status === 'ticket_empty') return tr('Ticket is empty');
    if (leg.status === 'fixture_not_found') return tr('Fixture not found');
    if (leg.status === 'error') return tr('Link check failed');
    return tr('Not checked (no per-fixture link)');
}

function renderLinkCheckPanel(sb) {
    const check = linkCheckState[sb.id];
    if (!check) return '';
    if (check.state === 'checking') {
        return `<div class="linkcheck-panel linkcheck-checking"><span class="spinner"></span> ${escapeHtml(tr('Checking links…'))}</div>`;
    }
    if (check.state === 'error') {
        return `<div class="linkcheck-panel linkcheck-bad">${escapeHtml(tr('Could not check the links: {error}', { error: check.message || tr('unknown') }))}</div>`;
    }
    const data = check.data || {};
    const legs = Array.isArray(data.legs) ? data.legs : [];
    if (!legs.length) {
        return `<div class="linkcheck-panel linkcheck-skip">${escapeHtml(data.skip_reason || tr('Not checked (no per-fixture link)'))}</div>`;
    }
    const opened = legs.filter(leg => leg.opens_fixture).length;
    const rows = legs.map(leg => {
        const tone = leg.failed ? 'linkcheck-bad' : leg.status === 'skipped' ? 'linkcheck-skip' : 'linkcheck-ok';
        const evidence = leg.error || leg.evidence || '';
        return `<li class="${tone}" title="${escapeHtml(evidence)}"><span class="linkcheck-book">${escapeHtml(bookName(leg.bookmaker))}</span><span class="linkcheck-state">${escapeHtml(linkStatusLabel(leg))}</span></li>`;
    }).join('');
    const ago = `<span data-ago="${check.at.getTime()}">${formatAgo(check.at)}</span>`;
    return `<div class="linkcheck-panel">
        <div class="linkcheck-head">
            <b>${escapeHtml(tr('Check links'))}</b>
            <span>${escapeHtml(tr('{opened} of {legs} legs open the match', { opened, legs: legs.length }))}</span>
            <span>${trWithMarkup('checked {ago}.', { ago })}</span>
        </div>
        <ul class="linkcheck-legs">${rows}</ul>
        <p class="linkcheck-note">${escapeHtml(tr('The link check is advisory; it never proves a link for the certainty gate.'))}</p>
    </div>`;
}

function setSlipInvestment(id, value) {
    const sb = allSurebets.find(s => s.id === id);
    const amount = parseFloat(value);
    if (!sb || !amount || amount <= 0) return;
    const state = slipFor(sb);
    state.investment = amount;
    state.touched = true;
    saveSlipState();
    // Re-render without losing focus on the input being typed in.
    const active = document.activeElement;
    const caret = active && active.selectionStart;
    renderSlip();
    const input = document.querySelector('.slip-stake input');
    if (input && active && active.closest && active.closest('.slip-stake')) {
        input.focus();
        try { input.setSelectionRange(caret, caret); } catch (e) { /* number inputs */ }
    }
}

function markPlaced(id, label, button) {
    const sb = allSurebets.find(s => s.id === id);
    if (!sb) return;
    const state = slipFor(sb);
    const leg = slipPlan(sb).legs.find(l => l.outcome_label === label);
    const row = button.closest('.leg');
    const input = row.querySelector('[data-placed-odds]');
    const stakeInput = row.querySelector('[data-placed-stake]');
    const odds = parseFloat(input?.value);
    const stake = parseFloat(stakeInput?.value);
    if (!leg || !odds || odds < 1.01) {
        showToast(tr('Enter the odds you actually got'));
        return;
    }
    if (!stake || stake <= 0) {
        showToast(tr('Enter the stake the bookmaker accepted'));
        return;
    }
    // Partial acceptance is a real outcome: the remaining legs are re-planned
    // around the amount the book actually took, not the amount we asked for.
    state.placed[label] = { odds, stake };
    saveSlipState();
    renderSlip();
}

function unmarkPlaced(id, label) {
    const sb = allSurebets.find(s => s.id === id);
    if (!sb) return;
    delete slipFor(sb).placed[label];
    saveSlipState();
    renderSlip();
}

// ─── Verify odds ──────────────────────────────────────────────────────────────
async function verifySurebet(id) {
    const sb = allSurebets.find(s => s.id === id);
    if (!sb) return;
    // One re-check at a time: a second click would re-scrape the same books.
    if (verifyState[id]?.state === 'checking') return;
    verifyState[id] = { state: 'checking', at: new Date() };
    refreshRowBadge(id);
    if (id === selectedSurebetId) renderSlip();
    let result;
    // D8: a re-read price is no newer than the moment the re-check was asked for.
    const sentAt = new Date();
    try {
        const res = await apiFetch('/api/verify', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ...candidateActionHeaders() },
            body: JSON.stringify({ surebet_id: id, mode: currentMode }),
        });
        const data = await res.json();
        if (!res.ok) {
            result = { state: 'unknown', at: new Date(), message: data.detail || tr('request failed ({status})', { status: res.status }) };
        } else if (data.still_profitable === true) {
            result = { state: 'ok', at: new Date(), data };
        } else if (data.still_profitable === false) {
            result = { state: 'gone', at: new Date(), data };
        } else {
            result = { state: 'unknown', at: new Date(), message: data.message || tr('the bookmakers did not all answer'), data };
        }
    } catch (e) {
        result = { state: 'unknown', at: new Date(), message: tr('network error') };
    }
    result.sentAt = sentAt;
    if (result.data) result.issues = verifyIssues(result.data, sb);
    verifyState[id] = result;
    refreshRowBadge(id);
    if (id === selectedSurebetId) renderSlip();
}

// SR9-3: ask the server to open this surebet's leg links. Operator-triggered
// only; the route refuses a second check of the same card inside its interval,
// and the 429's detail is shown instead of being swallowed.
async function checkSurebetLinks(id) {
    const sb = allSurebets.find(s => s.id === id);
    if (!sb) return;
    linkCheckState[id] = { state: 'checking', at: new Date() };
    if (id === selectedSurebetId) renderSlip();
    let result;
    try {
        const res = await apiFetch(`/api/surebets/${encodeURIComponent(id)}/check-links?mode=${currentMode}`, {
            method: 'POST',
            headers: candidateActionHeaders(),
        });
        const data = await res.json();
        if (!res.ok) {
            result = { state: 'error', at: new Date(), message: data.detail || tr('request failed ({status})', { status: res.status }) };
        } else {
            result = { state: 'done', at: new Date(), data };
        }
    } catch (e) {
        result = { state: 'error', at: new Date(), message: tr('network error') };
    }
    linkCheckState[id] = result;
    if (id === selectedSurebetId) renderSlip();
}

function refreshRowBadge(id) {
    const row = document.querySelector(`.sb-row[data-id="${CSS.escape(id)}"]`);
    const sb = allSurebets.find(s => s.id === id);
    if (!row || !sb) return;
    const fresh = buildSurebetRow(sb);
    fresh.classList.toggle('selected', row.classList.contains('selected'));
    fresh.setAttribute('aria-selected', row.getAttribute('aria-selected') || 'false');
    row.replaceWith(fresh);
}

function tickAges() {
    document.querySelectorAll('[data-ago]').forEach(el => {
        el.textContent = formatAgo(new Date(Number(el.dataset.ago)));
    });
    // P0-4: crossing the TTL while the page is open must change what the page
    // allows, not just a number in a corner. Re-render once on the transition.
    const wasStale = document.body.classList.contains('feed-stale');
    renderFreshnessBanner();
    renderScanTiming();
    if (wasStale !== document.body.classList.contains('feed-stale')) {
        applyFilters();
        if (selectedSurebetId) renderSlip();
    }
    // UX1-6: a kickoff crossing a phase boundary changes the slip's advice, so
    // repaint once on the transition instead of on every tick.
    if (slipKickoffPhase !== null) {
        const slip = allSurebets.find(s => s.id === selectedSurebetId);
        const kickoff = slip ? parseKickoff(slip.kickoff) : null;
        const phase = kickoffPhase(kickoff ? kickoff.getTime() : NaN, Date.now());
        if (phase !== slipKickoffPhase) renderSlip();
    }
    // A check that just went stale changes the banner's colour and advice.
    const check = verifyState[selectedSurebetId];
    if (check && check.state === 'ok') {
        const banner = document.querySelector('.verify-banner');
        if (banner && banner.classList.contains('verify-ok') !== (verifyIsFresh(check) && !verifyIsPartial(check))) renderSlip();
    }
}

// ─── Copy ─────────────────────────────────────────────────────────────────────
// A data attribute, never a JavaScript string inside an HTML attribute. The
// value is escaped for attribute context and the click handler reads it back
// from `dataset`, so a quote, backtick, parenthesis or `</script>` in a scraped
// name cannot break out of the button.
function copyAttributes(value, message) {
    // Copying a stale price is the one action that turns a historical number
    // into something a reviewer might place. Re-check stays enabled as the way
    // to establish the current price.
    // `typeof` keeps this helper executable in isolation by the XSS tests, while
    // the browser uses the real freshness state.
    const stale = typeof staleFeed === 'function' && staleFeed()
        ? ' disabled aria-disabled="true" data-stale-blocked="true"'
        : '';
    return `data-action="copy-text" data-copy="${escapeHtml(value)}" data-copy-message="${escapeHtml(message)}"${stale}`;
}

// ─── Ticket filler (bookmarklet) ──────────────────────────────────────────────
// "Fill ticket" hands ONE leg to the BH_Arb bookmarklet as data: "bharb1:" +
// base64url JSON, in the new tab's window.name (opened with noopener, so the book
// page gets no handle on this tab) and on the clipboard for a browser that
// clears the name. On the book's page the operator clicks the bookmarklet; it
// puts the pick on the slip and types the stake. It never places a bet: the
// operator checks the slip and presses the book's own button.
const FILL_PREFIX = 'bharb1:';

function encodeFillLeg(leg) {
    const bytes = new TextEncoder().encode(JSON.stringify(leg));
    let binary = '';
    bytes.forEach(b => { binary += String.fromCharCode(b); });
    return FILL_PREFIX + btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

// The leg as the bookmarklet reads it: the server's proven fill data plus the
// stake and odds this slip plans right now.
function fillLegFor(sb, leg) {
    const fill = leg?.destination?.fill;
    if (!fill || !fill.leg || !fill.url) return null;
    return { ...fill.leg, odds: Number(leg.takenOdds), stake: Number(Number(leg.plannedStake).toFixed(2)), surebet_id: String(sb.id) };
}

function fillButtonHtml(sb, leg) {
    const fill = leg?.destination?.fill;
    if (!fill || !fill.url || leg.placed) return '';
    // A stale price must not become a filled ticket, the same rule as copying it.
    const stale = typeof staleFeed === 'function' && staleFeed()
        ? ' disabled aria-disabled="true" data-stale-blocked="true"' : '';
    const title = fill.stake_supported
        ? tr('Opens {name} with this pick; click the BH_Arb bookmarklet there to put it on the slip with the stake. You place the bet.', { name: bookName(leg.bookmaker) })
        : tr('Opens {name} with this pick; click the BH_Arb bookmarklet there to put it on the slip, then type the stake. You place the bet.', { name: bookName(leg.bookmaker) });
    return `<button type="button" class="btn btn-small btn-primary fill-ticket" data-action="fill-ticket" data-slip-id="${escapeHtml(sb.id)}" data-outcome-label="${escapeHtml(leg.outcome_label)}" title="${escapeHtml(title)}"${stale}>${escapeHtml(tr(fill.stake_supported ? 'Fill ticket' : 'Fill pick'))}</button>`;
}

function fillTicket(id, label) {
    const sb = allSurebets.find(s => s.id === id);
    if (!sb) return;
    const leg = slipPlan(sb).legs.find(l => l.outcome_label === label);
    const payload = fillLegFor(sb, leg);
    const url = payload ? safeUrl(leg.destination.fill.url) : '';
    if (!payload || !url) {
        showToast(tr('No ticket filler for this leg'));
        return;
    }
    const code = encodeFillLeg(payload);
    window.open(url, code, 'noopener');
    copyText(code, tr('Leg code copied. On the {name} page, click the BH_Arb bookmarklet.', { name: bookName(leg.bookmaker) }));
}

// Mirrors scripts/build_bookmarklet.py bookmarklet_href(): escape only what a URL
// would drop or misread (%, #, tabs, newlines).
function bookmarkletHref(code) {
    return 'javascript:' + String(code).replace(/%/g, '%25').replace(/#/g, '%23')
        .replace(/\t/g, '%09').replace(/\r/g, '').replace(/\n/g, '%0A');
}

async function loadBookmarklet() {
    const link = document.getElementById('bookmarklet-link');
    if (!link || link.dataset.ready === 'true') return;
    try {
        const response = await fetch('/js/bharb-fill.min.js');
        if (!response.ok) throw new Error(String(response.status));
        link.setAttribute('href', bookmarkletHref(await response.text()));
        link.dataset.ready = 'true';
        link.removeAttribute('aria-disabled');
    } catch (e) {
        link.setAttribute('aria-disabled', 'true');
    }
}

async function copyText(text, message) {
    try {
        await navigator.clipboard.writeText(text);
    } catch (e) {
        const ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
    }
    if (message) showToast(message);
}

// A manual record of what was actually placed. It never places a bet and it
// does not change the scanner's trust model.
async function logBet(id) {
    const sb = allSurebets.find(s => s.id === id);
    if (!sb) return;
    const state = slipFor(sb);
    const plan = slipPlan(sb);
    const body = {
        surebet_id: sb.id,
        mode: currentMode,
        home_team: sb.home_team,
        away_team: sb.away_team,
        market_type: sb.market_type,
        event_key: sb.event_key || '',
        kickoff: sb.kickoff || '',
        league: sb.league || '',
        sport: sb.sport || 'football',
        investment: state.investment,
        notes: tr('Logged from the bet slip'),
        legs: plan.legs.map(leg => ({
            bookmaker: leg.bookmaker,
            outcome_label: leg.outcome_label,
            odds: leg.odds,
            stake: leg.plannedStake,
            accepted_odds: leg.placed ? leg.takenOdds : 0,
            accepted_stake: leg.placed ? leg.plannedStake : 0,
            market_type: leg.market_type || sb.market_type,
            line: leg.line || '',
            settlement: leg.settlement || '',
            period: leg.period || '',
        })),
    };
    try {
        const response = await apiFetch('/api/bets', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        }, tr('This SureBet deployment requires an API key to log a bet.'));
        if (!response.ok) throw new Error(tr('HTTP {status}', { status: response.status }));
        showToast(tr('Bet logged. Settle it in the bet log when the legs finish.'));
        if (activeTab === 'bets') loadBets();
        refreshLoggedBets();
    } catch (error) {
        showToast(tr('Could not log the bet: {error}', { error: error.message }));
    }
}

function copySurebetDetails(id) {
    if (staleFeed()) {
        showToast(tr('Historical prices — re-check the odds before copying.'));
        return;
    }
    const sb = allSurebets.find(s => s.id === id);
    if (!sb) return;
    const plan = slipPlan(sb);
    const kickoff = parseKickoff(sb.kickoff);
    const lines = [
        `${formatTeamName(sb.home_team)} – ${formatTeamName(sb.away_team)}`,
        `${formatLeague(sb.league)} · ${kickoff ? formatKickoffLong(kickoff) : tr('kickoff unknown')}`,
        tr('{market} · profit {profit}% ({amount} KM on {total} KM)', { market: marketLabel(sb.market_type), profit: plan.profitPercent.toFixed(2), amount: money(plan.profit), total: money(plan.total) }),
        '',
        ...plan.legs.map((leg, index) => {
            const dest = leg.destination || {};
            const link = dest.url || '';
            const listing = sb.listings?.[leg.bookmaker];
            const listed = listing ? ` [${listing.home} – ${listing.away}]` : '';
            const where = dest.kind ? ` {${dest.kind}}` : '';
            return `${index + 1}. ${bookName(leg.bookmaker)}${listed}: ${leg.outcome_label} @ ${leg.takenOdds.toFixed(2)} → ${leg.plannedStake.toFixed(stakeRounding === 'exact' ? 2 : 0)} KM${where}${link ? ' ' + link : ''}`;
        }),
    ];
    copyText(lines.join('\n'), tr('Slip copied'));
}

// ─── No-surebet diagnostic ─────────────────────────────────────────────────────
//
// The reason a surebet is absent is the one thing an operator cannot work out
// from the screen. It is read off the two payloads the dashboard already polls.
// `frontend/js/no-surebet-reasons.json` holds the copy and the guards; this
// module holds the arithmetic, and `tests/test_frontend_empty_state.py` holds
// the truth table that proves the two cannot disagree.

// The only place a case's behaviour is defined. An action the table names that
// this map does not implement renders nothing.
const DIAGNOSTIC_ACTIONS = {
    resetFilters: { label: 'Reset Filters', handler: () => resetFilters() },
    showReview: { label: 'Open review queue', handler: () => switchTab('review') },
    scanNow: { label: 'Scan now', handler: () => scanNow() },
};

// Which elements hold the copy in each panel.
const DIAGNOSTIC_PANELS = {
    'empty-state': { title: '.empty-state-title', body: '.empty-state-desc', actions: '#empty-state-actions' },
    'no-results': { title: '#no-results-title', body: '#no-results-desc', actions: '#no-results-actions' },
};

function formatCount(value) {
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric.toLocaleString() : '0';
}

async function loadNoSurebetReasons() {
    try {
        const res = await fetch('/js/no-surebet-reasons.json');
        if (!res.ok) throw new Error(`copy table responded ${res.status}`);
        noSurebetReasons = await res.json();
    } catch (error) {
        // Falling back to a hard-coded sentence would name a cause that has not
        // been checked, so the dashboard says it does not know instead.
        console.warn('No-surebet copy table unavailable:', error);
        noSurebetReasons = null;
    }
}

// The facts every case is decided from. `match_groups` is read from the
// results payload, the same list the dashboard shows.
function diagnosticFlags(health, results, counts) {
    const feed = health?.prematch;
    return {
        scan_completed: feed?.last_scan_age_sec != null,
        scanned: Number(health?.matches_cached) > 0 && feed?.last_scan_age_sec != null,
        unverified_links: Number(health?.unverified_links) > 0,
        verified_groups: Number(results?.match_groups) > 0,
        have_surebets: Number(counts.surebets) > 0,
        show_surebets: Number(counts.shownSurebets) > 0,
    };
}

function selectNoSurebetReason(flags) {
    const table = noSurebetReasons;
    if (!table || !Array.isArray(table.cases)) return null;
    return table.cases.find(reason => {
        const guard = reason.guard || {};
        const all = Array.isArray(guard.all) ? guard.all : [];
        const none = Array.isArray(guard.none) ? guard.none : [];
        return all.every(flag => flags[flag] === true) && none.every(flag => flags[flag] !== true);
    }) || null;
}

function diagnosticValues(health, results, counts) {
    return {
        matches: formatCount(health?.matches_cached),
        unverified_links: formatCount(health?.unverified_links),
        verified_groups: formatCount(results?.match_groups),
        surebets: formatCount(counts.surebets),
        profit_floor_percent: formatCount(noSurebetReasons?.profit_floor_percent),
    };
}

// Every count substituted into the copy goes through escapeHtml. An unknown
// placeholder is left alone so a typo in the table shows up.
function fillDiagnosticBody(template, values) {
    return String(template ?? '').replace(/\{([a-z_]+)\}/g, (whole, name) => (
        Object.prototype.hasOwnProperty.call(values, name) ? escapeHtml(values[name]) : whole
    ));
}

function renderCaseCopy(reason, values) {
    if (!reason) return { title: '', body: '' };
    const bosnian = language === 'bs';
    const title = (bosnian && reason.title_bs) || reason.title;
    const body = (bosnian && reason.body_bs) || reason.body;
    return {
        title: fillDiagnosticBody(title, values),
        body: fillDiagnosticBody(body, values),
    };
}

function renderDiagnosticActions(reason) {
    const names = Array.isArray(reason?.actions) ? reason.actions : [];
    return names
        .filter(name => Object.prototype.hasOwnProperty.call(DIAGNOSTIC_ACTIONS, name))
        .map(name => {
            const action = DIAGNOSTIC_ACTIONS[name];
            return `<button type="button" class="btn btn-secondary" data-diagnostic-action="${escapeHtml(name)}">${escapeHtml(tr(action.label))}</button>`;
        })
        .join('');
}

function writeDiagnosticPanel(panel, reason, copy) {
    const slots = DIAGNOSTIC_PANELS[reason.panel] || DIAGNOSTIC_PANELS['empty-state'];
    const title = panel.querySelector(slots.title);
    const body = panel.querySelector(slots.body);
    const actions = document.querySelector(slots.actions);
    if (title) title.innerHTML = copy.title;
    if (body) body.innerHTML = copy.body;
    if (!actions) return;
    actions.innerHTML = renderDiagnosticActions(reason);
    actions.hidden = !actions.innerHTML;
    actions.querySelectorAll('[data-diagnostic-action]').forEach(button => {
        const action = DIAGNOSTIC_ACTIONS[button.dataset.diagnosticAction];
        if (action) button.addEventListener('click', action.handler);
    });
}

// Shown when the dashboard cannot name a cause. Neither case may fall back to a
// hard-coded sentence: guessing is the defect this module exists to remove.
const DIAGNOSTIC_UNAVAILABLE = {
    noCopyTable: 'The dashboard could not read its diagnostic copy, so it cannot tell you why this scan returned nothing. /api/health and /api/results hold the counts it would have used.',
    countsUnread: 'The dashboard has not read the counts for this scan yet, so it cannot tell you why there is no surebet. /api/health and /api/results hold them.',
};

function renderNoSurebetState() {
    const emptyState = document.getElementById('empty-state');
    const noResults = document.getElementById('no-results');
    if (!emptyState || !noResults) return;
    // Without the counts, "no surebets" is not evidence of anything, so nothing
    // is claimed until /api/health has answered.
    if (!noSurebetReasons || !healthSnapshot) {
        renderDiagnosticUnavailable();
        return;
    }
    const counts = {
        surebets: allSurebets.length,
        shownSurebets: filteredSurebets.length,
    };
    const reason = selectNoSurebetReason(
        diagnosticFlags(healthSnapshot, resultsSnapshot, counts)
    );
    if (!reason) {
        emptyState.hidden = true;
        noResults.hidden = true;
        return;
    }
    const intoNoResults = reason.panel === 'no-results';
    const panel = intoNoResults ? noResults : emptyState;
    const other = intoNoResults ? emptyState : noResults;
    panel.hidden = false;
    other.hidden = true;
    // The bookmaker row is an invitation to scan, so it only shows for the case
    // that asks for one. The stylesheet's `[hidden]` rule outranks the row's
    // `display: flex`, so the attribute is enough.
    const bookies = emptyState.querySelector('.empty-state-bookies');
    if (bookies) bookies.hidden = reason.id !== 'never_scanned';
    const cta = emptyState.querySelector('.empty-cta');
    if (cta) cta.hidden = reason.id !== 'never_scanned';
    writeDiagnosticPanel(panel, reason, renderCaseCopy(
        reason,
        diagnosticValues(healthSnapshot, resultsSnapshot, counts),
    ));
}

function renderDiagnosticUnavailable() {
    const emptyState = document.getElementById('empty-state');
    const noResults = document.getElementById('no-results');
    if (noResults) {
        noResults.hidden = true;
    }
    if (!emptyState) return;
    emptyState.hidden = false;
    const title = emptyState.querySelector('.empty-state-title');
    const body = emptyState.querySelector('.empty-state-desc');
    if (title) title.textContent = tr('No Surebets — Reason Unknown');
    if (body) body.textContent = noSurebetReasons
        ? tr(DIAGNOSTIC_UNAVAILABLE.countsUnread)
        : tr(DIAGNOSTIC_UNAVAILABLE.noCopyTable);
    const bookies = emptyState.querySelector('.empty-state-bookies');
    if (bookies) bookies.hidden = true;
    const cta = emptyState.querySelector('.empty-cta');
    if (cta) cta.hidden = true;
    const actions = document.getElementById('empty-state-actions');
    if (actions) {
        actions.innerHTML = '';
        actions.hidden = true;
    }
}

// Re-read the retained payloads on the 30s cadence, so a reason that changes
// is corrected without waiting for a filter change.
function refreshNoSurebetState() {
    const emptyState = document.getElementById('empty-state');
    const noResults = document.getElementById('no-results');
    const panelIsUp = [emptyState, noResults]
        .some(panel => panel && !panel.hidden);
    if (!panelIsUp) return;
    renderNoSurebetState();
}

// ─── Candidate review ──────────────────────────────────────────────────────────
const REASON_UNKNOWN_LABEL = 'Unrecognised gate reason';

function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, character => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#039;',
    })[character]);
}

function safeUrl(value) {
    if (!value) return '';
    try {
        const parsed = new URL(String(value), window.location.href);
        return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : '';
    } catch (e) {
        return '';
    }
}

// The card is a name judgement, so give the reviewer the evidence: one search
// for both spellings, the competition and the date. This is a link, not a
// server-side verdict — a human still decides, and the gate still proves.
function fixtureSearchUrl(candidate) {
    const teams = [candidate.home_team, candidate.away_team].filter(Boolean).join(' vs ');
    const date = candidate.kickoff ? String(candidate.kickoff).slice(0, 10) : '';
    const query = [teams, candidate.league || '', date].filter(Boolean).join(' ');
    return `https://www.google.com/search?q=${encodeURIComponent(query)}`;
}

// ─── Group evidence (P1-1) ───────────────────────────────────────────────────
// The list is always bounded by `/api/groups`; the detail call is the only
// place a full evidence trail is downloaded.
async function loadEvidence(reset = false) {
    if (reset) evidenceOffset = 0;
    const list = document.getElementById('evidence-list');
    const detail = document.getElementById('evidence-detail');
    if (!list) return;
    if (detail) detail.hidden = true;
    list.hidden = false;

    const status = document.getElementById('evidence-status')?.value || '';
    const search = (document.getElementById('evidence-search')?.value || '').trim();
    let query = `mode=${encodeURIComponent(currentMode)}&limit=${EVIDENCE_PAGE_SIZE}&offset=${evidenceOffset}`;
    if (status) query += `&status=${encodeURIComponent(status)}`;
    if (search) query += `&search=${encodeURIComponent(search)}`;
    // Only the newest request may paint: an older search answering late must
    // not replace the page for what the box says now.
    const token = ++evidenceRequestSeq;

    try {
        const response = await apiFetch(`/api/groups?${query}`);
        if (!response.ok) throw new Error(`groups responded ${response.status}`);
        const payload = await response.json();
        if (token !== evidenceRequestSeq) return;
        evidenceTotal = Number(payload.total) || 0;
        evidenceOffset = Number(payload.offset) || 0;
        renderEvidenceList(payload);
    } catch (error) {
        if (token !== evidenceRequestSeq) return;
        console.error('Group evidence load failed:', error);
        list.innerHTML = `<div class="empty-state"><h2 class="empty-state-title">${escapeHtml(tr('Could not load group evidence.'))}</h2><p class="empty-state-desc">${escapeHtml(tr('The API did not return a group page.'))}</p></div>`;
        setText('evidence-page', '—');
    }
}

function renderEvidenceList(payload) {
    const list = document.getElementById('evidence-list');
    if (!list) return;
    const groups = payload.groups || [];
    const total = Number(payload.total) || 0;
    const offset = Number(payload.offset) || 0;
    const count = Number(payload.count) || groups.length;
    setText('evidence-page', total
        ? tr('{start}–{end} of {total}', { start: offset + 1, end: offset + count, total })
        : tr('0 groups'));
    if (!groups.length) {
        list.innerHTML = `<div class="empty-state"><h2 class="empty-state-title">${escapeHtml(tr('No matching groups.'))}</h2><p class="empty-state-desc">${escapeHtml(tr('Change the filters or run a scan for this feed.'))}</p></div>`;
        return;
    }
    list.innerHTML = groups.map(group => {
        const bookmakers = (group.bookmakers || []).map(book => bookName(book.bookmaker)).join(' · ');
        const reasons = (group.reasons || []).slice(0, 4).map(reason => reasonLabel(reason)).join(', ');
        return `<button type="button" class="evidence-row" data-action="evidence-open" data-group-id="${escapeHtml(group.group_id)}">
            <span class="evidence-row-title">${escapeHtml(group.canonical_match || tr('unknown fixture'))}</span>
            <span class="evidence-row-status" data-state="${escapeHtml(group.status || '')}">${escapeHtml(groupStatusLabel(group.status))}</span>
            <span class="evidence-row-meta">${escapeHtml(formatLeague(group.league))} · ${escapeHtml(bookmakers || tr('no books'))}</span>
            <span class="evidence-row-meta">${escapeHtml(reasons || tr('no gate reasons'))}</span>
        </button>`;
    }).join('');
}

function setEvidenceOffset(offset) {
    const lastPageStart = evidenceTotal
        ? Math.floor((evidenceTotal - 1) / EVIDENCE_PAGE_SIZE) * EVIDENCE_PAGE_SIZE
        : 0;
    evidenceOffset = Math.max(0, Math.min(offset, lastPageStart));
    loadEvidence();
}

function showEvidenceList() {
    const list = document.getElementById('evidence-list');
    const detail = document.getElementById('evidence-detail');
    if (list) list.hidden = false;
    if (detail) { detail.hidden = true; detail.innerHTML = ''; }
}

async function loadEvidenceDetail(groupId) {
    const list = document.getElementById('evidence-list');
    const detail = document.getElementById('evidence-detail');
    if (!list || !detail || groupId == null) return;
    try {
        const response = await apiFetch(`/api/groups/${encodeURIComponent(groupId)}?mode=${encodeURIComponent(currentMode)}`);
        if (!response.ok) throw new Error(tr('group responded {status}', { status: response.status }));
        const payload = await response.json();
        renderEvidenceDetail(payload.group);
        list.hidden = true;
        detail.hidden = false;
        // M12-4: the per-book odds table is a verified-group extra.
        if (payload.group && payload.group.status === 'verified') {
            loadGroupOdds(groupId);
        }
    } catch (error) {
        console.error('Group detail load failed:', error);
        list.hidden = true;
        detail.hidden = false;
        detail.innerHTML = `<div class="empty-state"><h2 class="empty-state-title">${escapeHtml(tr('Could not load this group.'))}</h2><p class="empty-state-desc">${escapeHtml(tr('The group may have been replaced by a new scan.'))}</p></div>`;
    }
}

// M12-4: every member book's last-scan price for one verified match. Pure
// (a payload in, a string out), so the node test renders it without a DOM.
// No margin, no stake, no link: this is not a surebet the pricing guards
// checked, and the caption says so.
function oddsTableHtml(payload) {
    const boards = Array.isArray(payload && payload.boards) ? payload.boards : [];
    if (!boards.length) return '';
    const parts = [
        `<p class="hint">${escapeHtml(tr('Prices as read by the last scan. Not re-checked, and not a list of surebets.'))}</p>`,
    ];
    for (const board of boards) {
        const labels = Array.isArray(board.labels) ? board.labels : [];
        const best = board.best || {};
        const heading = `${escapeHtml(marketLabel(board.market_type))}`;
        const head = `<tr><th></th>${labels.map(label => `<th>${escapeHtml(label)}</th>`).join('')}</tr>`;
        const rows = (Array.isArray(board.rows) ? board.rows : []).map(row => {
            const unpriced = row.priced === false;
            const cells = labels.map(label => {
                const cell = row.prices && row.prices[label];
                if (!cell) return '<td class="mono">—</td>';
                const classes = ['mono'];
                const isBest = !unpriced && !cell.stale
                    && best[label] && cell.value === best[label].value
                    && (best[label].books || []).includes(row.bookmaker);
                if (isBest) classes.push('odds-best');
                if (cell.stale) classes.push('odds-stale');
                const title = cell.stale ? ` title="${escapeHtml(tr('frozen price'))}"` : '';
                return `<td class="${classes.join(' ')}"${title}>${escapeHtml(Number(cell.value).toFixed(2))}</td>`;
            }).join('');
            const note = unpriced ? ` <span class="odds-unpriced">${escapeHtml(tr('not priced this scan'))}</span>` : '';
            return `<tr${unpriced ? ' class="odds-unpriced"' : ''}><td>${escapeHtml(bookName(row.bookmaker))}${note}</td>${cells}</tr>`;
        }).join('');
        parts.push(`<h3>${heading}</h3><table class="scan-cost-table"><thead>${head}</thead><tbody>${rows}</tbody></table>`);
    }
    const skipped = (payload && payload.skipped_books) || [];
    if (skipped.length) {
        parts.push(`<p class="hint">${skipped.map(item =>
            escapeHtml(tr('{book}: not shown ({reason})', { book: bookName(item.bookmaker), reason: item.reason }))
        ).join('<br>')}</p>`);
    }
    return parts.join('\n');
}

// M12-4: load the odds table into the detail's container. The evidence trail
// stands on its own, so a failed or refused load just leaves the box empty.
async function loadGroupOdds(groupId) {
    const box = document.getElementById('evidence-odds');
    if (!box || groupId == null) return;
    box.innerHTML = '';
    try {
        const response = await apiFetch(`/api/groups/${encodeURIComponent(groupId)}/odds?mode=${encodeURIComponent(currentMode)}`);
        if (!response.ok) return;
        const payload = await response.json();
        box.innerHTML = oddsTableHtml(payload);
    } catch (e) { /* the odds table is advisory */ }
}

function renderEvidenceDetail(group) {
    const detail = document.getElementById('evidence-detail');
    if (!detail || !group) return;
    const books = (group.bookmakers || []).map(book =>
        `<li><b>${escapeHtml(bookName(book.bookmaker))}</b> · ${escapeHtml(tr('event'))} ${escapeHtml(book.event_id || '—')} · ${escapeHtml(tr('{count} markets', { count: String(book.num_markets || 0) }))}</li>`
    ).join('');
    const evidence = (group.evidence || []).map(item => {
        const confidence = Number(item.confidence);
        const confidenceText = Number.isFinite(confidence) ? tr(' · confidence {value}', { value: confidence.toFixed(2) }) : '';
        const league = (item.league_pair || []).length ? tr(' · league {leagues}', { leagues: item.league_pair.join(' / ') }) : '';
        return `<li><b>${escapeHtml(tr(item.rule || 'evidence'))}</b> <span class="evidence-reason">${escapeHtml(item.reason || '')}${escapeHtml(confidenceText)}${escapeHtml(league)}</span></li>`;
    }).join('');
    detail.innerHTML = `
        <div class="evidence-detail-head">
            <button type="button" class="btn btn-small btn-secondary" data-action="evidence-close">← ${escapeHtml(tr('All groups'))}</button>
            <h3>${escapeHtml(group.canonical_match || tr('unknown fixture'))}</h3>
            <span class="evidence-row-status" data-state="${escapeHtml(group.status || '')}">${escapeHtml(groupStatusLabel(group.status))}</span>
        </div>
        <div class="evidence-row-meta">${escapeHtml(formatLeague(group.league))} · ${escapeHtml(group.kickoff || tr('kickoff unknown'))}</div>
        <h3>${escapeHtml(tr('Bookmakers'))}</h3>
        <ul>${books || `<li>${escapeHtml(tr('none'))}</li>`}</ul>
        <h3>${escapeHtml(tr('Gate evidence'))}</h3>
        <ul>${evidence || `<li>${escapeHtml(tr('none recorded'))}</li>`}</ul>
        <div id="evidence-odds"></div>
    `;
}

function renderCandidatesMessage(message) {
    const list = document.getElementById('candidates-list');
    if (!list) return;
    list.innerHTML = `
        <div class="empty-state">
            <h2 class="empty-state-title">${escapeHtml(message)}</h2>
            <p class="empty-state-desc">${escapeHtml(tr('The review queue could not be refreshed. Try again in a moment.'))}</p>
        </div>
    `;
}

// The queue is served one bounded page at a time: a full scan can queue five
// figures, and this tab re-renders every poll.
const CANDIDATE_PAGE_SIZE = 100;

function candidateActionHeaders(headers = {}) {
    const merged = { ...headers };
    if (candidateApiKey) merged['X-API-Key'] = candidateApiKey;
    return merged;
}

async function apiFetch(url, options = {}, promptText = 'This SureBet deployment requires an API key.') {
    const send = () => fetch(url, { ...options, headers: candidateActionHeaders(options.headers || {}) });
    const keyUsed = candidateApiKey;
    let response = await send();
    if (response.status !== 401) return response;
    if (candidateApiKey && candidateApiKey !== keyUsed) return send();
    // A background poll does not re-ask after a cancel; a click (a POST) does.
    if (candidateApiKeyDeclined && !options.method) return response;
    const entered = window.prompt(tr(promptText));
    if (entered && entered.trim()) {
        candidateApiKey = entered.trim();
        candidateApiKeyDeclined = false;
        try { sessionStorage.setItem('apiKey', candidateApiKey); } catch (e) { /* storage unavailable */ }
        response = await send();
    } else {
        candidateApiKeyDeclined = true;
    }
    return response;
}

const SWEEP_MAX_CALLS = 100;
// Mirrors scripts/sweep_links.py: ten waits, then give up and say why.
const SWEEP_MAX_RATE_LIMIT_WAITS = 10;

function sweepDelay(ms) {
    return new Promise(resolve => setTimeout(resolve, ms));
}

// A sweep is just repeated verify-links calls. The server owns the cursor, so
// this loop stops when it reports remaining=0; a 429 is waited out, never
// bypassed. One completed report is posted to /api/link-sweeps, even when the
// sweep failed — the measurement matters most when it did.
async function sweepLinks() {
    if (sweepState.running) return;
    const bookEl = document.getElementById('sweep-book');
    const statusEl = document.getElementById('sweep-status');
    const bookmaker = bookEl ? bookEl.value : '';
    const mode = currentMode;
    if (!bookmaker) {
        if (statusEl) statusEl.textContent = tr('Pick a book with a declared event route first.');
        return;
    }
    sweepState.running = true;
    const startedAt = new Date().toISOString();
    const totals = {
        bookmaker, mode, calls: 0, available: 0, checked: 0,
        verified: 0, failed: 0, errored: 0, unchecked: 0,
        remaining: 0, last_next_offset: 0,
    };
    let status = 'budget_exhausted';
    let httpError = '';
    let rateLimitWaits = 0;
    const callsDetail = [];
    try {
        while (totals.calls < SWEEP_MAX_CALLS) {
            const query = `bookmaker=${encodeURIComponent(bookmaker)}&mode=${encodeURIComponent(mode)}&limit=5`;
            const response = await apiFetch(
                `/api/verify-links?${query}`,
                { method: 'POST' },
                'This SureBet deployment requires an API key to sweep links.'
            );
            if (response.status === 429) {
                rateLimitWaits += 1;
                if (rateLimitWaits > SWEEP_MAX_RATE_LIMIT_WAITS) {
                    status = 'rate_limited';
                    httpError = 'rate limit did not clear after 10 waits';
                    break;
                }
                if (statusEl) statusEl.textContent = tr('Rate limited by the server — waiting before the next check…');
                await sweepDelay(5000);
                continue;
            }
            if (!response.ok) throw new Error(tr('verify-links returned {status}', { status: response.status }));
            const body = await response.json();
            totals.calls += 1;
            totals.available = Math.max(totals.available, Number(body.available || 0));
            for (const key of ['checked', 'verified', 'failed', 'errored', 'unchecked']) {
                totals[key] += Number(body[key] || 0);
            }
            totals.remaining = Number(body.remaining || 0);
            totals.last_next_offset = Number(body.next_offset || 0);
            callsDetail.push({
                status: body.status,
                checked: Number(body.checked || 0),
                verified: Number(body.verified || 0),
                failed: Number(body.failed || 0),
                errored: Number(body.errored || 0),
                unchecked: Number(body.unchecked || 0),
                remaining: totals.remaining,
            });
            if (statusEl) {
                statusEl.textContent = tr('Checked {checked} · verified {verified} · failed {failed} · errored {errored} · remaining {remaining}', totals);
            }
            if (body.status === 'skipped' || totals.remaining === 0) {
                status = body.status === 'skipped' ? 'skipped' : 'converged';
                break;
            }
            await sweepDelay(1500);
        }
    } catch (error) {
        status = 'request_failed';
        httpError = error.message;
        if (statusEl) statusEl.textContent = tr('Sweep failed: {error}', { error: error.message });
    }
    const report = {
        ...totals, status, http_error: httpError,
        started_at: startedAt, ended_at: new Date().toISOString(),
        rate_limit_waits: rateLimitWaits, calls_detail: callsDetail,
    };
    try {
        const reportResponse = await apiFetch(
            '/api/link-sweeps',
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(report),
            },
            'This SureBet deployment requires an API key to save the sweep report.'
        );
        if (!reportResponse.ok) throw new Error(tr('HTTP {status}', { status: reportResponse.status }));
        if (statusEl && status !== 'request_failed') {
            statusEl.textContent = tr('Sweep {status}: {checked} checked, {verified} verified, {failed} failed, {errored} errored.', { status, checked: totals.checked, verified: totals.verified, failed: totals.failed, errored: totals.errored });
        }
    } catch (error) {
        if (statusEl) statusEl.textContent = tr('Sweep failed: {error}', { error: error.message });
    } finally {
        sweepState.running = false;
    }
}

async function loadCandidates() {
    // The 30 s refresh, a scan's completion and a tab switch can overlap: only
    // the newest answer paints.
    const token = ++candidatesRequestSeq;
    try {
        // Only the pairs a mapping can clear. A full scan queues thousands, and
        // most are refused for a league gap, a kickoff no decision moves or a
        // name pair below the reviewed-alias floor: a card there promises a fix
        // that does not exist. `closeable_only` includes both team aliases and
        // league mappings (N2-3); the server still reports the full `total`, the
        // alias-only `actionable_total` and the closeable `closeable_total` so
        // the tab can say exactly what it is not showing.
        // The shared apiFetch: this tab re-reads every 30 s, so a cancelled key
        // prompt must stay cancelled and an entered key must be kept for the
        // session, or each refresh would re-ask (and count against the server's
        // API-key lockout).
        const response = await apiFetch(
            `/api/candidates?closeable_only=true&limit=${CANDIDATE_PAGE_SIZE}&offset=0&mode=${currentMode}`,
            {},
            'This SureBet deployment requires an API key to read the review queue.'
        );
        if (response.ok === false) throw new Error(tr('Candidate request failed ({status})', { status: response.status }));
        const data = await response.json();
        if (token !== candidatesRequestSeq) return;
        renderCandidates(
            Array.isArray(data.candidates) ? data.candidates : [],
            Number(data.total) || 0,
            Number(data.closeable_total ?? data.actionable_total) || 0,
            data.blocker_counts || {},
            data.remediation_counts || {},
            {
                found: Number(data.found) || 0,
                dropped: Number(data.dropped) || 0,
                cap: Number(data.cap) || 0,
            },
        );
    } catch (error) {
        console.error('Candidates load failed:', error);
        if (token !== candidatesRequestSeq) return;
        renderCandidatesMessage(tr('Could not load candidates.'));
    }
}

function renderCandidates(candidates, total, closeableTotal, blockerCounts = {}, remediationCounts = {}, capInfo = {}) {
    const list = document.getElementById('candidates-list');
    const count = document.getElementById('review-count');
    const queue = Array.isArray(candidates) ? candidates : [];
    if (!list) return;
    if (count) count.textContent = closeableTotal;

    if (!queue.length) {
        // Two different nothings: an empty filtered page can still sit on top
        // of a large queue no human decision can move.
        const nothingQueued = total === 0;
        list.innerHTML = `
            <div class="empty-state">
                <h2 class="empty-state-title">${escapeHtml(nothingQueued ? tr('No unresolved pairings.') : tr('No actionable pairings.'))}</h2>
                <p class="empty-state-desc">${escapeHtml(nothingQueued
                    ? tr('The ledger has not left any pairing without a terminal decision.')
                    : tr('{count} pairing(s) are informational; the ledger learns them automatically.', { count: total }))}</p>
            </div>
        `;
        return;
    }

    // The closest spellings first: those are the quickest for a human to decide.
    const orderedCandidates = [...queue].sort(
        (left, right) => (Number(right.name_score) || 0) - (Number(left.name_score) || 0),
    );

    // M2-4: the queue is capped, so the tab says so. A reviewer must never read
    // a retained page as the whole queue.
    const droppedByCap = Number(capInfo.dropped) || 0;
    const capNote = droppedByCap > 0
        ? `<p class="candidates-page-note">${escapeHtml(tr('The review queue keeps {retained} of {found} pairings found this scan (cap {cap}); {dropped} lower-priority pairings were not retained.', { retained: total, found: Number(capInfo.found) || total, cap: Number(capInfo.cap) || 0, dropped: droppedByCap }))}</p>`
        : '';
    const pageNote = total > queue.length
        ? `<p class="candidates-page-note">${escapeHtml(tr('Showing {shown} of {closeable} pairings a mapping can close, of {total} queued in total. The rest cannot be closed by a team alias or league mapping.', { shown: queue.length, closeable: closeableTotal, total }))}</p>`
        : '';
    const blockers = {
        alias: Number(blockerCounts.alias) || 0,
        league: Number(blockerCounts.league) || 0,
        link: Number(blockerCounts.link) || 0,
        other: Number(blockerCounts.other) || 0,
    };
    const remediation = {
        alias: Number(remediationCounts.alias) || 0,
        league: Number(remediationCounts.league) || 0,
        both: Number(remediationCounts['alias+league']) || 0,
        systemLink: Number(remediationCounts.system_link) || 0,
        none: Number(remediationCounts.none) || 0,
    };
    const blockerNote = total
        ? `<p class="candidates-page-note">${escapeHtml(tr('Queue: {alias} actionable · {league} league-blocked · {link} link-pending · {other} informational. Closeable by a proposed mapping: {rAlias} alias · {rLeague} league · {rBoth} alias+league · {rLink} system-link · {rNone} none of {total}.', { alias: blockers.alias, league: blockers.league, link: blockers.link, other: blockers.other, rAlias: remediation.alias, rLeague: remediation.league, rBoth: remediation.both, rLink: remediation.systemLink, rNone: remediation.none, total }))}</p>`
        : '';

    list.innerHTML = capNote + blockerNote + pageNote + orderedCandidates.map((candidate) => {
        const id = escapeHtml(candidate.id || '');
        const homeTeam = escapeHtml(formatTeamName(candidate.home_team || tr('Unknown')));
        const awayTeam = escapeHtml(formatTeamName(candidate.away_team || tr('Unknown')));
        const league = escapeHtml(formatLeague(candidate.league || tr('Unknown league')));
        const kickoffDate = candidate.kickoff ? parseKickoff(candidate.kickoff) : null;
        const kickoff = kickoffDate ? escapeHtml(formatKickoff(kickoffDate)) : tr('Kickoff unknown');
        const bookmakers = (Array.isArray(candidate.bookmakers) ? candidate.bookmakers : [])
            .map(bookmaker => escapeHtml(bookName(bookmaker)))
            .join(' / ') || tr('No bookmakers recorded');
        const nameScore = Math.round(Number(candidate.name_score) || 0);
        const positions = Array.isArray(candidate.team_positions) ? candidate.team_positions : [];
        const positionItems = positions.length
            ? positions.map(position => `
                <li class="candidate-position${position.team_a !== position.team_b ? ' differs' : ''}">
                    <span class="candidate-position-slot">${escapeHtml(position.position)}</span>
                    <span>${escapeHtml(position.team_a)}</span>
                    <span aria-hidden="true">≈</span>
                    <span>${escapeHtml(position.team_b)}</span>
                </li>
            `).join('')
            : `<li class="candidate-position candidate-position-none">${escapeHtml(tr('No cross-bookmaker names recorded — run a scan to regenerate this candidate'))}</li>`;
        const searchUrl = fixtureSearchUrl(candidate);
        const readOnlyNote = tr(candidate.link_blocked
            ? 'The ledger learns this pairing automatically; the link half is a separate machine check.'
            : 'The ledger learns this pairing automatically; this card is informational.');
        const reasons = Array.isArray(candidate.rule_rejections) ? candidate.rule_rejections : [];
        const reasonItems = reasons.length
            ? reasons.map(reason => {
                const rawCode = String(reason);
                const label = reasonLabel(rawCode) || tr(REASON_UNKNOWN_LABEL);
                return `<li class="candidate-reason" title="${escapeHtml(rawCode)}">${escapeHtml(label)}</li>`;
            }).join('')
            : `<li class="candidate-reason candidate-reason-none">${escapeHtml(tr('No reason recorded'))}</li>`;
        const candidateRemediation = candidate.remediation || null;
        const actionKey = candidateRemediation ? String(candidateRemediation.action || 'none') : 'none';
        const actionLabel = tr(REMEDIATION_LABELS[actionKey] || REMEDIATION_LABELS.none);
        const proposalItems = candidateRemediation && Array.isArray(candidateRemediation.proposals)
            ? candidateRemediation.proposals.map(proposal => {
                const kind = tr(proposal.kind === 'league_equivalence' ? 'league mapping' : 'team alias');
                const ledger = proposal.ledger_status && proposal.ledger_status !== 'absent'
                    ? `${tr(proposal.ledger_status)} ${(Number(proposal.ledger_confidence) * 100).toFixed(0)}%`
                    : tr('absent from ledger');
                return `<li class="candidate-proposal" title="${escapeHtml(tr('{entry} — ledger {ledger}; proposal only', { entry: proposal.entry || '', ledger }))}">`
                    + `<span class="candidate-proposal-kind">${escapeHtml(kind)}</span> `
                    + `<span class="mono">${escapeHtml(proposal.entry || '')}</span> `
                    + `<span class="candidate-proposal-ledger">${escapeHtml(tr('ledger {ledger}', { ledger }))}</span></li>`;
            }).join('')
            : '';
        const remediationBlock = candidateRemediation
            ? `<div class="candidate-remediation" data-action="${escapeHtml(actionKey)}">
                    <p class="candidate-remediation-head"><span class="candidate-remediation-action">${escapeHtml(actionLabel)}</span> <span class="candidate-proposal-only">${escapeHtml(tr('proposal only — nothing is applied'))}</span></p>
                    ${proposalItems ? `<ul class="candidate-proposals" aria-label="${escapeHtml(tr('Proposed mappings'))}">${proposalItems}</ul>` : ''}
                </div>`
            : '';
        return `
            <article class="candidate-card" data-id="${id}">
                <div class="candidate-body">
                    <div class="candidate-card-header">
                        <div class="candidate-teams"><span>${homeTeam}</span> <span class="candidate-vs">vs</span> <span>${awayTeam}</span></div>
                        <span class="name-score" data-score="${nameScore >= 85 ? 'high' : nameScore >= 65 ? 'mid' : 'low'}" title="${escapeHtml(tr('How alike the least-alike name pair is'))}">${escapeHtml(tr('{score}% alike', { score: nameScore }))}</span>
                    </div>
                    <div class="candidate-meta">${league} · ${kickoff} · ${bookmakers}</div>
                    <ul class="candidate-positions" aria-label="${escapeHtml(tr('How the two bookmakers spell each team'))}">${positionItems}</ul>
                    <ul class="candidate-reasons" aria-label="${escapeHtml(tr('Why the certainty gate refused'))}">${reasonItems}</ul>
                    ${remediationBlock}
                    <p class="candidate-approval-note">${escapeHtml(readOnlyNote)}</p>
                </div>
                <div class="candidate-actions">
                    <a class="btn btn-secondary btn-small" href="${escapeHtml(safeUrl(searchUrl))}" target="_blank" rel="noopener noreferrer"
                       title="${escapeHtml(tr('Search the web for this fixture'))}">${escapeHtml(tr('Check on the web ↗'))}</a>
                </div>
            </article>
        `;
    }).join('');
}

// ─── History ──────────────────────────────────────────────────────────────────
async function loadHistory() {
    const body = document.getElementById('history-body');
    if (!body) return;
    try {
        const res = await apiFetch('/api/history', { headers: candidateActionHeaders() });
        if (!res.ok) throw new Error(tr('request failed ({status})', { status: res.status }));
        const data = await res.json();
        // Rows recorded by a live scan before live matches were removed
        // (2026-12-06) are not this feed's history.
        const entries = (data.entries || []).filter(e => (e.mode || currentMode) === currentMode);
        if (entries.length === 0) {
            body.innerHTML = `<tr><td colspan="6" class="history-empty">${escapeHtml(tr('No scans yet'))}</td></tr>`;
            return;
        }
        body.innerHTML = entries.map(e => {
            const time = e.scan_time ? escapeHtml(parseKickoff(e.scan_time).toLocaleString()) : '—';
            const errs = (e.errors || []).length;
            return `<tr>
                <td>${time}</td>
                <td class="mono">${formatCount(e.total_matches)}</td>
                <td class="mono">${formatCount(e.match_groups)}</td>
                <td class="mono${e.surebets_found > 0 ? ' good' : ''}">${formatCount(e.surebets_found)}</td>
                <td class="mono" title="${escapeHtml(tr('actionable / queued after this scan'))}">${formatCount(e.candidate_actionable)} / ${formatCount(e.candidate_queue)}</td>
                <td class="mono${errs > 0 ? ' bad' : ''}" title="${escapeHtml((e.errors || []).join(' | '))}">${errs}</td>
            </tr>`;
        }).join('');
    } catch (e) {
        body.innerHTML = `<tr><td colspan="6" class="history-empty">${escapeHtml(tr('Failed to load history'))}</td></tr>`;
    }
}

// ─── Bet log ──────────────────────────────────────────────────────────────────
// A quarter line settles in halves (M10-10), so a leg has five outcomes.
const SETTLE_RESULTS = ['won', 'half_won', 'half_lost', 'lost', 'void'];

// UX1-1/UX1-2: what you logged yourself, and the picker that settles it. Pure
// (a bet in, a string out), so the node test renders it without a DOM.
// `profit` is null while a bet is open.
function betRowHtml(bet) {
    const when = bet.created_at ? parseKickoff(bet.created_at) : null;
    const created = when ? escapeHtml(when.toLocaleString()) : '—';
    const match = `${escapeHtml(formatTeamName(bet.home_team))} – ${escapeHtml(formatTeamName(bet.away_team))}`;
    // M12-2: the three known states are translated; any other value is data,
    // escaped raw, never fed through tr().
    const knownStatus = bet.status === 'open' || bet.status === 'settled' || bet.status === 'cancelled';
    const status = escapeHtml(knownStatus ? tr(bet.status) : String(bet.status));
    let profit = '—';
    let profitClass = '';
    if (bet.profit !== null && bet.profit !== undefined) {
        const value = Number(bet.profit);
        profit = `${value > 0 ? '+' : ''}${money(value)}`;
        profitClass = value > 0 ? ' good' : value < 0 ? ' bad' : '';
    }
    const row = `<tr data-bet="${escapeHtml(bet.id ?? '')}">
        <td>${created}</td>
        <td>${match}</td>
        <td>${escapeHtml(marketLabel(bet.market_type))}</td>
        <td class="mono">${escapeHtml(money(bet.investment))} KM</td>
        <td>${status}</td>
        <td class="mono${profitClass}">${escapeHtml(profit)}</td>
    </tr>`;
    return row + betLegsHtml(bet);
}

// One line per leg. An open bet gets a select per leg; a settled bet shows the
// result the operator picked. The scanner never chooses a result (UX1-2).
// A cancelled bet reads like a settled one but without results, and offers
// Reopen instead of Settle (M12-2).
function betLegsHtml(bet) {
    const legs = Array.isArray(bet.legs) ? bet.legs : [];
    if (!legs.length) return '';
    const settled = bet.status === 'settled';
    const cancelled = bet.status === 'cancelled';
    const closed = settled || cancelled;
    const cells = legs.map(leg => {
        const name = escapeHtml(bookName(leg.bookmaker));
        const label = escapeHtml(leg.outcome_label);
        // Zero accepted odds and stake is the explicit "not placed" sentinel.
        const notPlaced = leg.accepted_odds === 0 && leg.accepted_stake === 0;
        const odds = notPlaced ? '' : escapeHtml(money(leg.accepted_odds ?? leg.odds));
        const stake = notPlaced
            ? escapeHtml(tr('not placed'))
            : escapeHtml(`${money(leg.accepted_stake ?? leg.stake)} KM`);
        if (closed) {
            const resultText = cancelled ? '' : ` — ${escapeHtml(tr(leg.result || 'open'))}`;
            return `<div class="bet-leg">${name} · ${label} · ${odds} · ${stake}${resultText}</div>`;
        }
        const options = SETTLE_RESULTS.map(result =>
            `<option value="${result}">${escapeHtml(tr(result))}</option>`).join('');
        return `<div class="bet-leg">
            ${name} · ${label} · <span class="mono">${odds}</span> · <span class="mono">${stake}</span>
            <select data-settle-leg data-outcome-label="${label}" aria-label="${label}">
                <option value="">${escapeHtml(tr('result…'))}</option>
                ${options}
            </select>
        </div>`;
    }).join('');
    const action = closed
        ? `<button type="button" class="link-btn" data-action="reopen-bet" data-bet-id="${escapeHtml(bet.id ?? '')}">${escapeHtml(tr('Reopen'))}</button>`
        : `<button type="button" class="btn btn-small btn-secondary" data-action="settle-bet" data-bet-id="${escapeHtml(bet.id ?? '')}">${escapeHtml(tr('Settle bet'))}</button>`
          + `<button type="button" class="link-btn" data-action="cancel-bet" data-bet-id="${escapeHtml(bet.id ?? '')}">${escapeHtml(tr('Cancel bet'))}</button>`;
    return `<tr class="bet-settle" data-bet="${escapeHtml(bet.id ?? '')}"><td colspan="6">${cells}${action}</td></tr>`;
}

// UX1-2: the settle request body, or null when a leg has no result yet. Pure.
function settlementBody(legResults) {
    const legs = Array.isArray(legResults) ? legResults : [];
    if (!legs.length) return null;
    for (const leg of legs) {
        if (!SETTLE_RESULTS.includes(leg.result)) return null;
    }
    return { legs: legs.map(leg => ({ outcome_label: leg.outcome_label, result: leg.result })) };
}

async function settleBet(betId, button) {
    const row = button.closest('tr');
    const selects = row ? [...row.querySelectorAll('[data-settle-leg]')] : [];
    const body = settlementBody(selects.map(select => ({
        outcome_label: select.dataset.outcomeLabel,
        result: select.value,
    })));
    if (body === null) {
        showToast(tr('Pick a result for every leg first.'));
        return;
    }
    try {
        const response = await apiFetch('/api/bets/' + encodeURIComponent(betId) + '/settle', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        if (!response.ok) throw new Error(tr('HTTP {status}', { status: response.status }));
        const data = await response.json();
        showToast(tr('Bet settled: {profit} KM', { profit: money(data.profit) }));
        loadBets();
        loadHealth();
        refreshLoggedBets();
    } catch (error) {
        showToast(tr('Could not settle the bet: {error}', { error: error.message }));
    }
}

// M12-2: cancel a bet logged by mistake, reopen one settled wrong. The server
// never deletes a row; both changes only re-mark it, so a confirm first (the
// shutdownServer pattern) is the whole guard the action needs.
const BET_STATE_CONFIRM = {
    cancel: 'Cancel this logged bet? It stays in the log as cancelled and is left out of every total.',
    reopen: 'Reopen this bet? Its results and profit are cleared so you can settle it again.',
};

async function changeBetState(betId, verb) {
    if (!window.confirm(tr(BET_STATE_CONFIRM[verb]))) return;
    try {
        const response = await apiFetch(`/api/bets/${encodeURIComponent(betId)}/${verb}`, { method: 'POST' });
        if (!response.ok) throw new Error(tr('HTTP {status}', { status: response.status }));
        showToast(tr(verb === 'cancel' ? 'Bet cancelled.' : 'Bet reopened.'));
        loadBets();
        // The logged marks on the surebet list follow the open bets.
        refreshLoggedBets();
    } catch (error) {
        showToast(tr('Could not change the bet: {error}', { error: error.message }));
    }
}

// UX1-3: the window the Bets tab reads and exports. 30 is the default the
// Settings summary still uses; only the four offered windows are accepted.
function betsWindowDays() {
    const windows = [7, 30, 90, 365];
    const select = document.getElementById('bets-window');
    const days = select ? parseInt(select.value, 10) : NaN;
    return windows.includes(days) ? days : 30;
}

// UX1-3: the summary strip. Pure (a summary in, six cells out), so the node
// test checks the numbers; the renderer passes each label through tr().
function betSummaryCells(summary) {
    const bet = summary || {};
    const profit = Number(bet.profit || 0);
    const roi = bet.roi == null ? '—' : `${(Number(bet.roi) * 100).toFixed(2)}%`;
    const clv = bet.clv == null ? '—' : `${(Number(bet.clv) * 100).toFixed(2)}%`;
    return [
        { label: 'Bets', value: `${Number(bet.settled_bets || 0)}/${Number(bet.bets || 0)}`, tone: '' },
        { label: 'Staked', value: `${money(bet.staked || 0)} KM`, tone: '' },
        {
            label: 'Profit',
            value: `${profit > 0 ? '+' : ''}${money(profit)} KM`,
            tone: profit > 0 ? 'good' : profit < 0 ? 'bad' : '',
        },
        { label: 'ROI', value: roi, tone: '' },
        { label: 'Bankroll', value: `${money(bet.bankroll || 0)} KM`, tone: '' },
        { label: 'CLV', value: `${clv} (${Number(bet.clv_legs || 0)})`, tone: '' },
    ];
}

async function loadBetSummary() {
    const strip = document.getElementById('bets-kpis');
    if (!strip) return;
    try {
        const res = await apiFetch(`/api/bets/summary?days=${betsWindowDays()}`);
        if (!res.ok) return;
        const data = await res.json();
        strip.innerHTML = betSummaryCells(data).map(cell => `
            <div class="kpi">
                <span class="kpi-k">${escapeHtml(tr(cell.label))}</span>
                <span class="kpi-v mono${cell.tone ? ' ' + cell.tone : ''}">${escapeHtml(cell.value)}</span>
            </div>`).join('');
    } catch (e) { /* the summary is optional */ }
}

// UX1-4: the money currently tied up per book over open bets. Pure. This is
// advisory bookkeeping from the bet log, never an account balance: no leg's
// "not placed" pair counts, and a stake must be a finite number above zero.
// UX2-7: one key for "this match, this market". The event key is stable
// across scans (N0-4); a bet without one falls back to its surebet id.
function betMarketKey(item) {
    if (!item) return '';
    if (item.event_key) return `${item.event_key}|${item.market_type || ''}`;
    const id = item.surebet_id || item.id;
    return id ? `id:${id}` : '';
}

// UX2-7: open logged bets by market key → when the newest was logged.
function openBetIndex(bets) {
    const index = {};
    (bets || []).forEach(bet => {
        if (!bet || bet.status !== 'open') return;
        const key = betMarketKey(bet);
        if (!key) return;
        const at = String(bet.created_at || '');
        if (!index[key] || at > index[key]) index[key] = at;
    });
    return index;
}

// UX2-7: the bet log is optional; any failure keeps the marks already shown.
async function refreshLoggedBets() {
    try {
        const response = await apiFetch('/api/bets?days=90');
        if (!response.ok) return;
        const data = await response.json();
        loggedBets = openBetIndex(data.bets || []);
        openStakeByBook = openStakeMap(data.bets || []);
        applyFilters();
    } catch (e) { /* the bet log is optional */ }
}

function openExposure(bets) {
    const totals = new Map();
    for (const bet of Array.isArray(bets) ? bets : []) {
        if (bet.status !== 'open') continue;
        for (const leg of bet.legs || []) {
            if (leg.accepted_odds === 0 && leg.accepted_stake === 0) continue;
            const stake = Number(leg.accepted_stake ?? leg.stake);
            if (!Number.isFinite(stake) || stake <= 0) continue;
            const book = String(leg.bookmaker || '');
            if (!book) continue;
            const row = totals.get(book) || { bookmaker: book, stake: 0, legs: 0 };
            row.stake += stake;
            row.legs += 1;
            totals.set(book, row);
        }
    }
    return [...totals.values()].sort((a, b) => b.stake - a.stake);
}

function renderOpenExposure(rows) {
    const box = document.getElementById('bets-exposure');
    const body = document.getElementById('bets-exposure-body');
    if (!box || !body) return;
    // M12-5: the table is advisory in both directions — open stakes the
    // operator logged, and balances the operator typed. It shows for either.
    const hasBalance = Object.values(bookBalances).some(amount => amount != null);
    if (!rows.length && !hasBalance) {
        box.hidden = true;
        body.innerHTML = '';
        return;
    }
    box.hidden = false;
    // Once any balance is tracked, every configured book gets a row, so the
    // rest can be typed in without leaving the tab.
    const byBook = new Map(rows.map(row => [row.bookmaker, row]));
    if (hasBalance) {
        for (const id of Object.keys(bookmakersConfig)) {
            if (!byBook.has(id)) byBook.set(id, { bookmaker: id, stake: 0, legs: 0 });
        }
    }
    const tableRows = [...byBook.values()].sort((a, b) =>
        b.stake - a.stake || String(a.bookmaker).localeCompare(String(b.bookmaker)));
    body.innerHTML = tableRows.map(row => {
        const limit = bookmakersConfig?.[row.bookmaker]?.max_stake;
        const balance = bookBalances[row.bookmaker];
        const free = freeBalance(balance, row.stake);
        return `<tr>
            <td>${escapeHtml(bookName(row.bookmaker))}</td>
            <td class="mono">${escapeHtml(money(row.stake))} KM</td>
            <td class="mono">${escapeHtml(String(row.legs))}</td>
            <td class="mono">${limit == null ? '—' : escapeHtml(money(limit)) + ' KM'}</td>
            <td class="mono"><input type="number" min="0" step="0.01" data-balance-input="1" data-balance-book="${escapeHtml(row.bookmaker)}" value="${balance == null ? '' : escapeHtml(String(balance))}" aria-label="${escapeHtml(tr('Balance'))}"></td>
            <td class="mono">${free == null ? '—' : escapeHtml(money(free)) + ' KM'}</td>
        </tr>`;
    }).join('');
}

// M12-5: the open stake per book, shared by the slip's free-balance warning.
function openStakeMap(bets) {
    const map = {};
    for (const row of openExposure(bets)) map[row.bookmaker] = row.stake;
    return map;
}

// The server's {book: {amount, updated_at}} store, as the plain map the UI reads.
function balancesMap(entries) {
    const map = {};
    for (const [book, entry] of Object.entries(entries || {})) {
        const amount = Number(entry && entry.amount);
        map[book] = Number.isFinite(amount) ? amount : null;
    }
    return map;
}

async function loadBalances() {
    try {
        const res = await apiFetch('/api/balances');
        if (!res.ok) return;
        const data = await res.json();
        bookBalances = balancesMap(data.balances);
    } catch (e) { /* balances are optional; the table simply has no column values */ }
}

// M12-5: the only writer besides the operator's typing. An empty input means
// "I do not track this book" and sends null; the server rejects the rest.
async function saveBookBalance(book, value) {
    const trimmed = String(value ?? '').trim();
    let parsed = null;
    if (trimmed !== '') parsed = Number(trimmed);
    if (parsed !== null && (!Number.isFinite(parsed) || parsed < 0)) {
        showToast(tr('Could not save the balance: {error}', { error: trimmed }));
        return;
    }
    try {
        const res = await apiFetch(`/api/balances/${encodeURIComponent(book)}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ amount: parsed }),
        });
        if (!res.ok) throw new Error(tr('HTTP {status}', { status: res.status }));
        const data = await res.json();
        bookBalances = balancesMap(data.balances);
        showToast(tr('Balance saved.'));
        renderSlip();
        if (activeTab === 'bets') loadBets();
    } catch (e) {
        showToast(tr('Could not save the balance: {error}', { error: e.message }));
    }
}

async function loadBets() {
    const body = document.getElementById('bets-body');
    if (!body) return;
    loadBetSummary();
    try {
        const res = await apiFetch(`/api/bets?days=${betsWindowDays()}`);
        if (!res.ok) throw new Error(tr('request failed ({status})', { status: res.status }));
        const data = await res.json();
        const bets = data.bets || [];
        openStakeByBook = openStakeMap(bets);
        renderOpenExposure(openExposure(bets));
        if (bets.length === 0) {
            body.innerHTML = `<tr><td colspan="6" class="history-empty">${escapeHtml(tr('No logged bets yet. Press Log bet on a slip after you place it.'))}</td></tr>`;
            return;
        }
        body.innerHTML = bets.map(betRowHtml).join('');
    } catch (e) {
        body.innerHTML = `<tr><td colspan="6" class="history-empty">${escapeHtml(tr('Failed to load the bet log'))}</td></tr>`;
    }
}

// ─── UI helpers ───────────────────────────────────────────────────────────────
function showScanProgress() {
    document.getElementById('scan-progress').hidden = false;
    document.getElementById('scan-bar').style.setProperty('--scan-progress', '5');
}

function hideScanProgress() {
    document.getElementById('scan-progress').hidden = true;
}

function setStatus(state, text, render) {
    const pill = document.getElementById('status-pill');
    if (pill) pill.className = 'status-pill ' + state;
    statusMessage = { text: text || '', render: typeof render === 'function' ? render : null };
    applyStatusText();
}

// The status line is live state, not a fixed label. It owns its text instead of
// a data-i18n attribute, so a language switch cannot reset a running scan back
// to "Ready".
function applyStatusText() {
    const el = document.getElementById('status-text');
    if (!el) return;
    delete el.dataset.i18n;
    el.textContent = statusMessage.render ? statusMessage.render() : (statusMessage.text || tr('Ready'));
}

function showError(msg) {
    document.getElementById('error-banner-text').textContent = msg;
    document.getElementById('error-banner').hidden = false;
}

function hideError() {
    document.getElementById('error-banner').hidden = true;
}

async function shutdownServer() {
    if (!window.confirm(tr('Stop the server? Scans stop and this page goes offline.'))) return;
    const btn = document.getElementById('shutdown-btn');
    btn.disabled = true;
    try {
        const res = await apiFetch('/api/shutdown', { method: 'POST', headers: candidateActionHeaders() });
        if (!res.ok) {
            const data = await res.json().catch(() => ({}));
            throw new Error(data.detail || tr('HTTP {status}', { status: res.status }));
        }
    } catch (e) {
        btn.disabled = false;
        showError(tr('Could not stop the server: {error}', { error: e.message }));
        return;
    }
    // Stop polling so the dead server does not fill the console with errors.
    stopPolling();
    clearAutoRescanTimer();
    clearInterval(diagnosticsTimer);
    toggleSettings(false);
    document.getElementById('stopped-screen').hidden = false;
}

let toastTimer = null;
function showToast(message) {
    const toast = document.getElementById('toast');
    if (!toast) return;
    toast.textContent = message;
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.hidden = true; }, 2500);
}

function setText(id, value) {
    const el = document.getElementById(id);
    if (el) el.textContent = value;
}

function bookName(id) {
    return bookmakersConfig[id]?.name || capitalize(id);
}

function applyDynamicStyles(root) {
    if (!root || !root.querySelectorAll) return;
    // Colours and progress widths are set as CSS custom properties through the
    // CSSOM. They are never serialised into an inline style attribute, so the
    // CSP needs no 'unsafe-inline' for styles.
    root.querySelectorAll('[data-book-color]').forEach(element => {
        element.style.setProperty('--color', bookColor(element.dataset.bookColor));
    });
    root.querySelectorAll('[data-progress]').forEach(element => {
        const value = Number(element.dataset.progress);
        element.style.setProperty('--progress', String(Number.isFinite(value) ? value : 0));
    });
}

function bookColor(id) {
    return bookmakersConfig[id]?.color || BOOKMAKER_COLORS[id] || '#888';
}

// Advisory only: the profile never changes the certainty gate, the price-source
// rule or the stake math. It tells the operator what kind of book a leg is at.
function bookRisk(id) {
    const cfg = bookmakersConfig?.[id] || {};
    return {
        profile: cfg.risk_profile || 'unknown',
        typical: cfg.typical_max_stake_note || tr('No typical stake recorded.'),
        limit: cfg.limit_risk || tr('Unknown risk profile: check the book limit policy.'),
    };
}

function riskProfileLabel(profile) {
    return tr(({ sharp: 'Sharp', soft: 'Soft book', exchange: 'Exchange', unknown: 'Unknown risk' })[profile] || 'Unknown risk');
}

function bookShort(id) {
    const name = bookName(id);
    return name.replace(/[^A-Za-z0-9]/g, '').slice(0, 3).toUpperCase();
}

// ─── Formatting ───────────────────────────────────────────────────────────────
function parseKickoff(str) {
    if (!str) return null;
    // Scrapers store naive UTC; JS would read a bare ISO string as local time.
    const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(str);
    const dt = new Date(hasTz ? str : str + 'Z');
    return isNaN(dt) ? null : dt;
}

function formatAgo(dt) {
    if (!dt || isNaN(dt)) return '—';
    const sec = Math.max(0, Math.round((Date.now() - dt.getTime()) / 1000));
    if (sec < 60) return tr('{count}s ago', { count: sec });
    const min = Math.floor(sec / 60);
    if (min < 60) return tr('{count}m ago', { count: min });
    const hr = Math.floor(min / 60);
    if (hr < 24) return tr('{count}h ago', { count: hr });
    return dt.toLocaleDateString();
}

function formatKickoff(dt) {
    if (!dt || isNaN(dt)) return '';
    const time = dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const today = new Date();
    const tomorrow = new Date(today.getTime() + 86400000);
    if (dt.toDateString() === today.toDateString()) return tr('Today {time}', { time });
    if (dt.toDateString() === tomorrow.toDateString()) return tr('Tomorrow {time}', { time });
    return `${dt.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' })} ${time}`;
}

function formatKickoffLong(dt) {
    const hours = (dt.getTime() - Date.now()) / 3600000;
    const rel = hours > 0 && hours < 48 ? tr(' ({when})', { when: hours < 1 ? tr('{count} min', { count: Math.round(hours * 60) }) : tr('{count} h', { count: Math.round(hours) }) }) : '';
    return formatKickoff(dt) + rel;
}

// UX1-6: where a kickoff sits relative to now. Pure, so the node test drives it
// with a fixed clock. A listing without a readable kickoff says "unknown"
// rather than guessing.
function kickoffPhase(kickoffMs, nowMs) {
    if (!Number.isFinite(kickoffMs)) return 'unknown';
    const minutes = (kickoffMs - nowMs) / 60000;
    if (minutes < 0) return 'started';
    if (minutes < 10) return 'closing';
    if (minutes < 60) return 'soon';
    return 'later';
}

// M12-1: how long the scanner has seen this surebet. "new" = first seen by the
// scan that produced it. No time on record → say nothing.
function firstSeenInfo(firstSeenIso, foundAtIso) {
    const first = firstSeenIso ? parseKickoff(firstSeenIso) : null;
    const found = foundAtIso ? parseKickoff(foundAtIso) : null;
    if (!first || isNaN(first) || !found || isNaN(found)) return null;
    const seconds = Math.max(0, (found.getTime() - first.getTime()) / 1000);
    return { isNew: seconds < 1, seconds };
}

// UX2-2: is this kickoff inside the window the operator chose? 0 = no limit.
// An unreadable kickoff is never hidden, and neither is a started match
// (UX1-6 flags it instead).
function withinKickoffWindow(kickoffMs, nowMs, hours) {
    const limit = Number(hours);
    if (!Number.isFinite(limit) || limit <= 0) return true;
    if (!Number.isFinite(kickoffMs)) return true;
    return kickoffMs - nowMs <= limit * 3600000;
}

// Upper-case the first letter of each word. `\b\w` is ASCII-only, so it treated
// "Željezničar" as the words "Ž", "eljezni", "ar" and printed "ŽEljezničAr".
function capitalizeWords(text) {
    return text.replace(/(^|[^\p{L}\p{M}\p{N}'’])(\p{L})/gu, (_, lead, letter) => lead + letter.toUpperCase());
}

function formatTeamName(name) {
    if (!name) return tr('Unknown');
    return capitalizeWords(name.replace(/_/g, ' ')).trim();
}

function formatLeague(league) {
    if (!league) return '';
    return capitalizeWords(league.replace(/_/g, ' ')).trim();
}

// UX2-4: a learner-made league id is not a name. Show the first leg's own
// league text instead; fall back to the id without its "auto_" prefix.
function leagueLabel(league, listings, books) {
    const id = String(league || '');
    if (!id.startsWith('auto_')) return formatLeague(id);
    for (const book of books || []) {
        const text = listings && listings[book] && listings[book].league;
        if (typeof text === 'string' && text.trim()) return text.replace(/\s+/g, ' ').trim();
    }
    return formatLeague(id.slice(5));
}

function capitalize(str) {
    if (!str) return '';
    return str.charAt(0).toUpperCase() + str.slice(1);
}

async function refreshDiagnostics() {
    // F8: no network work while the page is hidden (the tick is a no-op;
    // becoming visible catches up at once, see handleVisibilityChange), and
    // the review queue is read only while its tab is open -- switchTab loads
    // it on arrival. Health and the scan sync ride every visible tick.
    if (typeof document !== 'undefined' && document.hidden) return;
    const jobs = [loadHealth(), syncWithServerScan()];
    if (activeTab === 'review') jobs.push(loadCandidates());
    await Promise.all(jobs);
}

// F8: returning to the tab refreshes immediately instead of waiting out the
// rest of the 30-second tick -- a scheduled scan's results and alerts land
// as soon as the operator looks. After a server shutdown the stopped screen
// stays put: the diagnostics interval is already cleared there.
function handleVisibilityChange() {
    if (document.hidden) return;
    const stopped = document.getElementById('stopped-screen');
    if (stopped && !stopped.hidden) return;
    refreshDiagnostics();
}

/**
 * M9-5: follow scans this page did not start. A scheduled scan
 * (AUTO_SCAN_*_MINUTES) or one started in another tab used to leave an open
 * dashboard on the old list until the banner called current data "historical";
 * a reload during a scan lost the progress row. One small /api/status read per
 * diagnostics tick fixes both: a running scan is followed with the normal
 * poll, and a finished scan newer than the shown list reloads the results.
 */
async function syncWithServerScan() {
    if (pollingInterval) return;
    try {
        const res = await apiFetch(`/api/status?mode=${currentMode}`);
        if (!res.ok || pollingInterval) return;
        const status = await res.json();
        if (status.is_scanning) {
            const btn = document.getElementById('scan-btn');
            if (btn) btn.disabled = true;
            setScanButtonLabel('Scanning…');
            showScanProgress();
            setStatus('scanning', scanModeText(), scanModeText);
            startPolling();
            return;
        }
        const served = parseKickoff(status.last_scan_time)?.getTime?.();
        const shown = parseKickoff(resultsSnapshot?.last_scan_time)?.getTime?.();
        // Not silent once a list is on screen: a scan this page did not start
        // (scheduled, or another tab) must still alert its new surebets once.
        // The known-signature set keeps an already-seen surebet quiet.
        if (served && served !== shown) await loadResults(!resultsSnapshot);
    } catch (e) {
        console.warn('Scan sync failed:', e);
    }
}

function coveragePolyline(points, key) {
    if (!Array.isArray(points) || !points.length) return '';
    const values = points.map(point => Math.max(0, Number(point?.[key]) || 0));
    const max = Math.max(1, ...values);
    const width = 240;
    const height = 44;
    return points.map((point, index) => {
        const x = points.length === 1 ? width / 2 : (index / (points.length - 1)) * width;
        const y = height - (values[index] / max) * (height - 4) - 2;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(' ');
}

function renderRemediation(data) {
    const panel = document.getElementById('remediation-panel');
    const list = document.getElementById('remediation-groups');
    if (!panel || !list) return;
    const remediation = data?.candidate_remediation?.[currentMode] || {};
    const groups = Array.isArray(remediation.groups) ? remediation.groups : [];
    const points = Array.isArray(data?.pairing_trend?.[currentMode])
        ? data.pairing_trend[currentMode]
        : [];
    if (!groups.length && !points.length) {
        panel.hidden = true;
        list.innerHTML = '';
        return;
    }
    panel.hidden = false;
    const counts = remediation.counts || {};
    const total = Number(remediation.total) || 0;
    const closeable = Number(remediation.closeable) || 0;
    setText(
        'remediation-summary',
        tr('{mode}: {closeable}/{total} closeable · alias {alias} · league {league} · alias+league {both} · system-link {link} · none {none}', {
            mode: currentMode,
            closeable,
            total,
            alias: Number(counts.alias) || 0,
            league: Number(counts.league) || 0,
            both: Number(counts['alias+league']) || 0,
            link: Number(counts.system_link) || 0,
            none: Number(counts.none) || 0,
        })
    );
    const note = document.getElementById('remediation-note');
    if (note) note.textContent = tr('Queue size is a diagnostic, not a coverage-progress claim. A proposal is never applied here.');
    list.innerHTML = groups.length
        ? groups.map(row => {
            const action = tr(REMEDIATION_LABELS[row.action] || row.action || 'unknown');
            const rawReasons = Array.isArray(row.reasons) ? row.reasons : [];
            const reasons = rawReasons.map(code => reasonLabel(code)).join(', ')
                || tr('no reason recorded');
            const share = (Number(row.share || 0) * 100).toFixed(1);
            return `<li class="remediation-group" data-action="${escapeHtml(String(row.action || 'none'))}" title="${escapeHtml(rawReasons.join(', '))}">`
                + `<span class="remediation-count mono">${Number(row.count) || 0}</span>`
                + `<span class="remediation-action">${escapeHtml(action)}</span>`
                + `<span class="remediation-meta">${escapeHtml(row.book_pair || '')} · ${escapeHtml(row.league || '')} · ${escapeHtml(reasons)}</span>`
                + `<span class="remediation-share mono">${escapeHtml(tr('{share}% of {total}', { share, total }))}</span>`
                + `</li>`;
        }).join('')
        : `<li class="remediation-empty">${escapeHtml(tr('No blocked candidates in this queue.'))}</li>`;
    const line = document.getElementById('remediation-line');
    if (line) line.setAttribute('points', coveragePolyline(points, 'strict_misses'));
    const last = points[points.length - 1] || {};
    setText(
        'remediation-trend-summary',
        points.length
            ? tr('{misses} miss(es) of {listings} listing(s) · {rate}%', { misses: Number(last.strict_misses) || 0, listings: Number(last.matches) || 0, rate: (Number(last.strict_miss_rate || 0) * 100).toFixed(2) })
            : tr('no scan yet')
    );
}

function renderCoverageTrend(data) {
    const box = document.getElementById('coverage-trend');
    if (!box) return;
    const points = Array.isArray(data?.coverage_trend?.[currentMode])
        ? data.coverage_trend[currentMode]
        : [];
    if (!points.length) {
        box.hidden = true;
        return;
    }
    box.hidden = false;
    const flags = document.getElementById('coverage-line-flags');
    const unmapped = document.getElementById('coverage-line-unmapped');
    if (flags) flags.setAttribute('points', coveragePolyline(points, 'flag_count'));
    if (unmapped) unmapped.setAttribute('points', coveragePolyline(points, 'unmapped_rows'));
    const last = points[points.length - 1] || {};
    const mapping = data?.mapping_coverage?.[currentMode] || {};
    const ratio = mapping.coverage == null ? '—' : `${(Number(mapping.coverage) * 100).toFixed(1)}%`;
    const rows = `${Number(mapping.numerator) || 0}/${Number(mapping.denominator) || 0}`;
    setText('coverage-trend-summary', tr('{mode}: {flags} flag(s) · {unmapped} unmapped rows · mapped {rows} ({ratio})', { mode: currentMode, flags: Number(last.flag_count) || 0, unmapped: Number(last.unmapped_rows) || 0, rows, ratio }));
}

function formatBytes(value) {
    if (value == null) return 'n/a';
    const bytes = Number(value);
    if (!Number.isFinite(bytes)) return 'n/a';
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

// UX1-7: the per-book health /api/health already returns. Display only — an
// unhealthy book must be the first thing the operator reads, and the server's
// reason is data, so it is escaped and never translated.
const BOOK_HEALTH_ORDER = ['blocked', 'drifted', 'open', 'degraded', 'disabled', 'healthy'];

function bookHealthRows(health) {
    const rows = Object.values(health || {}).filter(row => row && typeof row === 'object');
    const rank = state => {
        const index = BOOK_HEALTH_ORDER.indexOf(String(state || ''));
        return index < 0 ? BOOK_HEALTH_ORDER.length : index;
    };
    return rows.sort((a, b) => rank(a.state) - rank(b.state)
        || String(a.bookmaker).localeCompare(String(b.bookmaker)));
}

function bookHealthLabel(state) {
    const labels = {
        healthy: 'healthy',
        degraded: 'degraded',
        open: 'paused after failures',
        blocked: 'blocked by the site',
        drifted: 'payload changed',
        disabled: 'turned off',
    };
    return tr(labels[state] || String(state ?? ''));
}

function bookHealthRowHtml(row) {
    const state = String((row && row.state) || '');
    const seconds = Number(row && row.last_scan_seconds);
    const last = Number.isFinite(seconds) && seconds > 0 ? `${seconds.toFixed(1)}s` : '—';
    const matches = row && row.matches != null ? String(row.matches) : '—';
    // M10-16: listings the parser could not read and dropped (fail closed).
    const skipped = row && row.parse_skipped != null ? String(row.parse_skipped) : '—';
    return `<tr>
        <td>${escapeHtml(bookName(row.bookmaker))}</td>
        <td><span class="health-state" data-state="${escapeHtml(state)}">${escapeHtml(bookHealthLabel(state))}</span></td>
        <td>${escapeHtml(row.reason ?? '')}</td>
        <td class="mono">${escapeHtml(matches)}</td>
        <td class="mono">${escapeHtml(skipped)}</td>
        <td class="mono">${last}</td>
    </tr>`;
}

function renderBookHealth(data) {
    const box = document.getElementById('book-health');
    const body = document.getElementById('book-health-body');
    if (!box || !body) return;
    const rows = bookHealthRows(data?.book_health?.[currentMode]);
    if (!rows.length) {
        box.hidden = true;
        body.innerHTML = '';
        return;
    }
    box.hidden = false;
    body.innerHTML = rows.map(bookHealthRowHtml).join('');
}

// UX1-8: the server's stage times, in the order it sent them, with `total`
// last. Pure, so the node test drives it without a DOM; a stage the server did
// not send is never invented.
// UX2-9: what the server's own schedule is, in words. Zero or missing = off.
function serverScheduleText(scheduler) {
    const prematch = Number(scheduler && scheduler.prematch_minutes) || 0;
    if (prematch <= 0) {
        return tr('Server schedule: off. With this page closed nothing scans and no alert is sent. To change that, set AUTO_SCAN_PREMATCH_MINUTES in .env and restart.');
    }
    return tr('Server schedule: upcoming {prematch}. It runs with this page closed.',
        { prematch: tr('every {minutes} min', { minutes: prematch }) });
}

// M12-6: set the server's own prematch schedule from here. The loop reads the
// effective value each turn, so this needs no restart.
async function saveServerSchedule(value) {
    const minutes = Number(value);
    if (!Number.isFinite(minutes)) return;
    try {
        const res = await apiFetch('/api/config/schedule', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ prematch_minutes: minutes }),
        });
        if (!res.ok) throw new Error(tr('HTTP {status}', { status: res.status }));
        showToast(tr('Schedule saved.'));
        loadHealth();
    } catch (e) {
        showToast(tr('Could not save the schedule: {error}', { error: e.message }));
    }
}

// M12-3: what the server's alert channel is doing, in one sentence. The
// not-set-up help names the exact env keys because the channel cannot be
// configured anywhere else.
const NO_ALERTS_HELP = 'No alert channel is set up, so alerts reach you only in this open page. For Telegram, set ALERT_TELEGRAM_BOT_TOKEN and ALERT_TELEGRAM_CHAT_ID in .env and restart (docs/ALERTING.md).';

// Pure (a health snapshot in, a sentence out), so the node test drives it
// without a DOM.
function alertsStatusText(alerts) {
    if (!alerts || !alerts.enabled) {
        return tr(NO_ALERTS_HELP);
    }
    return tr('Alerts go to {transports} for surebets from {min}%. Sent {sent}, failed {failed}.', {
        transports: (alerts.transports || []).join(', '),
        min: Number(alerts.min_profit_percent).toFixed(1),
        sent: Number(alerts.sent) || 0,
        failed: Number(alerts.failed) || 0,
    });
}

function stageLine(stageSeconds, loopLag) {
    if (!stageSeconds || typeof stageSeconds !== 'object') return '';
    const names = Object.keys(stageSeconds);
    if (!names.length) return '';
    const ordered = names.filter(name => name !== 'total');
    if (names.includes('total')) ordered.push('total');
    const parts = ordered.map(name => {
        const seconds = Number(stageSeconds[name]);
        return `${name} ${Number.isFinite(seconds) ? seconds.toFixed(1) : '—'}s`;
    });
    if (loopLag != null && Number.isFinite(Number(loopLag))) {
        parts.push(tr('event-loop lag max {seconds}s', { seconds: Number(loopLag).toFixed(2) }));
    }
    return parts.join(' · ');
}

// UX1-8: stage times come from /api/status, the loop lag from the scan-cost
// totals already in healthSnapshot. No new timer: loadHealth runs the poll.
async function loadScanTiming() {
    const line = document.getElementById('scan-stages');
    if (!line) return;
    try {
        const res = await apiFetch('/api/status?mode=' + currentMode);
        if (!res.ok) throw new Error(tr('HTTP {status}', { status: res.status }));
        const status = await res.json();
        const text = stageLine(
            status.stage_seconds,
            healthSnapshot?.scan_cost?.[currentMode]?.totals?.loop_lag_max_seconds,
        );
        line.textContent = text;
        line.hidden = !text;
    } catch (e) {
        line.textContent = '';
        line.hidden = true;
    }
}

function renderScanCost(data) {
    const box = document.getElementById('scan-cost');
    const body = document.getElementById('scan-cost-body');
    if (!box || !body) return;
    const report = data?.scan_cost?.[currentMode] || {};
    const books = report.books || {};
    const names = Object.keys(books).sort();
    if (!names.length) {
        box.hidden = true;
        body.innerHTML = '';
        return;
    }
    box.hidden = false;
    const totals = report.totals || {};
    const fmt = (value, suffix = '') => (
        value == null || !Number.isFinite(Number(value))
            ? tr('n/a')
            : `${Number(value).toFixed(2)}${suffix}`
    );
    setText('scan-cost-summary', tr('{mode}: {books} book(s) · {elapsed} elapsed · {requests} requests · {matches} matches · {sum} book time summed', { mode: currentMode, books: Number(totals.books) || names.length, elapsed: fmt(totals.elapsed_seconds, 's'), requests: fmt(totals.requests), matches: Number(totals.matches) || 0, sum: fmt(totals.wall_seconds, 's') }));
    body.innerHTML = names.map(name => {
        const book = books[name] || {};
        const missing = (book.missing || []).join('; ');
        const perMatch = Number(book.matches) > 0
            ? Number(book.wall_seconds) / Number(book.matches)
            : null;
        return `<tr title="${escapeHtml(missing)}">`
            + `<td>${escapeHtml(name)}</td>`
            + `<td>${escapeHtml(book.outcome || '?')}</td>`
            + `<td>${fmt(book.wall_seconds, 's')}</td>`
            + `<td>${fmt(book.browser_seconds, 's')}</td>`
            + `<td>${fmt(book.requests)}</td>`
            + `<td>${formatBytes(book.bytes)}</td>`
            + `<td>${Number(book.matches) || 0}</td>`
            + `<td>${fmt(perMatch, 's')}</td>`
            + '</tr>';
    }).join('');
}

// Downloads carry the API key in a header, never in the URL: a link or a
// navigation cannot attach sessionStorage, so the fetch is the only way an
// API-key deployment can export anything.
async function downloadProtected(url, filename, promptText) {
    try {
        const res = await apiFetch(
            url,
            {},
            promptText || tr('This SureBet deployment requires an API key to download this file.')
        );
        if (!res.ok) {
            const body = await res.json().catch(() => ({}));
            throw new Error(body.detail || tr('HTTP {status}', { status: res.status }));
        }
        const blob = await res.blob();
        const objectUrl = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = objectUrl;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    } catch (error) {
        showError(tr('Could not download the file: {error}', { error: error.message }));
    }
}

function exportBetsCsv() {
    return downloadProtected(`/api/bets/export.csv?days=${betsWindowDays()}`, 'bh-arb-bets.csv');
}

async function openProtectedReport(url) {
    const popup = window.open('', '_blank');
    try {
        const res = await apiFetch(url);
        if (!res.ok) throw new Error(tr('HTTP {status}', { status: res.status }));
        const text = await res.text();
        const objectUrl = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
        if (popup) popup.location.href = objectUrl;
        else downloadProtected(url, 'bh-arb-report.json');
        setTimeout(() => URL.revokeObjectURL(objectUrl), 30000);
    } catch (error) {
        if (popup) popup.close();
        showError(tr('Could not open the report: {error}', { error: error.message }));
    }
}

async function loadHealth() {
    try {
        const res = await fetch('/api/health');
        const data = await res.json();
        // The counts that say WHY there is no surebet live in this response, so
        // the payload is kept for the diagnostic.
        healthSnapshot = data;
        renderCoverageTrend(data);
        renderBookHealth(data);
        const schedule = document.getElementById('server-schedule');
        if (schedule) schedule.textContent = serverScheduleText(data.scheduler);
        // M12-6: the select shows the effective value. An `.env` value off
        // the offered list changes nothing here — the sentence above states
        // it in words, and the select never invents an option.
        const scheduleSelect = document.getElementById('server-schedule-select');
        if (scheduleSelect) {
            const effective = String(Number(data.scheduler && data.scheduler.prematch_minutes) || 0);
            if ([...scheduleSelect.options].some(option => option.value === effective)) {
                scheduleSelect.value = effective;
            }
        }
        // E5: the effective server schedule decides whether this tab's own
        // auto-rescan timer may run; re-applied here so either select's change
        // takes effect on the next health read.
        applyAutoRescanTimer();
        // M12-3: the alert channel's state, as text (the transport names are
        // server data), and the test button only when a transport exists.
        const alertsText = document.getElementById('alerts-status');
        if (alertsText) alertsText.textContent = alertsStatusText(data.alerts);
        const alertsBtn = document.getElementById('alerts-test-btn');
        if (alertsBtn) alertsBtn.hidden = !(data.alerts && data.alerts.enabled);
        renderScanCost(data);
        loadScanTiming();
        renderRemediation(data);
        const bar = document.getElementById('health-bar');
        if (!bar) return;
        const fmtAge = (sec) => sec == null ? '—' : formatAgo(new Date(Date.now() - Number(sec) * 1000));
        const fmtPer = (obj) => obj && Object.keys(obj).length ? Object.entries(obj).map(([k,v]) => `${k}:${v}`).join(' ') : '—';
        bar.hidden = false;
        const missRate = Number(data.pairing?.strict_miss_rate);
        const pairing = Number.isFinite(missRate)
            ? tr('Pairing {rate}% miss', { rate: (missRate * 100).toFixed(2) })
            : tr('Pairing —');
        const coverageFlags = Number(data.coverage_budget?.prematch?.flag_count) || 0;
        bar.innerHTML = escapeHtml(tr('Health — Prematch {prematch} | TTL {ttl}s | {pairing}', { prematch: `${fmtAge(data.prematch?.last_scan_age_sec)} [${fmtPer(data.prematch?.per_bookie)}]`, ttl: data.odds_ttl_sec, pairing }));
        const titles = [...(data.prematch?.errors||[])];
        if (coverageFlags) titles.push(tr('Coverage {count} flag(s)', { count: coverageFlags }));
        for (const flag of (data.coverage_budget?.prematch?.flags || [])) {
            titles.push(`prematch ${flag.bookmaker}/${flag.sport}/${flag.market}: ${flag.kind} ${flag.observed}/${flag.baseline}`);
        }
        if (titles.length) bar.title = titles.join(' | ');
        try {
            const betResponse = await apiFetch('/api/bets/summary?days=30');
            if (betResponse.ok) {
                const bet = await betResponse.json();
                const roi = bet.roi == null ? '—' : `${(Number(bet.roi) * 100).toFixed(2)}%`;
                const clv = bet.clv == null ? '—' : `${(Number(bet.clv) * 100).toFixed(2)}%`;
                const closing = bet.closing_capture || {};
                const closingLegs = `${Number(closing.legs_with_closing || 0)}/${Number(closing.legs_total || 0)}`;
                const sources = Object.entries(closing.by_source || {})
                    .map(([source, count]) => `${source} ${count}`).join(', ');
                setText('bet-summary', tr('Bet log: {settled}/{bets} settled · ROI {roi} · bankroll {bankroll} KM · CLV {clv} ({legs} legs) · closing {closing}{sources}', { settled: bet.settled_bets, bets: bet.bets, roi, bankroll: money(bet.bankroll), clv, legs: bet.clv_legs, closing: closingLegs, sources: sources ? ` (${sources})` : '' }));
            }
        } catch (e) { /* the bet log is optional */ }
        refreshNoSurebetState();
    } catch (e) { /* ignore */ }
}

// M12-3: one test message through the normal worker and dedupe. The operator
// presses the button; nothing here sends anything on its own.
async function sendTestAlert() {
    const btn = document.getElementById('alerts-test-btn');
    if (btn) btn.disabled = true;
    try {
        const response = await apiFetch('/api/alerts/test', { method: 'POST' });
        if (response.status === 409) {
            showToast(tr(NO_ALERTS_HELP));
            return;
        }
        if (!response.ok) throw new Error(tr('HTTP {status}', { status: response.status }));
        const data = await response.json();
        if (data.queued) {
            showToast(tr('Test alert queued — check {transports}.', {
                transports: (data.transports || []).join(', '),
            }));
        } else {
            showToast(tr('A test was sent less than a minute ago.'));
        }
        // The sent counter moved; read it back.
        loadHealth();
    } catch (error) {
        showToast(tr('Could not send the test alert: {error}', { error: error.message }));
    } finally {
        if (btn) btn.disabled = false;
    }
}

// ─── Alert sound ──────────────────────────────────────────────────────────────
function toggleSound() {
    soundMuted = !soundMuted;
    try { localStorage.setItem('soundMuted', soundMuted ? '1' : '0'); } catch (e) { /* ignore */ }
    const box = document.getElementById('sound-toggle');
    if (box) box.checked = !soundMuted;
}

function playAlertSound() {
    if (soundMuted) return;
    try {
        if (!audioContext) audioContext = new (window.AudioContext || window.webkitAudioContext)();
        if (audioContext.state === 'suspended') audioContext.resume();
        const playNote = (freq, startTime, duration) => {
            const osc = audioContext.createOscillator();
            const gain = audioContext.createGain();
            osc.connect(gain);
            gain.connect(audioContext.destination);
            osc.frequency.value = freq;
            osc.type = 'sine';
            gain.gain.setValueAtTime(0, startTime);
            gain.gain.linearRampToValueAtTime(0.2, startTime + 0.01);
            gain.gain.linearRampToValueAtTime(0, startTime + duration);
            osc.start(startTime);
            osc.stop(startTime + duration + 0.01);
        };
        playNote(523, audioContext.currentTime, 0.2);
        playNote(659, audioContext.currentTime + 0.2, 0.2);
        playNote(784, audioContext.currentTime + 0.4, 0.3);
    } catch (e) {
        // Audio not available — silent.
    }
}
