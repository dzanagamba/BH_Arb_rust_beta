// BH_Arb ticket filler: the source of the one bookmarklet the operator drags to
// the bookmarks bar (Settings -> Ticket filler). Run on a bookmaker's page, it
// puts ONE surebet leg on that book's slip and types the planned stake.
//
// It NEVER places a bet (trust invariant 9): every click goes through
// safeClick(), which refuses any control that reads like a submit, login or
// payment action, and nothing here submits a form or presses Enter. The operator
// checks the slip and presses the book's own button by hand.
//
// The leg arrives as DATA only ("bharb1:" + base64url JSON in window.name, set
// by the dashboard's "Fill ticket" button, or pasted from the clipboard). It is
// validated field by field and never evaluated: the code that runs is only the
// code below, which the operator installed from their own dashboard.
//
// Each fill_<book>() was written from a recorded probe of that book's page
// (docs/DESTINATIONS.md "Ticket filler"). Every one fails closed: when the exact
// selection is not found it reports "not filled" and never picks a nearby cell.
(async () => {
'use strict';
const BHARB_FILL_VERSION = 1;
const FORBID = /uplat|potvrdi|odigraj|ispi[sš]i|pošalji|posalji|kladi se|place ?bet|bet now|submit|prijav|log ?in|uloguj|registr|freebet|poslovnic|ekspres|deposit|isplat/i;
const clickText = (el) => [el.id, typeof el.className === 'string' ? el.className : '',
  el.getAttribute && el.getAttribute('data-cy-item'), el.getAttribute && el.getAttribute('data-testid'),
  el.getAttribute && el.getAttribute('aria-label'), el.getAttribute && el.getAttribute('name'),
  String(el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120)].filter(Boolean).join(' | ');
const safeClick = (el) => {
  if (!el || typeof el.click !== 'function') throw new Error('nothing to click');
  const what = clickText(el);
  if (FORBID.test(what) || (el.form && /submit/i.test(el.getAttribute('formaction') || ''))) {
    throw new Error('refused to click a control that looks like a submit: ' + what.slice(0, 80));
  }
  el.click();
};

// Mozzartbet (mozzartbet.ba) ticket fill — runs on the match page
//   https://www.mozzartbet.ba/sr/kladjenje/sport/1/match/{event_id}
// Puts ONE selection on the betting slip and types the stake. Never touches
// the "Uplati tiket" (submit) button. Fails closed on any mismatch.
//
// Method: the Vue 2 page (BettingSingleMatch component) holds the match's own
// offer (match.odds[] with game.id, subgame.name, subgame.fullId). We resolve
// the scanner's (source_id/game id, label) to that exact fullId, click the odds
// button whose Vue vnode key is "<group>+<fullId>+..." and then confirm the
// Vuex slip row (BettingTicket.bettingTicket.matches[eventId].fullSubgameId).
async function fill_mozzartbet(leg) {
  const res = (ok, odds, stakeSet, msg) => ({ ok, odds_on_slip: odds, stake_set: stakeSet, message: msg });
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const waitFor = async (fn, ms = 5000) => {
    const t0 = Date.now();
    for (;;) {
      let v; try { v = fn(); } catch (e) { v = null; }
      if (v) return v;
      if (Date.now() - t0 > ms) return null;
      await sleep(100);
    }
  };
  const norm = (s) => String(s || "").normalize("NFKD").replace(/[̀-ͯ]/g, "")
    .toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const num = (s) => { const m = String(s || "").replace(/\s/g, "").match(/-?\d+(?:[.,]\d+)*/);
    if (!m) return null; let t = m[0];
    if (t.includes(",")) t = t.replace(/\./g, "").replace(",", "."); return parseFloat(t); };

  // 1. Market + label -> (game id, subgame name). Scanner's source_id is the game id.
  const MAP = {
    "1x2": { game: 1, labels: { "1": "1", "X": "X", "2": "2" } },
    "over_under_2_5": { game: 3, labels: { "Over 2.5": "3+", "Under 2.5": "0-2" } },
  };
  MAP.double_chance = { game: 2, labels: { "1X": "1x", "12": "12", "X2": "x2" } };
  MAP.btts = { game: 130, labels: { "GG": "gg", "NG": "ng" } };
  let spec = MAP[leg.market_type];
  const ouLine = /^over_under_(\d)_5$/.exec(leg.market_type || "");
  if (ouLine) { const n = +ouLine[1]; spec = { game: 3, labels: { ["Over " + n + ".5"]: (n + 1) + "+", ["Under " + n + ".5"]: "0-" + n } }; }
  if (!spec) return res(false, null, false, "not filled: unsupported market_type " + leg.market_type);
  const gameId = leg.source_id != null && leg.source_id !== "" ? parseInt(leg.source_id, 10) : spec.game;
  if (gameId !== spec.game) return res(false, null, false, "not filled: source_id " + leg.source_id + " does not match " + leg.market_type);
  const subName = spec.labels[leg.label];
  if (!subName) return res(false, null, false, "not filled: unknown label " + leg.label);
  const eid = String(leg.event_id);

  // 2. Page's own match component + Vuex store.
  const vms = () => [...document.querySelectorAll("body *")].map((e) => e.__vue__).filter(Boolean);
  const sm = await waitFor(() => vms().find((v) => v.$options.name === "BettingSingleMatch" && v.match && v.match.odds), 15000);
  if (!sm) return res(false, null, false, "not filled: Mozzartbet match view not found (open the match page)");
  if (String(sm.matchId) !== eid || String(sm.match.id) !== eid)
    return res(false, null, false, "not filled: page shows match " + sm.matchId + ", leg wants " + eid);
  const home = sm.match.home && sm.match.home.name, away = sm.match.visitor && sm.match.visitor.name;
  if ((leg.home && norm(leg.home) !== norm(home)) || (leg.away && norm(leg.away) !== norm(away)))
    return res(false, null, false, "not filled: teams on page '" + home + " - " + away + "' differ from leg");
  const store = sm.$store;
  if (!store || !store.state || !store.state.BettingTicket) return res(false, null, false, "not filled: slip store not found");

  // 3. Exact odd in the page's offer (not a special/handicap line).
  const odds = sm.match.odds.filter((o) => o && o.game && o.subgame && o.game.id === gameId &&
    String(o.subgame.name).trim().toLowerCase() === String(subName).toLowerCase() && String(o.specialOddValue) === "-1");
  if (odds.length !== 1) return res(false, null, false, "not filled: " + odds.length + " offers match game " + gameId + " '" + subName + "'");
  const fullId = String(odds[0].subgame.fullId || odds[0].id);
  if (!odds[0].value) return res(false, null, false, "not filled: selection is not offered right now");

  // 4. Clear the slip (a second match would turn the bet into a combo).
  const ticket = () => store.state.BettingTicket.bettingTicket;
  if (ticket().order.length) {
    store.dispatch("clearBettingTicket");
    if (!(await waitFor(() => ticket().order.length === 0, 3000)))
      return res(false, null, false, "not filled: could not clear the existing slip");
  }

  // 5. Click the odds button whose vnode key carries the exact fullId.
  const btn = await waitFor(() => [...document.querySelectorAll(".full-betting-match-odds button.odd")]
    .find((b) => b.__vue__ && b.__vue__.$vnode && String(b.__vue__.$vnode.key).split("+")[1] === fullId), 5000);
  if (!btn) return res(false, null, false, "not filled: odds button " + fullId + " not on page (try the 'Kompletna ponuda' tab)");
  if (btn.disabled || btn.type !== "submit" || !btn.classList.contains("odd")) return res(false, null, false, "not filled: odds button disabled");
  safeClick(btn);
  const row = await waitFor(() => { const r = ticket().matches[eid];
    return r && String(r.fullSubgameId) === fullId && ticket().order.length === 1 ? r : null; }, 4000);
  if (!row) {
    store.dispatch("clearBettingTicket");
    return res(false, null, false, "not filled: slip did not take selection " + fullId);
  }
  const slipOdds = parseFloat(row.value);

  // 6. Expand the slip and type the stake (Vue v-model listens to 'input').
  // The slip element is created after the first pick; wait for it, then expand it.
  const tk = await waitFor(() => document.querySelector("#betting-ticket .betting-ticket-header"), 4000);
  if (tk) {
    const arrow = await waitFor(() => document.querySelector("#betting-ticket .top-info .arrow-icon"), 2000);
    if (arrow && document.querySelector("#betting-ticket .top-info.closed")) safeClick(arrow);
    await waitFor(() => norm((document.querySelector("#betting-ticket") || {}).innerText).includes(norm(home)), 3000);
  }
  let stakeSet = false, payout = null;
  const stake = Number(leg.stake);
  if (stake > 0) {
    const part = await waitFor(() => document.querySelector("#betting-ticket .input-group .stake-part"), 3000);
    if (part) {
      if (!part.querySelector("input")) safeClick(part);
      const inp = await waitFor(() => part.querySelector("input"), 2000);
      if (inp) {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
        inp.focus(); setter.call(inp, stake.toFixed(2)); inp.dispatchEvent(new Event("input", { bubbles: true }));
        inp.blur(); // focusout -> shows the formatted amount; NO Enter key.
        await sleep(500);
        const amt = num((document.querySelector("#betting-ticket .input-group .amount") || {}).textContent);
        const btnTxt = (document.querySelector("#betting-ticket .button-group button") || {}).textContent || "";
        payout = num(btnTxt.replace(/Bonus[\s\S]*$/, "")); // read-only: the payout shown on the (untouched) submit button
        stakeSet = amt !== null && Math.abs(amt - stake) < 0.005 && payout !== null &&
          payout <= stake * slipOdds + 0.02 && payout >= stake * slipOdds * 0.8 - 0.02;
      }
    }
  }

  // 7. Read back the slip row from the DOM.
  const slipTxt = (document.querySelector("#betting-ticket") || {}).innerText || "";
  const domOk = norm(slipTxt).includes(norm(home)) && norm(slipTxt).includes(norm(away));
  const changed = leg.odds != null && Math.abs(slipOdds - Number(leg.odds)) > 0.001;
  const msg = (changed ? "odds changed: " + leg.odds + " -> " + slipOdds : "filled: odds " + slipOdds) +
    " | " + home + " - " + away + " " + row.shortName + " " + row.subgameShortName +
    (stakeSet ? " | stake " + stake.toFixed(2) + " BAM, payout " + payout : " | stake NOT set") +
    (domOk ? "" : " | slip text not found");
  if (!domOk) return res(false, slipOdds, false, "not filled: the slip does not show " + home + " - " + away);
  return res(!changed, slipOdds, stakeSet, msg);
}

// fill_mdshop(leg): MDShop and Admiralbet (same NSoft "sport-site" Angular client).
// Puts ONE selection on the slip by the book's own ids and types the stake.
// It never touches "PRIPREMA ZA UPLATU" / "Uplata" or any other submit control.
async function fill_mdshop(leg) {
  const res = (ok, odds, stakeSet, message) =>
    ({ ok, odds_on_slip: odds, stake_set: stakeSet, message });
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const num = (t) => {
    const m = String(t || "").replace(/\s/g, "").replace(/\.(?=\d{3}(\D|$))/g, "").replace(",", ".").match(/-?\d+(\.\d+)?/);
    return m ? parseFloat(m[0]) : null;
  };
  const fold = (s) => String(s || "").normalize("NFKD").replace(/[̀-ͯ]/g, "")
    .toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();

  // 1. Host check, and find the sport-site window (top page or its same-origin iframe).
  if (!/(^|\.)(mdshop|admiralbet)\.ba$/.test(location.hostname))
    return res(false, null, false, "not an MDShop/Admiralbet page");
  let win = window;
  if (!location.pathname.includes("/sport-site/")) {
    const fr = [...document.querySelectorAll("iframe")].find((f) => /[/]sport-site[/]/.test(f.src || ""));
    try { win = fr && fr.contentWindow && fr.contentWindow.document ? fr.contentWindow : null; } catch (e) { win = null; }
    if (!win) return res(false, null, false, "sport-site frame not found; open the ticket link");
  }
  const doc = win.document;

  // 2. The exact NSoft ids. A missing one fails closed.
  const c = leg.source_context || {};
  const ids = [c.sport_id, c.region_id, c.competition_id, leg.event_id || c.event_id, c.bet_id, leg.outcome_id];
  if (ids.some((v) => v === undefined || v === null || !/^\d+$/.test(String(v))))
    return res(false, null, false, "leg lacks NSoft ids (sport/region/competition/event/bet/outcome)");
  const eventId = String(ids[3]), outcomeId = String(ids[5]);

  const groups = () => { try { return JSON.parse(win.sessionStorage.getItem("ticketItemGroups") || "{}") || {}; } catch (e) { return {}; } };
  const slipOutcomes = () => {
    const out = [];
    for (const [ev, g] of Object.entries(groups()))
      for (const [oid, it] of Object.entries((g && g.ticketItems) || {})) out.push({ ev, oid, it, g });
    return out;
  };
  const ours = () => slipOutcomes().find((o) => o.ev === eventId && o.oid === outcomeId);
  const domItems = () => doc.querySelectorAll("#ticketMainWrap .ticket-body article.ticket-item");

  // 3. Add the pick when it is not on the slip yet: the app's own ticketItems query
  //    param (read by queryParamsChanged$ only while the slip is empty).
  if (!ours()) {
    if (slipOutcomes().length || domItems().length)
      return res(false, null, false, "slip holds other picks; clear it (BRIŠI TIKET) and run again");
    const path = /#\/betting\/live/.test(win.location.hash) || leg.live ? "/betting/live" : "/betting/prematch";
    const q = "sport=Fudbal&ticketItems=" + encodeURIComponent(JSON.stringify([ids.map(Number)])) + "&_f=" + Date.now();
    win.location.hash = "#" + path + "?" + q;
    for (let i = 0; i < 40 && !(ours() && domItems().length); i++) await sleep(250);
    if (!ours()) return res(false, null, false, "site did not add the selection (event or market closed?)");
  }

  // 4. Read-back: exactly one pick, ours, with the expected teams.
  const all = slipOutcomes();
  if (all.length !== 1 || domItems().length !== 1)
    return res(false, null, false, `slip holds ${all.length} picks; expected only this one`);
  const { it, g } = ours();
  const evName = fold(g.eventName || `${g.eventHomeTeam} - ${g.eventAwayTeam}`);
  if ((leg.home && !evName.includes(fold(leg.home))) || (leg.away && !evName.includes(fold(leg.away))))
    return res(false, null, false, `slip event "${g.eventName}" does not match ${leg.home} - ${leg.away}`);
  if (leg.source_id && it.betTypeId !== undefined && String(it.betTypeId) !== String(leg.source_id))
    return res(false, null, false, `slip market ${it.betTypeId} is not the planned market ${leg.source_id}`);
  const line = (String(leg.market_type || "").match(/over_under_(\d+)_(\d+)/) || []).slice(1).join(".");
  if (line && it.sbv !== null && it.sbv !== undefined && num(it.sbv) !== num(line))
    return res(false, null, false, `slip line ${it.sbv} is not ${line}`);
  const domOdd = num((domItems()[0].querySelector(".outcome .odd") || {}).textContent);
  const slipOdds = domOdd || num(it.odd);
  const pickText = `${g.eventName} | ${it.betTypeName || ""} ${it.betOutcomeName || it.betName || ""}${it.sbv ? " " + it.sbv : ""}`.trim();

  // 5. Stake: native setter + input/keyup/change/blur (Angular reads input events).
  const input = doc.querySelector("#totalStakeInput");
  let stakeSet = false, win_ = null;
  if (input && leg.stake) {
    const want = Number(leg.stake);
    const setter = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, "value").set;
    input.focus();
    setter.call(input, String(want));
    for (const t of ["input", "keyup", "change"]) input.dispatchEvent(new win.Event(t, { bubbles: true }));
    input.blur();
    input.dispatchEvent(new win.Event("blur", { bubbles: true }));
    for (let i = 0; i < 20; i++) {
      await sleep(150);
      // MDShop: app-ticket-single + .potential-winning; Admiralbet: app-ticket-combi + .posible-win.
      const ulog = [...doc.querySelectorAll("#ticketMainWrap .ticket-info-row")].find((r) => /Ulog/i.test(r.textContent));
      const pw = doc.querySelector("#ticketMainWrap .potential-winning .bold, #ticketMainWrap .posible-win .bold");
      win_ = pw ? num(pw.textContent) : null;
      const shown = ulog ? num(ulog.querySelector(".highlight") && ulog.querySelector(".highlight").textContent) : null;
      // Accepted when the input kept the value and the payout moved to ~stake x odds (tax may lower it).
      if (num(input.value) === want && win_ !== null && slipOdds &&
          win_ <= want * slipOdds + 0.011 && win_ >= want * slipOdds * 0.8 && (shown === null || shown <= want + 0.001)) {
        stakeSet = true; break;
      }
    }
  }

  const planned = Number(leg.odds);
  if (planned && slipOdds && Math.abs(slipOdds - planned) > 0.0049)
    return res(false, slipOdds, stakeSet, `odds changed: slip ${slipOdds} vs planned ${planned} (${pickText})`);
  return res(true, slipOdds, stakeSet,
    `filled: odds ${slipOdds}; ${pickText}; ` + (stakeSet ? `stake ${leg.stake}, potential win ${win_}` : "stake NOT set; type it by hand"));
}

// Betole (NSoft/ExeFeed, Angular 7 + Ionic 4) ticket fill. Runs on
// https://www.betole.ba/match-special/{event_id}. Never touches "UPLATI".
// Identity: odds group header [bp-id=<betPickGroupId>] + exact caption text,
// then read-back from the app's own persisted ticket (localStorage
// "__ibet-storage/_ionickv/ticket"): event id + tipTypeCode (= scanner pick code).
async function fill_betole(leg) {
  const res = (ok, odds, stake, msg) => ({ok, odds_on_slip: odds, stake_set: stake, message: msg});
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  // market_type -> {group: betPickGroupId, picks: {label: [caption, tipTypeCode]}}
  const MAP = {
    "1x2": {group: "3131", picks: {"1": ["1", 1], "X": ["X", 2], "2": ["2", 3]}},
    "double_chance": {group: "3130", picks: {"1X": ["1X", 7], "12": ["12", 8], "X2": ["X2", 9]}},
    "btts": {group: "6560", picks: {"GG": ["gg", 272], "NG": ["ng", 273]}},
    "first_half_1x2": {group: "3147", picks: {"1": ["Ip 1", 4], "X": ["Ip X", 5], "2": ["Ip 2", 6]}},
    "over_under_1_5": {group: "3142", picks: {"Over 1.5": ["više 1.5", 242], "Under 1.5": ["manje 1.5", 21]}},
    "over_under_2_5": {group: "3142", picks: {"Over 2.5": ["više 2.5", 24], "Under 2.5": ["manje 2.5", 22]}},
    "over_under_3_5": {group: "3142", picks: {"Over 3.5": ["više 3.5", 25], "Under 3.5": ["manje 3.5", 219]}},
  };
  const norm = (s) => (s || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/\s+/g, " ").trim();
  const STORE = "__ibet-storage/_ionickv/ticket";
  const readTicket = () => {
    try { let v = JSON.parse(localStorage.getItem(STORE)); if (typeof v === "string") v = JSON.parse(v); return v; }
    catch (e) { return null; }
  };
  const ticketPicks = () => {
    const t = readTicket(); const out = [];
    if (!t || !Array.isArray(t.systems)) return out;
    for (const s of t.systems) for (const m of ((s.value || {}).matches || []))
      for (const tt of ((m.value || {}).tipTypes || []))
        out.push({id: String(m.value.id), home: m.value.home, away: m.value.away, code: tt.value.code, odd: tt.value.odd});
    return out;
  };

  const spec = MAP[leg.market_type];
  if (!spec || !spec.picks[leg.label]) return res(false, null, false, `not filled: unsupported market ${leg.market_type}/${leg.label}`);
  const [caption, code] = spec.picks[leg.label];
  if (!new RegExp(`^/match-special/${leg.event_id}/?$`).test(location.pathname))
    return res(false, null, false, `not filled: open https://www.betole.ba/match-special/${leg.event_id} first`);

  // Wait for the offer to render (SPA).
  let header = null;
  for (let i = 0; i < 40 && !(header = document.querySelector(`ds-match-special [bp-id="${spec.group}"]`)); i++) await sleep(250);
  if (!header) return res(false, null, false, "not filled: market group not shown on page");
  const pageText = norm((document.querySelector("ds-match-special") || {}).innerText);
  if (leg.home && leg.away && !(pageText.includes(norm(leg.home)) && pageText.includes(norm(leg.away))))
    return res(false, null, false, "not filled: page teams do not match leg");

  const grp = header.closest("ds-match-special-group");
  const btns = grp ? [...grp.querySelectorAll("ds-odd button.odd-btn")].filter(b => {
    const tip = b.querySelector(".odd-btn--tip");
    return tip && tip.childNodes[0] && tip.childNodes[0].textContent.trim() === caption && !tip.querySelector(".odd-btn--special-value");
  }) : [];
  if (btns.length !== 1) return res(false, null, false, `not filled: found ${btns.length} cells for "${caption}"`);
  const btn = btns[0];

  const already = ticketPicks().some(p => p.id === String(leg.event_id) && p.code === code);
  if (!already) safeClick(btn); // click on an active odd would remove it, so only click when absent
  let pick = null;
  for (let i = 0; i < 20 && !(pick = ticketPicks().find(p => p.id === String(leg.event_id) && p.code === code)); i++) await sleep(150);
  if (!pick) return res(false, null, false, "not filled: pick did not reach the slip");
  const odds = Number(pick.odd);
  const others = ticketPicks().filter(p => !(p.id === String(leg.event_id) && p.code === code));
  if (others.length) return res(false, odds, false, `pick added but slip holds ${others.length} other pick(s); clear them and retry`);

  // Stake: Ionic ion-input; native setter + input event is what the app accepts.
  let stakeSet = false;
  const inp = document.querySelector("ion-input.ticket-payin-input-field input");
  if (inp && leg.stake != null) {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    inp.focus(); setter.call(inp, String(leg.stake));
    inp.dispatchEvent(new Event("input", {bubbles: true}));
    inp.dispatchEvent(new Event("change", {bubbles: true}));
    inp.blur();
    for (let i = 0; i < 20; i++) {
      await sleep(150);
      const t = readTicket();
      if (t && Math.abs(Number(t.payin) - Number(leg.stake)) < 0.005) { stakeSet = true; break; }
    }
  }
  const t = readTicket() || {};
  const win = Number(t.maxWin);
  const expected = Number(leg.stake) * odds;
  const winOk = stakeSet && Math.abs(win - expected) < 0.02 * Math.max(1, expected); // tax may apply
  let msg = (leg.odds && Math.abs(odds - Number(leg.odds)) > 1e-9) ? `odds changed: ${leg.odds} -> ${odds}` : `filled: odds ${odds}`;
  msg += stakeSet ? `; stake ${t.payin}, max. isplata ${win}${winOk ? "" : " (unexpected)"}` : "; stake NOT set";
  return res(true, odds, stakeSet && winOk, msg);
}

// MBet (Alea platform, React) ticket fill. Runs on https://mbet.ba/single?id={event_id}
// (prematch) or https://mbet.ba/live?id={event_id} (live, unverified).
// Puts ONE selection on the slip and types the stake. Never touches "Uplati"/"Freebet".
async function fill_mbet(leg) {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const res = (ok, odds, stakeSet, message) => ({ ok, odds_on_slip: odds, stake_set: stakeSet, message });
  const num = (s) => { const v = parseFloat(String(s).replace(',', '.').replace(/[^0-9.]/g, '')); return isFinite(v) ? v : null; };

  // 1. The Alea odd-type key, e.g. "ofb:fs:1", "ofb:tg:3+", "lfb:tg:over|2.5".
  function oddKey() {
    if (leg.outcome_id) return String(leg.outcome_id);
    const src = leg.source_id || '';
    const mt = leg.market_type || '';
    const lab = String(leg.label || '');
    if (/^[ol]fb:(fs|ft)$/.test(src) && (mt === '1x2' || mt === 'match_result') && ['1', 'X', '2'].includes(lab)) return src + ':' + lab;
    const ou = mt.match(/^over_under_(\d)_5$/);
    const lm = lab.match(/^(Over|Under) (\d)\.5$/);
    if (ou && lm && lm[2] === ou[1]) {
      const n = parseInt(ou[1], 10);
      if (src === 'ofb:tg') return lm[1] === 'Over' ? `ofb:tg:${n + 1}+` : `ofb:tg:0-${n}`;
      if (src === 'lfb:tg') return `lfb:tg:${lm[1].toLowerCase()}|${n}.5`;
    }
    return null;
  }
  const key = oddKey();
  if (!key) return res(false, null, false, 'not filled: no MBet odd key for ' + leg.market_type + ' / ' + leg.label);
  if (!leg.event_id) return res(false, null, false, 'not filled: no event_id');
  const urlId = new URLSearchParams(location.search).get('id');
  if (location.hostname.replace(/^www\./, '') !== 'mbet.ba' || urlId !== String(leg.event_id))
    return res(false, null, false, 'not filled: open https://mbet.ba/single?id=' + leg.event_id + ' first');

  // React fiber of a DOM node (React internals; same in Chromium and Firefox).
  const fiberOf = (el) => { const k = Object.keys(el).find((n) => n.startsWith('__reactFiber$')); return k ? el[k] : null; };
  // For an odds button: the nearest list key that looks like an odd-type key, and the event id in props.
  function describe(btn) {
    let f = fiberOf(btn), k = null, ev = null;
    for (let d = 0; f && d < 10; d++, f = f.return) {
      if (!k && typeof f.key === 'string' && /^[ol][a-z0-9]{1,5}:[^:]+:.+/.test(f.key)) k = f.key;
      const p = f.memoizedProps;
      if (!ev && p && p.event && p.event.id) ev = String(p.event.id);
      if (k && ev) break;
    }
    return { key: k, eventId: ev };
  }
  function findButton() {
    const hits = [];
    for (const b of document.querySelectorAll('button[aria-pressed]')) {
      const d = describe(b);
      if (d.key === key && d.eventId === String(leg.event_id)) hits.push(b);
    }
    return hits;
  }
  // Slip helpers (stable hooks: data-rbd-draggable-id = event id, #pay_in, aria-labels).
  const slipCards = () => [...document.querySelectorAll('[data-rbd-draggable-id]')];
  function slipState() {
    try {
      const t = JSON.parse(localStorage.getItem('CapacitorStorage.default_ticket#tickets') || '[]');
      const item = t[0] && t[0].items && t[0].items[String(leg.event_id)];
      return { count: t[0] ? Object.keys(t[0].items || {}).length : 0, odds: item ? item.odds || {} : null };
    } catch (e) { return { count: 0, odds: null }; }
  }

  // 2. Wait for the offer to render, then find exactly one matching button.
  let hits = [];
  for (let i = 0; i < 40 && hits.length === 0; i++) { hits = findButton(); if (!hits.length) await sleep(250); }
  if (hits.length !== 1) return res(false, null, false, `not filled: ${hits.length} buttons for ${key} on event ${leg.event_id}`);
  const btn = hits[0];
  if (btn.disabled) return res(false, null, false, 'not filled: selection is locked/suspended');

  // 3. Clear other selections (per-selection "Remove selection" checkbox; not a submit).
  if (leg.clear_slip !== false) {
    for (const card of slipCards()) {
      const ours = card.getAttribute('data-rbd-draggable-id') === String(leg.event_id);
      const st = slipState();
      if (ours && st.odds && Object.keys(st.odds).length === 1 && st.odds[key]) continue;
      const cb = card.querySelector('input[type="checkbox"][aria-label^="Remove selection"]');
      if (cb) { safeClick(cb); await sleep(400); }
    }
    for (let i = 0; i < 12 && slipCards().some((c) => c.getAttribute('data-rbd-draggable-id') !== String(leg.event_id)); i++) await sleep(250);
    if (slipCards().some((c) => c.getAttribute('data-rbd-draggable-id') !== String(leg.event_id)))
      return res(false, null, false, 'not filled: could not clear other selections from the slip');
  }

  // 4. Click the odd (only if not already selected; a second click would remove it).
  const fresh = findButton()[0] || btn;
  if (fresh.getAttribute('aria-pressed') !== 'true') safeClick(fresh);
  let st = null;
  for (let i = 0; i < 20; i++) { st = slipState(); if (st.odds && st.odds[key]) break; await sleep(250); }
  if (!st || !st.odds || !st.odds[key] || Object.keys(st.odds).length !== 1)
    return res(false, null, false, 'not filled: slip does not hold exactly ' + key);
  const card = slipCards().find((c) => c.getAttribute('data-rbd-draggable-id') === String(leg.event_id));
  const oddEl = card && card.querySelector('[class*="_odd_"]');
  const slipOdds = num(oddEl ? oddEl.textContent : st.odds[key].value);
  const title = card ? (card.querySelector('[class*="_match_"]') || card).textContent.trim() : '';
  const pick = card ? ((card.querySelector('[class*="_pick_"]') || {}).textContent || '').trim() : '';

  // 5. Stake: React-controlled input; native setter + input/change, then read back the payout.
  let stakeSet = false, stakeMsg = '';
  const stake = Number(leg.stake);
  const input = document.querySelector('input#pay_in[aria-label="Stake amount"]') || document.getElementById('pay_in');
  if (input && stake > 0) {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    input.focus();
    setter.call(input, stake.toFixed(2));
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    input.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true, key: '0' }));
    input.blur();
    await sleep(800);
    const payout = num((document.querySelector('[class*="storybookTicket_payoutValue"] strong') || {}).textContent);
    const t = JSON.parse(localStorage.getItem('CapacitorStorage.default_ticket#tickets') || '[]')[0] || {};
    const expected = stake * (slipOdds || 0);
    stakeSet = Math.abs((t.betAmount || 0) - stake) < 0.005 && payout !== null && payout <= expected + 0.011 && payout >= expected * 0.85;
    stakeMsg = stakeSet ? `stake ${stake.toFixed(2)}, max win ${payout}` : `stake not accepted (input ${input.value}, ticket ${t.betAmount}, max win ${payout})`;
  } else stakeMsg = 'stake input #pay_in not found';

  const changed = leg.odds && slipOdds && Math.abs(slipOdds - Number(leg.odds)) > 0.001;
  const head = changed ? `odds changed: ${slipOdds} (expected ${leg.odds})` : `filled: odds ${slipOdds}`;
  return res(true, slipOdds, stakeSet, `${head}; ${title} | ${pick} | ${stakeMsg}`);
}

