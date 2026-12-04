# Surebet leg destinations — dated coverage record

**Checked:** 2026-11-03; re-checked 2026-11-11 (SR9-1, and SR9-2 for the
MaxBet ticket and WWIN live); Formula, EVLBet and the ticket filler 2026-11-28  
**Scope:** the eleven enabled football books (Formula and EVLBet were added on
2026-11-28, prematch only; their rows carry their own dates).  
**Method:** operator spot check in the OpenChamber browser against each book's
own site. No bookmaker credentials were stored and no bet was placed. A route is
confirmed only when the fixture (and, for a ticket-filled route, the populated
selection) was seen on the page.

The machine-readable record is `config/bookmaker_destinations.json`. It is the
only input to `engine/destinations.py`; the dashboard does not infer a label
from the presence of a URL. A route without a confirmed proof is never used at a
higher rung: a ticket route without a populated-ticket proof is not a ticket, and
a per-event route without a fixture proof is not a match page.

## Route ladder

| Rung | Meaning |
|---|---|
| `ticket_filled` | The fixture opens with this leg's selection already on the ticket. Where the site accepts it, the planned stake is shown too. |
| `match_page` | The per-event page for the fixture. |
| `search` | The book's own spelling, offered for copying (and a search URL only when one is confirmed). |
| `competition` | The book's competition page. |

## Prematch

Re-checked 2026-11-11 (SR9-1) against fixtures from that day's scan; each
route's `proof.method` in the JSON record says whether the OpenChamber panel,
plain headless Chromium, or both showed it.

