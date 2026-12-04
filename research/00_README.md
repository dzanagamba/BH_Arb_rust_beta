# Scraper architecture map and research — index

Written 2026-11-07 by research agents; read-only investigation. Line numbers drift:
re-check before relying on one. The backlog built from these briefs became the
`SR*` rows of `ROADMAP.md`; the closed ones are in git
(`git show 3be565c:docs/archive/ROADMAP_2026-11-11.md` holds `SR0`…`SR7`).
REL1-11 deleted the briefs nothing cited (`01`, `02`, `03`, `07`); read them
with `git show 3be565c:research/<file>`. Every brief is a dated record; the
summary below describes the repository as of 2026-11-07.

| File | Contents |
|------|----------|
| `04_http_reliability_research.md` | httpx ecosystem, retry, rate limiting, circuit breakers, observability, frameworks; adopt/borrow/avoid verdicts |
| `05_browser_automation_research.md` | Playwright features and lifecycle, Crawlee, Crawl4AI, scrapy-playwright, alternatives; adopt/borrow/avoid verdicts |
| `06_parser_contract_testing_research.md` | Wire schemas, snapshot tests, record/replay, property tests, contract testing, drift detection |
| `../docs/RESEARCH_ARBITRAGE_2026-11-04.md` | Market and community research (2026-11-04): base rates, stale prices, account limits, what mature products do |

**Since then (2026-11-28):** eleven adapters, all plain HTTP through
`scrapers/transport.py` since SR12-6 (2026-11-21); Chromium serves only the
link checks and fixture capture. Formula and EVLBet (on SportsOfferApi v3)
were added on 2026-11-28. The operator kept the launcher's automation markers
as the SR0-1 exception (`AGENTS.md` → "Scraper rules"). For the current state
read `docs/SESSION_BRIEF.md`.

## Summary (2026-11-07)

- 10 adapters: 7 plain httpx (mdshop, betole, evlbet, maxbet, mbet, sportplus,
  premier_kladionica), 3 Playwright hybrids reading network JSON (mozzartbet,
  admiralbet, wwin). No DOM parsing, no websockets.
- One process, `asyncio.gather` per scan, `Semaphore(3)` for browsers, no
  scan-level timeout; a fresh httpx client and a fresh Chromium per scrape.
- One shared retry helper (3 attempts, 5xx/network, no jitter, no 429/403
  handling), not used by three books; per-book scheduled backoff after 3 failures.
- Anti-breakage is strong at the parsed-result level (pydantic, dated fixture
  contracts, quarantine, coverage deltas, stale/outlier guards) and weak at the
  raw-payload and transport level (no wire schemas, no transport tests, no
  browser replay).
- The browser launcher masks automation markers (`scrapers/base.py:32`,
  `:50-55`), which conflicts with the no-evasion rule; flagged for an operator
  decision (SR0-1).