// SportPlus (sportplus.ba) ticket fill. Run on https://www.sportplus.ba/prematch/betting.
// Never places a bet: it only writes the app's own slip storage, reloads, types the stake
// into #stakeInput and reads the slip back. It never touches a submit control.
//
// SportPlus reads its slip ONCE, after the offer loads, from
// localStorage['cn-prematch.ticket'] (angular-2-local-storage, prefix "cn-prematch",
// key "ticket"); it re-resolves each stored pair against its own offer by
// matchId -> market.code -> odd.alias, and marks it closed (canBet=false) if any is missing.
// The stored stake is ignored on load (setTicket copies pairs only), so the stake is typed
// into #stakeInput after the reload. That makes this a two-run flow:
//   run 1: slip lacks the pick -> verify against the site's own offer, write storage, reload
//   run 2: slip holds exactly the pick -> type the stake, read the slip back
async function fill_sportplus(leg) {
  const KEY = 'cn-prematch.ticket';
  const res = (ok, odds, stake_set, message, extra) =>
    Object.assign({ ok, odds_on_slip: odds, stake_set, message }, extra || {});
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const num = (t) => {
    const m = String(t || '').replace(/\s/g, '').replace(',', '.').match(/-?\d+(\.\d+)?/);
    return m ? parseFloat(m[0]) : null;
  };
  try {
    if (!/(^|\.)sportplus\.ba$/.test(location.hostname) || !location.pathname.startsWith('/prematch')) {
      return res(false, null, false, 'not filled: open https://www.sportplus.ba/prematch/betting first (live not supported)');
    }
    const ctx = leg.source_context || {};
    const matchId = String(ctx.sportplus_match_id || leg.event_id || '');
    const marketCode = String(ctx.sportplus_market_code || '');
    let aliases = ctx.sportplus_odd_aliases || {};
    if (typeof aliases === 'string') { try { aliases = JSON.parse(aliases); } catch (e) { aliases = {}; } }
    const alias = String(aliases[leg.label] || '');
    const stake = Number(leg.stake);
    if (!matchId || !marketCode || !alias) {
      return res(false, null, false, 'not filled: leg lacks sportplus_match_id / sportplus_market_code / alias for ' + leg.label);
    }
    if (!(stake >= 1)) return res(false, null, false, 'not filled: SportPlus minimum stake is 1.00 KM');

    const isTarget = (p) => p && String(p.matchId) === matchId &&
      p.market && String(p.market.code) === marketCode && p.odd && String(p.odd.alias) === alias;
    let stored = null;
    try { stored = JSON.parse(localStorage.getItem(KEY) || 'null'); } catch (e) { stored = null; }
    const storedIsTarget = !!(stored && Array.isArray(stored.pairs) && stored.pairs.length === 1 && isTarget(stored.pairs[0]));

    // Wait for the app to render the slip from storage (it does so after its offer loads).
    const domPairs = () => [...document.querySelectorAll('.ticket-pair')];
    if (storedIsTarget) {
      for (let i = 0; i < 40 && domPairs().length === 0; i++) await sleep(250);
    }
    const pairs = domPairs();
    const readPair = (el) => {
      const ps = el.querySelectorAll(':scope > .pair-type > p, :scope p');
      const h3 = el.querySelector('.sport-header-text h3');
      const spans = (p) => (p ? [...p.querySelectorAll(':scope > span')].map((s) => s.textContent.trim()) : []);
      const a = spans(ps[0]), b = spans(ps[1]);
      return { competitors: h3 ? h3.textContent.trim() : '', market: a[0] || '', pick: a[1] || '',
               date: b[0] || '', odds: num(b[1]), closed: el.classList.contains('closed') };
    };

    if (!(storedIsTarget && pairs.length === 1)) {
      // ---- run 1: verify against the site's own offer, then write the slip and reload.
      const r = await fetch('/api/v1/prematch/offer', { credentials: 'same-origin' });
      if (!r.ok) return res(false, null, false, 'not filled: offer HTTP ' + r.status);
      let text = (await r.text()).trim();
      text = text.replace(/^<string[^>]*>/, '').replace(/<\/string>\s*$/, '').trim();
      let data = JSON.parse(text);
      for (let n = 0; typeof data === 'string' && n < 3; n++) data = JSON.parse(data);
      if (!data || !Array.isArray(data.matches)) return res(false, null, false, 'not filled: offer shape not recognised');
      const match = data.matches.find((m) => String(m.id) === matchId);
      if (!match) return res(false, null, false, 'not filled: match ' + matchId + ' not in the current offer');
      const market = (match.markets || []).find((m) => String(m.code) === marketCode);
      if (!market) return res(false, null, false, 'not filled: market ' + marketCode + ' not offered');
      const odd = (market.odds || []).find((o) => String(o.alias) === alias);
      if (!odd || !odd.value) return res(false, null, false, 'not filled: selection ' + alias + ' not offered');
      const ticket = {
        pairs: [{ sportId: match.sportId, matchId: match.id, matchDate: match.matchDate, market, odd, isFix: false, canBet: true }],
        info: { numberOfPairs: 1, totalOdd: odd.value, possiblePayout: 0, stakeTax: 0, taxedStake: 0, possibleWin: 0,
                bonus: 0, bonusPercentage: 0, winTax: 0, taxedWin: 0, stake: stake, systemCombinations: [],
                selectedCombination: [], fixedPairsNumber: 0, systemPairsNumber: 0,
                minCombinations: { numberOfMinimumCombinations: 1, pairName: '' } },
        type: 0,
      };
      localStorage.setItem(KEY, JSON.stringify(ticket));
      setTimeout(() => location.reload(), 300);
      return res(false, Number(odd.value), false,
        'pending: slip written (' + market.competitors + ' ' + market.name + ' ' + alias + ' @ ' + odd.value +
        '), page reloading - run again to set the stake', { phase: 'reload' });
    }

    // ---- run 2: the slip holds exactly our pick. Check it, type the stake, read back.
    const p = readPair(pairs[0]);
    if (p.closed) return res(false, p.odds, false, 'not filled: SportPlus marks the pick closed (no longer bettable)', { slip: p });
    if (p.pick !== alias) return res(false, p.odds, false, 'not filled: slip shows pick "' + p.pick + '", expected "' + alias + '"', { slip: p });
    const input = document.getElementById('stakeInput');
    if (!input) return res(false, p.odds, false, 'not filled: stake input #stakeInput not found', { slip: p });
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setter.call(input, stake.toFixed(2));
    input.dispatchEvent(new Event('input', { bubbles: true }));   // Angular (input)="setStake($event)"
    input.dispatchEvent(new Event('change', { bubbles: true }));
    await sleep(1500);                                             // app debounces 500 ms then recalculates
    const footer = document.querySelector('.ticket-footer');
    const row = (label) => {
      const el = footer && [...footer.querySelectorAll('p')].find((x) => x.textContent.includes(label));
      if (!el) return null;
      const sp = el.querySelectorAll(':scope > span');
      return sp.length > 1 ? num(sp[1].textContent) : null;
    };
    const totalOdd = row('Koeficijent');
    const payout = row('Moguća isplata');
    const stakeSet = num(input.value) === stake && payout !== null && payout > 0 &&
      payout <= stake * p.odds * 1.001 && payout >= stake * p.odds * 0.7; // app adds payin/win tax
    const planned = Number(leg.odds);
    const oddsSame = p.odds !== null && Math.abs(p.odds - planned) < 0.005;
    const msg = (oddsSame ? 'filled: odds ' + p.odds : 'odds changed: slip ' + p.odds + ', planned ' + planned) +
      (stakeSet ? ', stake ' + stake.toFixed(2) + ' KM, moguća isplata ' + payout : ', stake NOT accepted (payout ' + payout + ')');
    return res(oddsSame && stakeSet, p.odds, stakeSet, msg, { slip: p, total_odd: totalOdd, possible_payout: payout });
  } catch (e) {
    return res(false, null, false, 'not filled: ' + (e && e.message ? e.message : String(e)));
  }
}