| Book | Best route | URL pattern | Identifier | Confirmed sample (2026-11-11) |
|---|---|---|---|---|
| Mozzartbet | match page | `https://www.mozzartbet.ba/sr/kladjenje/sport/1/match/{event_id}` | feed event id | `10105660`, America Mineiro – Avai (panel) |
| MDShop | ticket filled | `https://www.mdshop.ba/sport-site/sr/#/betting/prematch?sport=Fudbal&ticketItems={ticket_items}` | NSoft `[sport, region, competition, event, bet, outcome]` | `7060446`, America MG – Avai; 1 @ 3.90 on the slip (panel) |
| Admiralbet | ticket filled | `https://www.admiralbet.ba/sport-site/sr/#/betting/prematch?sport=Fudbal&ticketItems={ticket_items}` | NSoft `[sport, region, competition, event, bet, outcome]` | `7060446`, America MG – Avai; 1 @ 3.90 on the slip (panel) |
| Betole | match page | `https://www.betole.ba/match-special/{event_id}` | feed event id (not `matchCode`) | `91420001`, America MG – Avai (operator's browser and headless; the panel renders all of Betole blank) |
| MBet | match page | `https://mbet.ba/single?id={event_id}` | feed event id | `e:fb:ame-ava:0002`, America MG – Avai (panel) |
| SportPlus | competition + manual prefill script | `https://www.sportplus.ba/prematch/betting` | book spelling for copying | page opened; no per-event route found yet (SR9-2) |
| Premier Kladionica | competition | `https://www.premier-kladionica.com/ponuda/` | book spelling for copying | page opened; no per-event route found yet (SR9-2) |
| WWIN | **match page (new)** | `https://wwin.ba/kladjenje/#/top-bets/match/{event_id}` | feed event id | `4730200`, America MG – Avai SC (operator's browser and headless; the panel shows an empty shell) |
| MaxBet | **ticket filled (new)** | `https://www.maxbet.ba/ba/sportsbook/match/{event_id}?outcome={outcome_id}` | feed event id + the row's own `odds[].outcomes[].id` | `1027619`, CD Universitario – Herrera FC; 1 @ 1.55 on the slip with the site's default stake (headless). Falls back to the confirmed match page when the row id is absent (SR9-2) |
| Formula | **match page (new, 2026-11-28)** | `https://www.formula.ba/prematch/1-ponuda/18-nogomet/0-x/0-x/{event_id}-x` | feed event id | `3736086`, Sloga Doboj – Radnik Bijeljina (headless, 2026-11-28): the site routes by the id alone and rewrites the placeholder slugs to the canonical URL. Ticket prefill not checked. Prematch only. |
| EVLBet | competition (2026-11-28) | `https://evlbet.com` | book spelling for copying | home page opens in the operator's own browser (reported in chat); headless Chromium renders an empty shell. No per-event route known. Prematch only. |

## Live

| Book | Best route | URL pattern | Identifier | Confirmed sample (2026-11-11) |
|---|---|---|---|---|
| Mozzartbet | **competition (demoted)** | `https://www.mozzartbet.ba/sr/uzivo` | book spelling for copying | The live page needs the live-feed id (`/sr/uzivo/mec/1/74723528` opened Czech Republic M19 – Netherland M19), but the adapter's live rows carry the prematch id, which opens nothing. SR9-2; closed as an accepted limitation (SR8-1, 2026-11-12) — no live Mozzartbet rows exist to link |
| MDShop | ticket filled | `…/#/betting/live?sport=Fudbal&ticketItems={ticket_items}` | NSoft ids | `7070062`, Bangladesh – Sri Lanka; selection on the slip (headless) |
| Admiralbet | ticket filled | `…/#/betting/live?sport=Fudbal&ticketItems={ticket_items}` | NSoft ids | `7070062`, Bangladesh – Sri Lanka; selection on the slip (headless) |
| Betole | search fallback (copy-only) | — | book spelling for copying | not re-checked: no live leg from this book is priced, so there is nothing to link yet. (Live legs are priced since SR8-1, 2026-11-11; no live route has a confirmed proof, so they stay copy-only.) |
| MBet | **match page (route changed)** | `https://mbet.ba/live?id={event_id}` | feed event id | `e:fb:cze-net:0001`, Czech Republic U19 – Netherlands U19 (panel and headless); the old `single-live?id=` is now a 404 |
| SportPlus | competition (URL changed) | `https://www.sportplus.ba/live/betting` | book spelling for copying | `/live` is now a 404; `/live/betting` is the site's own live link |
| Premier Kladionica | competition (URL changed) | `https://www.premier-kladionica.com/live` | book spelling for copying | `/live` lists the in-play rows; `/ponuda/` does not |
| WWIN | **match page (new)** | `https://wwin.ba/kladjenje-uzivo/#/match/{event_id}` | feed live event id | `4732588`, Z.Podbrezova – Z.Moravce (operator's browser, 2026-11-11; the panel shows an empty shell, as for prematch) |
| MaxBet | **ticket filled (new)** | `https://www.maxbet.ba/ba/sportsbook/match/{event_id}?outcome={outcome_id}` | feed event id + the row's own `odds[].outcomes[].id` | `1032215`, CD Ibiza Islas Pitiusas – UD Arenal at HT; 1 @ 1.21 on the slip (headless). Falls back to the confirmed match page when the row id is absent (SR9-2) |
| Formula | none (live not covered) | — | — | not checked (2026-11-28): live is an accepted limitation, so no live leg exists to link |
| EVLBet | none (live not covered) | — | — | not checked (2026-11-28): live is an accepted limitation, so no live leg exists to link |

### Gate vs destination (MaxBet)

Until 2026-11-11 `config/bookmaker_deeplinks.json` declared MaxBet's route as
`https://sportsbook.maxbet.ba/match/{event_id}`, which renders blank in a
browser. By operator decision (2026-11-11) the declaration now names the page
that opens the fixture, `https://www.maxbet.ba/ba/sportsbook/match/{event_id}`,
for both modes; the fallback is `https://www.maxbet.ba/ba`. Event identity and
`route_pattern_verified` are unchanged.

### Operator browser checks (2026-11-11)

The operator opened the WWIN prematch route
(`#/top-bets/match/4730200`) and the Betole match route
(`/match-special/91420001`) in a normal browser and both showed the fixture. The
OpenChamber panel renders both sites as an empty shell, so it is not the reference
for these two books. WWIN prematch is a confirmed match page. Later the same day
the operator opened the WWIN live route for a live fixture from that day's scan
(`#/match/4732588`, Z.Podbrezova – Z.Moravce) and reported that it opens the
fixture, so WWIN live is a confirmed match page too.

## SportPlus manual ticket prefill

SportPlus has no per-event URL and no ticket query parameter. Its Angular page
keeps the slip in `localStorage["cn-prematch.ticket"]`: an object with `pairs`, `info` and
`type`. On load, `checkTicketFromStorage` matches each pair against the current
offer by `matchId`, `market.code` and `odd.alias`, then recalculates the slip.

The dashboard therefore keeps the honest `competition` label and additionally
offers **Copy SportPlus prefill script (manual, not a link)**. The script:

1. fetches `/api/v1/prematch/offer` (the response is XML-wrapped JSON),
2. finds the match by the scraper's `sportplus_match_id`,
3. finds the market by `sportplus_market_code`,
4. finds the selection by the alias recorded for that outcome,
5. writes one pair to `localStorage["cn-prematch.ticket"]` and reloads the page.
   The site restores only the pick: the stored stake is ignored and the stake box
   starts at 1.00 (2026-11-28 probe), so the stake is typed by hand, or by the
   ticket filler below.

It never places a bet. It is not labelled `ticket_filled` because a URL cannot
perform it and the operator must paste it into the SportPlus page console. The
live offer has a different shape, so the script is prematch-only.

The ticket filler's SportPlus fill (below) makes the same `cn-prematch.ticket`
write from the site's own offer and then types the stake on a second click.
The dashboard still offers this script next to it, for a browser without the
bookmarklet.

## Honest limits

- **NSoft stake.** MDShop and Admiralbet accept the selection and its odds in
  the URL (`ticketItems`). They do not accept a stake query parameter, so the
  slip shows the site's default stake. The dashboard labels these links
  “pick prefilled; set stake” and still shows the planned stake for copying.
- **MaxBet stake.** `?outcome=<row id>` puts the selection and its price on the
  slip; the stake stays the site's default (0.50 BAM). No stake parameter was
  found, so the ticket label also says “pick prefilled; set stake”. The row id is
  the `id` of each `odds[].outcomes[]` entry in the adapter's own list response;
  `outcomeId` is the market-type id and fills nothing.
- **Betole live.** The client route `live-special/{matchCode}` exists — in the
  first pass the sampled live event `273` opened Shakhtar Donetsk U19 –
  Sporting CP U19 — but the attempts recorded in the JSON (2026-11-03, events
  `116` and `213`) answered "no data for this match", so the route stays
  unproven. When this was written the scraper did not price Betole live (its
  desk feed exposes rest-of-match markets without a score field). Since SR8-1
  (2026-11-11) it prices Betole live from pick codes proven against the site's
  own pages (`docs/evidence/2026-11-11-sr8-1-live.md`); with no confirmed live
  route, a live Betole leg gets the copy-only search fallback instead of an
  invented link.
- **Operator-browser truth.** The first pass confirmed several routes only in a
  headless probe. Re-checking them one by one in the actual operator browser
  changed the classification: Betole prematch/live, WWIN prematch/live and
  MaxBet prematch/live render blank or generic pages, so they are recorded as
  failed routes. WWIN and MaxBet use a confirmed competition page; Betole's own
  site rendered blank even at the competition page, so it is a copy-only search
  fallback. (2026-11-11: MaxBet is resolved by the `/ba/sportsbook/match/` path;
  WWIN opens in headless Chromium but still not in the panel. The operator's own
  browser then confirmed Betole prematch and WWIN prematch and live as match
  pages; see "Operator browser checks".) The attempts are in the JSON record.
  This is the intended behaviour: a route the operator cannot reach is not
  called a match page.
- **Search URLs.** Mozzartbet, MDShop, Admiralbet, Betole, MBet, SportPlus,
  Premier Kladionica, WWIN and MaxBet expose in-page search, not a stable
  query-string URL. Their search rung therefore offers the book's own spelling
  for copying instead of inventing a query URL. When a competition URL is also
  recorded, the dashboard uses that clickable page and keeps the spelling for
  its in-page search. Formula and EVLBet (2026-11-28) have no search rung
  recorded; their legs use the confirmed match or home page above.
- **No gate effect.** These destinations never set `deep_link_verified`, never
  change a group's status, and are not part of the certainty gate. A manual link
  check still cannot make an unverified group display.

## On-demand link check (SR9-3)

The slip's **Check links** button calls `POST /api/surebets/{id}/check-links`
(`scan` scope). For each leg whose destination is a filled ticket or a match
page, the server opens the URL in its own fresh browser context (no cookies
kept between legs, so one leg's filled slip cannot leak into the next) and reads
the page's rendered accessibility text:

- **opens the match** — both team names, as the book spells them in
  `listings`, appear on the page. A competition page that does not show the
  fixture fails;
- **ticket has the pick** — for a `ticket_filled` leg, the text after the page's
  own slip wording (Tiket/Listić/Selekcije…) repeats both team names and the
  pick. An empty slip ("Vaš tiket je prazan") fails, and so does a page with no
  slip wording at all;
- a line market also needs its side (više/manje/over/under) and its line, so the
  other side of the same line does not pass.

A leg with only a search or competition destination is reported as skipped — it
has no per-fixture page to open, and "we never tried" is not a failure. The
result lists every leg with its status and the check's time, and it is advisory:
it never sets `deep_link_verified`, never changes a group's status and never
submits anything. Each surebet has its own rate window
(`SUREBET_LINK_CHECK_MIN_INTERVAL_SECONDS`, 30 s by default), so a double-click
cannot queue a second browser run, while checking several cards in a row is
normal. The check never runs inside a scan and shares the deep-link checker's
one-browser lock.

The captured page text the check is tested against lives in
`tests/fixtures/link_check/` (MaxBet filled and empty slip, MDShop filled slip, a
MaxBet home page).

## Reachability labels (SR9-4)

Without opening anything, the dashboard shows how many of a surebet's legs can
reach the fixture: each card carries `Match links: N/M`, and every leg pill whose
destination is only a search or competition page is dimmed with a dashed edge
and a “no per-match link” title. In the slip, such a leg carries a “no per-match
link” tag and its copyable book spelling moves to the front of the row, because
that is what the operator needs on a book with no per-event page. These labels
are display only: they never hide or deprioritise a surebet, and they never
change the certainty gate. Hiding or deprioritising unlinked surebets needs an
operator decision recorded in SR9-4 before it exists.

## Ticket filler (bookmarklet, 2026-11-28)

One bookmarklet, installed once from **Settings → Ticket filler** (drag the
“BH_Arb fill” link to the bookmarks bar), fills the slip on every enabled book.
On a leg, **Fill ticket** (or **Fill pick** where the stake cannot be typed)
opens the book's fill page in a new tab with the leg as data in `window.name`
and copies the same leg code. On that page the operator clicks the bookmark: it
puts that one pick on the slip, types the planned stake, reads the slip back
and shows a banner: *filled*, *ODDS CHANGED* (slip price ≠ planned price; the
surebet may be gone), *type the stake by hand*, or *NOT filled – place by hand*.

**It never places a bet** (invariant 9). Every click goes through `safeClick`,
which refuses any control whose text or attributes read like a submit, login
or payment action (Uplati, Potvrdi, Ispiši, Prijavi, Freebet, Poslovnica,
`betslip-submit`, …); nothing submits a form or presses Enter.
`tests/test_ticket_filler.py` pins that only the guard clicks. The leg is
validated data (known keys, plain values, a known book matching the page's
host); the bookmarklet never runs code it is handed, so a site that names a
window cannot make it do anything else. It never logs in, and it fails closed:
an exact selection that is not on the page is reported, never replaced by a
nearby cell.

Source: `frontend/js/bharb-fill.js` (one `fill_<book>()` per site, each from a
probe of that site's page). Served: `frontend/js/bharb-fill.min.js`, rebuilt
with `python scripts/build_bookmarklet.py` (`--check` in tests; the link must
stay under Firefox's ~64 KB bookmark limit, budget 62,000 characters).

The machine-readable proof is the `fill` block of each mode in
`config/bookmaker_destinations.json`: the fill page, the method, and one dated
proof per market (`ticket_confirmed`, `stake_confirmed`, the sample event and
the odds seen on the slip). `engine.destinations.build_fill` offers the filler
only for a market with a confirmed proof; live has no `fill` block and never
borrows the prematch one. The filler never touches the certainty gate.

Proof run (2026-11-28, plain headless Chromium, no login, the shipped minified
bookmarklet with the leg handed over in `window.name`): 44 legs on 11 books,
the pick landed on the slip on all 44; the stake was typed and accepted
(payout = stake × odds) on all but Formula.

| Book | Fill page | Markets proven | Stake | How |
|---|---|---|---|---|
| Mozzartbet | match page | 1X2, O/U (1.5, 2.5), DC, BTTS | typed | the odds button whose Vue key carries the page's own `fullId` |
| MDShop, Admiralbet | `ticketItems` ticket link | 1X2, O/U (1.5, 2.5), DC, BTTS | typed | the link adds the pick by NSoft ids; the filler confirms `sessionStorage.ticketItemGroups` |
| Betole | match page | 1X2, O/U 1.5 and 2.5 only, DC, BTTS | typed | the one button with the exact caption in the `[bp-id]` market group |
| MBet | match page | 1X2, O/U (1.5, 2.5) | typed | the button whose React key is the book's odd key (`ofb:tg:3+`) |
| SportPlus | `/prematch/betting` | 1X2, O/U 2.5, DC, BTTS | typed (second click) | writes `cn-prematch.ticket` from the site's own offer and reloads; click the bookmark again for the stake |
| Premier Kladionica | `/ponuda` | 1X2, O/U (1.5, 2.5) | typed | adds the whole offer (SVE) if needed; the cell by `tr[data-who]` + its title code |
| WWIN | match page | 1X2, O/U 2.5 | typed | `[data-bet-type-id]` / `[data-outcome]` in the single match pane |
| MaxBet | match page (no `?outcome=`) | 1X2, O/U (1.5, 2.5), DC, BTTS | typed | `button[data-cy-id=<outcome id>]` inside the shadow roots |
| Formula | match page | 1X2, O/U 2.5, DC | **by hand** | reloads the cross-origin sportsbook frame with its own deep link; a bookmarklet cannot reach the frame's stake box |
| EVLBet | `/sports-betting/offer?match=<betradar id or -event id>` | 1X2, O/U 2.5, DC, BTTS | typed | the odd component whose Angular context has this event, market key and outcome id |

“O/U (1.5, 2.5)” is recorded as the pattern `over_under_*`: those fillers find a
line by the book's own ids or line text and refuse a line they cannot find
exactly. Elsewhere only the listed lines are offered.

### Limits

- **Live is not offered.** WWIN live filled an Over 3.5 in a probe (the same
  method), but no live leg was proven through the shipped bookmarklet; MBet,
  Premier, SportPlus and EVLBet live pages are built differently.
- **The slip is cleared or refused.** Mozzartbet, WWIN, MBet, MaxBet and
  SportPlus replace what is on the slip; MDShop, Admiralbet, Premier and EVLBet
  refuse while other picks are on it ("clear it and run again"), so a stake
  never lands on an accumulator. Betole adds the pick but then refuses the
  stake if the slip was not empty ("clear them and retry").
- **Firefox** clears `window.name` on some cross-site navigations; the
  bookmarklet then asks for the leg code, which **Fill ticket** copied. Not run in
  Firefox; the fillers use plain DOM/storage JavaScript only.
- **Redesign risk.** Mozzartbet (Vue 2 internals), MBet (React keys) and EVLBet
  (Angular context) read framework internals; a redesign makes them report
  “NOT filled”, never a wrong pick. Re-run the proof after a site change.
- **Phones.** Measured on a 1440-px desktop layout only.
- **Premier Kladionica has no prefilled-ticket link** (2026-11-28 probe). The
  site has no per-event route and reads no query parameter or hash. Adding a
  pick sends no request and writes nothing to localStorage, sessionStorage or
  cookies (only `devID`), and a reload empties the slip, so the slip exists
  only in the open page. Its own "copy ticket" path (`kopiranjeListica`, keyed
  by `dogID.grupaTipID.setTipID.setTipVarID` + `setTipTipID`) is reachable
  only through a MessageChannel from the site's embedded ticket-archive frame,
  never from a URL. The bookmarklet is therefore the only way to prefill it.
- **MaxBet `?outcome=`** (the ticket link above): in two headless loads on
  2026-11-28 the logged-out site cleared the pick after its auth check. Not yet
  re-checked in the operator's browser; the filler does not use the parameter.
