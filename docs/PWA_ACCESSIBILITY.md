# PWA, accessibility and Bosnian UI

The N2-5 localization and accessibility work is documented in
[`ACCESSIBILITY.md`](ACCESSIBILITY.md). This file keeps the installable-shell
facts that predate it.

## Installable shell

- `frontend/manifest.webmanifest` declares name, short name, start URL `/`,
  standalone display and theme colours, plus 192 and 512 pixel icons (one
  `maskable`). The PNGs were rendered once with no image dependency and are
  committed under `frontend/icons/` (the one-off generator was removed on
  2026-11-16, git history `3d805db`).
- `frontend/sw.js` caches only `/`, the versioned stylesheets (`style.css`,
  `skins.css`) and scripts (`i18n.js`, `app.js`) the document actually requests
  (`?v=<hash>`, filled by the server from the files' bytes — UX1-12), the
  manifest and the two icons. It **never**
  caches `/api/` responses or odds: a stale service-worker cache would be a
  second stale-feed layer.
- The worker uses network-first and falls back to the cached shell **only for a
  navigation request**. A missing script, stylesheet or font fails as itself
  (`Response.error()`), so an asset request can never be answered with HTML.
  Asset lookups use `ignoreSearch` so a version bump still resolves.
- `/index.html` is not part of the shell: the server serves the document at `/`
  only, and a 404 in the install list aborts the whole install. Registration is
  optional and guarded by `'serviceWorker' in navigator`.
- The "Enable browser alerts" button requests permission and then **sends a
  confirmation notification** (through the ready service worker, or the page
  constructor when there is none), so the label reflects a working grant, not
  only a stored permission.

## Language

The full catalog is `frontend/js/i18n.js`; `tr()` and
`refreshLocalizedViews()` in `app.js` apply it. The language select in
Settings → Language (`#filter-language`) writes `localStorage.language`, sets
`<html lang>` and repaints generated views.
`tests/test_i18n_coverage.py` enforces coverage; see `ACCESSIBILITY.md` for the
conventions.

## Accessibility hooks

- Skip link to `#main` (`tabindex="-1"` on the main region), visible on focus.
- Tab buttons use `role="tab"`, `aria-selected`, `aria-controls` and a roving
  `tabindex`; their keydown handler is in `handleTabKeydown`. The two feed-mode
  tabs in the top bar use the same contract, both control
  `#surebets-panel`, and share `handleModeTabKeydown`.
- Live regions: the error banner is `role="alert"`; the freshness banner is
  `role="status"` with no extra `aria-live` (the role already implies polite,
  M9-11); the feed-integrity strip, slip status (`#slip-status`) and toast are
  `role="status"` with `aria-live="polite"`, and the sweep status is
  `aria-live="polite"`. The slip pane itself is not a live region: announcing
  every price tick and stake edit made the whole panel noisy, so only the
  opened fixture is announced.
- The surebet lists are `role="listbox"` grids that name the selected row
  through `aria-activedescendant` (M9-11).
- Every generated link/button is a real `<button>`/`<a>` with an accessible
  label; no inline handlers.
- Form controls have a visible `<span>` label or `aria-label`.
- The Settings gear exposes `aria-expanded`/`aria-controls`; the drawer is a
  modal `role="dialog"`. Opening it moves focus to its first control, Tab stays
  inside it (`trapDrawerFocus`), and closing it (button, backdrop or Escape)
  returns focus to the gear.

The machine checks, axe runner and keyboard path are in
`tests/test_accessibility_axe.py` and `scripts/a11y_audit.py`.