// Premier Kladionica ticket fill. Runs on https://www.premier-kladionica.com/ponuda
// (prematch) or /live. Never touches a submit control: the only buttons/cells it
// clicks are the menu "add" icon (span[data-what=addRm]), the "+N" all-markets
// toggle (td[data-what=tglSpec]), the odds cell (td[data-what=dogTipK]) and,
// only when leg.clear_slip is true, "Ukloni sve stavke sa listića"
// (button[data-who=cmdClr]). Uplati / Poslovnica are never referenced.
async function fill_premier_kladionica(leg) {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const res = (ok, odds, stakeSet, message) => ({ ok, odds_on_slip: odds, stake_set: stakeSet, message });
  const num = (s) => { const v = parseFloat(String(s || "").trim().replace(/\./g, "").replace(",", ".")); return isFinite(v) ? v : null; };
  const norm = (s) => String(s || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/\s+/g, " ").trim();
  const waitFor = async (fn, ms) => { const t0 = Date.now(); for (;;) { const v = fn(); if (v) return v; if (Date.now() - t0 > ms) return null; await sleep(150); } };
  const eid = String(leg.event_id || "");
  const setTipID = String(leg.source_id || "");
  if (!/^\d+$/.test(eid) || !/^\d+$/.test(setTipID)) return res(false, null, false, "leg needs numeric event_id and source_id (setTipID)");
  if (!/premier-kladionica\.com$/.test(location.hostname) || !/^\/(ponuda|live)\/?$/.test(location.pathname))
    return res(false, null, false, "open https://www.premier-kladionica.com/ponuda (or /live) first");
  const prikaz = document.querySelector("#prPrikaz");
  if (!prikaz) return res(false, null, false, "offer view (#prPrikaz) not found");

  // What to click: cell title is "<kod> = <description>".
  let kod, lineTxt = null;
  if (leg.market_type === "1x2") {
    if (!["1", "X", "2"].includes(leg.label)) return res(false, null, false, "unsupported 1x2 label " + leg.label);
    kod = leg.label;
  } else {
    const m = /^over_under_(\d+)_5$/.exec(leg.market_type || "");
    const l = /^(Over|Under) (\d+)\.5$/.exec(leg.label || "");
    if (!m || !l || l[2] !== m[1]) return res(false, null, false, "unsupported market/label " + leg.market_type + " " + leg.label);
    kod = l[1] === "Over" ? "v" : "m";
    lineTxt = "(-" + m[1] + ",5+)";   // the setTipVar line printed after the team names
  }

  const rowsFor = (st) => [...prikaz.querySelectorAll('tr[data-who^="' + eid + '."]')]
    .filter((tr) => tr.getAttribute("data-who").split(".")[2] === st);
  const anyRow = () => prikaz.querySelector('tr[data-who^="' + eid + '."]');

  // 1. Bring the event into the view: add "SVE" (whole offer) from the left menu if needed.
  if (!anyRow()) {
    const sve = [...document.querySelectorAll("#prMenu ul.Lroot > li")]
      .find((li) => /^SVE\b/.test((li.querySelector(':scope > span[data-what="toggle"]') || {}).textContent || ""));
    const add = sve && sve.querySelector(':scope > span[data-what="addRm"]');
    if (!add) return res(false, null, false, "event not in view and the 'SVE' menu entry was not found");
    safeClick(add);
    if (!(await waitFor(anyRow, 20000))) return res(false, null, false, "event " + eid + " not in the offer (not found after adding SVE)");
  }
  // Narrow the list to this event with the site's own filter (cosmetic, helps the operator see it).
  const search = prikaz.querySelector('input[data-what="search"]');
  if (search && leg.home) {
    search.value = String(leg.home).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    search.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true, key: "a" }));
    await sleep(900);
  }

  // 2. Find the market row. Main view shows the primary market; others need "+N" (tglSpec).
  const pickRow = () => {
    let rows = rowsFor(setTipID);
    if (lineTxt) rows = rows.filter((tr) => {
      const n = tr.querySelector('td[data-what="tglSpec"]:not(.brspec)');
      return n && n.firstChild && String(n.firstChild.textContent).trim().endsWith(lineTxt);
    });
    return rows;
  };
  let rows = pickRow();
  if (rows.length === 0) {
    const spec = prikaz.querySelector('tr[data-who^="' + eid + '."] td.brspec[data-what="tglSpec"]');
    if (!spec) return res(false, null, false, "market " + setTipID + " not shown and no all-markets toggle");
    safeClick(spec);
    rows = (await waitFor(() => { const r = pickRow(); return r.length ? r : null; }, 8000)) || [];
  }
  if (rows.length !== 1) return res(false, null, false, "expected exactly one row for market " + setTipID + (lineTxt || "") + ", found " + rows.length);
  const row = rows[0];

  // 3. Team check against the row's own name cell ("Home-Away").
  const nameCell = row.querySelector('td[data-what="tglSpec"]:not(.brspec)');
  const rowName = nameCell && nameCell.firstChild ? String(nameCell.firstChild.textContent).trim() : "";
  const want = String(leg.home) + "-" + String(leg.away) + (lineTxt || "");
  if (norm(rowName) !== norm(want)) return res(false, null, false, "team names differ: page '" + rowName + "' vs '" + want + "'");

  // 4. The exact outcome cell, by its kod (title "<kod> = ...").
  const cells = [...row.querySelectorAll('td[data-what="dogTipK"]')].filter((td) => (td.getAttribute("title") || "").split(" = ")[0] === kod);
  if (cells.length !== 1) return res(false, null, false, "outcome '" + kod + "' not found exactly once (" + cells.length + ")");
  const cell = cells[0];
  if (leg.outcome_id && String(cell.getAttribute("data-who")) !== String(leg.outcome_id))
    return res(false, null, false, "outcome id differs: page " + cell.getAttribute("data-who") + " vs " + leg.outcome_id);
  const pageOdds = num(cell.textContent);

  // 5. Slip state. Clicking a cell already on the slip would REMOVE it, so check first.
  const slip = document.querySelector("#mListic");
  if (!slip) return res(false, null, false, "slip (#mListic) not found");
  // Only rendered picks count: the slip keeps removed/hidden <li> nodes around after a clear.
  const stavke = () => [...slip.querySelectorAll("li.stavka")].filter((li) => li.isConnected && li.getClientRects().length > 0);
  const label = (li) => (li.querySelector("label[title]") || {}).title || "";
  const tipOf = (li) => { const tds = li.querySelectorAll("tr:last-child td"); return tds[1] ? tds[1].textContent.replace(/^\s*Tip:\s*/, "").trim() : ""; };
  const koefOf = (li) => { const tds = li.querySelectorAll("tr:last-child td"); return tds[2] ? num(tds[2].textContent.replace(/^\s*Koef:\s*/, "")) : null; };
  // Slip shows "Home-Away" (+ "(-2,5+)" for a totals line), the market name and "Tip: <kod>".
  const marketName = lineTxt ? "ZBROJ GOLOVA" : "UTAKMICA";
  const isOurs = (li) => norm(label(li)) === norm(leg.home + "-" + leg.away + (lineTxt || "")) && tipOf(li) === kod &&
    norm((li.querySelector("tr.dogVarNaziv") || {}).textContent || "") === norm(marketName);
  // Removed picks linger briefly while the slip animates; let it settle first.
  await waitFor(() => stavke().length === 0 || stavke().every(isOurs), 2500);
  if (stavke().length && !stavke().every(isOurs)) {
    if (!leg.clear_slip) return res(false, null, false, "slip already holds other picks (" + stavke().map((li) => label(li) + " " + tipOf(li)).join("; ") + "); clear it (or pass clear_slip:true)");
    const clr = slip.querySelector('button[data-who="cmdClr"]');
    if (!clr) return res(false, null, false, "slip clear button not found");
    safeClick(clr);
    if (!(await waitFor(() => stavke().length === 0, 5000))) return res(false, null, false, "slip did not clear");
  }
  if (!stavke().some(isOurs)) {
    safeClick(cell);
    if (!(await waitFor(() => stavke().some(isOurs), 6000))) return res(false, null, false, "pick did not appear on the slip");
  }
  const mine = stavke().filter(isOurs);
  if (mine.length !== 1 || stavke().length !== 1) return res(false, null, false, "slip holds " + stavke().length + " picks, expected exactly this one");
  const slipOdds = koefOf(mine[0]);

  // 6. Stake: the app decodes #tbxUplata on focusout (parseFloat of value with ',' -> '.').
  let stakeSet = false;
  const stake = Number(leg.stake);
  const box = await waitFor(() => slip.querySelector('input[data-who="ukUplata"]'), 3000);
  if (box && isFinite(stake) && stake > 0) {
    const txt = stake.toFixed(2).replace(".", ",");
    box.focus();
    box.value = txt;
    box.dispatchEvent(new Event("input", { bubbles: true }));
    // #mListic listens to keyup -> "ukUplata_change" (uplataCh), which is what commits the stake.
    box.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true, key: "0" }));
    await sleep(300);
    box.blur();
    box.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
    await sleep(600);
    const b2 = slip.querySelector('input[data-who="ukUplata"]');
    const raw = b2 ? num(b2.getAttribute("data-raw-value")) : null;
    const isp = num(((slip.querySelector("p.isplata span") || {}).textContent) || "");
    stakeSet = raw !== null && Math.abs(raw - stake) < 0.005 && isp !== null && slipOdds !== null &&
      Math.abs(isp - stake * slipOdds) <= Math.max(0.02, 0.15 * stake * slipOdds); // payout may be reduced by tax
  }
  const want_odds = Number(leg.odds);
  if (slipOdds === null) return res(false, null, stakeSet, "pick on slip but odds unreadable");
  if (isFinite(want_odds) && Math.abs(slipOdds - want_odds) > 1e-9)
    return res(false, slipOdds, stakeSet, "odds changed: expected " + want_odds + ", slip " + slipOdds + (pageOdds !== slipOdds ? " (page " + pageOdds + ")" : ""));
  return res(stakeSet, slipOdds, stakeSet, stakeSet ? "filled: odds " + slipOdds + ", stake " + stake.toFixed(2) : "filled: odds " + slipOdds + "; stake NOT confirmed");
}

