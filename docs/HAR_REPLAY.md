# HAR replay for the browser books (SR4-8; dormant since SR12-6)

The HAR record/replay machinery covers books that fetch their JSON from inside
a loaded page (SR4-8a), because only then can Playwright see and serve every
request. **SR12-6 moved every book off the shared browser** — mozzartbet reads
the Bosnian Mozzart portal API (`www.mozzart.ba`), and admiralbet and wwin
read their JSON APIs over plain HTTP — so no browser book remains, no
committed HAR fixture exists, and this flow is dormant. It does not change
what reaches pricing: a replay is a test, never a data source.

When a browser book returns (a declaration with `transport: "browser"`), the
flow comes back exactly as it was:

1. Register the book's API prefixes in `REPLAY_PREFIXES`
   (`scrapers/har_fixtures.py`).
2. Record a capture through the real adapter:

   ```bash
   python scripts/capture_har.py --books <book>
   ```

   The script keeps the page document plus the book's API calls (everything
   else — analytics, chat widgets, images, fonts, JS bundles — is dropped: a
   replay aborts what is not in the file and the adapter needs none of it),
   scrubs every `cookie`/`set-cookie`/`authorization`/`proxy-authorization`
   header and empties the HAR's cookie jar, writes
   `tests/fixtures/har/<book>.har.gz` with a `<book>.meta.json` sidecar, and
   replays the new file offline so the sidecar's expected output is measured,
   not assumed.
3. Re-run the replay any time:

   ```bash
   BH_ARB_TEST_BROWSER=1 python -m pytest tests/test_browser_har_replay.py
   ```

   The replay runs the real `scrape()` from the committed file
   (`route_from_har(not_found="abort")`) and asserts the sidecar's recorded
   output. `ci.yml` does not run it; the separate manual workflow
   `.github/workflows/browser.yml` runs it with the other Chromium tests.

A HAR is a **transport** recording, not a market fixture: the parser
contracts are the dated captures in `tests/fixtures/markets/`. The files are
gzipped because a raw capture is 9–88 MB; a committed set should stay under a
couple of megabytes (bounded by capping the per-event offers kept, if a book's
full offer is one request per event — the rule mozzartbet's ~72 MB captures
needed before SR12-6 moved it off the browser path; that cap,
`MAX_REPLAY_OFFERS`, was removed with it).
