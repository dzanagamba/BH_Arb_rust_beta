# Premier Kladionica per-event route probe — D7 (2026-12-11)

**Question:** is there a URL that opens one football event on
`www.premier-kladionica.com`, buildable from what `Match` already carries
(`event_id` = the book's `dogID`), so a Premier leg could land on a
`match_page` destination instead of the `/ponuda/` competition page?

**Method:** plain headless Chromium via the project's
`scrapers.base.launch_browser()` (no login, no bet placed). The offer was
navigated the way an operator clicks it: date menu → SVE → NOGOMET →
competition → event row. Candidate URL forms were then loaded fresh with a
real `dogID` taken from the rendered rows. Five page loads in total.

## What clicking does (no URL ever changes)

Every step stayed at `https://www.premier-kladionica.com/ponuda`:

1. On load the offer pane is empty ("Prikaz je trenutno prazan...") until a
   league is picked in the left menu (`ponuda.png`).
2. Left-menu items carry `data-who` selection paths, e.g. the football
   sport `10.8760.3.2.-9999...2` (NOGOMET) and a competition
   `10.8760.3.2.4135.54.621.620.-9999...3` (BiH PREMIJER LIGA).
3. Event rows are `tr[data-who="<dogID>.<grupaTipID>.<setTipID>.1"]`, e.g.
   `4625802.2.1546.1` for Sarajevo–Čelik.
4. Clicking the team cell **expands that one event's full market list in
   place** on the same page ("povratak na normalan prikaz" appears;
   `event_click.png` shows Sarajevo–Čelik, kickoff 13.12. ned 17:30, with
   UTAKMICA / KLAĐENJE NA POBJEDU / ZBROJ GOLOVA / OBA DAJU GOL blocks).
   The URL does not change — no path, query or hash is written.

## Candidate URL forms tested (real dogID 4625802, Sarajevo–Čelik)

| URL | Result |
|---|---|
| `/ponuda/4625802` | HTTP **404** |
| `/ponuda/?event=4625802` | 200, inert empty offer, fixture never rendered |
| `/ponuda/?dogID=4625802` | 200, inert empty offer (`candidate_last.png`) |
| `/ponuda/#4625802` | 200, inert empty offer |

Static check of every JS chunk the page loads: **no `searchParams.get(...)`
call exists**; the only `location.hash` reads are the Next.js router's
generic title handling. Fresh-load storage holds only Raygun keys. The
offer page reads no query parameter or hash, so no URL form can select an
event. This matches the 2026-11-03 attempts already recorded in
`config/bookmaker_destinations.json` ("/ponuda/<id> and ?event=<id> both
return 404 or an inert list") and the 2026-11-28 ticket probe in
`docs/DESTINATIONS.md`.

## Identifiers

- Required by any conceivable template: `dogID` — **already on `Match`**
  as `event_id` (and `match_code`).
- The competition id (`grupaDogID`, e.g. 620 for BiH Premijer Liga) appears
  only inside the menu's `data-who` path; the adapter does not carry it on
  `Match` (only the league name). It would not help: no tested form that
  could consume either id opens the fixture.

## Conclusion

There is **no per-event route to record**. The single-event view exists
only as in-page state reached through menu clicks. Per D7's rule, no
`match_page` rung was added to `config/bookmaker_destinations.json`, and
the gate-side declaration in `config/bookmaker_deeplinks.json`
(`supports_event_id: false`) is unchanged — it remains correct. Premier
legs keep the confirmed competition destination plus the ticket-filler
hand-off, which is the only way to prefill a Premier slip.

Events seen live during the probe (BiH Premijer Liga, 2026-12-11):
Široki Brijeg–Velež (12.12. 16:00), Zrinjski–Sloga Doboj (12.12. 18:30),
Željezničar–Radnik Bijeljina (13.12. 15:00), Sarajevo–Čelik (13.12. 17:30).