// WWIN ticket fill. Runs on https://wwin.ba/kladjenje/#/top-bets/match/{event_id}
// (prematch) or https://wwin.ba/kladjenje-uzivo/#/match/{event_id} (live).
// Puts ONE selection on the slip and types the stake. It never touches a
// submit control ("Prijavi se", "Uplati", "Uplati u poslovnici", ...): the only
// controls it clicks are the odds cell and the slip's trash icon
// ([data-testid="ticket-clear-btn"]).
async function fill_wwin(leg) {
  const res = (ok, odds, stakeSet, message) =>
    ({ ok, odds_on_slip: odds, stake_set: stakeSet, message });
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const norm = (s) => String(s || "").replace(/ /g, " ").replace(/\s+/g, " ").trim().toLowerCase();
  const num = (s) => {
    const m = String(s || "").replace(",", ".").match(/-?\d+(?:\.\d+)?/);
    return m ? parseFloat(m[0]) : null;
  };
  const waitFor = async (fn, ms = 10000) => {
    const t0 = Date.now();
    for (;;) {
      const v = fn();
      if (v) return v;
      if (Date.now() - t0 > ms) return null;
      await sleep(150);
    }
  };

  const eid = String(leg.event_id || "");
  if (!eid) return res(false, null, false, "not filled: leg has no event_id");
  if (!new RegExp("/match/" + eid + "(?:[/?]|$)").test(location.hash))
    return res(false, null, false, "not filled: open the WWIN match page for event " + eid);

  // 1. The match header must show this fixture. Prematch: one
  //    [data-testid="match-detail-teams"] "Home - Away"; live: two
  //    [data-testid="match-details-team"][data-side=home|away].
  const want = norm(leg.home) + " - " + norm(leg.away);
  const shown = await waitFor(() => {
    const pre = document.querySelector('[data-testid="match-detail-teams"]');
    if (pre) return norm(pre.textContent);
    const h = document.querySelector('[data-testid="match-details-team"][data-side="home"]');
    const a = document.querySelector('[data-testid="match-details-team"][data-side="away"]');
    if (h && a) return norm(h.textContent) + " - " + norm(a.textContent);
    return null;
  });
  if (!shown) return res(false, null, false, "not filled: match page did not render");
  if (shown !== want)
    return res(false, null, false, "not filled: page shows '" + shown + "', expected '" + leg.home + " - " + leg.away + "'");
  // The live page also lists other matches (with their own 1X2 cells): only
  // the single match-detail odds pane is searched.
  const pane = await waitFor(() => {
    const p = document.querySelectorAll(".live-matchsingle__odds__wrapper");
    return p.length === 1 ? p[0] : null;
  });
  if (!pane) return res(false, null, false, "not filled: no single match-detail odds pane");

  // 2. Map the leg to WWIN's bet type id, outcome code and line.
  let betType, outcome, line = null;
  const mt = String(leg.market_type || "");
  const label = String(leg.label || "").trim();
  if (mt === "1x2") {
    betType = "95";
    if (!["1", "X", "2"].includes(label)) return res(false, null, false, "not filled: bad 1x2 label " + label);
    outcome = label;
  } else {
    const m = mt.match(/^over_under_(\d+)_5$/);
    const l = label.match(/^(Over|Under) (\d+)\.5$/);
    if (!m || !l || l[2] !== m[1]) return res(false, null, false, "not filled: unsupported market " + mt + " / " + label);
    betType = "11";
    outcome = l[1];
    line = parseFloat(m[1] + ".5");
  }
  if (leg.source_id != null && String(leg.source_id) !== betType)
    return res(false, null, false, "not filled: source_id " + leg.source_id + " does not match bet type " + betType);

  // 3. Find exactly one active odds cell.
  const cells = await waitFor(() => {
    const out = [];
    pane.querySelectorAll('[data-testid="market"][data-bet-type-id="' + betType + '"]').forEach((mk) => {
      mk.querySelectorAll('[data-testid="odd"][data-outcome="' + outcome + '"]').forEach((c) => {
        if (line !== null) {
          const wrap = c.closest(".msport-bet-odds__single-odd");
          const sib = wrap && (outcome === "Over" ? wrap.nextElementSibling : wrap.previousElementSibling);
          const spec = sib && sib.classList.contains("wmspecifier") ? sib.querySelector(".wmspecifier__txt") : null;
          if (!spec || num(spec.textContent) !== line) return; // "2,5" prematch, "2.5" live
        }
        out.push({ cell: c, market: mk });
      });
    });
    return out.length ? out : null;
  }, 8000);
  if (!cells) return res(false, null, false, "not filled: selection " + label + " not offered on the page");
  if (cells.length !== 1) return res(false, null, false, "not filled: " + cells.length + " candidate cells for " + label);
  const { cell, market } = cells[0];
  if (cell.dataset.state !== "active" || market.dataset.state !== "active")
    return res(false, null, false, "not filled: selection is suspended/locked");
  const pageOdds = num(cell.querySelector(".wmodd__bet-odd")?.textContent);

  // 4. Slip: keep only this pick. Clicking a selected cell would REMOVE it.
  const slipRows = () => [...document.querySelectorAll('[data-testid="ticket-event"]')];
  const tipOf = (row) => norm(row.querySelector(".wticketevent__type__typ")?.textContent).replace(/^tip:\s*/, "");
  const alreadyOn = cell.classList.contains("selected") && slipRows().length === 1 &&
    slipRows()[0].dataset.eventId === eid;
  if (!alreadyOn) {
    if (slipRows().length) {
      const trash = document.querySelector('[data-testid="ticket-clear-btn"]');
      if (!trash) return res(false, null, false, "not filled: slip not empty and no clear control");
      safeClick(trash);
      if (!(await waitFor(() => slipRows().length === 0, 4000)))
        return res(false, null, false, "not filled: could not clear the slip");
    }
    if (cell.classList.contains("selected")) return res(false, null, false, "not filled: cell still marked selected");
    safeClick(cell);
  }
  const row = await waitFor(() => {
    const r = slipRows();
    return r.length === 1 && r[0].dataset.eventId === eid ? r[0] : null;
  }, 5000);
  if (!row) return res(false, null, false, "not filled: pick did not appear on the slip");
  if (!cell.classList.contains("selected")) return res(false, null, false, "not filled: cell not selected after click");
  const slipName = norm(row.querySelector(".wticketevent__name")?.textContent);
  if (slipName !== want) return res(false, null, false, "not filled: slip shows " + slipName);
  const slipOdds = num(row.querySelector('[data-testid="ticket-event-odd"]')?.textContent);
  const tip = tipOf(row);
  // Read back the app's own ticket (localStorage "ticket") to prove the exact pick.
  const ticket = () => { try { return JSON.parse(localStorage.getItem("ticket") || "null"); } catch (e) { return null; } };
  const pickOk = (t) => {
    const b = t && Array.isArray(t.bets) && t.bets.length === 1 ? t.bets[0] : null;
    return !!b && String(b.spEvent?.idEvent) === eid && String(b.bet?.idBt) === betType &&
      b.odd?.t === outcome && (line === null ? (b.bet?.spec || "") === "" : /^total=\d+[.,]5$/.test(b.bet?.spec || "") && num(b.bet.spec) === line);
  };
  if (!(await waitFor(() => pickOk(ticket()), 3000)))
    return res(false, slipOdds, false, "not filled: slip holds a different pick than " + label);

  // 5. Stake: React-controlled text input -> native setter + input event, then blur.
  let stakeSet = false;
  const stake = Number(leg.stake);
  const input = document.querySelector('[data-testid="ticket-stake-input"]');
  if (input && stake > 0) {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    input.focus();
    setter.call(input, stake.toFixed(2));
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    input.blur();
    input.dispatchEvent(new Event("focusout", { bubbles: true }));
    // Accepted when the slip's own "Ulog" summary and payout follow the stake.
    stakeSet = !!(await waitFor(() => {
      const shown = num(document.querySelector(".wpayoutinfo_stake .wpayoutinfo__payout")?.textContent);
      const pay = num(document.querySelector('[data-testid="ticket-payout-max"]')?.textContent);
      const odds = num(row.querySelector('[data-testid="ticket-event-odd"]')?.textContent);
      return shown !== null && Math.abs(shown - stake) < 0.005 && pay !== null && odds !== null &&
        pay <= stake * odds + 0.011 && pay >= stake * odds * 0.85; // ±tax
    }, 4000));
  }

  const finalOdds = num(row.querySelector('[data-testid="ticket-event-odd"]')?.textContent) ?? slipOdds;
  const pay = document.querySelector('[data-testid="ticket-payout-max"]')?.textContent.trim();
  let msg = "filled: " + leg.home + " - " + leg.away + " tip " + tip + " odds " + finalOdds;
  if (leg.odds != null && finalOdds !== null && Math.abs(finalOdds - Number(leg.odds)) > 0.001)
    msg = "odds changed: planned " + leg.odds + ", slip " + finalOdds + " (" + msg + ")";
  if (pageOdds !== null && finalOdds !== null && Math.abs(pageOdds - finalOdds) > 0.001)
    msg += "; page cell showed " + pageOdds;
  msg += stakeSet ? "; stake " + stake.toFixed(2) + " KM, isplata " + pay : "; stake NOT set";
  return res(true, finalOdds, stakeSet, msg);
}

