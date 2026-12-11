# Operator alerts

P1-5. The scanner can notify an operator when a new surebet clears a threshold,
a feed goes stale or a book is quarantined, a book reaches the scheduled-scan
backoff threshold, or a resource budget is crossed.

The default is **no transport**. A checkout that configures nothing sends
nothing, and `/api/health` still reports zero counters.

## Configure

Set either or both transports in `.env` (or the systemd `EnvironmentFile`):

```bash
# Generic webhook: one JSON POST per alert.
ALERT_WEBHOOK_URL=https://example.invalid/bh-arb

# Telegram: both values are required.
ALERT_TELEGRAM_BOT_TOKEN=...
ALERT_TELEGRAM_CHAT_ID=...
```

| Variable | Default | Meaning |
|---|---|---|
| `ALERT_WEBHOOK_URL` | empty | POST `{kind, signature, mode, title, message}` as JSON; a surebet message adds `data.surebets` (per surebet: kickoff, profit, stake total, min return, oldest price age, and per leg book, pick, odds, stake, link). |
| `ALERT_TELEGRAM_BOT_TOKEN` | empty | Telegram bot token. Never logged or exposed. |
| `ALERT_TELEGRAM_CHAT_ID` | empty | Destination chat id. |
| `ALERT_MIN_PROFIT_PERCENT` | `3.0` | Minimum `profit_percent` for a surebet alert. |
| `ALERT_DEDUPE_MINUTES` | `60` | At most one alert per signature in this window. |
| `ALERT_RETRY_ATTEMPTS` | `3` | Attempts per transport, from the alert worker. |
| `ALERT_RETRY_BASE_SECONDS` | `1.0` | Exponential backoff base. |
| `COVERAGE_FLAG_ALERT_THRESHOLD` | `1` | Minimum coverage-budget flag count for `coverage_drop`; `0` disables it. |
| `MAPPING_COVERAGE_FLOOR` | `0.95` | Ratio of mapped rows in families the registry prices below which `mapping_coverage_low` fires (SR8-3: the full-offer long tail is reported but not judged). |
| `MAPPING_COVERAGE_MIN_ROWS` | `20` | Denominator below which mapping coverage is not judged. |
| `COVERAGE_ALERT_CONSECUTIVE_SCANS` | `2` | Consecutive `stale_data` / `no_priced_boards` scans before `zero_result_reason`. |

## Behaviour

- **Dedupe** is keyed by a hash of match, market, leg identities and the
  one-point profit bucket. A price move inside the same bucket is the same
  opportunity; crossing into the next bucket is a new alert. The server keeps
  the record in `cache/alert_dedupe.json` (D4), written by the alert worker
  after each delivery, so a restart does not re-send what already went out.
  An alert that failed on every transport is forgotten, so the next scan
  sends it again instead of suppressing it.
- **One surebet message per scan** (D4). A scan's new surebets above the
  threshold go out as one message, best first, at most 8; any more are named
  as "+N more" and sent with the next scan. Each surebet shows its kickoff
  (Sarajevo time), the whole-KM stake split for `DEFAULT_INVESTMENT`
  (`engine.pricing_invariant.rounded_stakes`, the dashboard's default
  rounding) with its minimum return, the oldest leg's price age, and each
  leg's destination link where the leg has one. The message is queued before
  the scan writes its caches, so it does not wait on the large persist step.
- **Delivery is asynchronous.** A single daemon worker sends the queued alert
  and retries with exponential backoff. A webhook timeout or a Telegram 500
  cannot block or fail the scan that produced the alert.
- **Failures are counted and logged by type only.** The raw exception can repeat
  a webhook URL or a Telegram bot token, so it is never logged.
- **Health and metrics expose counts, never secrets.** `/api/health` has
  `alerts.sent`, `alerts.failed`, `alerts.suppressed`, `alerts.pending` and
  transport names. Prometheus gets
  `bh_alerts_sent_total`, `bh_alerts_failed_total` and
  `bh_alerts_suppressed_total`, labelled by kind (and transport for sent/failed,
  `reason="dedupe"` for suppressed).
- **Triggers** (the `kind` label in brackets). Surebets at or above
  `ALERT_MIN_PROFIT_PERCENT` (`surebet`), stale feed per book (`feed_stale`), a
  quarantined or degraded book with its reasons (`book_quarantined`,
  `book_degraded`), the scheduled-scan backoff threshold (`book_failing`),
  cache budget (`cache_budget`), RSS budget (`rss_budget`), a peer-populated
  coverage drop (`coverage_drop`), mapping coverage below its floor
  (`mapping_coverage_low`), and a repeated `stale_data` / `no_priced_boards`
  zero (`zero_result_reason`). The Settings button sends `test`. Coverage
  alerts carry the peer evidence,
  baseline-scan count or numerator/denominator they were decided on. Degraded
  books still price, but they are named so a missing market family cannot stay
  silent for a whole run.
- **Coverage is a warning.** A coverage alert never drops, merges or approves a
  group; the certainty gate is unchanged. See `docs/COVERAGE_BUDGET.md` for the
  SLO denominators and the trend series.
- **Alert bodies use dashboard labels.** They carry the match, market, profit
  and one line per leg, not the full scan payload or any API key.
  A Telegram message is cut at 4000 characters (the Bot API limit is 4096).

## Check it

Settings → **Alerts** (M12-3) shows where alerts go and the sent/failed
counters, read from `/api/health`. When a transport is configured it also
offers **Send test alert**: one message ("BH_Arb test alert") through the
normal worker and dedupe, so a mistyped chat id fails on the spot instead of
silently for days. One test per minute is allowed; a second press inside
that minute is suppressed.

```bash
# Counters and transport names (no URLs or tokens)
curl -fsS http://127.0.0.1:8000/api/health | python -m json.tool | grep -A8 '"alerts"'

# One test message through the same worker the scans use (API key required)
curl -fsS -X POST -H "X-API-Key: $API_KEY" http://127.0.0.1:8000/api/alerts/test
# → {"queued": true, "transports": ["telegram"]}; 409 when nothing is configured

# Prometheus
curl -fsS -H "X-API-Key: $API_KEY" http://127.0.0.1:8000/api/metrics | grep bh_alerts
```

`POST /api/alerts/test` needs the `scan` scope, returns only `queued` and
the transport names — never a URL, token or chat id — and sends nothing
unless the operator presses the button.

The offline tests use a fake transport:
`python -m pytest tests/test_alerts.py tests/test_alerts_d4.py`.

## Notes

- A webhook URL should be treated as a secret if it embeds a token. Put it in
  `.env` or the systemd environment file, not in the repository.
- Alerts are a notification path, not a health guarantee. Keep the existing
  `/api/health`, `/api/metrics` and dashboard banners as the source of truth.