// MaxBet ticket fill. Run on https://www.maxbet.ba/ba/sportsbook/match/{event_id}
// (no ?outcome= needed). Clicks the exact odds button by outcome id, sets the
// stake, reads the slip back. NEVER touches betslip-submit / express-submit.
async function fill_maxbet(leg) {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const res = (ok, odds, stake_set, message) => ({ ok, odds_on_slip: odds, stake_set, message });
  const deepAll = (root) => {
    const out = [], stack = [root || document];
    while (stack.length) {
      const r = stack.pop();
      for (const el of r.querySelectorAll('*')) { out.push(el); if (el.shadowRoot) stack.push(el.shadowRoot); }
    }
    return out;
  };
  const cy = (els, item) => els.filter((e) => e.getAttribute && e.getAttribute('data-cy-item') === item);
  const txt = (e) => (e ? (e.textContent || '').replace(/\s+/g, ' ').trim() : '');
  const num = (s) => { const m = String(s || '').replace(',', '.').match(/-?\d+(\.\d+)?/); return m ? parseFloat(m[0]) : null; };
  const norm = (s) => String(s || '').normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();

  const eventId = String(leg.event_id || '');
  const outcomeId = String(leg.outcome_id || '');
  if (!eventId || !outcomeId) return res(false, null, false, 'not filled: leg needs event_id and outcome_id');
  if (!location.hostname.endsWith('maxbet.ba')) return res(false, null, false, 'not filled: not on maxbet.ba');

  const slipEls = () => {
    const app = deepAll().find((e) => e.tagName === 'MB-BETSLIP-APP');
    return app && app.shadowRoot ? deepAll(app.shadowRoot) : [];
  };
  const findBtn = () => deepAll().find((e) => e.tagName === 'BUTTON' && e.getAttribute('data-cy-item') === 'outcome' && e.getAttribute('data-cy-id') === outcomeId);

  // 1. wait for the page's odds button (exact outcome id; never a nearest cell)
  let btn = null;
  for (let i = 0; i < 40 && !(btn = findBtn()); i++) await sleep(250);
  if (!btn) return res(false, null, false, 'not filled: outcome ' + outcomeId + ' not on this page (market closed or wrong event page)');
  // market cross-check: the button's market wrapper carries the market type id
  if (leg.source_id) {
    let e = btn, wrap = null;
    for (let i = 0; i < 25 && e; i++) { if (e.tagName === 'SB-MARKET-WRAPPER-ATOMIC') { wrap = e; break; } e = e.parentElement || (e.getRootNode() && e.getRootNode().host); }
    if (wrap && wrap.getAttribute('data-cy-id') !== String(leg.source_id)) return res(false, null, false, 'not filled: outcome is in market ' + wrap.getAttribute('data-cy-id') + ', expected ' + leg.source_id);
  }
  if (btn.getAttribute('aria-disabled') === 'true' || btn.disabled) return res(false, null, false, 'not filled: odds button is locked/suspended');

  // 2. one pick only: remove every other selection (remove-selection buttons only)
  for (let pass = 0; pass < 20; pass++) {
    const others = cy(slipEls(), 'betslip-selection').filter((s) => !deepAll(s).some((e) => e.getAttribute && e.getAttribute('data-cy-item') === 'outcome-value' && e.getAttribute('data-cy-id') === outcomeId));
    if (!others.length) break;
    const rm = cy(deepAll(others[0]), 'betslip-remove-selection')[0];
    if (!rm) return res(false, null, false, 'not filled: slip holds other picks and they could not be removed');
    safeClick(rm); await sleep(400);
  }

  // 3. select (clicking an already-selected cell would toggle it off)
  const isOnSlip = () => cy(slipEls(), 'outcome-value').some((e) => e.getAttribute('data-cy-id') === outcomeId);
  if (!isOnSlip()) {
    safeClick(findBtn() || btn);
    for (let i = 0; i < 20 && !isOnSlip(); i++) await sleep(250);
  }
  let s = slipEls();
  const sels = cy(s, 'betslip-selection');
  if (sels.length !== 1 || !isOnSlip()) return res(false, null, false, 'not filled: slip has ' + sels.length + ' selections after click');
  const sel = sels[0], selEls = deepAll(sel);
  if (sel.getAttribute('data-cy-id') !== eventId) return res(false, null, false, 'not filled: slip event ' + sel.getAttribute('data-cy-id') + ' != ' + eventId);
  const home = txt(cy(selEls, 'home-competitor')[0]), away = txt(cy(selEls, 'away-competitor')[0]);
  if ((leg.home && norm(home) !== norm(leg.home)) || (leg.away && norm(away) !== norm(leg.away)))
    return res(false, null, false, 'not filled: slip shows ' + home + ' - ' + away);
  const market = txt(cy(selEls, 'market-title')[0]), pick = txt(cy(selEls, 'outcome-title')[0]);
  const odds = num(txt(cy(selEls, 'outcome-value')[0]));
  const pickText = home + ' - ' + away + ' | ' + market + ' ' + pick + ' @ ' + odds;

  // 4. stake: Angular input -> native setter + input/change/blur
  let stakeSet = false, win = null;
  const want = Number(leg.stake);
  const input = cy(s, 'input-stake')[0];
  if (input && want > 0) {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    input.focus();
    setter.call(input, want.toFixed(2));
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    input.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true, key: '0' }));
    input.blur();
    input.dispatchEvent(new FocusEvent('focusout', { bubbles: true }));
    for (let i = 0; i < 12; i++) {
      await sleep(250);
      s = slipEls();
      const inp = cy(s, 'input-stake')[0];
      win = num(txt(cy(s, 'betslip-submit-value')[0]));
      const shown = inp ? num(inp.value) : null;
      if (shown !== null && Math.abs(shown - want) < 0.005 && win !== null && odds && Math.abs(win - want * odds) <= Math.max(0.02, want * odds * 0.15)) { stakeSet = true; break; }
    }
  }
  const stakeMsg = stakeSet ? 'stake ' + want.toFixed(2) + ', max win ' + win : 'stake NOT set (type ' + (want ? want.toFixed(2) : '?') + ' by hand)';
  if (leg.odds && odds !== null && Math.abs(odds - Number(leg.odds)) > 0.001)
    return res(false, odds, stakeSet, 'odds changed: ' + odds + ' (planned ' + leg.odds + '); ' + pickText + '; ' + stakeMsg);
  return res(stakeSet, odds, stakeSet, (stakeSet ? 'filled: odds ' : 'filled without stake: odds ') + odds + '; ' + pickText + '; ' + stakeMsg);
}

// Formula.ba ticket fill (runs in the TOP frame on any www.formula.ba prematch page).
// The sportsbook and its slip live in a cross-origin NSoft iframe
// (sports-sm-web.7platform.net), so the top frame cannot click in it or type a stake.
// It uses the sportsbook's own deep link instead: the iframe, when loaded with
//   source=external_cloud&idEventMarket=<market instance id>&idEventMarketOutcome=<outcome instance id>
// runs its store action selectBetFromDeeplink, which puts exactly that outcome on the slip
// (it finds market and outcome by id and does nothing when either is missing).
// Never touches a submit control; the stake must be typed by the operator.
async function fill_formula(leg) {
  const res = (ok, odds, msg, extra) => Object.assign(
    {ok: ok, odds_on_slip: odds, stake_set: false, message: msg}, extra || {});
  const COMPANY = '95408b8e-1a6c-43ae-b32b-157848cc670a';
  const API = 'https://sports-sm-distribution-api.de-2.nsoftcdn.com/api/v1/events/';
  // Catalogue outcome ids per scanner label (scrapers/formula.py OUTCOMES), and market ids.
  const EXPECT = {
    '1x2': {market: 6, outcomes: {'1': 6, 'X': 9, '2': 12}},
    'double_chance': {market: 368, outcomes: {'1X': 1004, '12': 1007, 'X2': 1013}},
    'over_under_2_5': {market: 443, outcomes: {'Under 2.5': 1364, 'Over 2.5': 1415}},
  };
  try {
    if (!/(^|\.)formula\.ba$/.test(location.hostname)) return res(false, null, 'not on formula.ba');
    const eventId = String(leg.event_id || ''), outcomeId = String(leg.outcome_id || '');
    if (!/^\d+$/.test(eventId) || !/^\d+$/.test(outcomeId))
      return res(false, null, 'not filled: leg needs numeric event_id and outcome_id');
    const exp = EXPECT[leg.market_type];
    const expOutcome = exp && exp.outcomes[leg.label];
    if (!expOutcome) return res(false, null, 'not filled: unsupported market/label ' + leg.market_type + ' ' + leg.label);
    if (leg.source_id && String(leg.source_id) !== String(exp.market))
      return res(false, null, 'not filled: source_id ' + leg.source_id + ' != ' + exp.market);

    // 1. Read the event exactly as the sportsbook does (same endpoint, same query shape).
    const lang = encodeURIComponent(JSON.stringify({default: 'hr', events: 'hr', sport: 'hr', category: 'hr', tournament: 'hr', team: 'hr', market: 'hr'}));
    const fmt = encodeURIComponent(JSON.stringify({default: 'array', markets: 'array', events: 'array'}));
    const url = API + eventId + '?companyUuid=' + COMPANY + '&id=' + eventId + '&language=' + lang +
      '&timezone=Europe%2FSarajevo&dataFormat=' + fmt;
    const r = await fetch(url, {credentials: 'omit'});
    if (!r.ok) return res(false, null, 'not filled: event API HTTP ' + r.status);
    const ev = (await r.json()).data;
    if (!ev || String(ev.id) !== eventId) return res(false, null, 'not filled: event not found');
    let market = null, outcome = null;
    for (const m of ev.markets || []) {
      const o = (m.outcomes || []).find(x => String(x.id) === outcomeId);
      if (o) { market = m; outcome = o; break; }
    }
    if (!outcome) return res(false, null, 'not filled: outcome ' + outcomeId + ' not in event (market closed?)');
    if (market.marketId !== exp.market || outcome.outcomeId !== expOutcome || (market.specialValues || []).length)
      return res(false, null, 'not filled: outcome ' + outcomeId + ' is marketId ' + market.marketId +
        '/outcomeId ' + outcome.outcomeId + ', expected ' + exp.market + '/' + expOutcome);
    if (market.active !== 1 || outcome.active !== 1) return res(false, null, 'not filled: market or outcome inactive');
    const odd = Number(outcome.odd);

    // 2. Point the sportsbook iframe at the deep link and wait for its own "Tickets.Changed".
    const frame = document.querySelector('iframe[src*="sports-sm-web.7platform.net"]');
    const link = 'https://www.formula.ba/prematch/1-ponuda/18-nogomet/0-x/0-x/' + eventId +
      '-x?source=external_cloud&idEventMarket=' + market.id + '&idEventMarketOutcome=' + outcome.id;
    if (!frame) return res(false, null, 'not filled: no sportsbook iframe on this page; open ' + link, {link: link});
    const src = new URL(frame.src);
    const set = {section: '1-ponuda', sport: '18-nogomet', category: '0-x', tournament: '0-x',
      event: eventId + '-x', source: 'external_cloud', idEventMarket: String(market.id),
      idEventMarketOutcome: String(outcome.id)};
    for (const k in set) src.searchParams.set(k, set[k]);
    const count = await new Promise(resolve => {
      let initSeen = false;
      const done = v => { removeEventListener('message', on); clearTimeout(t); resolve(v); };
      const on = e => {
        if (e.source !== frame.contentWindow || !e.data || typeof e.data !== 'object') return;
        if (e.data.action === 'Slave.Init') initSeen = true;
        if (initSeen && e.data.action === 'Tickets.Changed') {
          const n = e.data.data && e.data.data.ticket && e.data.data.ticket.betCount;
          if (n > 0) done(n);
        }
      };
      const t = setTimeout(() => done(null), 25000);
      addEventListener('message', on);
      frame.src = src.toString();
    });
    if (!count) return res(false, null, 'not filled: slip did not report the pick within 25 s', {link: link});
    const changed = leg.odds && Math.abs(odd - Number(leg.odds)) > 1e-9;
    const what = (ev.name || '') + ' | ' + market.name + ' | ' + outcome.name + ' @ ' + odd.toFixed(2);
    return res(true, odd,
      (changed ? 'odds changed: ' + Number(leg.odds).toFixed(2) + ' -> ' + odd.toFixed(2) : 'filled: odds ' + odd.toFixed(2)) +
      ' (' + what + '; slip bet count ' + count + '). Type stake ' + leg.stake + ' by hand: the slip is in a cross-origin frame.',
      {odds_changed: !!changed, slip_bet_count: count, link: link});
  } catch (e) {
    return res(false, null, 'not filled: ' + (e && e.message || e));
  }
}

// EVLBet (BetX/Evona Angular 9 app) ticket fill. Never touches #submitSportTicket ("Uplati").
// Runs on https://evlbet.com/sports-betting/offer?match=<Id>  (Id = betradar_id, or -event_id
// when the book has not linked a Betradar id yet). It also works on any EVLBet page that renders
// the wanted odd (the list pages render only 1X2).
// leg = {event_id, home, away, market_type, label, odds, stake, outcome_id?, clear_slip?}
async function fill_evlbet(leg) {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const res = (ok, odds_on_slip, stake_set, message) => ({ ok, odds_on_slip, stake_set, message });
  const UOF = {
    "1x2": { "1": "1/1X2/1", "X": "1/1X2/X", "2": "1/1X2/2" },
    "double_chance": { "1X": "1/DOUBLE_CHANCE/1X", "12": "1/DOUBLE_CHANCE/12", "X2": "1/DOUBLE_CHANCE/X2" },
    "btts": { "GG": "1/BOTH_TEAMS_TO_SCORE/Y", "NG": "1/BOTH_TEAMS_TO_SCORE/N" },
  };
  let wantKey = (UOF[leg.market_type] || {})[leg.label];
  const ou = /^over_under_(\d+)_5$/.exec(leg.market_type || "");
  if (ou) {
    const m = /^(Over|Under) (\d+\.5)$/.exec(leg.label || "");
    if (m && m[2] === ou[1] + ".5") wantKey = `1/TOTAL_GOALS/${m[1]}?sbv=${m[2]}`;
  }
  if (!wantKey) return res(false, null, false, `unsupported market/label ${leg.market_type} ${leg.label}`);
  const num = (t) => { const m = /(\d+(?:[.,]\d+)?)/.exec((t || "").replace(/\s/g, "")); return m ? parseFloat(m[1].replace(",", ".")) : null; };
  const inst = (el) => { const c = el && el.__ngContext__; return Array.isArray(c) ? c[8] : null; };

  // 1. Find the exact odd component: same BetxId (scanner event_id) AND same outcome id / UOF key.
  const findOdd = () => {
    for (const el of document.querySelectorAll("app-sport-betting-offer-odd .offer-odd")) {
      const i = inst(el);
      if (!i || !i.odd || !i.match) continue;
      if (String(i.match.betxId) !== String(leg.event_id)) continue;
      if (i.odd.uofKey !== wantKey) continue;
      if (leg.outcome_id && String(i.odd.id) !== String(leg.outcome_id)) continue;
      return { el, i };
    }
    return null;
  };
  let hit = null;
  for (let t = 0; t < 40 && !(hit = findOdd()); t++) await sleep(250);
  if (!hit) return res(false, null, false, "selection not on this page (event/outcome id not found); open " +
    "https://evlbet.com/sports-betting/offer?match=<betradar_id or -event_id>");
  if (!hit.i.odd.active || hit.i.isDisabled) return res(false, null, false, "selection is suspended on the site");

  // 2. Slip state. Other picks would turn this into an accumulator: refuse unless clear_slip.
  const bets = () => [...document.querySelectorAll("app-sport-ticket .ticket-bet")];
  // Ours = exactly one bet on the slip and this odd component is marked selected.
  const alreadyOurs = () => hit.i.selected && bets().length === 1;
  if (bets().length && !alreadyOurs()) {
    if (!leg.clear_slip) return res(false, null, false, `slip already has ${bets().length} other pick(s); clear it first`);
    for (const b of bets()) { const x = b.querySelector(".delete-bet .icon-cross"); if (x) safeClick(x); }
    for (let t = 0; t < 20 && bets().length; t++) await sleep(200);   // removal is animated
    if (bets().length) return res(false, null, false, "could not clear the slip");
  }
  // 3. Add (clicking an already-selected odd would REMOVE it, so only click when not selected).
  if (!hit.i.selected) { safeClick(hit.el); }
  for (let t = 0; t < 20 && !(bets().length === 1 && hit.i.selected); t++) await sleep(250);
  if (bets().length !== 1 || !hit.i.selected) return res(false, null, false, "pick did not reach the slip");
  const bet = bets()[0];
  const desc = (bet.querySelector(".description") || {}).innerText || "";
  const oddsOnSlip = num((bet.querySelector(".bet-odd") || {}).innerText);
  if (!(desc.includes(leg.home) && desc.includes(leg.away)))
    return res(false, oddsOnSlip, false, `slip shows a different match: ${desc.trim()}`);

  // 4. Stake: type into the ng-select search input, then blur -> app's setStakeValueOnBlur emits it.
  let stakeSet = false;
  const input = document.querySelector("app-ticket-pay-in #payinInput input");
  if (input && leg.stake) {
    const txt = Number(leg.stake).toFixed(2).replace(".", ",");
    input.focus();
    input.dispatchEvent(new FocusEvent("focus"));
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    setter.call(input, txt);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await sleep(150);
    // One blur only: a second blur with an empty search term would reset the stake.
    if (document.activeElement === input) input.blur(); else input.dispatchEvent(new FocusEvent("blur"));
    for (let t = 0; t < 20 && !stakeSet; t++) {
      await sleep(200);
      const shown = num((document.querySelector("app-ticket-pay-in .ng-value-label") || {}).innerText);
      const win = num((document.querySelector("#potentionalWin") || {}).innerText);
      stakeSet = shown !== null && Math.abs(shown - leg.stake) < 0.005 &&
      win !== null && oddsOnSlip !== null && Math.abs(win - leg.stake * oddsOnSlip) <= 0.02 + leg.stake * oddsOnSlip * 0.1;
    }
  }
  const changed = oddsOnSlip !== null && leg.odds && Math.abs(oddsOnSlip - leg.odds) > 1e-9;
  const msg = `${changed ? "odds changed" : "filled"}: odds ${oddsOnSlip}` + (stakeSet ? `, stake ${leg.stake}` : ", stake NOT set");
  return res(true, oddsOnSlip, stakeSet, msg);
}

// ---- dispatch ------------------------------------------------------------
const BOOKS = [
  ['mozzartbet', /(^|\.)mozzartbet\.ba$/, fill_mozzartbet],
  ['mdshop', /(^|\.)mdshop\.ba$/, fill_mdshop],
  ['admiralbet', /(^|\.)admiralbet\.ba$/, fill_mdshop],
  ['betole', /(^|\.)betole\.ba$/, fill_betole],
  ['mbet', /(^|\.)mbet\.ba$/, fill_mbet],
  ['sportplus', /(^|\.)sportplus\.ba$/, fill_sportplus],
  ['premier_kladionica', /(^|\.)premier-kladionica\.com$/, fill_premier_kladionica],
  ['wwin', /(^|\.)wwin\.ba$/, fill_wwin],
  ['maxbet', /(^|\.)maxbet\.ba$/, fill_maxbet],
  ['formula', /(^|\.)formula\.ba$/, fill_formula],
  ['evlbet', /(^|\.)evlbet\.com$/, fill_evlbet],
];
const PREFIX = 'bharb1:';
const LEG_KEYS = new Set(['book', 'mode', 'url', 'event_id', 'betradar_id', 'home', 'away', 'market_type',
  'label', 'odds', 'stake', 'outcome_id', 'source_id', 'source_context', 'clear_slip', 'live', 'surebet_id']);
const prim = (v) => v === null || ['string', 'number', 'boolean'].includes(typeof v);
const decodeLeg = (text) => {
  const s = String(text || '').trim();
  if (!s.startsWith(PREFIX)) return null;
  let leg;
  try {
    const b = atob(s.slice(PREFIX.length).replace(/-/g, '+').replace(/_/g, '/'));
    leg = JSON.parse(new TextDecoder().decode(Uint8Array.from(b, (c) => c.charCodeAt(0))));
  } catch (e) { return null; }
  if (!leg || typeof leg !== 'object' || Array.isArray(leg)) return null;
  for (const [k, v] of Object.entries(leg)) {
    if (!LEG_KEYS.has(k)) return null;
    if (k === 'source_context') {
      if (!v || typeof v !== 'object' || Array.isArray(v) || !Object.values(v).every(prim)) return null;
    } else if (!prim(v)) return null;
  }
  if (!BOOKS.some((b) => b[0] === leg.book) || !leg.market_type || !leg.label) return null;
  return leg;
};
const host = location.hostname;
const here = BOOKS.find((b) => b[1].test(host));
const banner = (tone, title, detail) => {
  const old = document.getElementById('bharb-fill-banner');
  if (old) old.remove();
  const box = document.createElement('div');
  box.id = 'bharb-fill-banner';
  const bg = { ok: '#14532d', warn: '#78350f', error: '#7f1d1d', info: '#1e3a8a' }[tone] || '#1e3a8a';
  box.setAttribute('style', 'position:fixed;top:8px;left:50%;transform:translateX(-50%);z-index:2147483647;' +
    'max-width:min(680px,94vw);padding:10px 36px 10px 14px;border-radius:8px;font:14px/1.4 system-ui,sans-serif;' +
    'color:#fff;background:' + bg + ';box-shadow:0 4px 18px rgba(0,0,0,.35);white-space:pre-wrap');
  const head = document.createElement('strong');
  head.textContent = 'BH_Arb: ' + title;
  const body = document.createElement('div');
  body.textContent = detail || '';
  const x = document.createElement('span');
  x.textContent = '×';
  x.setAttribute('style', 'position:absolute;top:6px;right:12px;cursor:pointer;font-size:18px');
  x.addEventListener('click', () => box.remove());
  box.append(head, body, x);
  document.documentElement.appendChild(box);
};
if (!here) {
  banner('error', 'not a supported bookmaker page', 'Open the leg from the BH_Arb slip ("Fill ticket"), then click the bookmarklet on that page.');
  return;
}
let leg = decodeLeg(window.name);
if (!leg || leg.book !== here[0]) {
  const pasted = window.prompt('BH_Arb: paste the leg code (the dashboard copied it when you pressed "Fill ticket")', '');
  if (pasted === null) return;
  leg = decodeLeg(pasted);
}
if (!leg) {
  banner('error', 'no leg code', 'The leg code is missing or not valid. Press "Fill ticket" on the leg in BH_Arb again.');
  return;
}
if (leg.book !== here[0]) {
  banner('error', 'wrong bookmaker', 'This leg is for ' + leg.book + ', but this page is ' + here[0] + '.');
  return;
}
const what = (leg.home || '') + ' – ' + (leg.away || '') + ' · ' + leg.label + ' @ ' + leg.odds;
banner('info', 'filling ' + leg.book + '…', what);
let r;
try {
  r = await here[2](leg);
} catch (e) {
  r = { ok: false, odds_on_slip: null, stake_set: false, message: 'not filled: ' + (e && e.message ? e.message : String(e)) };
}
r = r || { ok: false, odds_on_slip: null, stake_set: false, message: 'not filled: no result' };
const msg = String(r.message || '');
const slipOdds = r.odds_on_slip === null || r.odds_on_slip === undefined ? null : Number(r.odds_on_slip);
const planned = Number(leg.odds);
const stakeText = leg.stake ? Number(leg.stake).toFixed(2) : '?';
if (r.phase === 'reload') {
  banner('info', 'slip written, page reloading', 'Click the bookmarklet once more after the page loads to set the stake.');
} else if (slipOdds === null || !/^\s*(filled|odds changed)/i.test(msg)) {
  banner('error', 'NOT filled – place this leg by hand', what + '\n' + msg);
} else if (planned > 0 && Math.abs(slipOdds - planned) > 0.0049) {
  banner('warn', 'ODDS CHANGED: slip ' + slipOdds + ', planned ' + planned,
    'The surebet may be gone. Re-check it in BH_Arb before placing anything.\n' + msg);
} else if (!r.stake_set) {
  banner('warn', 'pick on the slip – type the stake ' + stakeText + ' by hand', what + '\n' + msg);
} else {
  banner('ok', 'filled: ' + leg.label + ' @ ' + slipOdds + ', stake ' + stakeText,
    'Check the slip, then place it yourself. ' + msg);
}
window.__bharbLastFill = { version: BHARB_FILL_VERSION, book: here[0], result: r };
})();
